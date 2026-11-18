"""Этап 7: проверки безопасности сайта — ошибки PHP, версия PHP, служебные файлы, скрипты по http, сертификат."""

from datetime import date, datetime, timedelta, timezone

import pytest

from app import analysis, config, probe, site_checks
from app.probe import Response
from app.site_checks import parse_page

TODAY = date(2026, 11, 17)


def page(html: str, url="https://example.com/"):
    return parse_page(url, 200, html.encode())


# --- 7.1 ошибки PHP на странице ---


@pytest.mark.parametrize(
    "html",
    [
        # так их выводит display_errors
        "<br />\n<b>Warning</b>:  Undefined variable $title in <b>/var/www/html/index.php</b> on line <b>12</b><br />",
        "<b>Fatal error</b>: Uncaught Error: Call to undefined function foo() in /home/u/public_html/index.php:5",
        "Deprecated: Function create_function() is deprecated in C:\\xampp\\htdocs\\site\\lib.php on line 3",
    ],
)
def test_php_error_on_page_is_found(html):
    advice = site_checks.check_php_errors([page(f"<html><body>{html}<p>Текст</p></body></html>")])
    assert advice.title == "На сайте видны технические ошибки"
    assert advice.group == site_checks.IMPORTANT
    assert "https://example.com/" in advice.details[0]


@pytest.mark.parametrize(
    "html",
    [
        # пример ошибки в статье — внутри <pre>/<code>
        "<pre>Warning: Undefined variable $x in /var/www/index.php on line 5</pre>",
        "<p>Пример:</p><code>Fatal error: Uncaught Error in /app/index.php:7</code>",
        # слово без пути к php-файлу
        "<p>Warning: на дороге гололёд</p>",
        "<script>console.log('Warning: x in /a.php on line 1')</script>",
    ],
)
def test_text_that_is_not_a_php_error(html):
    assert site_checks.check_php_errors([page(f"<html><body>{html}</body></html>")]) is None


# --- 7.2 устаревший PHP ---


def php_advice(header: str, today=TODAY, name="x-powered-by"):
    return site_checks.check_php_version(
        {name: header}, today, config.PHP_SECURITY_EOL, config.PHP_DISTRO_SUPPORT
    )


def test_old_php_gets_advice_with_recommended_version():
    advice = php_advice("PHP/7.4.33")
    assert advice.title == "Сайт работает на устаревшей версии PHP"
    assert advice.group == site_checks.IMPORTANT
    assert "PHP 7.4.33" in advice.details[0]
    assert "версию 8.3 или новее" in advice.details[1]  # исправления у 8.3 — ещё больше года


def test_php_in_server_header_and_very_old_versions():
    assert php_advice("Apache/2.4.6 (CentOS) PHP/5.4.16", name="server") is not None
    assert php_advice("PHP/5.2.17") is not None  # старее всех в таблице


@pytest.mark.parametrize("header", ["PHP/8.2.10", "PHP/8.3.1", "PHP/9.0.0", "Express", "ASP.NET", ""])
def test_supported_or_unknown_php_says_nothing(header):
    assert php_advice(header) is None


def test_php_82_becomes_outdated_by_itself_next_year():
    advice = php_advice("PHP/8.2.10", today=date(2027, 1, 2))
    assert advice is not None
    assert "версию 8.4 или новее" in advice.details[1]  # у 8.3 исправлений осталось меньше года


def test_distro_build_that_distro_still_patches():
    assert php_advice("PHP/8.1.2-1ubuntu2.14") is None  # Ubuntu 22.04 исправляет до 30.04.2027
    assert php_advice("PHP/8.1.2-1ubuntu2.14", today=date(2027, 5, 1)) is not None
    assert php_advice("PHP/8.1.27") is not None  # не из дистрибутива — устарела
    assert php_advice("PHP/7.4.3-4ubuntu2.24") is not None  # Ubuntu 20.04 бесплатно уже не исправляет


# --- 7.3 служебные файлы: признаки «настоящего» файла ---

MAIN_PAGE = b"<!doctype html><html><head><title>Main</title></head><body>Welcome</body></html>"
PHPINFO = (
    b'<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Transitional//EN"><html><head><style>body{}</style>'
    b"<title>PHP 8.1.2-1ubuntu2.14 - phpinfo()</title></head><body><h1>PHP Version 8.1.2</h1>"
)


@pytest.mark.parametrize(
    ("check", "real"),
    [
        (site_checks.is_phpinfo, PHPINFO),
        (site_checks.is_server_status, b"<html><body><h1>Apache Server Status for example.com</h1>"),
        (site_checks.is_zip, b"PK\x03\x04\x14\x00"),
        (site_checks.is_sql_dump, b"-- MySQL dump 10.13  Distrib 8.0.33\n--\nCREATE TABLE `users` (\n"),
        (site_checks.is_sql_dump, b"-- phpMyAdmin SQL Dump\n-- version 5.2.1\n"),
        (site_checks.is_svn_db, b"SQLite format 3\x00\x10\x00"),
        (site_checks.is_php_log, b"[17-Nov-2026 10:00:00 UTC] PHP Warning:  Undefined array key in /x.php on line 3\n"),
    ],
)
def test_service_file_signatures(check, real):
    assert check(real)
    assert not check(MAIN_PAGE)  # главная, отданная на любой адрес, — не файл
    assert not check(b"")


# Старый вид phpinfo (PHP 5.x) — как на учебном сайте php.testsparker.com
OLD_PHPINFO = (
    b'<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Transitional//EN"><html><head><style>body{}</style>'
    b'<title>phpinfo()</title></head><body><div class="center"><h1 class="p">PHP Version 5.2.6</h1>'
)


def test_old_phpinfo_page_is_recognized():
    assert site_checks.is_phpinfo(OLD_PHPINFO)
    # статья про функцию phpinfo() — без строки «PHP Version x.y» это не сама страница
    assert not site_checks.is_phpinfo(b"<html><head><title>phpinfo()</title></head><body>About the function</body>")


def test_sql_signature_inside_html_page_does_not_count():
    assert not site_checks.is_sql_dump(b"<html><body><pre>CREATE TABLE users</pre></body></html>")


def test_advice_for_backup_asks_to_change_admin_passwords():
    backup = next(item for item in site_checks.SERVICE_FILES if item.path == "/dump.sql")
    advice = site_checks.check_service_files([(backup, "https://example.com/dump.sql")])
    assert "https://example.com/dump.sql" in advice.details[0]
    assert "смените пароли администраторов" in advice.details[-1]


# --- 7.4 скрипты по http на https-странице ---


def test_http_script_on_https_page():
    advice = site_checks.check_insecure_scripts([page('<script src="http://cdn.example.org/jquery.js"></script>')])
    assert advice.title == "Часть сайта может не работать: скрипты подключены по http"
    assert "http://cdn.example.org/jquery.js" in advice.details[0]


def test_http_script_on_http_page_or_https_scripts_say_nothing():
    http_page = page('<script src="http://cdn.example.org/a.js"></script>', url="http://example.com/")
    https_page = page('<script src="https://cdn.example.org/a.js"></script><script src="/b.js"></script>')
    assert site_checks.check_insecure_scripts([http_page, https_page]) is None


# --- 7.5 срок сертификата ---

NOW = datetime(2026, 11, 17, 12, 0, tzinfo=timezone.utc)


def cert(days_left, lifetime_days=90):
    expires = NOW + timedelta(days=days_left)
    return expires - timedelta(days=lifetime_days), expires


def test_certificate_ending_soon():
    advice = site_checks.check_certificate_expiry(cert(4.125), NOW, 14)
    assert advice.title == "Сертификат сайта скоро закончится"
    assert "через 5 дн. (21.11.2026)" in advice.details[0]


@pytest.mark.parametrize("dates", [cert(20), cert(-1), None])
def test_certificate_fine_expired_or_unknown_says_nothing(dates):
    assert site_checks.check_certificate_expiry(dates, NOW, 14) is None


def test_short_lived_certificate_is_not_a_problem():
    assert site_checks.check_certificate_expiry(cert(3, lifetime_days=6), NOW, 14) is None  # 6-дневный, половина срока
    assert site_checks.check_certificate_expiry(cert(1, lifetime_days=6), NOW, 14) is not None  # продление не случилось


# --- Весь анализ ---

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 20


@pytest.fixture
def network(monkeypatch):
    answers = {}
    requested = []

    def fetch(url, user_agent=probe.USER_AGENT, timeout=None, max_bytes=None):
        requested.append(url)
        answer = answers.get(url, Response(404, "text/html", b"", {}, url))
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(probe, "fetch", fetch)
    answers["__requested__"] = requested
    return answers


def site_html(extra_head="", body="Текст " * 50):
    return (
        "<html><head><title>Сайт</title><meta name='description' content='d'>"
        "<meta property='og:image' content='https://example.com/og.png'>"
        f"{extra_head}</head><body>{body}</body></html>"
    ).encode()


def titles(result):
    return [item["title"] for item in result["advice"]]


def test_wordpress_site_with_everything_wrong(network, monkeypatch):
    expires = datetime.now(timezone.utc) + timedelta(days=3)
    monkeypatch.setattr(probe, "certificate_dates", lambda host, timeout=None: (expires - timedelta(days=90), expires))
    main = site_html(
        "<link rel='stylesheet' href='/wp-content/themes/x/style.css'><script src='http://example.com/old.js'></script>",
        body="<b>Warning</b>: Undefined variable $x in <b>/var/www/html/wp-content/themes/x/header.php</b> on line <b>7</b>"
        + "Текст " * 50,
    )
    network.update({
        "https://example.com/": Response(200, "text/html", main, {"x-powered-by": "PHP/7.4.33"}, "https://example.com/"),
        "https://example.com/og.png": Response(200, "image/png", PNG, {}, ""),
        "https://example.com/phpinfo.php": Response(200, "text/html", PHPINFO, {}, ""),
        "https://example.com/wp-content/debug.log": Response(
            200, "text/plain", b"[17-Nov-2026 10:00:00 UTC] PHP Notice:  x in /a.php on line 1\n", {}, ""
        ),
    })
    result = analysis.analyze("https://example.com/")
    assert titles(result)[:5] == [
        "Служебные файлы сайта открыты всем",
        "На сайте видны технические ошибки",
        "Сайт работает на устаревшей версии PHP",
        "Часть сайта может не работать: скрипты подключены по http",
        "Сертификат сайта скоро закончится",
    ]
    files_advice = result["advice"][0]["details"]
    assert any("https://example.com/phpinfo.php" in line for line in files_advice)
    assert any("https://example.com/wp-content/debug.log" in line for line in files_advice)
    assert all(item["group"] == "important" for item in result["advice"][:5])


def test_not_wordpress_debug_log_is_not_requested(network):
    network["https://example.com/"] = Response(200, "text/html", site_html(), {}, "https://example.com/")
    network["https://example.com/og.png"] = Response(200, "image/png", PNG, {}, "")
    assert analysis.analyze("https://example.com/")["advice"] == []
    requested = network["__requested__"]
    assert "https://example.com/phpinfo.php" in requested
    assert "https://example.com/wp-content/debug.log" not in requested


def test_site_answering_main_page_everywhere_gets_no_service_files_advice(network):
    html = site_html()
    network["https://example.com/"] = Response(200, "text/html", html, {}, "https://example.com/")
    network["https://example.com/og.png"] = Response(200, "image/png", PNG, {}, "")
    for item in site_checks.SERVICE_FILES:
        network["https://example.com" + item.path] = Response(200, "text/html", html, {}, "")
    assert "Служебные файлы сайта открыты всем" not in titles(analysis.analyze("https://example.com/"))
