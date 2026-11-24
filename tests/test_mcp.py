"""Генератор MCP-сервера (этапы 8 и 11): признаки сайта, анкета, сборка серверов, API."""

import io
import json
import re
import shutil
import subprocess
import zipfile

import pytest

from app import config, mcp, probe, site_checks, tasks

from test_analysis import html_page, network, site  # noqa: F401 — фикстура network

GOOD = {
    "platform": "self",
    "run": "cloudflare",
    "topics": ["products", "contacts"],
    "storage": "pages",
    "actions": "no",
    "hidden": ["account"],
    "hidden_other": "",
    "ai": "no",
}


def answers(**changes):
    return {**GOOD, **changes}


@pytest.fixture(autouse=True)
def site_does_not_answer(monkeypatch):
    """Этап 16: /generate-mcp при способах 3–5 открывает сайт. В тестах сети нет — по умолчанию сайт
    сразу «не отвечает»; тест, которому нужен ответ, подставляет свой probe.fetch (или фикстуру network)."""
    def no_answer(url, *args, **kwargs):
        raise probe.NoAnswer("в тестах сети нет")
    monkeypatch.setattr(probe, "fetch", no_answer)


def page(html, url="https://example.com/"):
    return site_checks.parse_page(url, 200, html.encode())


# --- Разбор страницы ---


def test_jsonld_types_from_graph_and_nested_offers():
    found = page(
        '<script type="application/ld+json">{"@graph":[{"@type":"Product","offers":{"@type":"Offer"}},'
        '{"@type":["Organization","LocalBusiness"]}]}</script>'
        '<div itemtype="https://schema.org/FAQPage"></div><iframe src="https://n1.yclients.com/x"></iframe>'
    )
    assert found.schema_types == {"Product", "Offer", "Organization", "LocalBusiness", "FAQPage"}
    assert found.frames == ["https://n1.yclients.com/x"]


def test_broken_jsonld_is_ignored():
    assert page('<script type="application/ld+json">{oops</script>').schema_types == set()


# --- Признаки и пункт в списке ---


def test_landing_without_catalog_does_not_need_mcp():
    main = page('<a href="/about">О нас</a><a href="tel:+79990000000">звонок</a>')
    signals = mcp.site_signals([main], b"<html></html>")
    assert signals.contacts and not signals.products and not signals.articles
    assert mcp.offer(signals) == (False, mcp.NOT_NEEDED)


def test_shop_with_blog_and_booking_is_recommended():
    main = page('<a href="/catalog/">Каталог</a><a href="/blog/">Блог</a>'
                '<script src="https://w123.yclients.com/widgetJS"></script>')
    signals = mcp.site_signals([main], b"<html></html>")
    assert signals.products and signals.articles and signals.booking == "YCLIENTS"
    assert mcp.offer(signals) == (True, "Нашли на сайте каталог товаров, статьи и онлайн-запись: ассистентам будет что искать.")


def test_only_own_links_count():
    """Ссылка на чужой каталог (cbr.ru → RuStore) и рубрика «store» — не каталог сайта."""
    main = page('<a href="https://www.rustore.ru/catalog/app/x">RuStore</a><a href="/news/category/store/">Store</a>'
                '<p>Новости WooCommerce</p>')
    signals = mcp.site_signals([main], b"<p>WooCommerce</p>")
    assert not signals.products and not signals.woocommerce and signals.articles


def test_relative_and_language_prefixed_links_count():
    main = page('<a href="catalogue/category/books_1/index.html">Books</a><a href="/ru/articles/">Статьи</a>',
                url="https://books.example/index.html")
    signals = mcp.site_signals([main], b"")
    assert signals.products and signals.articles


def test_wordpress_with_woocommerce():
    body = b'<link href="/wp-content/plugins/woocommerce/style.css">'
    signals = mcp.site_signals([page(body.decode())], body)
    assert signals.platform == "wordpress" and signals.woocommerce and signals.products
    prefill = mcp.prefill(signals)
    assert prefill["platform"] == "wordpress" and prefill["storage"] == "admin" and prefill["hidden"] == ["account"]


@pytest.mark.parametrize("body, url, name, answer", [
    (b'<script src="https://static.tildacdn.com/js/tilda.js"></script>', "https://shop.ru/", "Tilda", "constructor"),
    (b'<meta name="generator" content="Wix.com Website Builder">', "https://shop.ru/", "Wix", "wix"),
    (b"<p>hi</p>", "https://my.taplink.cc/", "Taplink", "constructor"),
])
def test_constructor_gets_server_outside_the_site(body, url, name, answer):
    """Этап 11: конструктор — не «не получится», а сервер вне сайта (Cloudflare — «проще всего»)."""
    body += ("<p>" + "Обычный текст страницы. " * 20 + "</p>").encode()
    signals = mcp.site_signals([page(body.decode(), url)], body)
    assert signals.platform == "constructor" and signals.constructor == name
    assert mcp.offer(signals) == (False, mcp.NOT_NEEDED)
    prefill = mcp.prefill(signals)
    assert prefill["platform"] == answer and prefill["run"] == mcp.CLOUDFLARE


def test_wix_with_builtin_mcp():
    signals = mcp.Signals(platform="constructor", constructor="Wix", products=True, wix_mcp="https://shop.ru/_api/mcp")
    assert mcp.offer(signals) == (False, mcp.WIX_HAS_MCP)
    guide = mcp.form(signals)["wix"]
    assert guide["address"] == "https://shop.ru/_api/mcp" and mcp.WIX_HELP_URL in guide["help"]


@pytest.mark.parametrize("url, mcp_url", [
    ("https://www.izzywheels.com/", "https://www.izzywheels.com/_api/mcp"),
    ("https://name.wixsite.com/my-site", "https://name.wixsite.com/my-site/_api/mcp"),
    ("https://name.wixsite.com/my-site/about", "https://name.wixsite.com/my-site/_api/mcp"),
])
def test_wix_mcp_url(url, mcp_url):
    assert mcp.wix_mcp_url(url) == mcp_url


def test_is_mcp_answer():
    good = b'{"result":{"protocolVersion":"2025-06-18","capabilities":{}},"jsonrpc":"2.0","id":1}'
    stream = b'event: message\ndata: {"result":{"protocolVersion":"2025-06-18"},"jsonrpc":"2.0","id":1}\n'
    assert mcp.is_mcp_answer(200, good) and mcp.is_mcp_answer(200, stream)
    assert not mcp.is_mcp_answer(404, good)
    assert not mcp.is_mcp_answer(200, b"<html>Site not found</html>")


def test_code_site_prefill():
    prefill = mcp.prefill(mcp.Signals(code=True, js_only=True))
    assert prefill["platform"] == "self" and prefill["ai"] == "yes" and prefill["run"] == mcp.CLOUDFLARE


def test_link_to_taplink_page_is_not_a_constructor():
    body = b"<a href=\"https://taplink.cc/shop\">Taplink</a>"
    assert mcp.site_signals([page(body.decode())], body).platform == ""


def test_analysis_gives_mcp_tab_not_file(network):
    from app import analysis

    network.update(site())
    result = analysis.analyze("https://example.com/")
    assert config.MCP_FILE not in [item["name"] for item in result["files"]]  # ответ владельца 3 этапа 11
    form = result["mcp"]
    assert form["about"] == config.FILE_ABOUT[config.MCP_FILE]
    assert form["reason"] == mcp.NOT_NEEDED and not form["recommended"]
    assert [q["id"] for q in form["questions"]] == ["ai", "platform", "project", "run", "topics", "storage", "actions", "hidden"]
    assert form["ai_text"] == mcp.ai_questions_text() and form["wix"] is None and form["js_warning"] == ""


def test_every_platform_has_methods_and_run_options_exist():
    run = {option[0] for option in mcp._QUESTION["run"]["options"]}
    platforms = {option[0] for option in mcp._QUESTION["platform"]["options"]}
    assert set(mcp.RUN_BY_PLATFORM) == platforms
    for methods in mcp.RUN_BY_PLATFORM.values():
        assert methods and set(methods) <= run - {mcp.AUTO}
    assert mcp.RUN_BY_PLATFORM["wordpress"][0] == mcp.PLUGIN and mcp.PLUGIN not in mcp.RUN_BY_PLATFORM["self"]


def test_ai_text_has_every_question_with_options_but_not_about_ai():
    text = mcp.ai_questions_text()
    for question in mcp.QUESTIONS:
        if question["id"] == "ai":
            assert question["text"] not in text
            continue
        assert question["text"] in text
        for option in question["options"]:
            if option[0] != mcp.AUTO:
                assert f"- {option[1]}" in text
    assert "1. Как сделан ваш сайт? (один вариант)" in text and "7. Что ассистенту показывать нельзя? (можно несколько)" in text


# --- Ответы и план ---


def test_storage_question_only_when_shown():
    assert mcp.parse_answers(answers(topics=["articles"], storage="nonsense")).storage == ""
    with pytest.raises(mcp.McpError):
        mcp.parse_answers(answers(topics=["products"], storage=None))


@pytest.mark.parametrize("bad", [
    {"platform": "joomla"}, {"topics": []}, {"topics": "products"}, {"actions": None},
    {"hidden": ["secret"]}, {"hidden_other": "x" * 501}, {"ai": 1}, {"run": None},
    {"run": "plugin"},  # плагин — только для WordPress
    {"platform": "wix", "run": "hosting"},
])
def test_bad_answers_are_rejected(bad):
    with pytest.raises(mcp.McpError):
        mcp.parse_answers(answers(**bad))


def test_auto_means_simplest():
    assert mcp.parse_answers(answers(run="auto")).run == mcp.RUN_BY_PLATFORM["self"][0]
    assert mcp.parse_answers(answers(platform="wordpress", run="auto")).run == mcp.PLUGIN


def test_orders_and_drafts_are_always_hidden():
    assert mcp.parse_answers(answers(hidden=[])).hidden == ["orders", "drafts"]


def test_hidden_paths_from_free_text():
    text = "https://example.com/opt/?a=1\n/private/\nexample.com/lk\nпросто текст\n/x y\n"
    assert mcp.hidden_paths(text) == ["/opt", "/private", "/lk"]


@pytest.mark.parametrize("changes, method, source", [
    ({"platform": "wordpress", "run": "plugin"}, "plugin", "wordpress"),
    ({"platform": "wordpress", "run": "hosting"}, "hosting", "wordpress"),
    ({"platform": "wordpress", "run": "cloudflare"}, "cloudflare", "wpapi"),
    ({"platform": "self", "run": "other_hosting"}, "other_hosting", "pages"),
    ({"platform": "constructor", "run": "cloudflare"}, "cloudflare", "pages"),
    ({"platform": "programmer", "run": "node"}, "node", "pages"),
])
def test_plan(changes, method, source):
    result = mcp.plan(mcp.parse_answers(answers(**changes)))
    assert (result.method, result.source, result.prompts, result.project) == (method, source, False, [])


@pytest.mark.parametrize("where, project, adapt, phrase", [
    ("lovable", ["supabase"], "", None),
    ("vercel", ["vercel"], "", None),
    ("netlify", ["netlify"], "", None),
    ("unknown", [], "functions", "встроить этот сервер в проект"),
    ("other", [], "backend", "встроить этот MCP-сервер в него"),
])
def test_project_template_by_answer(where, project, adapt, phrase):
    """Заготовка — по ответу «Где сделан проект» (этап 14.2), одна (ответ владельца 4-A, этап 13)."""
    parsed = mcp.parse_answers(answers(ai="yes", project=where))
    found = mcp.plan(parsed)
    assert (found.project, found.adapt) == (project, adapt)
    text = mcp.prompts_text("https://example.com/", parsed, found)
    name_, data = mcp.build("https://example.com/", parsed, found)
    in_archive = any(mcp.PROJECT_DIR in item for item in zipfile.ZipFile(io.BytesIO(data)).namelist())
    assert in_archive == bool(project) and (mcp.PROJECT_DIR in text) == bool(project)
    if phrase:
        assert phrase in text


@pytest.mark.parametrize("changes", [
    {"ai": "no", "project": "lovable"},  # без нейросети вопрос скрыт — ответ не учитываем
    {"ai": "yes", "platform": "wordpress", "run": "plugin", "project": "lovable"},
    {"ai": "yes", "platform": "constructor", "project": "vercel"},
])
def test_project_question_hidden_answer_ignored(changes):
    parsed = mcp.parse_answers(answers(**changes))
    assert parsed.project == "" and mcp.plan(parsed).project == []


@pytest.mark.parametrize("platform", ["programmer", "self", "unknown"])
def test_project_question_required_when_shown(platform):
    run = mcp.RUN_BY_PLATFORM[platform][0]
    with pytest.raises(mcp.McpError):
        mcp.parse_answers(answers(ai="yes", platform=platform, run=run))
    with pytest.raises(mcp.McpError):
        mcp.parse_answers(answers(ai="yes", platform=platform, run=run, project="bolt"))


@pytest.mark.parametrize("name, expected", [
    ("Lovable", "lovable"), ("Vercel", "vercel"), ("Netlify", "netlify"), ("GitHub Pages", ""), ("", ""),
])
def test_project_prefill_from_analysis(name, expected):
    assert mcp.project_answer(site_checks.Platform(site_checks.CODE, name)) == expected
    prefill = mcp.prefill(mcp.Signals(code=True, project=expected))
    assert prefill.get("project", "") == expected
    assert mcp.project_answer(site_checks.Platform(site_checks.WORDPRESS, "WordPress")) == ""


# --- Сборка ---


def settings_of(php):
    found = re.search(r"<<<'JSON'\n(.*?)\nJSON\n, true\);", php, re.S)
    return json.loads(found.group(1))


def js_settings_of(js):
    found = re.search(r"^const MCP_CONFIG = (\{.*?^\});$", js, re.S | re.M)
    return json.loads(found.group(1))


@pytest.mark.parametrize("source", ["pages", "wordpress", "wpapi"])
def test_render_php_embeds_settings_as_data(source):
    parsed = mcp.parse_answers(answers(topics=["products", "articles"], hidden=["stock"], hidden_other="/opt\n"))
    server = mcp.server_config("https://example.com/some/page?x=1", parsed, source)
    php = mcp.render_php(source, server)
    assert php.startswith("<?php") and php.count("<?php") == 1
    assert settings_of(php) == server
    assert server["site_url"] == "https://example.com/" and server["source"] == source
    assert server["tools"] == ["search_site", "get_page", "list_pages", "list_products", "list_articles"]
    assert server["hide_stock"] and not server["hide_account"] and server["hidden_paths"] == ["/opt"]
    assert "mcp_main($MCP_CONFIG);" in php and "function mcp_site_selfcheck" in php
    assert ("function mcp_wpapi(" in php) == (source == "wpapi")
    assert ("wp-load.php" in php) == (source == "wordpress")


def test_render_plugin():
    parsed = mcp.parse_answers(answers(platform="wordpress", run="plugin"))
    server = mcp.server_config("https://example.com/", parsed, "wordpress")
    php = mcp.render_plugin(server)
    assert php.startswith("<?php") and php.count("<?php") == 1
    assert "Plugin Name:" in php.split("*/", 1)[0]  # заголовок плагина — в первом комментарии
    assert settings_of(php) == server
    assert "define('MCP_AS_PLUGIN', true);" in php and "add_action('wp_loaded'" in php


@pytest.mark.parametrize("wrapper", ["cloudflare", "node", "supabase", "vercel", "netlify"])
def test_render_js_embeds_settings_as_data(wrapper):
    server = mcp.server_config("https://example.com/", mcp.parse_answers(answers(hidden_other="/opt\n")))
    js = mcp.render_js(wrapper, server)
    assert js_settings_of(js) == server
    assert "async function handle(request" in js


NODE = shutil.which("node")


@pytest.mark.skipif(not NODE, reason="нужен Node.js")
@pytest.mark.parametrize("wrapper", ["cloudflare", "node", "vercel", "netlify"])
def test_render_js_is_valid_module(wrapper, tmp_path):
    server = mcp.server_config("https://example.com/", mcp.parse_answers(answers()))
    path = tmp_path / "server.mjs"
    path.write_text(mcp.render_js(wrapper, server), encoding="utf-8")
    result = subprocess.run([NODE, "--check", str(path)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_comment_cannot_be_closed_by_site_url():
    server = mcp.server_config("https://example.com/", mcp.parse_answers(answers()))
    server["site_url"] = "https://example.com/*/"
    head = mcp.render_js("node", server).split("const MCP_CONFIG", 1)[0]
    assert head.count("*/") == 1  # закрывается только сам комментарий


def test_prompts_warn_about_actions_only_when_asked():
    calm = mcp.parse_answers(answers(ai="yes", project="unknown"))
    busy = mcp.parse_answers(answers(ai="yes", project="unknown", actions="yes"))
    calm_text = mcp.prompts_text("https://example.com/", calm, mcp.plan(calm))
    busy_text = mcp.prompts_text("https://example.com/", busy, mcp.plan(busy))
    assert "Промпт 3" in calm_text and "заявк" not in calm_text
    assert "оставить заявку" in busy_text and "это риск" in busy_text


def test_prompt_matches_where_data_lives():
    on_pages = mcp.parse_answers(answers(ai="yes", project="unknown", storage="pages"))
    elsewhere = mcp.parse_answers(answers(ai="yes", project="unknown", storage="external"))
    assert "а не со страниц" not in mcp.prompts_text("https://example.com/", on_pages, mcp.plan(on_pages))
    assert "а не со страниц" in mcp.prompts_text("https://example.com/", elsewhere, mcp.plan(elsewhere))


def test_prompt_names_the_server_file_and_project_templates():
    parsed = mcp.parse_answers(answers(ai="yes", run="cloudflare", project="lovable"))
    plan = mcp.plan(parsed)
    text = mcp.prompts_text("https://example.com/", parsed, plan)
    assert "worker.js" in text and "mcp.php" not in text
    assert mcp.PROJECT_DIR in text and "verify_jwt = false" in text


@pytest.mark.parametrize("topics, storage, phrase", [
    (["articles", "contacts"], None, None),  # вопрос о хранении скрыт — фразы о месте данных нет
    (["products"], "pages", "данные лежат прямо на страницах сайта."),
    (["products"], "unknown", "Где лежат данные, я не знаю — найди сам."),
])
def test_prompt_storage_phrase(topics, storage, phrase):
    parsed = mcp.parse_answers(answers(ai="yes", project="unknown", topics=topics, storage=storage))
    first = mcp.prompts_text("https://example.com/", parsed, mcp.plan(parsed)).split("=== Промпт 2")[0]
    assert " ." not in first and "  " not in first and "лежат ." not in first
    if phrase:
        assert phrase in first
    else:
        assert "лежат" not in first


@pytest.mark.parametrize("changes, address", [
    ({"platform": "wordpress", "run": "plugin"}, "https://example.com/mcp"),
    ({"platform": "wordpress", "run": "hosting"}, "https://example.com/mcp.php"),
    ({"run": "cloudflare"}, "workers.dev"),
    ({"run": "node", "platform": "programmer"}, "reverse_proxy 127.0.0.1:8787"),
])
def test_instruction_per_method(changes, address):
    parsed = mcp.parse_answers(answers(**changes))
    text = mcp.instruction_text("https://example.com/", parsed, mcp.plan(parsed))
    assert address in text and config.FILE_ABOUT[config.MCP_FILE] in text and "\r\n" in text
    assert "не получится" not in text


def test_instruction_for_wix_and_script_sites():
    parsed = mcp.parse_answers(answers(platform="wix", run="cloudflare"))
    text = mcp.instruction_text("https://shop.ru/", parsed, mcp.plan(parsed), js_only=True)
    assert "https://shop.ru/_api/mcp" in text and mcp.JS_WARNING in text


# --- API ---


def mcp_start(client, mcp_answers, **extra):
    return client.post("/generate-mcp", json={"url": "https://example.com", "mcp": mcp_answers, **extra})


def unzip(response):
    archive = zipfile.ZipFile(io.BytesIO(response.content))
    return {name: archive.read(name).decode("utf-8") for name in archive.namelist()}


def test_generate_mcp_returns_archive_without_crawl_and_limits(client, monkeypatch):
    def no_crawl(*args, **kwargs):
        raise AssertionError("обход сайта не нужен")

    monkeypatch.setattr(tasks, "generate", no_crawl)
    for _ in range(config.USER_GENERATIONS_PER_HOUR + 2):  # попытки генерации не тратятся (ответ 5)
        response = mcp_start(client, answers())
        assert response.status_code == 200
    assert response.headers["content-disposition"] == f'attachment; filename="{mcp.ARCHIVE_NAME}"'
    files = unzip(response)
    assert list(files) == [mcp.WORKER_FILE, config.INSTRUCTION_NAME]
    assert js_settings_of(files[mcp.WORKER_FILE])["site_url"] == "https://example.com/"


def test_generate_mcp_plugin_is_wordpress_plugin_archive(client):
    response = mcp_start(client, answers(platform="wordpress", run="plugin", ai="yes"))
    assert response.headers["content-disposition"] == f'attachment; filename="{mcp.PLUGIN_ARCHIVE_NAME}"'
    files = unzip(response)
    assert list(files) == ["site-mcp/site-mcp.php", "site-mcp/" + mcp.PROMPTS_FILE, "site-mcp/" + config.INSTRUCTION_NAME]
    assert "Plugin Name:" in files["site-mcp/site-mcp.php"]


def test_generate_mcp_project_templates_for_lovable(client):
    """Заготовка — по ответу анкеты, без анализа (этап 14.2)."""
    response = mcp_start(client, answers(ai="yes", project="lovable"), js_only=True)
    files = unzip(response)
    supabase = f"{mcp.PROJECT_DIR}/Lovable-Supabase/supabase/functions/mcp/index.ts"
    assert "Deno.serve" in files[supabase]
    assert mcp.JS_WARNING in files[config.INSTRUCTION_NAME]


@pytest.mark.parametrize("given", [None, answers(topics=[]), answers(platform="wix", run="plugin")])
def test_generate_mcp_bad_answers(client, given):
    response = mcp_start(client, given)
    assert response.status_code == 422 and response.json()["error"] == mcp.ANSWER_ERROR


def test_generate_no_longer_accepts_mcp(client):
    response = client.post("/generate", json={"url": "https://example.com", "files": [config.MCP_FILE]})
    assert response.status_code == 422


@pytest.mark.parametrize("answer, has_guide", [
    (b'{"result":{"protocolVersion":"2025-06-18"},"jsonrpc":"2.0","id":1}', True),
    (b"<html>Site not found</html>", False),
])
def test_analysis_checks_builtin_wix_mcp(network, monkeypatch, answer, has_guide):
    from app import analysis, probe
    from app.probe import Response

    wix = b'<html><head><title>Shop</title></head><body><img src="https://static.wixstatic.com/a.png">' + "Текст. ".encode() * 80 + b"</body></html>"
    network.update(site(**{"https://example.com/": Response(200, "text/html", wix, {}, "https://example.com/")}))
    fetch = probe.fetch
    asked = []

    def with_post(url, *args, json_body=None, **kwargs):
        if json_body is not None:
            asked.append(url)
            return Response(200 if has_guide else 404, "application/json", answer, {}, url)
        return fetch(url, *args, **kwargs)

    monkeypatch.setattr(probe, "fetch", with_post)
    form = analysis.analyze("https://example.com/")["mcp"]
    assert asked == ["https://example.com/_api/mcp"]
    assert (form["wix"] is not None) == has_guide
    assert form["prefill"]["platform"] == "wix" and form["prefill"]["run"] == mcp.CLOUDFLARE


# --- Сайт в папке (этап 12.1, правило владельца 1-B) ---

WP_LINK = b'<link rel="https://api.w.org/" href="https://www.shop.ru/blog/wp-json/" />'


@pytest.mark.parametrize("url, kind, body, base", [
    ("https://shop.ru/", "", b"", "https://shop.ru/"),
    ("https://shop.ru/catalog/lamp", "", b"", "https://shop.ru/"),  # внутренняя страница — весь сайт
    ("https://shop.ru/tenant/", "", b"", "https://shop.ru/tenant/"),  # адрес с «/» на конце — папка
    ("https://shop.ru/tenant/index.html?x=1", "", b"", "https://shop.ru/"),
    ("https://name.wixsite.com/mysite/about", site_checks.WIX, b"", "https://name.wixsite.com/mysite/"),
    ("https://shop.ru/blog/about/", site_checks.WORDPRESS, WP_LINK, "https://www.shop.ru/blog/"),
    ("https://shop.ru/about/", site_checks.WORDPRESS, b'<link href="/wp-json/" rel="https://api.w.org/">', "https://shop.ru/"),
    ("https://shop.ru/about/", site_checks.WORDPRESS, b"", "https://shop.ru/"),  # WordPress без ссылки — корень
    ("https://shop.ru/x/", site_checks.WORDPRESS, b'<link rel="https://api.w.org/" href="https://shop.ru/x/?rest_route=/">', "https://shop.ru/x/"),
    ("https://shop.ru/", site_checks.WORDPRESS, b'<link rel="https://api.w.org/" href="https://evil.ru/wp-json/">', "https://shop.ru/"),
])
def test_site_base(url, kind, body, base):
    assert mcp.site_base(url, kind, body) == base
    assert mcp.server_config(base, mcp.parse_answers(answers()))["site_url"] == base  # готовый адрес не меняется


@pytest.mark.parametrize("given, ok", [
    ("https://www.shop.ru/blog/", True),
    ("http://shop.ru/", True),
    ("https://evil.ru/blog/", False),
    ("https://shop.ru/blog", False),
    ("https://shop.ru/blog/?x=1", False),
    ("https://shop.ru:8080/blog/", False),
    ("https://user@shop.ru/blog/", False),
    ("javascript:alert(1)//", False),
    (None, False),
    (["https://shop.ru/"], False),
])
def test_accept_base(given, ok):
    assert mcp.accept_base(given, "https://shop.ru/blog/post") == (given if ok else "")


def test_steps_for_wordpress_in_folder_point_into_folder():
    parsed = mcp.parse_answers(answers(platform="wordpress", run="plugin"))
    steps = "\n".join(mcp.method_steps("https://shop.ru/blog/", mcp.plan(parsed)))
    assert "https://shop.ru/blog/mcp" in steps and "https://shop.ru/blog/?site-mcp" in steps
    parsed = mcp.parse_answers(answers(platform="wordpress", run="hosting"))
    assert "https://shop.ru/blog/mcp.php" in "\n".join(mcp.method_steps("https://shop.ru/blog/", mcp.plan(parsed)))


def test_generate_mcp_uses_site_base_from_analysis(client):
    response = client.post("/generate-mcp", json={
        "url": "https://example.com/blog/post", "mcp": answers(), "site_base": "https://example.com/blog/"})
    files = unzip(response)
    assert js_settings_of(files[mcp.WORKER_FILE])["site_url"] == "https://example.com/blog/"
    response = client.post("/generate-mcp", json={
        "url": "https://example.com/blog/post", "mcp": answers(), "site_base": "https://other.example/blog/"})
    assert js_settings_of(unzip(response)[mcp.WORKER_FILE])["site_url"] == "https://example.com/"  # чужой — не верим


def test_generate_mcp_without_analysis_picks_scheme(client, monkeypatch):
    """До анализа (этап 13): адрес без схемы — один запрос к сайту решает, https или http."""
    from app import probe

    monkeypatch.setattr(probe, "pick_scheme", lambda url: url.replace("https://", "http://"))
    response = client.post("/generate-mcp", json={"url": "example.com/shop/", "mcp": answers()})
    assert js_settings_of(unzip(response)[mcp.WORKER_FILE])["site_url"] == "http://example.com/shop/"


WP_PAGE = b'<html><head><link rel="https://api.w.org/" href="%s"></head><body>Blog</body></html>'


@pytest.mark.parametrize("fetched, expected", [
    # WordPress в папке: адрес установки — из кода страницы, как в анализе
    (lambda url: probe.Response(200, "text/html", WP_PAGE % b"https://example.com/blog/wp-json/", url=url),
     "https://example.com/blog/"),
    # адрес установки с чужого сайта — не верим, корень домена
    (lambda url: probe.Response(200, "text/html", WP_PAGE % b"https://other.example/blog/wp-json/", url=url),
     "https://example.com/"),
    # страница не открылась — корень домена, архив всё равно собирается
    (lambda url: (_ for _ in ()).throw(probe.NoAnswer("нет ответа")), "https://example.com/"),
    (lambda url: probe.Response(404, "text/html", b"", url=url), "https://example.com/"),
])
def test_generate_mcp_without_analysis_finds_wordpress_folder(client, monkeypatch, fetched, expected):
    """Этап 14.1: без анализа и с ответом «WordPress» адрес установки берётся одним запросом."""
    monkeypatch.setattr(probe, "fetch", fetched)
    response = client.post("/generate-mcp", json={
        "url": "https://example.com/blog/hello-world", "mcp": answers(platform="wordpress")})
    files = unzip(response)
    assert js_settings_of(files[mcp.WORKER_FILE])["site_url"] == expected


def test_generate_mcp_without_analysis_asks_site_only_when_it_matters(client, monkeypatch):
    """Сайт открываем, только если ответ это меняет: «WordPress» (14.1) или способы 3–5 (этап 16).
    Файл на хостинге сайта при ответе «Делаю сам» — без запроса."""
    def no_fetch(*args, **kwargs):
        raise AssertionError("сайт открывать незачем")
    monkeypatch.setattr(probe, "fetch", no_fetch)
    response = client.post("/generate-mcp", json={"url": "https://example.com/blog/post", "mcp": answers(run="hosting")})
    assert response.status_code == 200
    assert '"site_url": "https://example.com/"' in unzip(response)[mcp.PHP_FILE]


@pytest.mark.parametrize("run, file", [("cloudflare", mcp.WORKER_FILE), ("node", mcp.NODE_FILE), ("other_hosting", mcp.PHP_FILE)])
def test_generate_mcp_wordpress_by_code_uses_api(client, monkeypatch, run, file):
    """Этап 16 (ответ владельца 3-A): сайт — WordPress по коду, в анкете «Делаю сам» — сервер вне
    сайта всё равно берёт данные через API WordPress, адрес — адрес установки."""
    monkeypatch.setattr(probe, "fetch", lambda url: probe.Response(
        200, "text/html", WP_PAGE % b"https://example.com/blog/wp-json/", url=url))
    response = client.post("/generate-mcp", json={"url": "https://example.com/blog/post", "mcp": answers(run=run)})
    text = unzip(response)[file]
    assert '"source": "wpapi"' in text and '"site_url": "https://example.com/blog/"' in text


def test_generate_mcp_not_wordpress_stays_pages(client, monkeypatch):
    monkeypatch.setattr(probe, "fetch", lambda url: probe.Response(200, "text/html", b"<html><body>Shop</body></html>", url=url))
    response = client.post("/generate-mcp", json={"url": "https://example.com/", "mcp": answers(run="node")})
    assert '"source": "pages"' in unzip(response)[mcp.NODE_FILE]


def test_plan_wordpress_site_only_for_outside_methods():
    parsed = lambda run: mcp.parse_answers(answers(run=run))  # noqa: E731
    assert mcp.plan(parsed("cloudflare"), wordpress_site=True).source == "wpapi"
    assert mcp.plan(parsed("hosting"), wordpress_site=True).source == "pages"  # способы 1–2 не трогали
    assert mcp.plan(parsed("cloudflare")).source == "pages"
