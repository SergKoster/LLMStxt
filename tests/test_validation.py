import pytest

from app.validation import (
    FOREIGN_PLATFORM,
    GITHUB_PAGES_HINT,
    LOCAL_COMPUTER,
    LOCAL_FILE,
    LOCAL_NETWORK,
    UrlError,
    scheme_given,
    validate_url,
)


def test_good_url_is_returned_trimmed():
    assert validate_url("  https://example.com/docs  ") == "https://example.com/docs"


@pytest.mark.parametrize("url", ["", "   ", "ftp://example.com", "javascript:alert(1)"])
def test_url_must_start_with_http(url):
    with pytest.raises(UrlError):
        validate_url(url)


@pytest.mark.parametrize("query", ["token=sample", "access%5Ftoken=sample", "X-Amz-Signature=sample"])
def test_access_links_are_rejected(query):
    with pytest.raises(UrlError, match="публичный адрес"):
        validate_url("https://example.com/?" + query)


def test_public_query_is_preserved():
    url = "https://example.com/catalog?page=2&lang=ru"
    assert validate_url(url) == url


def test_url_without_scheme_gets_https():
    assert validate_url(" example.com/docs ") == "https://example.com/docs"
    assert not scheme_given("example.com")
    assert scheme_given("http://example.com")


def test_internal_address_without_scheme_is_blocked():
    with pytest.raises(UrlError, match="на вашем компьютере"):
        validate_url("localhost")


@pytest.mark.parametrize("url", ["http://", "https:///path", "https://exa mple.com", "https://example.com:99999"])
def test_broken_url(url):
    with pytest.raises(UrlError):
        validate_url(url)


def test_unknown_site_gives_clear_message():
    with pytest.raises(UrlError, match="Сайт не найден"):
        validate_url("https://no-such-site.example")


# Тексты — решение владельца 2026-11-19 (этап 10.2): человек должен понять, что сайт надо опубликовать
@pytest.mark.parametrize("url, text", [
    ("http://localhost", LOCAL_COMPUTER),
    ("localhost:5173", LOCAL_COMPUTER),  # не «без номера порта»: дело не в порте
    ("http://127.0.0.1:3000/", LOCAL_COMPUTER),
    ("app.localhost", LOCAL_COMPUTER),
    ("http://192.168.0.5", LOCAL_NETWORK),
    ("10.0.0.7:8080", LOCAL_NETWORK),
    ("http://intranet.test/admin", LOCAL_NETWORK),  # имя, которое ведёт во внутреннюю сеть
    (r"C:\Users\me\site\index.html", LOCAL_FILE),
    ("file:///C:/site/index.html", LOCAL_FILE),
    ("/home/me/site/index.html", LOCAL_FILE),
])
def test_local_addresses_are_explained(url, text):
    with pytest.raises(UrlError) as error:
        validate_url(url)
    assert str(error.value) == text


@pytest.mark.parametrize("url, where", [
    ("https://github.com/user/my-site", "в GitHub"),
    ("gist.github.com/user/1", "в GitHub"),
    ("t.me/mychannel", "в Telegram"),
    ("https://m.vk.com/club1", "во ВКонтакте"),
    ("https://www.ozon.ru/seller/x", "на Ozon"),
    ("https://docs.google.com/document/d/1", "в Google Документах"),
])
def test_foreign_platforms_are_refused(url, where):
    with pytest.raises(UrlError) as error:
        validate_url(url)
    assert str(error.value).startswith(FOREIGN_PLATFORM.format(where=where))
    assert (GITHUB_PAGES_HINT in str(error.value)) == ("github" in url)


def test_github_pages_site_is_allowed(monkeypatch):
    monkeypatch.setattr("socket.getaddrinfo", lambda *a, **k: [(2, 1, 6, "", ("185.199.108.153", 443))])
    assert validate_url("user.github.io") == "https://user.github.io"


def test_too_long_url():
    with pytest.raises(UrlError, match="длинный"):
        validate_url("https://example.com/" + "a" * 3000)


@pytest.mark.parametrize("url", ["https://example.com:8080", "example.com:22"])
def test_non_standard_port_is_refused(url):
    with pytest.raises(UrlError, match="порта"):
        validate_url(url)


@pytest.mark.parametrize("url", ["https://example.com:443", "http://example.com:80", "https://example.com:80"])
def test_standard_ports_are_allowed(url):
    assert validate_url(url) == url


# --- Стенд проверки MCP (этап 15): адреса *.qa.test только с переключателем ---

def _private_dns(monkeypatch):
    import socket

    monkeypatch.setattr(socket, "getaddrinfo", lambda host, port, *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("172.18.0.5", port))])


def test_test_host_blocked_by_default(monkeypatch):
    from app import config

    _private_dns(monkeypatch)
    monkeypatch.setattr(config, "TEST_HOSTS", "")
    with pytest.raises(UrlError) as error:
        validate_url("http://shop.qa.test/")
    assert str(error.value) == LOCAL_NETWORK


def test_test_host_allowed_with_switch(monkeypatch):
    from app import config

    _private_dns(monkeypatch)
    monkeypatch.setattr(config, "TEST_HOSTS", "qa.test")
    assert validate_url("http://shop.qa.test/tenant/") == "http://shop.qa.test/tenant/"
    with pytest.raises(UrlError):  # другие внутренние имена — по-прежнему нельзя
        validate_url("http://intranet.example.com/")


@pytest.mark.parametrize("value, expected", [("qa.test", "qa.test"), (".QA.test.", "qa.test"),
                                             ("example.com", ""), ("", ""), ("evil.test.com", "")])
def test_test_hosts_only_in_reserved_domain(monkeypatch, value, expected):
    import importlib

    from app import config

    monkeypatch.setenv("LLMS_TEST_HOSTS", value)
    try:
        assert importlib.reload(config).TEST_HOSTS == expected
    finally:
        monkeypatch.delenv("LLMS_TEST_HOSTS")
        importlib.reload(config)


@pytest.mark.parametrize("auth", ["user:pass@", "user@", "@"])
def test_embedded_credentials_are_rejected(auth):
    with pytest.raises(UrlError, match="без логина и пароля"):
        validate_url(f"https://{auth}example.com/")


def test_unicode_and_existing_escapes():
    url = validate_url("https://example.com/я/%2F?q=ю%26x#fragment")
    assert url == "https://example.com/%D1%8F/%2F?q=%D1%8E%26x"
    assert validate_url(url) == url
