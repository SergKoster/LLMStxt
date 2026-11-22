"""Этап 11.2: блок «Что в порядке» — пройденные проверки и то, что проверить не удалось."""

from datetime import datetime, timedelta, timezone

from app import analysis, probe, site_checks
from app.probe import NoAnswer, Response
from tests.test_analysis import html_page, network, site  # noqa: F401 — фикстура network


def test_summary_puts_each_check_in_one_place():
    advice = site_checks.Advice("Проблема", ["что сделать"])
    results = [
        site_checks.CheckResult("robots", [advice]),
        site_checks.CheckResult("noindex", []),
        site_checks.CheckResult("php_version", [], site_checks.SKIP_PHP_VERSION),
        site_checks.CheckResult("certificate", [], passed_text="Сертификат https действует ещё 5 дн."),
    ]
    passed, skipped = site_checks.check_summary(results)
    assert passed == [site_checks.PASSED["noindex"], "Сертификат https действует ещё 5 дн."]
    assert skipped == [site_checks.SKIP_PHP_VERSION]


def test_every_check_has_passed_text():
    names = {"secret_keys", "service_files", "php_errors", "php_version", "insecure_scripts", "certificate",
             "robots", "noindex", "https", "broken_pages", "empty_without_js", "titles", "not_found", "preview"}
    assert set(site_checks.PASSED) == names
    assert all(site_checks.PASSED.values())


def test_certificate_days_left():
    now = datetime(2026, 11, 22, tzinfo=timezone.utc)
    assert site_checks.certificate_days_left((now - timedelta(days=10), now + timedelta(days=40, hours=3)), now) == 40
    assert site_checks.certificate_days_left((now - timedelta(days=10), now - timedelta(days=1)), now) is None
    assert site_checks.certificate_days_left(None, now) is None


def test_good_site_lists_passed_checks(network, monkeypatch):
    network.update(site())
    now = datetime.now(timezone.utc)
    monkeypatch.setattr(probe, "certificate_dates", lambda host, timeout=None: (now - timedelta(days=5), now + timedelta(days=80)))
    result = analysis.analyze("https://example.com/")
    passed = result["passed"]
    assert site_checks.PASSED["robots"] in passed
    assert site_checks.PASSED["https"] in passed
    assert site_checks.PASSED["broken_pages"] in passed
    assert site_checks.PASSED["not_found"] in passed
    assert site_checks.PASSED["preview"] in passed
    assert any(text.startswith("Сертификат https действует ещё 7") for text in passed)
    # Сервер не показывает версию PHP — это не «в порядке», а «не проверили»
    assert site_checks.SKIP_PHP_VERSION in result["skipped"]
    # Найденная проблема не попадает ни в один список
    titles = {item["title"] for item in result["advice"]}
    assert not titles & set(passed)


def test_problem_is_not_listed_as_passed(network):
    network.update(site(**{
        "https://example.com/robots.txt": Response(200, "text/plain", b"User-agent: *\nDisallow: /\n", {}, "https://example.com/robots.txt"),
    }))
    result = analysis.analyze("https://example.com/")
    assert "Сайт закрыт от поисковиков" in {item["title"] for item in result["advice"]}
    assert site_checks.PASSED["robots"] not in result["passed"]


def test_skipped_reasons(network, monkeypatch):
    # главная без ссылок на другие страницы
    network.update(site(**{"https://example.com/": html_page("https://example.com/")}))
    fetch = probe.fetch

    def silent_missing(url, *args, **kwargs):
        if "/llms-check-" in url:  # проверочный адрес не ответил
            raise NoAnswer("нет ответа")
        return fetch(url, *args, **kwargs)

    monkeypatch.setattr(probe, "fetch", silent_missing)
    result = analysis.analyze("https://example.com/")
    assert site_checks.SKIP_NO_LINKS in result["skipped"]
    assert site_checks.SKIP_NOT_FOUND in result["skipped"]
    assert site_checks.SKIP_CERTIFICATE_UNKNOWN in result["skipped"]  # conftest: сертификат не получить
    assert site_checks.PASSED["broken_pages"] not in result["passed"]


def test_http_site_skips_https_only_checks(network):
    page = html_page("http://example.com/", body='<a href="/a">A</a>' + "Текст. " * 50)
    network.update({
        "http://example.com/": page,
        "http://example.com/a": html_page("http://example.com/a", title="A"),
        "https://example.com/og.png": Response(200, "image/png", b"\x89PNG\r\n\x1a\n" + b"\0" * 20, {}, "https://example.com/og.png"),
    })
    result = analysis.analyze("http://example.com/")
    assert site_checks.SKIP_INSECURE_SCRIPTS in result["skipped"]
    assert site_checks.SKIP_CERTIFICATE in result["skipped"]
