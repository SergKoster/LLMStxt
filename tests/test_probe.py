import pytest

from app import probe
from app.probe import NoAnswer, Response, Unusable

PAGE = Response(200, "text/html; charset=utf-8", b"<html><body>Text</body></html>")


def fake_fetch(answers):
    """Подмена сети: url → Response или исключение. Остальные адреса — нет ответа."""

    def fetch(url, user_agent=probe.USER_AGENT):
        answer = answers.get(url, NoAnswer("timeout"))
        if isinstance(answer, Exception):
            raise answer
        return answer

    return fetch


@pytest.mark.parametrize(
    ("status", "text"),
    [
        (401, probe.AUTH),
        (403, probe.BLOCKED_FILES),  # генерация файлов — текст про файлы (этап 13)
        (429, probe.BLOCKED_FILES),
        (404, probe.NOT_FOUND),
        (502, probe.SERVER_ERROR),
    ],
)
def test_http_errors_get_their_text(monkeypatch, status, text):
    monkeypatch.setattr(probe, "fetch", fake_fetch({"https://example.com": Response(status, "text/html", b"")}))
    assert probe.diagnose("https://example.com") == text


def test_blocked_analysis_text_is_not_about_files():
    assert probe.text_for_status(403) == probe.BLOCKED and "проверить его не получится" in probe.BLOCKED


def test_silent_site(monkeypatch):
    monkeypatch.setattr(probe, "fetch", fake_fetch({}))
    assert probe.diagnose("https://example.com") == probe.NO_ANSWER


def test_unusable_answer_gives_no_reason(monkeypatch):
    monkeypatch.setattr(probe, "fetch", fake_fetch({"https://example.com": Unusable("tls")}))
    assert probe.diagnose("https://example.com") is None


def test_file_instead_of_page(monkeypatch):
    pdf = Response(200, "application/pdf", b"%PDF-1.7")
    monkeypatch.setattr(probe, "fetch", fake_fetch({"https://example.com/a.pdf": pdf}))
    assert probe.diagnose("https://example.com/a.pdf") == probe.NOT_A_PAGE


def test_empty_page(monkeypatch):
    monkeypatch.setattr(probe, "fetch", fake_fetch({"https://example.com": Response(200, "text/html", b"  ")}))
    assert probe.diagnose("https://example.com") == probe.NO_TEXT


def test_robots_forbids_llms_generator(monkeypatch):
    robots = Response(200, "text/plain", b"User-agent: llms-generator\nDisallow: /\n")
    answers = {"https://example.com": PAGE, "https://example.com/robots.txt": robots}
    monkeypatch.setattr(probe, "fetch", fake_fetch(answers))
    assert probe.diagnose("https://example.com") == probe.ROBOTS


def test_robots_with_only_star_rules_is_ignored_like_llms_gen(monkeypatch):
    robots = Response(200, "text/plain", b"User-agent: *\nDisallow: /\n")
    answers = {"https://example.com": PAGE, "https://example.com/robots.txt": robots}
    monkeypatch.setattr(probe, "fetch", fake_fetch(answers))
    assert probe.diagnose("https://example.com") is None


def test_pick_scheme_prefers_https_even_with_error_status(monkeypatch):
    answers = {"https://example.com/a": Response(403, "text/html", b""), "http://example.com/a": PAGE}
    monkeypatch.setattr(probe, "fetch", fake_fetch(answers))
    assert probe.pick_scheme("https://example.com/a") == "https://example.com/a"


def test_pick_scheme_falls_back_to_http(monkeypatch):
    monkeypatch.setattr(probe, "fetch", fake_fetch({"http://example.com": PAGE}))
    assert probe.pick_scheme("https://example.com") == "http://example.com"


def test_pick_scheme_gives_up(monkeypatch):
    monkeypatch.setattr(probe, "fetch", fake_fetch({}))
    assert probe.pick_scheme("https://example.com") is None


def test_redirect_into_internal_network_is_refused():
    handler = probe._SafeRedirect()

    class Req:
        full_url = "https://example.com/"

    with pytest.raises(Unusable):
        handler.redirect_request(Req(), None, 302, "Found", {}, "http://localhost/admin")
    with pytest.raises(Unusable):
        handler.redirect_request(Req(), None, 302, "Found", {}, "file:///etc/passwd")


def test_connection_to_internal_ip_is_refused_at_connect_time():
    # conftest: localhost → 127.0.0.1. Так выглядит и перепривязка DNS: при проверке адреса
    # домен смотрел в интернет, а в момент соединения — на сам сервер.
    with pytest.raises(Unusable):
        probe.safe_create_connection(("localhost", 443))
    with pytest.raises(Unusable):
        probe.fetch("http://intranet.test/")


def test_connection_to_other_port_is_refused():
    with pytest.raises(Unusable):
        probe.safe_create_connection(("example.com", 22))


def test_connection_uses_the_checked_ip(monkeypatch):
    connected = []

    class FakeSocket:
        def __init__(self, *args):
            pass

        def settimeout(self, timeout):
            pass

        def connect(self, sockaddr):
            connected.append(sockaddr)

    monkeypatch.setattr(probe.socket, "socket", FakeSocket)
    probe.safe_create_connection(("example.com", 443), timeout=5)
    assert connected == [("93.184.216.34", 443)]


def test_redirect_to_other_port_is_refused():
    handler = probe._SafeRedirect()

    class Req:
        full_url = "https://example.com/"

    with pytest.raises(Unusable):
        handler.redirect_request(Req(), None, 302, "Found", {}, "https://example.com:6379/")
