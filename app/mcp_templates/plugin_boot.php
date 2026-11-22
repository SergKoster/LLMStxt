<?php
/* ---------- Плагин: сервер отвечает по адресу вашсайт/mcp (или вашсайт/?site-mcp) ---------- */

/** Адрес сервера: красивый /mcp, а если в WordPress «простые» постоянные ссылки — ?site-mcp. */
function mcp_plugin_address()
{
    return get_option('permalink_structure') ? home_url('/mcp') : home_url('/?site-mcp');
}

/** Запрос пришёл на адрес сервера. */
function mcp_plugin_requested()
{
    if (isset($_GET['site-mcp'])) {
        return true;
    }
    $path = (string)parse_url(isset($_SERVER['REQUEST_URI']) ? (string)$_SERVER['REQUEST_URI'] : '/', PHP_URL_PATH);
    $home = rtrim((string)parse_url(home_url('/'), PHP_URL_PATH), '/');
    return rtrim($path, '/') === $home . '/mcp';
}

// wp_loaded: WordPress и плагины (WooCommerce) готовы, а страница сайта ещё не собирается.
add_action('wp_loaded', function () {
    if (mcp_plugin_requested()) {
        mcp_main($GLOBALS['MCP_CONFIG']);
    }
}, 0);

// В списке плагинов под названием — адрес, который нужно подключить в ассистенте
add_filter('plugin_row_meta', function ($links, $file) {
    if ($file === plugin_basename(__FILE__)) {
        $address = esc_url(mcp_plugin_address());
        $links[] = 'Адрес для ассистента: <a href="' . $address . '" target="_blank" rel="noopener">' . esc_html($address) . '</a>';
    }
    return $links;
}, 10, 2);
