<?php
/* ---------- Данные сайта на WordPress (берутся прямо из базы, только опубликованное) ---------- */

// WordPress подключается в общей области видимости: его файлы рассчитывают на глобальные переменные.
// В плагине (этап 11.4.7) WordPress уже загружен — подключать нечего.
if (!function_exists('get_post') && is_file(__DIR__ . '/wp-load.php')) {
    define('WP_USE_THEMES', false);
    ob_start(); // плагины иногда что-то печатают — в ответ это не попадёт
    require_once __DIR__ . '/wp-load.php';
}
$GLOBALS['MCP_WP_LOADED'] = function_exists('get_post');

function mcp_site_problem()
{
    return $GLOBALS['MCP_WP_LOADED'] ? null : 'файл mcp.php нужно положить в папку WordPress, рядом с wp-config.php';
}

function mcp_site_selfcheck($config)
{
    $count = wp_count_posts('page');
    $pages = $count && isset($count->publish) ? (int)$count->publish : 0;
    return 'MCP-сервер работает и берёт данные прямо из WordPress (опубликованных страниц: ' . $pages
        . '). Подключите этот адрес в ИИ-ассистенте.';
}

function mcp_wc_ready()
{
    return function_exists('wc_get_product') && post_type_exists('product');
}

function mcp_site_has_tool($name, $config)
{
    if ($name === 'list_products') {
        return mcp_wc_ready();
    }
    return true;
}

function mcp_site_instructions($config)
{
    $about = trim(get_bloginfo('name') . '. ' . get_bloginfo('description'), ' .');
    return $about === '' ? '' : 'О сайте: ' . $about . '.';
}

/** Типы записей, которые отдаём: страницы, записи и (если надо) товары. */
function mcp_wp_types($config)
{
    $types = array('page', 'post');
    if (in_array('list_products', $config['tools'], true) && mcp_wc_ready()) {
        $types[] = 'product';
    }
    return $types;
}

/** Служебные страницы WooCommerce: корзина, оформление, кабинет — не отдаём никогда. */
function mcp_wp_service_ids()
{
    $ids = array();
    if (function_exists('wc_get_page_id')) {
        foreach (array('cart', 'checkout', 'myaccount') as $page) {
            $id = (int)wc_get_page_id($page);
            if ($id > 0) {
                $ids[] = $id;
            }
        }
    }
    return $ids;
}

/** Запись можно показать: опубликована, без пароля, нужного типа, не в скрытых адресах. */
function mcp_wp_allowed($post, $config)
{
    if (!$post || $post->post_status !== 'publish' || $post->post_password !== '') {
        return false;
    }
    if (!in_array($post->post_type, mcp_wp_types($config), true) || in_array((int)$post->ID, mcp_wp_service_ids(), true)) {
        return false;
    }
    if (mcp_path_hidden(parse_url(get_permalink($post), PHP_URL_PATH), $config)) {
        return false;
    }
    if ($post->post_type === 'product') {
        $product = wc_get_product($post->ID);
        if (!$product || !$product->is_visible()) {
            return false;
        }
    }
    return true;
}

function mcp_wp_query($config, $args)
{
    $query = new WP_Query(array_merge(array(
        'post_type' => mcp_wp_types($config),
        'post_status' => 'publish',
        'has_password' => false,
        'no_found_rows' => true,
        'ignore_sticky_posts' => true,
        'suppress_filters' => false,
    ), $args));
    $posts = array();
    foreach ($query->posts as $post) {
        if (mcp_wp_allowed($post, $config)) {
            $posts[] = $post;
        }
    }
    return $posts;
}

function mcp_wp_text($post)
{
    $html = $post->post_content;
    ob_start();
    try {
        $html = apply_filters('the_content', $html); // как видит посетитель: с шорткодами и блоками
    } catch (Throwable $e) {
        $html = strip_shortcodes($post->post_content);
    }
    ob_end_clean();
    return mcp_html_to_text($html);
}

function mcp_wp_excerpt($post)
{
    $text = $post->post_excerpt !== '' ? mcp_html_to_text($post->post_excerpt) : mcp_wp_text($post);
    return mcp_cut(preg_replace('~\s+~u', ' ', $text), 300);
}

function mcp_wp_product_line($product, $config)
{
    $line = $product->get_name();
    $price = $product->get_price();
    if ($price !== '' && $price !== null) {
        $line .= ' — ' . wc_format_decimal($price, wc_get_price_decimals()) . ' ' . get_woocommerce_currency();
    }
    if ($product->is_in_stock()) {
        $stock = 'в наличии';
        if (empty($config['hide_stock']) && $product->managing_stock() && $product->get_stock_quantity() !== null) {
            $stock .= ', ' . (int)$product->get_stock_quantity() . ' шт.';
        }
    } else {
        $stock = 'нет в наличии';
    }
    return $line . ' (' . $stock . ')';
}

function mcp_wp_list($posts, $config, $withExcerpt = true)
{
    if (!$posts) {
        return 'Ничего не найдено.';
    }
    $lines = array();
    foreach ($posts as $post) {
        $title = $post->post_type === 'product' ? mcp_wp_product_line(wc_get_product($post->ID), $config) : get_the_title($post);
        $line = '- ' . html_entity_decode($title, ENT_QUOTES, 'UTF-8') . "\n  " . get_permalink($post);
        if ($withExcerpt) {
            $excerpt = mcp_wp_excerpt($post);
            if ($excerpt !== '') {
                $line .= "\n  " . $excerpt;
            }
        }
        $lines[] = $line;
    }
    return implode("\n", $lines);
}

function mcp_site_call($name, $args, $config)
{
    switch ($name) {
        case 'search_site':
            $query = mcp_arg_string($args, 'query');
            if ($query === '') {
                throw new McpToolError('Укажите, что искать.');
            }
            $found = mcp_wp_query($config, array('s' => $query, 'posts_per_page' => mcp_limit($args) * 2));
            return mcp_wp_list(array_slice($found, 0, mcp_limit($args)), $config);

        case 'get_page':
            $url = mcp_arg_string($args, 'url', 2000);
            if (!mcp_same_site($url, $config)) {
                throw new McpToolError('Можно читать только страницы этого сайта.');
            }
            $id = url_to_postid($url);
            if (!$id && rtrim(parse_url($url, PHP_URL_PATH) ?: '/', '/') === rtrim(parse_url(home_url('/'), PHP_URL_PATH) ?: '/', '/')) {
                $id = (int)get_option('page_on_front'); // главная
                if (!$id) {
                    $about = trim(get_bloginfo('name') . "\n" . get_bloginfo('description'));
                    return ltrim($about . "\n\nПоследние записи:\n")
                        . mcp_wp_list(mcp_wp_query($config, array('post_type' => 'post', 'posts_per_page' => 10)), $config, false);
                }
            }
            $post = $id ? get_post($id) : null;
            if (!$post || !mcp_wp_allowed($post, $config)) {
                throw new McpToolError('Страница не найдена или закрыта.');
            }
            $text = html_entity_decode(get_the_title($post), ENT_QUOTES, 'UTF-8') . "\n" . get_permalink($post) . "\n\n";
            if ($post->post_type === 'product') {
                $text .= mcp_wp_product_line(wc_get_product($post->ID), $config) . "\n\n";
            }
            return mcp_cut($text . mcp_wp_text($post), MCP_MAX_TEXT_CHARS);

        case 'list_pages':
            return mcp_wp_list(mcp_wp_query($config, array('post_type' => 'page', 'posts_per_page' => 100, 'orderby' => 'menu_order title', 'order' => 'ASC')), $config, false);

        case 'get_contacts':
            $page = null;
            foreach (array('contacts', 'kontakty', 'contact', 'kontakti', 'контакты') as $slug) {
                $found = get_page_by_path($slug);
                if ($found && mcp_wp_allowed($found, $config)) {
                    $page = $found;
                    break;
                }
            }
            if (!$page) {
                $found = mcp_wp_query($config, array('post_type' => 'page', 's' => 'Контакты', 'posts_per_page' => 3));
                $page = $found ? $found[0] : null;
            }
            $front = (int)get_option('page_on_front') ? get_post((int)get_option('page_on_front')) : null;
            $text = $page ? mcp_wp_text($page) : '';
            $all = $text . "\n" . ($front && mcp_wp_allowed($front, $config) ? mcp_wp_text($front) : '');
            $result = implode("\n", mcp_find_contacts($all));
            if ($page) {
                $result .= "\n\nСтраница контактов: " . get_permalink($page) . "\n" . mcp_cut($text, 3000);
            }
            return trim($result) === '' ? 'Контакты на сайте не найдены.' : trim($result);

        case 'list_products':
            $args2 = array('post_type' => 'product', 'posts_per_page' => mcp_limit($args) * 2);
            $query = mcp_arg_string($args, 'query');
            if ($query !== '') {
                $args2['s'] = $query;
            }
            return mcp_wp_list(array_slice(mcp_wp_query($config, $args2), 0, mcp_limit($args)), $config);

        case 'list_articles':
            $args2 = array('post_type' => 'post', 'posts_per_page' => mcp_limit($args), 'orderby' => 'date', 'order' => 'DESC');
            $query = mcp_arg_string($args, 'query');
            if ($query !== '') {
                $args2['s'] = $query;
            }
            $posts = mcp_wp_query($config, $args2);
            $lines = array();
            foreach ($posts as $post) {
                $lines[] = '- ' . get_the_date('d.m.Y', $post) . ' ' . html_entity_decode(get_the_title($post), ENT_QUOTES, 'UTF-8')
                    . "\n  " . get_permalink($post) . "\n  " . mcp_wp_excerpt($post);
            }
            return $lines ? implode("\n", $lines) : 'Ничего не найдено.';
    }
    throw new McpToolError('Неизвестный инструмент.');
}
