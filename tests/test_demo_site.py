"""Анализ целиком на тестовом сайте «со всеми проблемами» (tests/demo_site.py): настоящие запросы,
настоящий разбор, ответ API — как у пользователя, только сайт поднят на этом компьютере.
"""

import socket

import pytest

from app import config, probe, validation
from tests import demo_site

REAL_GETADDRINFO = socket.getaddrinfo  # conftest подменяет DNS уже после импорта модуля


@pytest.fixture
def demo(monkeypatch):
    with demo_site.running() as (url, port):
        # Обычно сервис на 127.0.0.1 не ходит (защита внутренней сети) — пускаем только здесь
        monkeypatch.setattr(socket, "getaddrinfo", REAL_GETADDRINFO)
        monkeypatch.setattr(validation, "is_public_ip", lambda address: True)
        monkeypatch.setattr(validation, "check_not_local", lambda raw, host: None)
        monkeypatch.setattr(probe, "is_public_ip", lambda address: True)
        monkeypatch.setattr(config, "ALLOWED_PORTS", (80, 443, port))
        yield url


def test_demo_site_gets_every_expected_advice(demo, client):
    response = client.post("/analyze", json={"url": demo})
    assert response.status_code == 200
    advice = response.json()["advice"]
    important = [item["title"] for item in advice if item["group"] == "important"]
    possible = [item["title"] for item in advice if item["group"] == "possible"]
    for title in demo_site.EXPECTED_IMPORTANT:
        assert title in important
    for title in demo_site.EXPECTED_POSSIBLE:
        assert title in possible

    by_title = {item["title"]: " ".join(item["details"]) for item in advice}
    keys = by_title["Секретный ключ виден в коде сайта"]
    assert "OpenAI" in keys and "Stripe" in keys and "бота Telegram" in keys
    assert demo + "assets/index.js" in keys and demo + "about" in keys

    files = by_title["Служебные файлы сайта открыты всем"]
    for path in (".env", ".git/", "phpinfo.php", "server-status", "backup.sql", "wp-content/debug.log"):
        assert demo + path in files
    for path in (".svn/", "info.php", "backup.zip", "dump.sql"):  # их на сайте нет
        assert demo + path not in files

    assert "PHP 7.4.33" in by_title["Сайт работает на устаревшей версии PHP"]
    assert demo + "gone" in by_title["Часть страниц открывается с ошибкой"]
    preview = by_title["Превью ссылки может выглядеть не так, как задумано"]
    assert "WebP" in preview and "без https" in preview and "«Vite + React + TS»" in preview


def test_demo_site_secrets_never_leave_the_service(demo, client, caplog):
    caplog.set_level("DEBUG")
    response = client.post("/analyze", json={"url": demo})
    for secret in demo_site.SECRETS:
        assert secret not in response.text
        assert secret not in caplog.text
