"""Генератор MCP-сервера (этап 8): признаки сайта, анкета, сборка mcp.php, API."""

import io
import json
import re
import zipfile

import pytest

from app import config, mcp, site_checks, tasks

from test_analysis import html_page, network, site  # noqa: F401 — фикстура network

GOOD = {
    "platform": "self",
    "upload": "yes",
    "topics": ["products", "contacts"],
    "storage": "pages",
    "actions": "no",
    "hidden": ["account"],
    "hidden_other": "",
    "ai": "no",
}


def answers(**changes):
    return {**GOOD, **changes}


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


@pytest.mark.parametrize("body, url, name", [
    (b'<script src="https://static.tildacdn.com/js/tilda.js"></script>', "https://shop.ru/", "Tilda"),
    (b'<meta name="generator" content="Wix.com Website Builder">', "https://shop.ru/", "Wix"),
    (b"<p>hi</p>", "https://my.taplink.cc/", "Taplink"),
])
def test_constructor_cannot_host_mcp(body, url, name):
    signals = mcp.site_signals([page(body.decode(), url)], body)
    assert signals.platform == "constructor" and signals.constructor == name
    recommended, reason = mcp.offer(signals)
    assert not recommended and name in reason
    assert mcp.prefill(signals)["upload"] == "no"


def test_link_to_taplink_page_is_not_a_constructor():
    body = b"<a href=\"https://taplink.cc/shop\">Taplink</a>"
    assert mcp.site_signals([page(body.decode())], body).platform == ""


def test_analysis_offers_mcp_with_form(network):
    from app import analysis

    network.update(site())
    result = analysis.analyze("https://example.com/")
    offer = next(item for item in result["files"] if item["name"] == config.MCP_FILE)
    assert offer["about"] == config.FILE_ABOUT[config.MCP_FILE]
    assert offer["reason"] == mcp.NOT_NEEDED and not offer["recommended"]
    assert [q["id"] for q in result["mcp"]["questions"]] == ["platform", "upload", "topics", "storage", "actions", "hidden", "ai"]
    assert result["mcp"]["ai_text"] == mcp.ai_questions_text()


def test_ai_text_has_every_question_with_options_but_not_about_ai():
    text = mcp.ai_questions_text()
    for question in mcp.QUESTIONS:
        if question["id"] == "ai":
            assert question["text"] not in text
            continue
        assert question["text"] in text
        for _, option in question["options"]:
            assert f"- {option}" in text
    assert "1. Как сделан ваш сайт? (один вариант)" in text and "6. Что ассистенту показывать нельзя? (можно несколько)" in text


# --- Ответы и план ---


def test_storage_question_only_when_shown():
    assert mcp.parse_answers(answers(topics=["articles"], storage="nonsense")).storage == ""
    with pytest.raises(mcp.McpError):
        mcp.parse_answers(answers(topics=["products"], storage=None))


@pytest.mark.parametrize("bad", [
    {"platform": "joomla"}, {"topics": []}, {"topics": "products"}, {"actions": None},
    {"hidden": ["secret"]}, {"hidden_other": "x" * 501}, {"ai": 1},
])
def test_bad_answers_are_rejected(bad):
    with pytest.raises(mcp.McpError):
        mcp.parse_answers(answers(**bad))


def test_orders_and_drafts_are_always_hidden():
    assert mcp.parse_answers(answers(hidden=[])).hidden == ["orders", "drafts"]


def test_hidden_paths_from_free_text():
    text = "https://example.com/opt/?a=1\n/private/\nexample.com/lk\nпросто текст\n/x y\n"
    assert mcp.hidden_paths(text) == ["/opt", "/private", "/lk"]


@pytest.mark.parametrize("changes, template, prompts", [
    ({"platform": "wordpress"}, "wordpress", False),
    ({"upload": "unknown"}, "pages", False),
    ({"ai": "yes"}, "pages", True),
    ({"platform": "constructor", "ai": "yes"}, None, True),
    ({"upload": "no", "ai": "yes"}, None, True),
])
def test_plan(changes, template, prompts):
    result = mcp.plan(mcp.parse_answers(answers(**changes)))
    assert (result.template, result.prompts) == (template, prompts)


@pytest.mark.parametrize("changes, why", [
    ({"platform": "constructor"}, mcp.WHY_CONSTRUCTOR),
    ({"upload": "no"}, mcp.WHY_NO_UPLOAD),
])
def test_cannot_host_without_ai(changes, why):
    with pytest.raises(mcp.McpError, match=why):
        mcp.plan(mcp.parse_answers(answers(**changes)))


# --- Сборка ---


def settings_of(php):
    found = re.search(r"<<<'JSON'\n(.*?)\nJSON\n, true\);", php, re.S)
    return json.loads(found.group(1))


@pytest.mark.parametrize("template", ["pages", "wordpress"])
def test_render_php_embeds_settings_as_data(template):
    parsed = mcp.parse_answers(answers(topics=["products", "articles"], hidden=["stock"], hidden_other="/opt\n"))
    server = mcp.server_config("https://example.com/some/page?x=1", parsed)
    php = mcp.render_php(template, server)
    assert php.startswith("<?php") and php.count("<?php") == 1
    assert settings_of(php) == server
    assert server["site_url"] == "https://example.com/"
    assert server["tools"] == ["search_site", "get_page", "list_pages", "list_products", "list_articles"]
    assert server["hide_stock"] and not server["hide_account"] and server["hidden_paths"] == ["/opt"]
    assert "mcp_main($MCP_CONFIG);" in php


def test_prompts_warn_about_actions_only_when_asked():
    calm = mcp.parse_answers(answers(ai="yes"))
    busy = mcp.parse_answers(answers(ai="yes", actions="yes"))
    calm_text = mcp.prompts_text("https://example.com/", calm, mcp.plan(calm))
    busy_text = mcp.prompts_text("https://example.com/", busy, mcp.plan(busy))
    assert "Промпт 3" in calm_text and "заявк" not in calm_text
    assert "оставить заявку" in busy_text and "это риск" in busy_text


def test_prompt_matches_where_data_lives():
    on_pages = mcp.parse_answers(answers(ai="yes", storage="pages"))
    elsewhere = mcp.parse_answers(answers(ai="yes", storage="external"))
    assert "а не со страниц" not in mcp.prompts_text("https://example.com/", on_pages, mcp.plan(on_pages))
    assert "а не со страниц" in mcp.prompts_text("https://example.com/", elsewhere, mcp.plan(elsewhere))


@pytest.mark.parametrize("topics, storage, phrase", [
    (["articles", "contacts"], None, None),  # вопрос 4 скрыт — фразы о месте данных нет
    (["products"], "pages", "данные лежат прямо на страницах сайта."),
    (["products"], "unknown", "Где лежат данные, я не знаю — найди сам."),
])
def test_prompt_storage_phrase(topics, storage, phrase):
    parsed = mcp.parse_answers(answers(ai="yes", topics=topics, storage=storage))
    first = mcp.prompts_text("https://example.com/", parsed, mcp.plan(parsed)).split("=== Промпт 2")[0]
    assert " ." not in first and "  " not in first and "лежат ." not in first
    if phrase:
        assert phrase in first
    else:
        assert "лежат" not in first


# --- API ---


def mcp_start(client, files, mcp_answers):
    response = client.post("/generate", json={"url": "https://example.com", "files": files, "mcp": mcp_answers})
    return response


def test_mcp_only_is_archive_without_crawl(client, monkeypatch):
    def no_crawl(*args, **kwargs):
        raise AssertionError("обход сайта не нужен")

    monkeypatch.setattr(tasks, "generate", no_crawl)
    response = mcp_start(client, [config.MCP_FILE], answers())
    assert response.status_code == 200
    status = client.get(f"/status/{response.json()['task_id']}")
    assert status.headers["content-disposition"] == 'attachment; filename="llms.zip"'
    with zipfile.ZipFile(io.BytesIO(status.content)) as archive:
        assert archive.namelist() == [mcp.PHP_FILE, config.INSTRUCTION_NAME]
        assert settings_of(archive.read(mcp.PHP_FILE).decode())["site_url"] == "https://example.com/"
        instruction = archive.read(config.INSTRUCTION_NAME).decode()
        assert "https://example.com/mcp.php" in instruction and config.FILE_ABOUT[config.MCP_FILE] in instruction


def test_mcp_with_llms_and_prompts(client, monkeypatch):
    from test_api import fake_generate

    monkeypatch.setattr(tasks, "generate", fake_generate)
    response = mcp_start(client, [config.MCP_FILE, config.LLMS_FILE], answers(ai="yes", platform="wordpress"))
    status = client.get(f"/status/{response.json()['task_id']}")
    with zipfile.ZipFile(io.BytesIO(status.content)) as archive:
        assert archive.namelist() == [config.LLMS_FILE, mcp.PHP_FILE, mcp.PROMPTS_FILE, config.INSTRUCTION_NAME]
        assert "wp-load.php" in archive.read(mcp.PHP_FILE).decode()
        assert mcp.PROMPTS_FILE in archive.read(config.INSTRUCTION_NAME).decode()


@pytest.mark.parametrize("given, text", [
    (None, mcp.ANSWER_ERROR),
    (answers(topics=[]), mcp.ANSWER_ERROR),
    (answers(platform="constructor"), "поставить не получится"),
])
def test_mcp_bad_answers_api(client, given, text):
    response = mcp_start(client, [config.MCP_FILE], given)
    assert response.status_code == 422 and text in response.json()["error"]
