"""Этап 9: сайты на скриптах, инструкции под платформу, промпты к советам."""

import io
import zipfile

import pytest

from app import analysis, config, instructions, mcp, site_checks, tasks
from app.probe import Response
from app.site_checks import CODE, CONSTRUCTOR, TILDA, WIX, WORDPRESS, Platform
from tests.test_analysis import files_of, network, site, text_file  # noqa: F401 — фикстура network
from tests.test_api import fake_generate

APP_SHELL = (
    b"<html><head><title>Florist</title><meta name='description' content='Shop'></head>"
    b"<body><div id='root'></div><script type='module' src='/assets/index.js'></script></body></html>"
)
ROOT = "https://shop.example.com/"


# --- Платформа ---


@pytest.mark.parametrize("url, body, headers, expected", [
    ("https://a.ru/", b"<link href='/wp-content/themes/x.css'>", {}, Platform(WORDPRESS, "WordPress")),
    ("https://shop.tilda.ws/", b"<p>text</p>", {}, Platform(TILDA, "Tilda")),
    ("https://a.ru/", b"<img src='https://static.wixstatic.com/x.png'>", {}, Platform(WIX, "Wix")),
    ("https://a.ru/", b"<meta name='generator' content='Craftum'>", {}, Platform(CONSTRUCTOR, "Craftum")),
    ("https://shop.lovable.app/", b"<p>text</p>", {}, Platform(CODE, "Lovable")),
    ("https://a.ru/", b"<script src='/lovable-customization.js'></script><p>text</p>", {}, Platform(CODE, "Lovable")),
    ("https://a.ru/", b"<p>text</p>", {"x-vercel-id": "fra1::x"}, Platform(CODE, "Vercel")),
    ("https://a.ru/", b"<p>text</p>", {"server": "GitHub.com"}, Platform(CODE, "GitHub Pages")),
    ("https://a.ru/", APP_SHELL, {}, Platform(CODE, "")),  # пустая без скриптов — JS-приложение
    ("https://a.ru/", b"<p>" + b"text " * 100 + b"</p>", {"server": "nginx"}, Platform()),
])
def test_detect_platform(url, body, headers, expected):
    assert site_checks.detect_platform(url, body, headers) == expected


# --- Инструкции ---


def test_tilda_cannot_take_llms_txt():
    text = instructions.howto(config.LLMS_FILE, Platform(TILDA, "Tilda"), ROOT)
    assert "нельзя" in text and "экспорт" in text
    assert instructions.ai_phrase([config.LLMS_FILE], Platform(TILDA, "Tilda"), ROOT) == ""


def test_wix_makes_llms_txt_itself():
    assert "Wix сам делает llms.txt" in instructions.howto(config.LLMS_FILE, Platform(WIX, "Wix"), ROOT)
    assert "Wix делает карту сайта сама" in instructions.howto(config.SITEMAP_FILE, Platform(WIX, "Wix"), ROOT)


def test_code_site_gets_public_folder_and_phrase_for_ai():
    platform = Platform(CODE, "Lovable")
    text = instructions.note(config.LLMS_FILE, platform, ROOT)
    assert "папку public" in text and ROOT + "llms.txt" in text
    assert "отправьте ей" in text  # фраза для нейросети (ответ владельца 7)


def test_wordpress_upload_next_to_wp_config_without_ai_phrase():
    text = instructions.note(config.LLMS_FILE, Platform(WORDPRESS, "WordPress"), ROOT)
    assert "wp-config.php" in text and "отправьте ей" not in text
    assert "wp-sitemap.xml" in instructions.howto(config.SITEMAP_FILE, Platform(WORDPRESS, "WordPress"), ROOT)


def test_unknown_platform_gets_real_addresses_and_phrase():
    text = instructions.note(config.SITEMAP_FILE, Platform(), ROOT)
    assert "корень сайта" in text and f"Sitemap: {ROOT}sitemap.xml" in text and "отправьте ей" in text


def test_mcp_has_own_instruction():
    assert instructions.howto(config.MCP_FILE, Platform(), ROOT) == ""
    assert instructions.about(config.MCP_FILE, Platform(), ROOT) == config.FILE_ABOUT[config.MCP_FILE]


def test_archive_instruction_has_one_phrase_for_all_files():
    text = tasks.instruction_text(["llms.txt", "llms-full.txt"], platform=Platform(CODE, ""), root=ROOT)
    assert text.count("отправьте ей") == 1
    assert "Положи файлы llms.txt, llms-full.txt" in text and ROOT + "llms-full.txt" in text


# --- Анализ сайта на скриптах ---


def shell_site():
    return site(**{
        "https://example.com/": Response(200, "text/html", APP_SHELL, {}, "https://example.com/"),
    })


def test_js_site_files_and_mcp(network):  # noqa: F811
    network.update(shell_site())
    result = analysis.analyze("https://example.com/")
    files = files_of(result)
    assert files["llms.txt"]["recommended"]
    assert not files["llms-full.txt"]["recommended"] and files["llms-full.txt"]["reason"] == analysis.JS_FULL
    assert not files["sitemap.xml"]["recommended"] and files["sitemap.xml"]["reason"] == analysis.JS_SITEMAP
    assert not result["mcp"]["recommended"] and result["mcp"]["reason"] == mcp.JS_ONLY  # вкладка MCP (этап 11)
    assert result["mcp"]["js_warning"] == mcp.JS_WARNING
    assert result["platform"] == {"kind": CODE, "name": ""}
    assert result["site_base"] == "https://example.com/"  # адрес сайта для MCP (этап 12.1)
    assert "папку public" in files["llms.txt"]["howto"]
    first = result["advice"][0]
    assert (first["group"], first["title"]) == ("important", "ИИ-ассистенты не видят текст сайта")
    assert "pre-rendering" in first["ai_prompt"] and "https://example.com/" in first["ai_prompt"]
    assert result["almost_empty_note"] == config.ALMOST_EMPTY_NOTE


def test_constructor_advice_has_no_prompt(network):  # noqa: F811
    body = (b"<html><head><title>T</title></head><body><img src='https://static.tildacdn.com/x.png'>"
            + b"text " * 100 + b"</body></html>")
    network.update(site(**{
        "https://example.com/": Response(200, "text/html", body, {}, "https://example.com/"),
        "https://example.com/robots.txt": text_file("https://example.com/robots.txt", b"User-agent: *\nDisallow: /\n"),
    }))
    result = analysis.analyze("https://example.com/")
    assert result["platform"] == {"kind": TILDA, "name": "Tilda"}
    assert result["advice"] and all(item["ai_prompt"] == "" for item in result["advice"])
    files = files_of(result)
    assert "нельзя" in files["llms.txt"]["about"]
    # На Тильде свой файл не положить — не рекомендуем (решение владельца 2026-11-19)
    for name in ("llms.txt", "llms-full.txt"):
        assert not files[name]["recommended"] and files[name]["reason"] == analysis.ON_TILDA


def test_ai_prompt_has_problem_code_and_task():
    advice = site_checks.Advice("Заголовок", ["Подробно."], code="<meta x>", ai_task="Сделай так.")
    prompt = site_checks.ai_prompt(advice, "https://a.ru/")
    for part in ("https://a.ru/", "«Заголовок»", "Подробно.", "<meta x>", "Сделай так."):
        assert part in prompt
    assert site_checks.AI_DEFAULT_TASK in site_checks.ai_prompt(site_checks.Advice("З", ["П"]), "https://a.ru/")


# --- API ---


def generate_with(client, monkeypatch, platform, files=("llms.txt", "llms-full.txt"), almost_empty=False):
    def fake(*args, **kwargs):
        produced = fake_generate(*args, **kwargs)
        produced.site_url = "https://example.com"
        produced.almost_empty = almost_empty
        return produced

    monkeypatch.setattr(tasks, "generate", fake)
    response = client.post("/generate", json={"url": "https://example.com", "files": list(files), "platform": platform})
    assert response.status_code == 200
    return client.get(f"/status/{response.json()['task_id']}")


def instruction_of(status):
    with zipfile.ZipFile(io.BytesIO(status.content)) as archive:
        return archive.read(config.INSTRUCTION_NAME).decode("utf-8")


def test_archive_instruction_follows_platform(client, monkeypatch):
    text = instruction_of(generate_with(client, monkeypatch, {"kind": "tilda", "name": "Tilda"}))
    assert "На Тильде свой файл в корень сайта положить нельзя" in text
    text = instruction_of(generate_with(client, monkeypatch, {"kind": "code", "name": "Lovable"}))
    assert "папку public" in text and "https://example.com/llms.txt" in text


@pytest.mark.parametrize("platform", [None, "tilda", {"kind": "joomla"}, ["code"]])
def test_strange_platform_means_unknown(client, monkeypatch, platform):
    text = instruction_of(generate_with(client, monkeypatch, platform))
    assert "корень сайта" in text


def test_strange_platform_name_is_dropped(client, monkeypatch):
    text = instruction_of(generate_with(client, monkeypatch, {"kind": "constructor", "name": "x" * 41}))
    assert "x" * 41 not in text and "На конструкторе" in text


def test_almost_empty_header(client, monkeypatch):
    assert generate_with(client, monkeypatch, None, ["llms.txt"], almost_empty=True).headers["x-almost-empty"] == "1"
    assert "x-almost-empty" not in generate_with(client, monkeypatch, None, ["llms.txt"]).headers
