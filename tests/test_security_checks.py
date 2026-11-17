"""Этап 5: ключи и служебные файлы в открытом доступе (5.1), превью ссылки (5.2).

Поддельные ключи собираются из кусков: целиком в файле их нет, иначе сканеры секретов
(например, при push на GitHub) приняли бы тест за утечку.
"""

import base64
import json

import pytest

from app import analysis, probe, site_checks
from app.probe import Response
from app.site_checks import IMAGE_BROKEN, IMAGE_OK, IMAGE_UNKNOWN, IMAGE_WEBP, parse_page

RANDOM = "a1B2c3D4e5F6g7H8i9J0kLmNoPqRsTuVwXyZ"  # много разных знаков — похоже на настоящий ключ


def jwt(payload: dict) -> str:
    def part(data):
        return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")

    return f"{part({'alg': 'HS256', 'typ': 'JWT'})}.{part(payload)}.{RANDOM}"


FAKE_KEYS = {
    "OpenAI": "sk-" + "proj-" + RANDOM + RANDOM,
    "Anthropic (Claude)": "sk-" + "ant-api03-" + RANDOM + RANDOM,
    "Stripe": "sk_" + "live_" + RANDOM,
    "Amazon Web Services": "AKIA" + "IOSFODNN7EXAMPL2",
    "GitHub": "ghp" + "_" + RANDOM,
    "бота Telegram": "123456789:" + "AA" + RANDOM[:33],
    "Slack": "xox" + "b-" + "1234567890-" + RANDOM,
    "SendGrid": "SG." + RANDOM[:22] + "." + (RANDOM + RANDOM)[:43],
    "приватный ключ": "-----BEGIN " + "PRIVATE KEY-----\\nMIIE",
    "Supabase (service_role)": jwt({"iss": "supabase", "role": "service_role"}),
}


@pytest.mark.parametrize(("kind", "key"), FAKE_KEYS.items())
def test_each_secret_key_kind_is_found(kind, key):
    script = f'const config = {{ apiKey: "{key}" }};'
    assert [found.name for found in site_checks.find_secret_keys(script)] == [kind]


@pytest.mark.parametrize(
    "text",
    [
        'firebase.initializeApp({apiKey: "AIza' + "SyA1B2c3D4e5F6g7H8i9J0kLmNoPqRsTuV" + '"})',  # Firebase — публичный
        'Stripe("pk_' + 'live_' + RANDOM + '")',  # публичный ключ Stripe
        'createClient(url, "' + jwt({"iss": "supabase", "role": "anon"}) + '")',  # anon — публичный
        'placeholder="sk-' + 'proj-' + "x" * 60 + '"',  # пример из документации
        "const task = 'sk-learn-pipeline';",
        "var x = 'AKIA';",
    ],
)
def test_public_keys_and_examples_are_not_secrets(text):
    assert site_checks.find_secret_keys(text) == []


def test_advice_about_key_never_contains_the_key():
    key = FAKE_KEYS["Stripe"]
    kinds = site_checks.find_secret_keys(f"x='{key}'")
    advice = site_checks.check_secret_keys([(kinds[0], "https://example.com/app.js")])
    assert advice.group == site_checks.IMPORTANT
    assert advice.title == "Секретный ключ виден в коде сайта"
    text = json.dumps(advice.__dict__, ensure_ascii=False)
    assert "Stripe" in text and "https://example.com/app.js" in text
    assert key not in text and RANDOM not in text


def test_parse_page_collects_scripts_and_preview_tags():
    page = parse_page(
        "https://example.com/",
        200,
        b"<html><head><title>T</title>"
        b'<meta property="og:title" content="Name"><meta name="og:image" content="/og.png">'
        b'<meta name="twitter:image" content="https://cdn.example.com/t.png">'
        b'<script src="/app.js"></script><script>var a = 1;</script></head>'
        b"<body>Text<script>var b = 2;</script></body></html>",
    )
    assert page.scripts == ["/app.js"]
    assert page.inline_scripts == ["var a = 1;", "var b = 2;"]
    assert page.meta == {"og:title": "Name", "og:image": "/og.png", "twitter:image": "https://cdn.example.com/t.png"}
    assert page.text_chars == len("Text")  # текст скриптов не считается видимым


def test_only_same_site_scripts_are_checked():
    page = parse_page(
        "https://example.com/",
        200,
        b'<script src="/a.js"></script><script src="https://www.example.com/b.js"></script>'
        b'<script src="https://mc.yandex.ru/metrika/tag.js"></script><script src="/a.js"></script>',
    )
    assert site_checks.same_site_scripts([page], 10) == ["https://example.com/a.js", "https://www.example.com/b.js"]
    assert site_checks.same_site_scripts([page], 1) == ["https://example.com/a.js"]


@pytest.mark.parametrize(
    ("body", "real"),
    [
        (b"DB_PASSWORD=secret\nAPI_KEY=123\n", True),
        (b"# comment\nexport NODE_ENV=production\n", True),
        (b"<!doctype html><html><body>Main page</body></html>", False),  # главная на любой адрес
        (b'{"error": "not found"}', False),
        (b"Not Found", False),
        (b"", False),
    ],
)
def test_env_file_must_look_real(body, real):
    assert site_checks.is_env_file(body) is real


@pytest.mark.parametrize(
    ("body", "real"),
    [
        (b"ref: refs/heads/main\n", True),
        (b"3f786850e387550fdab836ed7e6dc881de23001b\n", True),
        (b"<html>Main page</html>", False),
        (b"ref", False),
    ],
)
def test_git_head_must_look_real(body, real):
    assert site_checks.is_git_head(body) is real


def test_service_files_advice():
    env, git = site_checks.SERVICE_FILES[0], site_checks.SERVICE_FILES[1]
    advice = site_checks.check_service_files([(env, "https://example.com/.env"), (git, "https://example.com/.git/")])
    assert advice.title == "Служебные файлы сайта открыты всем"
    assert advice.group == site_checks.IMPORTANT
    assert any("https://example.com/.env" in line for line in advice.details)
    assert any("https://example.com/.git/" in line for line in advice.details)
    assert site_checks.check_service_files([]) is None


# --- 5.2 превью ---

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 20
WEBP = b"RIFF\x00\x00\x00\x00WEBPVP8 "


@pytest.mark.parametrize(
    ("content_type", "body", "kind"),
    [
        ("image/png", PNG, IMAGE_OK),
        ("application/octet-stream", b"\xff\xd8\xff\xe0", IMAGE_OK),
        ("image/webp", b"", IMAGE_WEBP),
        ("application/octet-stream", WEBP, IMAGE_WEBP),
        ("text/html", b"<html>Main page</html>", IMAGE_BROKEN),
    ],
)
def test_image_kind(content_type, body, kind):
    assert site_checks.image_kind(content_type, body) == kind


def page_with(head: str):
    return parse_page("https://example.com/", 200, f"<html><head>{head}</head><body>Text</body></html>".encode())


GOOD_PREVIEW = '<title>Мой сайт</title><meta property="og:title" content="Мой сайт"><meta property="og:image" content="https://example.com/og.png">'


def titles(advice):
    return [(item.group, item.title) for item in advice]


def test_good_preview_gives_no_advice():
    assert site_checks.check_preview(page_with(GOOD_PREVIEW), "https://example.com/og.png", IMAGE_OK) == []


def test_no_preview_tags_is_important():
    advice = site_checks.check_preview(page_with("<title>Мой сайт</title>"), None, IMAGE_UNKNOWN)
    assert titles(advice) == [("important", "Ссылка на сайт приходит без превью")]
    assert "нет тегов для превью" in advice[0].details[0]
    assert 'og:image' in advice[0].code


def test_title_without_image_is_important():
    advice = site_checks.check_preview(page_with('<meta property="og:title" content="Сайт">'), None, IMAGE_UNKNOWN)
    assert "нет картинки для превью" in advice[0].details[0]


def test_broken_image_is_important():
    advice = site_checks.check_preview(page_with(GOOD_PREVIEW), "https://example.com/og.png", IMAGE_BROKEN)
    assert titles(advice) == [("important", "Ссылка на сайт приходит без превью")]
    assert "https://example.com/og.png" in advice[0].details[0]


def test_unknown_image_state_says_nothing():
    assert site_checks.check_preview(page_with(GOOD_PREVIEW), "https://example.com/og.png", IMAGE_UNKNOWN) == []


def test_webp_relative_and_template_are_possible():
    page = page_with('<title>Vite + React + TS</title><meta property="og:image" content="/og.webp">')
    advice = site_checks.check_preview(page, "https://example.com/og.webp", IMAGE_WEBP)
    assert titles(advice) == [("possible", "Превью ссылки может выглядеть не так, как задумано")]
    text = " ".join(advice[0].details)
    assert "WebP" in text and "https://" in text and "«Vite + React + TS»" in text


def test_lovable_placeholder_image():
    page = page_with('<title>Мой сайт</title><meta property="og:image" content="https://lovable.dev/opengraph-image-p98pqg.png">')
    advice = site_checks.check_preview(page, "https://lovable.dev/opengraph-image-p98pqg.png", IMAGE_OK)
    assert "заглушка из шаблона Lovable" in " ".join(advice[0].details)


def test_site_name_mentioning_react_is_not_a_template():
    page = page_with('<title>React App Studio — разработка</title><meta property="og:image" content="https://example.com/og.png">')
    assert site_checks.check_preview(page, "https://example.com/og.png", IMAGE_OK) == []


# --- Весь анализ целиком ---


@pytest.fixture
def network(monkeypatch):
    answers = {}
    requested = []

    def fetch(url, user_agent=probe.USER_AGENT, timeout=None, max_bytes=None):
        requested.append((url, max_bytes))
        answer = answers.get(url, Response(404, "text/html", b"", {}, url))
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(probe, "fetch", fetch)
    answers["requested"] = requested
    return answers


def test_analysis_finds_key_in_js_and_open_service_files(network, client):
    key = FAKE_KEYS["OpenAI"]
    main = (
        "<html><head><title>Сайт</title><meta name='description' content='d'>"
        "<meta property='og:image' content='https://example.com/og.png'>"
        "<script src='/assets/index.js'></script></head><body>" + "Текст " * 50 + "</body></html>"
    ).encode()
    network.update({
        "https://example.com/": Response(200, "text/html", main, {}, "https://example.com/"),
        "https://example.com/assets/index.js": Response(200, "application/javascript", f'fetch(u,{{key:"{key}"}})'.encode(), {}, ""),
        "https://example.com/.env": Response(200, "text/plain", b"OPENAI_API_KEY=" + key.encode() + b"\n", {}, ""),
        "https://example.com/.git/HEAD": Response(200, "text/plain", b"ref: refs/heads/main\n", {}, ""),
        "https://example.com/og.png": Response(200, "image/png", PNG, {}, ""),
    })
    response = client.post("/analyze", json={"url": "https://example.com/"})
    assert response.status_code == 200
    advice = response.json()["advice"]
    assert [(item["group"], item["title"]) for item in advice][:2] == [
        ("important", "Секретный ключ виден в коде сайта"),
        ("important", "Служебные файлы сайта открыты всем"),
    ]
    assert "https://example.com/assets/index.js" in advice[0]["details"][0]
    assert key not in response.text and RANDOM not in response.text  # ключ не уходит наружу

    sizes = dict(network["requested"])
    assert sizes["https://example.com/assets/index.js"] == 2 * 1024 * 1024
    assert sizes["https://example.com/.env"] == analysis.SERVICE_FILE_BYTES


def test_site_that_answers_main_page_everywhere_has_no_service_files(network):
    page = (
        "<html><head><title>Сайт</title><meta name='description' content='d'>"
        "<meta property='og:image' content='https://example.com/og.png'></head><body>" + "Текст " * 50 + "</body></html>"
    ).encode()
    network["https://example.com/"] = Response(200, "text/html", page, {}, "https://example.com/")
    for path in ("/.env", "/.git/HEAD"):
        network["https://example.com" + path] = Response(200, "text/html", page, {}, "")
    network["https://example.com/og.png"] = Response(200, "image/png", PNG, {}, "")
    advice = analysis.analyze("https://example.com/")["advice"]
    assert "Служебные файлы сайта открыты всем" not in [item["title"] for item in advice]


def test_image_state_from_answers(network):
    network["https://example.com/ok.png"] = Response(200, "image/png", PNG, {}, "")
    network["https://example.com/a.webp"] = Response(200, "image/webp", WEBP, {}, "")
    network["https://example.com/slow.png"] = probe.NoAnswer("timeout")
    network["https://intranet.test/x.png"] = probe.Unusable("internal")
    assert analysis.image_state("https://example.com/ok.png") == IMAGE_OK
    assert analysis.image_state("https://example.com/a.webp") == IMAGE_WEBP
    assert analysis.image_state("https://example.com/missing.png") == IMAGE_BROKEN  # 404
    assert analysis.image_state("https://example.com/slow.png") == IMAGE_BROKEN
    assert analysis.image_state("https://intranet.test/x.png") == IMAGE_UNKNOWN
