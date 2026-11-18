"""Тестовый сайт «со всеми проблемами» — для проверки анализа целиком, без интернета.

Сайт собирается в памяти и поднимается на этом же компьютере (127.0.0.1) только на время теста.
Поддельные ключи собираются из кусков: целиком в репозитории их нет, иначе сканеры секретов
(например, при push на GitHub) приняли бы файл за утечку.

Что на сайте не так (и какой совет анализ должен показать):
- заголовок из шаблона «Vite + React + TS», картинка превью в WebP по неполному адресу;
- в JS-файле сайта — ключи OpenAI и Stripe, во встроенном скрипте страницы /about — токен бота Telegram;
- открыты /.env, /.git, /phpinfo.php, /server-status, /backup.sql, /wp-content/debug.log;
- на главной видна ошибка PHP, сервер сообщает PHP 7.4;
- ссылка с главной ведёт на несуществующую страницу /gone;
- сайт работает только по http.

Скрипты по http на https-странице и срок сертификата здесь не показать (сайт без https) —
они проверяются в tests/test_site_security.py.
"""

import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

RANDOM = "a1B2c3D4e5F6g7H8i9J0kLmNoPqRsTuVwXyZ"
OPENAI_KEY = "sk-" + "proj-" + RANDOM + RANDOM
STRIPE_KEY = "sk_" + "live_" + RANDOM
TELEGRAM_TOKEN = "123456789:" + "AA" + RANDOM[:33]
SECRETS = (OPENAI_KEY, STRIPE_KEY, TELEGRAM_TOKEN, "s3cr3t-db-password")

TEXT = "<p>Мы делаем сайты под ключ. " * 30 + "</p>"

PAGES = {
    "/": (
        "text/html; charset=utf-8",
        "<!doctype html><html><head><title>Vite + React + TS</title>"
        "<meta name='description' content='Студия сайтов'>"
        "<meta property='og:title' content='Vite + React + TS'>"
        "<meta property='og:image' content='/og.webp'>"
        "<link rel='stylesheet' href='/wp-content/themes/demo/style.css'>"
        "<script src='/assets/index.js'></script></head><body>"
        "<b>Warning</b>:  Undefined variable $menu in <b>/var/www/html/wp-content/themes/demo/header.php</b>"
        " on line <b>14</b><br />"
        "<a href='/about'>О нас</a> <a href='/gone'>Старая страница</a>" + TEXT + "</body></html>",
    ),
    "/about": (
        "text/html; charset=utf-8",
        "<!doctype html><html><head><title>О нас</title><meta name='description' content='О студии'></head>"
        f"<body><script>const bot = '{TELEGRAM_TOKEN}';</script>" + TEXT + "</body></html>",
    ),
    "/assets/index.js": ("application/javascript", f'const ai="{OPENAI_KEY}";const pay="{STRIPE_KEY}";'),
    "/og.webp": ("image/webp", b"RIFF\x00\x00\x00\x00WEBPVP8 " + b"\x00" * 20),
    "/robots.txt": ("text/plain", "User-agent: *\nAllow: /\n"),
    "/.env": ("text/plain", f"DB_PASSWORD=s3cr3t-db-password\nOPENAI_API_KEY={OPENAI_KEY}\n"),
    "/.git/HEAD": ("text/plain", "ref: refs/heads/main\n"),
    "/phpinfo.php": (
        "text/html",
        "<!DOCTYPE html><html><head><title>PHP 7.4.33 - phpinfo()</title></head><body><h1>PHP Version 7.4.33</h1>",
    ),
    "/server-status": ("text/html", "<html><body><h1>Apache Server Status for demo.local</h1></body></html>"),
    "/backup.sql": ("application/sql", "-- MySQL dump 10.13\n--\nCREATE TABLE `users` (`id` int);\n"),
    "/wp-content/debug.log": ("text/plain", "[18-Nov-2026 10:00:00 UTC] PHP Notice:  Undefined index in /x.php on line 3\n"),
}

# Какие советы анализ обязан показать на этом сайте
EXPECTED_IMPORTANT = [
    "Секретный ключ виден в коде сайта",
    "Служебные файлы сайта открыты всем",
    "На сайте видны технические ошибки",
    "Сайт работает на устаревшей версии PHP",
    "Сайт не открывается по защищённому адресу https://",
    "Часть страниц открывается с ошибкой",
]
EXPECTED_POSSIBLE = ["Превью ссылки может выглядеть не так, как задумано"]


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        path = self.path.split("?", 1)[0]
        content_type, body = PAGES.get(path, ("text/html", None))
        body = body.encode() if isinstance(body, str) else body
        self.send_response(200 if body is not None else 404)
        self.send_header("X-Powered-By", "PHP/7.4.33")
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body or b"")))
        self.end_headers()
        self.wfile.write(body or b"")

    def log_message(self, *args):
        pass


@contextmanager
def running():
    """Поднимает сайт на 127.0.0.1, отдаёт его адрес «http://127.0.0.1:порт/»."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/", server.server_port
    finally:
        server.shutdown()
