import pytest

from app import analysis, config, limits, tasks
from app.limits import Limited, Window
from tests.test_api import fake_generate


def test_window_frees_place_after_an_hour():
    window = Window(2, 3600)
    window.add("ip", 0)
    window.add("ip", 10)
    assert window.wait("ip", 100) == 3500  # место освободится, когда уйдёт первая попытка
    assert window.wait("ip", 3600) == 0
    assert window.wait("other", 100) == 0


def test_user_limit_then_text_with_minutes():
    for _ in range(config.USER_ANALYSES_PER_HOUR):
        limits.take(limits.ANALYZE, "1.1.1.1", f"site{_}.ru", now=0)
    with pytest.raises(Limited, match="слишком много проверок подряд.*через 60 мин"):
        limits.take(limits.ANALYZE, "1.1.1.1", "new.ru", now=1)
    limits.take(limits.ANALYZE, "2.2.2.2", "new.ru", now=1)  # другого пользователя не касается


def test_site_limit_counts_all_users_together():
    for n in range(config.SITE_GENERATIONS_PER_HOUR):
        limits.take(limits.GENERATE, f"10.0.0.{n}", "mysite.ru", now=0)
    with pytest.raises(Limited, match="Этот сайт сейчас проверяли слишком часто"):
        limits.take(limits.GENERATE, "3.3.3.3", limits.site_key("WWW.MySite.ru"), now=59)


def test_refused_attempt_is_not_counted():
    for n in range(config.USER_ANALYSES_PER_HOUR):
        limits.take(limits.ANALYZE, "1.1.1.1", f"a{n}.ru", now=0)
    # пользователь упёрся в лимит — счётчик сайта от этого не растёт
    with pytest.raises(Limited):
        limits.take(limits.ANALYZE, "1.1.1.1", "b.ru", now=1)
    for n in range(config.SITE_ANALYSES_PER_HOUR):
        limits.take(limits.ANALYZE, f"9.9.9.{n}", "b.ru", now=1)


def test_analyze_api_limit(client, monkeypatch):
    monkeypatch.setattr(analysis, "analyze", lambda url, guess_scheme=False: {"status": "done"})
    for _ in range(config.USER_ANALYSES_PER_HOUR):
        assert client.post("/analyze", json={"url": "https://example.com"}).status_code == 200
    response = client.post("/analyze", json={"url": "https://example.com"})
    assert response.status_code == 429
    assert "слишком много проверок" in response.json()["error"]


def test_bad_url_does_not_use_up_attempts(client, monkeypatch):
    monkeypatch.setattr(analysis, "analyze", lambda url, guess_scheme=False: {"status": "done"})
    for _ in range(config.USER_ANALYSES_PER_HOUR + 5):
        assert client.post("/analyze", json={"url": "https://no-such-site.example"}).status_code == 422
    assert client.post("/analyze", json={"url": "https://example.com"}).status_code == 200


def test_busy_service_gives_attempt_back(client, monkeypatch):
    def busy(url, guess_scheme=False):
        raise analysis.Busy

    monkeypatch.setattr(analysis, "analyze", busy)
    for _ in range(config.USER_ANALYSES_PER_HOUR + 5):
        assert client.post("/analyze", json={"url": "https://example.com"}).json()["error"] == analysis.BUSY


def test_generate_api_limit(client, monkeypatch):
    monkeypatch.setattr(tasks, "generate", fake_generate)
    for _ in range(config.USER_GENERATIONS_PER_HOUR):
        assert client.post("/generate", json={"url": "https://example.com"}).status_code == 200
    response = client.post("/generate", json={"url": "https://example.com"})
    assert response.status_code == 429


def test_one_generation_at_a_time_per_user():
    tasks.create_task(owner="1.1.1.1")
    with pytest.raises(tasks.AlreadyRunning):
        tasks.create_task(owner="1.1.1.1")
    tasks.create_task(owner="2.2.2.2")


def test_full_disk_refuses_new_tasks(monkeypatch):
    (config.OUTPUT_DIR / "big.txt").write_bytes(b"x" * 100)
    monkeypatch.setattr(config, "MAX_OUTPUT_BYTES", 100)
    with pytest.raises(tasks.TooManyTasks):
        tasks.create_task(owner="1.1.1.1")


def test_too_large_request_is_refused(client):
    response = client.post("/analyze", json={"url": "https://example.com/" + "a" * config.MAX_REQUEST_BODY_BYTES})
    assert response.status_code == 413
    assert response.json()["status"] == "error"


def test_security_headers(client):
    response = client.get("/")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert "script-src" not in response.headers["content-security-policy"]  # всё по default-src 'self'
    assert "default-src 'self'" in response.headers["content-security-policy"]
    assert "content-security-policy" not in client.get("/docs").headers
