<?php
/* ---------- Данные сайта на WordPress через его открытое API (этап 11.4.6) ----------
 * Сервер лежит не в папке WordPress, а на другом хостинге: записи, страницы и товары WooCommerce
 * берёт из API WordPress (только то, что API отдаёт всем: опубликованное). API закрыт — читает
 * страницы сайта (pages.php ниже). Страница и контакты — всегда по страницам, как видит посетитель.
 */

define('MCP_WP_FIELDS', 'link,title,excerpt,date');

/** Ответ API WordPress (массив) или null. Пробует /wp-json/… и запасной ?rest_route=…. */
function mcp_wpapi($config, $route, $params)
{
    static $style = null; // какой адрес ответил — в пределах одного запроса
    $query = http_build_query($params);
    $urls = array(
        $config['site_url'] . 'wp-json' . $route . '?' . $query,
        $config['site_url'] . '?rest_route=' . rawurlencode($route) . '&' . $query,
    );
    $order = $style === 1 ? array(1, 0) : array(0, 1);
    foreach ($order as $i) {
        $answer = mcp_fetch($urls[$i], $config);
        if (!$answer || $answer[0] !== 200 || stripos($answer[1], 'json') === false) {
            continue;
        }
        $data = json_decode($answer[2], true);
        if (is_array($data)) {
            $style = $i;
            return $data;
        }
    }
    return null;
}

function mcp_wpapi_visible($item, $config)
{
    if (!is_array($item) || empty($item['link']) || !is_string($item['link']) || !mcp_same_site($item['link'], $config)) {
        return false;
    }
    if (!empty($item['excerpt']['protected']) || !empty($item['content']['protected'])) {
        return false; // запись с паролем
    }
    return !mcp_path_hidden((string)parse_url($item['link'], PHP_URL_PATH), $config);
}

function mcp_wpapi_title($item)
{
    $title = isset($item['title']['rendered']) ? (string)$item['title']['rendered'] : '';
    $title = trim(strip_tags(html_entity_decode($title, ENT_QUOTES | ENT_HTML5, 'UTF-8')));
    return $title !== '' ? $title : $item['link'];
}

function mcp_wpapi_excerpt($item)
{
    $html = isset($item['excerpt']['rendered']) ? (string)$item['excerpt']['rendered'] : '';
    return mcp_cut(preg_replace('~\s+~u', ' ', mcp_html_to_text($html)), 300);
}

function mcp_wpapi_lines($items, $config, $withExcerpt = true)
{
    $lines = array();
    foreach (is_array($items) ? $items : array() as $item) {
        if (!mcp_wpapi_visible($item, $config)) {
            continue;
        }
        $line = '- ' . mcp_wpapi_title($item) . "\n  " . $item['link'];
        $excerpt = $withExcerpt ? mcp_wpapi_excerpt($item) : '';
        $lines[] = $excerpt !== '' ? $line . "\n  " . $excerpt : $line;
    }
    return $lines;
}

/** Товары из Store API WooCommerce (без ключей) или null, если его нет. */
function mcp_wpapi_products($config, $query, $limit)
{
    // Как в самом WooCommerce: без поиска — товары, видимые в каталоге, с поиском — видимые в поиске;
    // «скрытые» (видимость «Скрыто») не отдаём. По умолчанию Store API отдаёт и их (этап 15).
    $params = array('per_page' => $limit, 'catalog_visibility' => $query !== '' ? 'search' : 'catalog');
    if ($query !== '') {
        $params['search'] = $query;
    }
    $data = mcp_wpapi($config, '/wc/store/v1/products', $params);
    if (!is_array($data) || ($data && array_keys($data) !== range(0, count($data) - 1))) {
        return null;
    }
    $lines = array();
    foreach ($data as $item) {
        if (!is_array($item) || empty($item['permalink']) || !mcp_same_site($item['permalink'], $config)
            || mcp_path_hidden((string)parse_url($item['permalink'], PHP_URL_PATH), $config)) {
            continue;
        }
        $prices = isset($item['prices']) && is_array($item['prices']) ? $item['prices'] : array();
        $minor = isset($prices['currency_minor_unit']) ? (int)$prices['currency_minor_unit'] : 0;
        $price = isset($prices['price']) && $prices['price'] !== ''
            ? number_format((float)$prices['price'] / pow(10, $minor), $minor, '.', '') . ' ' . (isset($prices['currency_code']) ? $prices['currency_code'] : '')
            : '';
        $inStock = !isset($item['is_in_stock']) || $item['is_in_stock'] !== false;
        $stock = $inStock ? 'в наличии' : 'нет в наличии';
        if ($inStock && empty($config['hide_stock']) && !empty($item['low_stock_remaining'])) {
            $stock .= ', осталось ' . (int)$item['low_stock_remaining'] . ' шт.';
        }
        $name = trim(html_entity_decode(isset($item['name']) ? (string)$item['name'] : '', ENT_QUOTES | ENT_HTML5, 'UTF-8'));
        $lines[] = '- ' . $name . (trim($price) !== '' ? ' — ' . trim($price) : '') . ' (' . $stock . ")\n  " . $item['permalink'];
    }
    return $lines;
}

/** Ответ по API или null — тогда ответят страницы сайта. */
function mcp_wpapi_call($name, $args, $config)
{
    $limit = mcp_limit($args);
    $query = mcp_arg_string($args, 'query');
    switch ($name) {
        case 'search_site':
            if ($query === '') {
                throw new McpToolError('Укажите, что искать.');
            }
            $params = array('search' => $query, 'per_page' => $limit, '_fields' => MCP_WP_FIELDS);
            $posts = mcp_wpapi($config, '/wp/v2/posts', $params);
            $pages = mcp_wpapi($config, '/wp/v2/pages', $params);
            if ($posts === null && $pages === null) {
                return null;
            }
            $lines = array_merge(mcp_wpapi_lines($pages, $config), mcp_wpapi_lines($posts, $config));
            if (in_array('list_products', $config['tools'], true)) {
                $lines = array_merge($lines, (array)mcp_wpapi_products($config, $query, $limit));
            }
            return $lines ? implode("\n", array_slice($lines, 0, $limit)) : 'Ничего не найдено.';

        case 'list_pages':
            $pages = mcp_wpapi($config, '/wp/v2/pages', array('per_page' => 100, 'orderby' => 'menu_order', 'order' => 'asc', '_fields' => MCP_WP_FIELDS));
            if ($pages === null) {
                return null;
            }
            $lines = mcp_wpapi_lines($pages, $config, false);
            return $lines ? implode("\n", $lines) : 'Страницы не найдены.';

        case 'list_products':
            $lines = mcp_wpapi_products($config, $query, $limit);
            if ($lines === null) {
                return null;
            }
            return $lines ? implode("\n", $lines) : 'Ничего не найдено.';

        case 'list_articles':
            $params = array('per_page' => $limit, 'orderby' => 'date', 'order' => 'desc', '_fields' => MCP_WP_FIELDS);
            if ($query !== '') {
                $params['search'] = $query;
            }
            $posts = mcp_wpapi($config, '/wp/v2/posts', $params);
            if ($posts === null) {
                return null;
            }
            $lines = array();
            foreach ($posts as $item) {
                if (!mcp_wpapi_visible($item, $config)) {
                    continue;
                }
                $date = isset($item['date']) && preg_match('~^(\d{4})-(\d{2})-(\d{2})~', (string)$item['date'], $d) ? "$d[3].$d[2].$d[1] " : '';
                $lines[] = '- ' . $date . mcp_wpapi_title($item) . "\n  " . $item['link'] . "\n  " . mcp_wpapi_excerpt($item);
            }
            return $lines ? implode("\n", $lines) : 'Ничего не найдено.';
    }
    return null; // get_page и get_contacts — по страницам
}

function mcp_site_call($name, $args, $config)
{
    $result = mcp_wpapi_call($name, $args, $config);
    return $result !== null ? $result : mcp_pages_call($name, $args, $config);
}

function mcp_site_selfcheck($config)
{
    $problem = mcp_pages_selfcheck($config);
    if ($problem !== null) {
        return $problem;
    }
    $api = mcp_wpapi($config, '/wp/v2/pages', array('per_page' => 1, '_fields' => 'link'));
    return 'MCP-сервер работает и читает сайт ' . $config['site_url'] . '. '
        . ($api !== null ? 'Данные WordPress берутся через его API.' : 'API WordPress закрыт — сервер будет читать страницы сайта.')
        . ' Подключите этот адрес в ИИ-ассистенте.';
}
