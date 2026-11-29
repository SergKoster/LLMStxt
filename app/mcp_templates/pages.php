<?php
/* ---------- Данные сайта: страницы читаются с самого сайта в момент запроса ---------- */

define('MCP_PAGES_MAX', 200);          // сколько страниц сайта знает поиск
define('MCP_PAGE_TTL', 900);           // через сколько секунд перечитывать страницу для поиска
define('MCP_URLS_TTL', 3600);          // через сколько секунд заново смотреть карту сайта
define('MCP_SEARCH_BUDGET', 10);       // сколько секунд поиск может читать страницы
define('MCP_FETCH_MAX_BYTES', 2097152);
define('MCP_CACHE_TEXT_CHARS', 8000);  // сколько текста страницы держим для поиска

function mcp_site_problem()
{
    if (!function_exists('curl_init') && !ini_get('allow_url_fopen')) {
        return 'на хостинге выключены и curl, и allow_url_fopen — серверу нечем читать страницы сайта';
    }
    return null;
}

function mcp_site_has_tool($name, $config)
{
    return true;
}

function mcp_site_instructions($config)
{
    return '';
}

/* --- Чтение страниц --- */

/** Один запрос без переадресаций: array(код, тип, тело, Location) или null. */
function mcp_fetch_once($url)
{
    if (function_exists('curl_init')) {
        $body = '';
        $ch = curl_init($url);
        curl_setopt_array($ch, array(
            CURLOPT_RETURNTRANSFER => false,
            CURLOPT_FOLLOWLOCATION => false,
            CURLOPT_CONNECTTIMEOUT => 4,
            CURLOPT_TIMEOUT => 8,
            CURLOPT_USERAGENT => 'site-mcp/1.0',
            CURLOPT_ENCODING => '',
            CURLOPT_PROTOCOLS => CURLPROTO_HTTP | CURLPROTO_HTTPS,
            CURLOPT_WRITEFUNCTION => function ($ch, $chunk) use (&$body) {
                $body .= $chunk;
                return strlen($body) > MCP_FETCH_MAX_BYTES ? 0 : strlen($chunk); // больше — обрываем
            },
        ));
        curl_exec($ch);
        $status = (int)curl_getinfo($ch, CURLINFO_RESPONSE_CODE);
        $type = (string)curl_getinfo($ch, CURLINFO_CONTENT_TYPE);
        $location = (string)curl_getinfo($ch, CURLINFO_REDIRECT_URL);
        curl_close($ch);
        return $status ? array($status, $type, substr($body, 0, MCP_FETCH_MAX_BYTES), $location) : null;
    }
    $context = stream_context_create(array('http' => array(
        'follow_location' => 0, 'timeout' => 8, 'ignore_errors' => true, 'user_agent' => 'site-mcp/1.0',
    )));
    $body = @file_get_contents($url, false, $context, 0, MCP_FETCH_MAX_BYTES);
    if ($body === false || empty($http_response_header)) {
        return null;
    }
    $status = 0;
    $type = '';
    $location = '';
    foreach ($http_response_header as $line) {
        if (preg_match('~^HTTP/\S+\s+(\d+)~', $line, $m)) {
            $status = (int)$m[1];
        } elseif (stripos($line, 'Content-Type:') === 0) {
            $type = trim(substr($line, 13));
        } elseif (stripos($line, 'Location:') === 0) {
            $location = trim(substr($line, 9));
        }
    }
    return array($status, $type, $body, $location);
}

/** Страница этого сайта: array(код, тип, тело, итоговый адрес) или null. Чужие сайты не открываем. */
function mcp_fetch($url, $config, $readingRobots = false)
{
    for ($hop = 0; $hop < 4; $hop++) {
        if (!mcp_same_site($url, $config)) {
            return null;
        }
        $path = (string)parse_url($url, PHP_URL_PATH);
        $decoded = rawurldecode($path);
        $robots = $readingRobots && $path === '/robots.txt';
        if (mcp_path_hidden($path, $config) || (!$robots && !mcp_in_folder($path, $config))
            || preg_match('~(?:^|/)[.]{1,2}(?:/|$)~', $decoded) || strpos($decoded, '\\') !== false) {
            return null;
        }
        $answer = mcp_fetch_once($url);
        if (!$answer) {
            return null;
        }
        list($status, $type, $body, $location) = $answer;
        if ($status >= 300 && $status < 400 && $location !== '') {
            $url = mcp_absolute($location, $url);
            continue;
        }
        return array($status, $type, $body, $url);
    }
    return null;
}

function mcp_absolute($href, $base)
{
    $href = trim(html_entity_decode((string)$href, ENT_QUOTES, 'UTF-8'));
    if (preg_match('~^https?://~i', $href)) {
        return $href;
    }
    $parts = parse_url($base);
    $root = $parts['scheme'] . '://' . $parts['host'] . (isset($parts['port']) ? ':' . $parts['port'] : '');
    if (strpos($href, '//') === 0) {
        return $parts['scheme'] . ':' . $href;
    }
    if (strpos($href, '/') === 0) {
        return $root . $href;
    }
    $dir = isset($parts['path']) ? preg_replace('~/[^/]*$~', '/', $parts['path']) : '/';
    return $root . $dir . $href;
}

/** Путь — внутри папки сайта: сайт может лежать в папке домена, а в корне — другой сайт (этап 12.1). */
function mcp_in_folder($path, $config)
{
    $folder = rawurldecode((string)parse_url($config['site_url'], PHP_URL_PATH));
    $path = rawurldecode((string)$path);
    return $folder === '' || $folder === '/' || strpos($path, $folder) === 0 || $path === rtrim($folder, '/');
}

/** Корень домена — там лежит robots.txt, даже если сайт в папке. */
function mcp_domain_root($config)
{
    $parts = parse_url($config['site_url']);
    return $parts['scheme'] . '://' . $parts['host'] . (isset($parts['port']) ? ':' . $parts['port'] : '') . '/';
}

/** Адрес похож на страницу этого сайта, которую можно показывать. */
function mcp_page_url($url, $config)
{
    $url = preg_replace('~#.*$~', '', (string)$url);
    if (!mcp_same_site($url, $config)) {
        return null;
    }
    $path = (string)parse_url($url, PHP_URL_PATH);
    if (!mcp_in_folder($path, $config)) {
        return null;
    }
    if (mcp_path_hidden($path, $config) || preg_match('~\.(pdf|jpe?g|png|gif|webp|svg|ico|zip|rar|7z|docx?|xlsx?|pptx?|mp3|mp4|avi|mov|xml|txt|json|css|js|exe|apk)$~i', $path)) {
        return null;
    }
    return $url;
}

/* --- Разбор страницы --- */

function mcp_jsonld_products($html, $pageUrl)
{
    $products = array();
    if (!preg_match_all('~<script[^>]+application/ld\+json[^>]*>(.*?)</script>~is', $html, $blocks)) {
        return $products;
    }
    foreach ($blocks[1] as $block) {
        $stack = array(json_decode(html_entity_decode(trim($block), ENT_QUOTES, 'UTF-8'), true));
        while ($stack && count($products) < 100) {
            $item = array_pop($stack);
            if (!is_array($item)) {
                continue;
            }
            $type = isset($item['@type']) ? (array)$item['@type'] : array();
            if (in_array('Product', $type, true) && !empty($item['name']) && is_string($item['name'])) {
                $offer = isset($item['offers']) && is_array($item['offers']) ? $item['offers'] : array();
                if ($offer && array_keys($offer) === range(0, count($offer) - 1)) {
                    $offer = is_array($offer[0]) ? $offer[0] : array();
                }
                $price = isset($offer['price']) ? $offer['price'] : (isset($offer['lowPrice']) ? $offer['lowPrice'] : '');
                $availability = isset($offer['availability']) && is_string($offer['availability']) ? $offer['availability'] : '';
                $products[] = array(
                    'name' => mcp_cut($item['name'], 200),
                    'price' => is_scalar($price) ? trim($price . ' ' . (isset($offer['priceCurrency']) && is_string($offer['priceCurrency']) ? $offer['priceCurrency'] : '')) : '',
                    'stock' => stripos($availability, 'OutOfStock') !== false ? 'нет в наличии'
                        : (stripos($availability, 'PreOrder') !== false ? 'под заказ'
                        : (stripos($availability, 'InStock') !== false ? 'в наличии' : '')),
                    'url' => isset($item['url']) && is_string($item['url']) ? mcp_absolute($item['url'], $pageUrl) : $pageUrl,
                );
                continue;
            }
            foreach ($item as $value) {
                if (is_array($value)) {
                    $stack[] = $value;
                }
            }
        }
    }
    return $products;
}

function mcp_parse_page($url, $html)
{
    $title = preg_match('~<title[^>]*>(.*?)</title>~is', $html, $m) ? trim(preg_replace('~\s+~u', ' ', html_entity_decode($m[1], ENT_QUOTES, 'UTF-8'))) : '';
    $isArticle = (bool)preg_match('~"@type"\s*:\s*"(Article|BlogPosting|NewsArticle)"~', $html)
        || (bool)preg_match('~/(blog|news|novosti|stati|statya|articles?|journal|zhurnal)/.+~i', (string)parse_url($url, PHP_URL_PATH))
        // запись блога без JSON-LD: og:type article (SEO-плагины) или класс single-post у body (WordPress)
        || (bool)preg_match('~<meta[^>]+property=["\']og:type["\'][^>]+content=["\']article["\']|<body[^>]+class=["\'][^"\']*\bsingle-post\b~i', $html);
    $date = preg_match('~"datePublished"\s*:\s*"(\d{4}-\d{2}-\d{2})~', $html, $d) ? $d[1] : '';
    if ($date === '' && $isArticle && preg_match('~article:published_time["\'][^>]*content=["\'](\d{4}-\d{2}-\d{2})~i', $html, $d)) {
        $date = $d[1];
    }
    return array(
        'title' => $title !== '' ? $title : $url,
        'text' => mcp_html_to_text($html),
        'products' => mcp_jsonld_products($html, $url),
        'article' => $isArticle,
        'date' => $date,
    );
}

/** Ссылки страницы на этот же сайт. */
function mcp_links($html, $base, $config)
{
    $links = array();
    if (preg_match_all('~<a\s[^>]*href\s*=\s*["\']([^"\']+)["\']~i', $html, $m)) {
        foreach ($m[1] as $href) {
            if (preg_match('~^(mailto|tel|javascript|data):~i', $href)) {
                continue;
            }
            $url = mcp_page_url(mcp_absolute($href, $base), $config);
            if ($url !== null) {
                $links[$url] = true;
            }
        }
    }
    return array_keys($links);
}

/* --- Кэш для поиска (во временной папке хостинга) --- */

function mcp_cache_file($config)
{
    return rtrim(sys_get_temp_dir(), '/\\') . '/mcp-pages-' . md5('v2|' . __FILE__ . '|' . mcp_json($config)) . '.json';
}

function mcp_cache_load($config)
{
    $data = @json_decode((string)@file_get_contents(mcp_cache_file($config)), true);
    return is_array($data) && isset($data['pages']) ? $data : array('urls' => array(), 'urls_at' => 0, 'pages' => array());
}

function mcp_cache_save($config, $cache)
{
    $file = mcp_cache_file($config);
    $part = $file . '.' . getmypid() . '.part';
    if (@file_put_contents($part, mcp_json($cache)) !== false) {
        @rename($part, $file);
    }
}

/** Адреса страниц: из sitemap.xml (и из robots.txt), иначе — ссылки с главной. */
function mcp_discover($config)
{
    $root = $config['site_url'];
    $sitemaps = array($root . 'sitemap.xml', $root . 'sitemap_index.xml');
    $robots = mcp_fetch(mcp_domain_root($config) . 'robots.txt', $config, true);
    if ($robots && $robots[0] === 200 && preg_match_all('~^\s*Sitemap:\s*(\S+)~im', $robots[2], $m)) {
        $sitemaps = array_merge($m[1], $sitemaps);
    }
    $urls = array();
    $seen = array();
    $read = 0;
    while ($sitemaps && $read < 6 && count($urls) < MCP_PAGES_MAX) {
        $sitemap = array_shift($sitemaps);
        if (isset($seen[$sitemap])) {
            continue;
        }
        $seen[$sitemap] = true;
        $read++;
        $answer = mcp_fetch($sitemap, $config);
        if (!$answer || $answer[0] !== 200 || stripos($answer[2], '<loc') === false) {
            continue;
        }
        preg_match_all('~<loc>\s*(.*?)\s*</loc>~is', $answer[2], $locs);
        $nested = stripos($answer[2], '<sitemapindex') !== false;
        foreach ($locs[1] as $loc) {
            $loc = html_entity_decode($loc, ENT_QUOTES, 'UTF-8');
            if ($nested) {
                $sitemaps[] = $loc;
            } elseif (($url = mcp_page_url($loc, $config)) !== null) {
                $urls[$url] = true;
            }
        }
    }
    $home = mcp_fetch($root, $config);
    if ($home && $home[0] === 200) {
        $urls = array($home[3] => true) + $urls;
        foreach (mcp_links($home[2], $home[3], $config) as $url) {
            $urls[$url] = true;
        }
    }
    return array_slice(array_keys($urls), 0, MCP_PAGES_MAX);
}

/** Дочитывает страницы, которых нет в кэше или которые устарели, пока есть время. */
function mcp_refresh($config, $budget)
{
    $started = microtime(true);
    $cache = mcp_cache_load($config);
    if (!$cache['urls'] || time() - $cache['urls_at'] > MCP_URLS_TTL) {
        $cache['urls'] = mcp_discover($config);
        $cache['urls_at'] = time();
        $cache['pages'] = array_intersect_key($cache['pages'], array_flip($cache['urls']));
    }
    $queue = array();
    foreach ($cache['urls'] as $url) {
        $at = isset($cache['pages'][$url]) ? $cache['pages'][$url]['at'] : 0;
        if (time() - $at > MCP_PAGE_TTL) {
            $queue[$url] = $at;
        }
    }
    asort($queue); // сначала те, что ни разу не читали, потом самые старые
    foreach (array_keys($queue) as $url) {
        if (microtime(true) - $started > $budget) {
            break;
        }
        $answer = mcp_fetch($url, $config);
        if (!$answer || $answer[0] !== 200 || stripos($answer[1], 'html') === false) {
            unset($cache['pages'][$url]);
            continue;
        }
        $page = mcp_parse_page($answer[3], $answer[2]);
        $page['text'] = mcp_cut($page['text'], MCP_CACHE_TEXT_CHARS);
        $page['at'] = time();
        $cache['pages'][$url] = $page;
    }
    mcp_cache_save($config, $cache);
    return $cache;
}

function mcp_coverage_note($cache)
{
    $total = count($cache['urls']);
    $read = count($cache['pages']);
    return $read < $total ? "\n\n(Просмотрено $read из $total страниц сайта. Повторите запрос позже — сервер дочитает остальные.)" : '';
}

/** Приписка ассистенту (этап 12.6, ответ владельца 2-A): поиск — по копии страниц, точные данные — в get_page. */
function mcp_fresh_note()
{
    return "\n\n(Цены и наличие здесь — по копии страниц не старше " . (int)round(MCP_PAGE_TTL / 60)
        . ' минут. Точные — через get_page по адресу страницы.)';
}

function mcp_words($text)
{
    $words = preg_split('~[^\p{L}\p{N}]+~u', mcp_strtolower((string)$text), -1, PREG_SPLIT_NO_EMPTY);
    return array_values(array_filter($words, function ($word) {
        return mcp_strlen($word) >= 2;
    }));
}

function mcp_snippet($text, $words)
{
    $lower = mcp_strtolower($text);
    $at = 0;
    foreach ($words as $word) {
        $found = mcp_strpos($lower, $word, 0);
        if ($found !== false) {
            $at = max(0, $found - 100);
            break;
        }
    }
    $snippet = preg_replace('~\s+~u', ' ', mcp_substr($text, $at, 300));
    return ($at > 0 ? '…' : '') . mcp_cut($snippet, 300);
}

/** Самопроверка: открыли адрес сервера в браузере — читается ли сайт (этап 11.4.3). */
function mcp_pages_selfcheck($config)
{
    $head = 'MCP-сервер работает.';
    $home = mcp_fetch($config['site_url'], $config);
    if (!$home) {
        return $head . ' Но прочитать сайт ' . $config['site_url'] . ' не получилось: сайт не открылся (или хостинг '
            . 'не пускает запросы наружу). Проверьте, что сайт открывается в браузере.';
    }
    if ($home[0] !== 200) {
        return $head . ' Но сайт ' . $config['site_url'] . ' ответил ошибкой ' . $home[0]
            . ' — серверу нечего читать. Проверьте адрес сайта в настройках в начале файла.';
    }
    if (mcp_strlen(mcp_html_to_text($home[2])) < 200 && preg_match('~<div[^>]+id=["\'](root|app|__next)["\']~i', $home[2])) {
        return $head . ' Сайт ' . $config['site_url'] . ' открывается, но его текст рисуют скрипты — серверу почти '
            . 'нечего читать. Включите на сайте предварительную отрисовку страниц.';
    }
    return null;
}

if (!function_exists('mcp_site_selfcheck')) {
    function mcp_site_selfcheck($config)
    {
        $problem = mcp_pages_selfcheck($config);
        return $problem !== null ? $problem
            : 'MCP-сервер работает и читает сайт ' . $config['site_url'] . '. Подключите этот адрес в ИИ-ассистенте.';
    }
}

if (!function_exists('mcp_site_call')) {
    function mcp_site_call($name, $args, $config)
    {
        return mcp_pages_call($name, $args, $config);
    }
}

function mcp_pages_call($name, $args, $config)
{
    switch ($name) {
        case 'search_site':
            $words = mcp_words(mcp_arg_string($args, 'query'));
            $limit = mcp_limit($args);
            if (!$words) {
                throw new McpToolError('Укажите, что искать.');
            }
            $cache = mcp_refresh($config, MCP_SEARCH_BUDGET);
            $scores = array();
            foreach ($cache['pages'] as $url => $page) {
                $title = mcp_strtolower($page['title']);
                $text = mcp_strtolower($page['text']);
                $score = 0;
                foreach ($words as $word) {
                    $score += 5 * substr_count($title, $word) + min(20, substr_count($text, $word));
                }
                if ($score > 0) {
                    $scores[$url] = $score;
                }
            }
            arsort($scores);
            $lines = array();
            $seen = array(); // одна страница по двум адресам (/ и /index.html) — один результат
            foreach (array_keys($scores) as $url) {
                $page = $cache['pages'][$url];
                $key = md5($page['title'] . '|' . $page['text']);
                if (isset($seen[$key])) {
                    continue;
                }
                $seen[$key] = true;
                $lines[] = '- ' . $page['title'] . "\n  " . $url . "\n  " . mcp_snippet($page['text'], $words);
                if (count($lines) >= $limit) {
                    break;
                }
            }
            return ($lines ? implode("\n", $lines) . mcp_fresh_note() : 'Ничего не найдено.') . mcp_coverage_note($cache);

        case 'get_page':
            $url = mcp_page_url(mcp_arg_string($args, 'url', 2000), $config);
            $answer = $url === null ? null : mcp_fetch($url, $config);
            if (!$answer || $answer[0] !== 200 || stripos($answer[1], 'html') === false || mcp_page_url($answer[3], $config) === null) {
                throw new McpToolError('Страница не найдена или закрыта. Можно читать только страницы этого сайта.');
            }
            $page = mcp_parse_page($answer[3], $answer[2]);
            $text = $page['title'] . "\n" . $answer[3] . "\n\n";
            foreach ($page['products'] as $product) {
                $text .= '- ' . $product['name'] . ($product['price'] !== '' ? ' — ' . $product['price'] : '') . ($product['stock'] !== '' ? ' (' . $product['stock'] . ')' : '') . "\n";
            }
            return mcp_cut($text . ($page['products'] ? "\n" : '') . $page['text'], MCP_MAX_TEXT_CHARS);

        case 'list_pages':
            $cache = mcp_refresh($config, 3);
            $lines = array();
            foreach ($cache['urls'] as $url) {
                $lines[] = '- ' . (isset($cache['pages'][$url]) ? $cache['pages'][$url]['title'] . ' — ' : '') . $url;
            }
            return $lines ? implode("\n", $lines) : 'Страницы не найдены.';

        case 'get_contacts':
            $cache = mcp_refresh($config, 3);
            $contactUrl = null;
            foreach ($cache['urls'] as $url) {
                if (preg_match('~/(contacts?|kontakty?|kontakti|контакты)(/|$|\.)~iu', rawurldecode((string)parse_url($url, PHP_URL_PATH)))) {
                    $contactUrl = $url;
                    break;
                }
            }
            $text = '';
            foreach (array_filter(array($contactUrl, $config['site_url'])) as $url) {
                $answer = mcp_fetch($url, $config);
                if ($answer && $answer[0] === 200) {
                    $text .= "\n" . mcp_html_to_text($answer[2]);
                    // Ссылки tel: и mailto: — самые точные контакты
                    if (preg_match_all('~href\s*=\s*["\'](?:tel|mailto):([^"\'?]+)~i', $answer[2], $m)) {
                        $text .= "\n" . implode("\n", array_map('rawurldecode', $m[1]));
                    }
                }
            }
            $found = mcp_find_contacts($text);
            $result = implode("\n", $found);
            if ($contactUrl) {
                $result .= "\n\nСтраница контактов: " . $contactUrl . "\n" . mcp_cut(isset($cache['pages'][$contactUrl]) ? $cache['pages'][$contactUrl]['text'] : '', 3000);
            }
            return trim($result) === '' ? 'Контакты на сайте не найдены.' : trim($result);

        case 'list_products':
            $words = mcp_words(mcp_arg_string($args, 'query'));
            $limit = mcp_limit($args);
            $cache = mcp_refresh($config, MCP_SEARCH_BUDGET);
            $lines = array();
            $seen = array();
            $any = false; // есть ли на просмотренных страницах товары вообще
            foreach ($cache['pages'] as $page) {
                foreach ($page['products'] as $product) {
                    $any = true;
                    $key = $product['name'] . '|' . $product['url'];
                    if (isset($seen[$key])) {
                        continue;
                    }
                    $name = mcp_strtolower($product['name']);
                    foreach ($words as $word) {
                        if (mcp_strpos($name, $word, 0) === false) {
                            continue 2;
                        }
                    }
                    $seen[$key] = true;
                    $lines[] = '- ' . $product['name'] . ($product['price'] !== '' ? ' — ' . $product['price'] : '')
                        . ($product['stock'] !== '' ? ' (' . $product['stock'] . ')' : '') . "\n  " . $product['url'];
                }
            }
            $lines = array_slice($lines, 0, $limit);
            if ($lines) {
                return implode("\n", $lines) . mcp_fresh_note() . mcp_coverage_note($cache);
            }
            $empty = $any
                ? 'Товаров по запросу «' . mcp_arg_string($args, 'query') . '» не найдено. Попробуйте другое слово или list_products без query.'
                : 'Товары с ценами не найдены: на страницах нет разметки товаров. Попробуйте search_site.';
            return $empty . mcp_coverage_note($cache);

        case 'list_articles':
            $words = mcp_words(mcp_arg_string($args, 'query'));
            mcp_limit($args); // неверный limit — ошибка до чтения сайта
            $cache = mcp_refresh($config, MCP_SEARCH_BUDGET);
            $articles = array();
            foreach ($cache['pages'] as $url => $page) {
                if (empty($page['article'])) {
                    continue;
                }
                $haystack = mcp_strtolower($page['title'] . ' ' . $page['text']);
                foreach ($words as $word) {
                    if (mcp_strpos($haystack, $word, 0) === false) {
                        continue 2;
                    }
                }
                $articles[$url] = $page;
            }
            uasort($articles, function ($a, $b) {
                return strcmp($b['date'], $a['date']);
            });
            $lines = array();
            foreach (array_slice($articles, 0, mcp_limit($args), true) as $url => $page) {
                $lines[] = '- ' . ($page['date'] !== '' ? $page['date'] . ' ' : '') . $page['title'] . "\n  " . $url . "\n  " . mcp_snippet($page['text'], $words);
            }
            return ($lines ? implode("\n", $lines) : 'Статьи не найдены.') . mcp_coverage_note($cache);
    }
    throw new McpToolError('Неизвестный инструмент.');
}
