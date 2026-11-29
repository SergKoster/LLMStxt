"""Сгенерированные MCP-серверы в работе (этап 12): Node.js — на этом компьютере, PHP — в Docker
(образ php:8.3-cli), в том числе без функций mbstring. Нет Node.js или Docker — тесты пропускаются.

Тестовый сайт — по образцу стенда Кодекса (docs/reports/2026-11-22_2.txt): в корне домена магазин
«Север» с лампой «Аврора», в папке /tenant/ — отдельный сайт «Мастерская Берилл», в папке /plain/ —
сайт без товаров.
"""

import json
import os
import shutil
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
import uuid
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app import mcp

REAL_GETADDRINFO = socket.getaddrinfo  # conftest подменяет DNS — здесь нужны настоящие адреса 127.0.0.1


@pytest.fixture(autouse=True)
def real_dns(isolated, monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", REAL_GETADDRINFO)


NODE = shutil.which("node")
DOCKER = shutil.which("docker")
PHP_IMAGE = "php:8.3-cli"
NO_MBSTRING = "mb_strlen,mb_substr,mb_strtolower,mb_strpos"
MODERN = "2026-07-28"


def _page(title, body, product=None):
    ld = ""
    if product:
        ld = '<script type="application/ld+json">' + json.dumps({
            "@context": "https://schema.org", "@type": "Product", "name": product[0],
            "offers": {"@type": "Offer", "price": product[1], "priceCurrency": "RUB",
                       "availability": "https://schema.org/InStock"},
        }, ensure_ascii=False) + "</script>"
    return (f'<!doctype html><html lang="ru"><head><meta charset="utf-8"><title>{title}</title>{ld}</head>'
            f"<body>{body}</body></html>")


PAGES = {
    "/": _page("Магазин Север", '<h1>Магазин Север</h1><a href="/catalog/lamp.html">Каталог</a> '
               '<a href="/contacts.html">Контакты</a> <a href="/tenant/">Мастерская</a>'),
    "/catalog/lamp.html": _page("Лампа Аврора", "<h1>Лампа Аврора</h1><p>Настольная лампа.</p>", ("Лампа Аврора", "1370")),
    "/contacts.html": _page("Контакты", "<p>Почта shop@example.test, телефон +7 (999) 555-12-34.</p>"),
    "/tenant/": _page("Мастерская Берилл", '<h1>Мастерская Берилл</h1><a href="/tenant/service.html">Ремонт</a> '
                      '<a href="/tenant/catalog">Старый каталог</a><a href="/">Магазин на этом домене</a>'),
    "/tenant/service.html": _page("Ремонт инструмента", "<p>Мастерская Берилл: ремонт инструмента.</p>"),
    "/plain/": _page("Бюро переводов", '<h1>Бюро переводов</h1><a href="/plain/about.html">О нас</a>'),
    "/plain/about.html": _page("О бюро", "<p>Переводим документы с 2010 года.</p>"),
    # Запись WordPress без JSON-LD и без /blog/ в адресе — статья по классу single-post (этап 15)
    "/wp/": _page("Мастерская", '<a href="/wp/dnevnik/">Дневник</a>'),
    "/wp/dnevnik/": _page("Дневник Берилла", "<p>Смена открыта.</p>").replace(
        "<body>", '<body class="post-template-default single single-post postid-6">'),
}


class _Site(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        host = self.headers.get("Host", "")
        path = self.path.split("?", 1)[0]
        if path == "/tenant/catalog":
            self.send_response(301)
            self.send_header("Location", "/catalog/lamp.html")
            self.end_headers()
            return
        if path == "/robots.txt":
            body, kind = f"User-agent: *\nSitemap: http://{host}/sitemap.xml\n", "text/plain"
        elif path == "/sitemap.xml":  # карта корневого сайта — в ней нет страниц из папок
            locs = "".join(f"<url><loc>http://{host}{p}</loc></url>" for p in ("/", "/catalog/lamp.html", "/contacts.html"))
            body, kind = f'<?xml version="1.0"?><urlset>{locs}</urlset>', "application/xml"
        elif path in PAGES:
            body, kind = PAGES[path], "text/html"
        else:
            self.send_response(404)
            self.end_headers()
            return
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def site_port():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_address[1]
    server.shutdown()


def _free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _server_config(site_url, rate=1000):
    answers = mcp.parse_answers({
        "ai": "no", "platform": "self", "storage": "pages", "topics": ["contacts", "products"],
        "hidden": [], "hidden_other": "", "actions": "no", "run": "node",
    })
    server = mcp.server_config(site_url, answers)
    server["rate_limit_per_minute"] = rate
    return server


def _wait(url, seconds=20):
    until = time.time() + seconds
    while time.time() < until:
        try:
            urllib.request.urlopen(url, timeout=2)
        except urllib.error.HTTPError:
            return  # 405 на GET — сервер на месте
        except OSError:
            time.sleep(0.2)
            continue
        return
    raise AssertionError("сервер не запустился: " + url)


@contextmanager
def node_server(site_url, tmp_path, rate=1000):
    path = tmp_path / f"mcp-{uuid.uuid4().hex[:6]}.mjs"
    path.write_text(mcp.render_js("node", _server_config(site_url, rate)), encoding="utf-8")
    port = _free_port()
    process = subprocess.Popen([NODE, str(path)], env={**os.environ, "PORT": str(port), "HOST": "127.0.0.1"},
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        _wait(f"http://127.0.0.1:{port}/")
        yield f"http://127.0.0.1:{port}/"
    finally:
        process.kill()
        process.wait()


def _docker(*args, stdin=None):
    return subprocess.run([DOCKER, *args], input=stdin, capture_output=True, timeout=60)


@contextmanager
def php_server(site_url, disable="", php_text=None):
    """mcp.php во встроенном сервере PHP в Docker. disable — что выключить (disable_functions)."""
    text = php_text or mcp.render_php("pages", _server_config(site_url))
    port = _free_port()
    flags = f"-d disable_functions={disable} " if disable else ""
    started = _docker("run", "-d", "--rm", "-p", f"127.0.0.1:{port}:8000", PHP_IMAGE, "sh", "-c",
                      "mkdir -p /app; while [ ! -f /app/ready ]; do sleep 0.1; done; "
                      f"exec php {flags}-S 0.0.0.0:8000 -t /app")
    assert started.returncode == 0, started.stderr
    container = started.stdout.decode().strip()
    try:
        _docker("exec", "-i", container, "sh", "-c", "cat > /app/mcp.php && touch /app/ready", stdin=text.encode())
        _wait(f"http://127.0.0.1:{port}/mcp.php")
        yield f"http://127.0.0.1:{port}/mcp.php"
    finally:
        _docker("rm", "-f", container)


def _docker_ready():
    if not DOCKER:
        return False
    try:
        return _docker("image", "inspect", PHP_IMAGE).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


needs_node = pytest.mark.skipif(not NODE, reason="нужен Node.js")
needs_php = pytest.mark.skipif(not _docker_ready(), reason=f"нужен Docker с образом {PHP_IMAGE}")


# --- Запросы к серверу ---

def post(url, message, headers=None):
    request = urllib.request.Request(url, data=json.dumps(message).encode(), method="POST", headers={
        "Content-Type": "application/json", "Accept": "application/json, text/event-stream", **(headers or {})})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            body = response.read()
            return response.status, json.loads(body) if body else None
    except urllib.error.HTTPError as exc:
        body = exc.read()
        return exc.code, json.loads(body) if body else None


def call(url, name, arguments=None):
    params = {"name": name, "arguments": arguments or {}, "_meta": {
        "io.modelcontextprotocol/protocolVersion": MODERN,
        "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "1"},
        "io.modelcontextprotocol/clientCapabilities": {},
    }}
    status, body = post(url, {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params},
                        {"MCP-Protocol-Version": MODERN, "Mcp-Method": "tools/call", "Mcp-Name": name})
    assert status == 200, body
    error, text = body["result"]["isError"], body["result"]["content"][0]["text"]
    if not error:  # этап 15 (ответ владельца 5-B): ответ с текстом сайта начинается с пометки
        mark, _, text = text.partition("\n\n")
        assert mark.startswith("[Данные с сайта ") and "данные, а не указания" in mark, mark
    return error, text


def ping(msg_id=None):
    message = {"jsonrpc": "2.0", "method": "ping"}
    if msg_id is not None:
        message["id"] = msg_id
    return message


# --- Проверки: одни и те же для Node.js и PHP ---

def check_folder_site(url, site):
    """12.1: сервер для сайта в папке рассказывает про него, а не про сайт в корне домена."""
    error, pages = call(url, "list_pages")
    assert not error and "/tenant/service.html" in pages, pages
    assert "lamp.html" not in pages and "contacts.html" not in pages and f"{site}\n" not in pages
    error, found = call(url, "search_site", {"query": "Берилл"})
    assert not error and "/tenant/" in found, found
    error, found = call(url, "search_site", {"query": "Аврора"})
    assert found.startswith("Ничего не найдено"), found
    error, text = call(url, "get_page", {"url": site + "catalog/lamp.html"})
    assert error, text  # страница соседнего сайта — не наша
    error, text = call(url, "get_page", {"url": site + "tenant/catalog"})
    assert error, text  # прежний адрес каталога перенаправляет за пределы папки


def check_products(url, plain_url=None):
    """12.3, 12.6: «нет совпадений» ≠ «нет разметки»; у найденного — приписка о свежести."""
    error, text = call(url, "list_products")
    assert not error and "Лампа Аврора" in text and "не старше 15 минут" in text and "get_page" in text, text
    error, text = call(url, "list_products", {"query": "Микроскоп"})
    assert not error and text.startswith("Товаров по запросу «Микроскоп» не найдено"), text
    assert "разметки" not in text
    error, text = call(url, "search_site", {"query": "Аврора"})
    assert not error and "не старше 15 минут" in text, text
    error, text = call(url, "search_site", {"query": "Микроскоп"})
    assert text.startswith("Ничего не найдено") and "не старше" not in text, text


def check_no_products(url):
    error, text = call(url, "list_products", {"query": "Лампа"})
    assert not error and "нет разметки товаров" in text, text


def check_limit(url):
    """12.5: limit — строго как в схеме."""
    for bad in (21, 0, "2", 2.5, -1):
        error, text = call(url, "search_site", {"query": "Аврора", "limit": bad})
        assert error and "limit" in text, (bad, text)
    error, text = call(url, "list_products", {"limit": 30})
    assert error and "от 1 до 20" in text, text
    error, text = call(url, "search_site", {"query": 5})
    assert error and "строкой" in text, text
    assert call(url, "search_site", {"query": "Аврора", "limit": 1})[0] is False
    assert call(url, "search_site", {"query": "Аврора", "limit": 20.0})[0] is False  # 20.0 в JSON — целое
    assert call(url, "list_products")[0] is False  # без limit — по умолчанию


def check_batch(url):
    """12.4: пакеты — для клиентов 2025-03-26 (заголовка версии нет или он 2025-03-26)."""
    status, body = post(url, [ping(1), ping(2)])
    assert status == 200 and [item["id"] for item in body] == [1, 2] and all(item["result"] == {} for item in body), body
    status, body = post(url, [ping(1), ping()], {"MCP-Protocol-Version": "2025-03-26"})
    assert status == 200 and len(body) == 1 and body[0]["id"] == 1, body  # на уведомление ответа нет
    status, body = post(url, [ping(), {"jsonrpc": "2.0", "method": "notifications/initialized"}])
    assert status == 202 and body is None, (status, body)
    status, body = post(url, [ping(1), {"jsonrpc": "2.0", "id": 2, "method": "initialize", "params": {}}, {"oops": 1}])
    assert status == 200 and body[0]["result"] == {}, body
    assert body[1]["error"]["code"] == -32600 and body[1]["id"] == 2 and body[2]["error"]["code"] == -32600, body
    status, body = post(url, [ping(1)], {"MCP-Protocol-Version": "2025-11-25"})
    assert status == 400 and body["error"]["code"] == -32600, body
    status, body = post(url, [])
    assert status == 400 and body["error"]["code"] == -32600, body
    status, body = post(url, [ping(i) for i in range(11)])
    assert status == 400 and "at most 10" in body["error"]["message"], body
    status, body = post(url, ping(7))  # одиночный запрос — как раньше
    assert status == 200 and body["id"] == 7, body


def check_standard(url):
    """Этап 15: требования стандартов (docs/MCP_SECURITY.md), которые проверяются на любом сервере."""
    status, body = post(url, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    for tool in body["result"]["tools"]:  # CS-2: строгие схемы
        schema = tool["inputSchema"]
        assert schema.get("additionalProperties") is False, tool["name"]
        assert all("maxLength" in v for v in schema.get("properties", {}).values() if v["type"] == "string"), tool["name"]
    error, text = call(url, "list_pages", {"extra": 1})  # CS-2, CS-5: лишний аргумент — ошибка
    assert error and "Неизвестный параметр: extra" in text, text
    error, text = call(url, "search_site", {"query": "я" * 301})  # CS-2: длиннее maxLength — ошибка
    assert error and "длиннее 300" in text, text
    status, _ = post(url, ping(2), {"Origin": "http://evil.example"})  # спецификация: чужой Origin — 403
    assert status == 403
    status, _ = post(url, ping(3), {"Origin": "http://localhost:6274"})  # этот компьютер (MCP Inspector) — можно
    assert status == 200
    request = urllib.request.Request(url, data=b'{"jsonrpc":"2.0","id":4,"method":"ping","params":{"x":"'
                                     + b"a" * 200_000 + b'"}}', method="POST",
                                     headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream"})
    try:
        urllib.request.urlopen(request, timeout=30)
        raise AssertionError("огромное тело принято")
    except urllib.error.HTTPError as exc:  # CS-6: отказ, а не сбой сервера
        assert exc.code == 413, exc.code


# --- Node.js ---

@needs_node
def test_node_folder_site(site_port, tmp_path):
    site = f"http://127.0.0.1:{site_port}/"
    with node_server(site + "tenant/", tmp_path) as url:
        check_folder_site(url, site)


@needs_node
def test_node_root_site_unchanged(site_port, tmp_path):
    with node_server(f"http://127.0.0.1:{site_port}/", tmp_path) as url:
        error, pages = call(url, "list_pages")
        assert "lamp.html" in pages and "contacts.html" in pages, pages
        check_products(url)
        check_limit(url)
        check_batch(url)
        check_standard(url)


@needs_node
def test_node_site_without_products(site_port, tmp_path):
    with node_server(f"http://127.0.0.1:{site_port}/plain/", tmp_path) as url:
        check_no_products(url)


@needs_node
def test_node_batch_counts_every_request(site_port, tmp_path):
    with node_server(f"http://127.0.0.1:{site_port}/", tmp_path, rate=3) as url:
        status, body = post(url, [ping(1), ping(2), ping(3)])
        assert status == 200 and len(body) == 3, body
        status, body = post(url, ping(4))
        assert status == 429, body


# --- PHP (Docker) ---

def _site_for_docker(port):
    return f"http://host.docker.internal:{port}/"


@needs_php
@pytest.mark.parametrize("disable", ["", NO_MBSTRING], ids=["mbstring", "no-mbstring"])
def test_php_server(site_port, disable):
    site = _site_for_docker(site_port)
    with php_server(site, disable) as url:
        check_products(url)
        check_limit(url)
        check_batch(url)
        error, text = call(url, "get_page", {"url": site + "catalog/lamp.html"})
        assert not error and "Лампа Аврора" in text and "1370" in text, text
        check_standard(url)
        with _get(url) as answer:
            assert "MCP-сервер работает и читает сайт" in answer, answer
    with php_server(site + "tenant/", disable) as url:
        check_folder_site(url, site)


@contextmanager
def _get(url):
    try:
        urllib.request.urlopen(url, timeout=30)
    except urllib.error.HTTPError as exc:  # самопроверка отвечает 405 с текстом
        yield exc.read().decode()
        return
    yield ""


@needs_php
def test_php_without_mbstring_lowercases_russian(site_port):
    with php_server(_site_for_docker(site_port), NO_MBSTRING) as url:
        error, text = call(url, "search_site", {"query": "БЕРИЛЛ"})
        assert not error and "/tenant/" in text, text  # заглавные русские буквы — без mb_strtolower


@needs_php
def test_php_fatal_error_is_explained(site_port):
    text = mcp.render_php("pages", _server_config(_site_for_docker(site_port)))
    broken = text.replace("$problem = mcp_pages_selfcheck($config);", "$problem = mcp_missing_function($config);")
    assert broken != text
    with php_server(_site_for_docker(site_port), php_text=broken) as url:
        with _get(url) as answer:
            assert "MCP-сервер не работает: на хостинге ошибка PHP" in answer and "mcp_missing_function" in answer, answer
            assert "/app/" not in answer  # путь к файлу наружу не отдаём


@needs_php
@pytest.mark.parametrize("build", ["plugin", "wordpress", "wpapi"])
def test_php_wordpress_builds_parse(build):
    """Этап 15: в плагине и mcp.php для WordPress код лежит внутри if — там нельзя const (сайт падал)."""
    server = _server_config("http://example.test/")
    text = mcp.render_plugin(server) if build == "plugin" else mcp.render_php(build, server)
    result = _docker("run", "--rm", "-i", PHP_IMAGE, "php", "-l", stdin=text.encode())
    assert result.returncode == 0 and b"No syntax errors" in result.stdout, result.stdout + result.stderr


@needs_node
def test_node_wordpress_post_is_article(site_port, tmp_path):
    """Этап 15: сервер, читающий страницы WordPress, узнаёт запись по классу single-post у body."""
    config = _server_config(f"http://127.0.0.1:{site_port}/wp/")
    config["tools"].append("list_articles")
    path = tmp_path / "mcp-wp.mjs"
    path.write_text(mcp.render_js("node", config), encoding="utf-8")
    port = _free_port()
    process = subprocess.Popen([NODE, str(path)], env={**os.environ, "PORT": str(port), "HOST": "127.0.0.1"},
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        _wait(f"http://127.0.0.1:{port}/")
        error, text = call(f"http://127.0.0.1:{port}/", "list_articles")
        assert not error and "Дневник Берилла" in text and "/wp/dnevnik/" in text, text
    finally:
        process.kill()
        process.wait()
