import io
import json
import re
import uuid
import zipfile

from app import config, tasks
from app.generator import GenerationError, Produced

LLMS_BYTES = b"# Example\n"
FULL_BYTES = b"# Example\n\nFull text.\n"
SITEMAP_BYTES = b'<?xml version="1.0" encoding="UTF-8"?>\n<urlset></urlset>\n'


def fake_generate(url, work_dir, full=False, guess_scheme=False, sitemap=False, partial=None):
    """Подмена генератора: кладёт файлы в рабочую папку, как настоящий.

    partial — сколько страниц в неполной карте сайта (как будто обход упёрся в предел).
    """
    work_dir.mkdir(parents=True)
    produced = Produced({"llms.txt": work_dir / "llms.txt"})
    produced["llms.txt"].write_bytes(LLMS_BYTES)
    if full:
        produced["llms-full.txt"] = work_dir / "llms-full.txt"
        produced["llms-full.txt"].write_bytes(FULL_BYTES)
    if sitemap:
        produced["sitemap.xml"] = work_dir / "sitemap.xml"
        produced["sitemap.xml"].write_bytes(SITEMAP_BYTES)
        produced.sitemap_partial = partial
    return produced


def start(client, files):
    response = client.post("/generate", json={"url": "https://example.com", "files": files})
    assert response.status_code == 200
    # TestClient выполняет фоновую задачу до возврата ответа, поэтому результат уже готов
    return client.get(f"/status/{response.json()['task_id']}")


def test_index_page(client):
    response = client.get("/")
    assert response.status_code == 200
    assert "Сгенерировать" in response.text


def test_static_links_carry_version_so_browser_skips_old_cache(client):
    response = client.get("/")
    assert response.headers["cache-control"] == "no-cache"
    assert re.search(r'/static/app\.js\?v=[0-9a-f]{10}"', response.text)
    assert re.search(r'/static/style\.css\?v=[0-9a-f]{10}"', response.text)
    assert client.get(re.search(r'/static/app\.js\?v=\w+', response.text).group()).status_code == 200


def test_generate_then_download(client, monkeypatch):
    monkeypatch.setattr(tasks, "generate", fake_generate)

    # без поля files — как в задании: только llms.txt
    response = client.post("/generate", json={"url": "https://example.com"})
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "processing"
    uuid.UUID(body["task_id"])

    status = client.get(f"/status/{body['task_id']}")
    assert status.status_code == 200
    assert status.content == LLMS_BYTES
    assert status.headers["content-disposition"] == 'attachment; filename="llms.txt"'
    assert not list(config.OUTPUT_DIR.glob("*.work"))  # рабочая папка убрана


def test_only_full_file_comes_without_archive(client, monkeypatch):
    monkeypatch.setattr(tasks, "generate", fake_generate)
    status = start(client, ["llms-full.txt"])
    assert status.headers["content-disposition"] == 'attachment; filename="llms-full.txt"'
    assert status.content == FULL_BYTES


def test_two_files_come_as_archive(client, monkeypatch):
    monkeypatch.setattr(tasks, "generate", fake_generate)
    status = start(client, ["llms-full.txt", "llms.txt"])
    assert status.headers["content-disposition"] == 'attachment; filename="llms.zip"'
    assert status.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(status.content)) as archive:
        assert archive.namelist() == ["llms.txt", "llms-full.txt", config.INSTRUCTION_NAME]
        assert archive.read("llms.txt") == LLMS_BYTES
        assert archive.read("llms-full.txt") == FULL_BYTES
        instruction = archive.read(config.INSTRUCTION_NAME).decode("utf-8")
        for name in ("llms.txt", "llms-full.txt"):
            assert config.FILE_ABOUT[name] in instruction


def test_only_sitemap_comes_as_xml_without_llms_txt(client, monkeypatch):
    monkeypatch.setattr(tasks, "generate", fake_generate)
    status = start(client, ["sitemap.xml"])
    assert status.headers["content-disposition"] == 'attachment; filename="sitemap.xml"'
    assert status.headers["content-type"].startswith("application/xml")
    assert status.content == SITEMAP_BYTES
    assert "x-sitemap-partial" not in status.headers  # карта полная — пометки нет


def test_partial_sitemap_is_marked_on_page_and_in_instruction(client, monkeypatch):
    monkeypatch.setattr(tasks, "generate", lambda *args, **kwargs: fake_generate(*args, **kwargs, partial=50))
    status = start(client, ["sitemap.xml", "llms.txt"])
    assert status.headers["x-sitemap-partial"] == "50"
    with zipfile.ZipFile(io.BytesIO(status.content)) as archive:
        assert archive.namelist() == ["llms.txt", "sitemap.xml", config.INSTRUCTION_NAME]
        instruction = archive.read(config.INSTRUCTION_NAME).decode("utf-8")
        assert config.SITEMAP_PARTIAL_NOTE.format(pages=50) in instruction


def test_partial_note_only_when_sitemap_chosen(client, monkeypatch):
    monkeypatch.setattr(tasks, "generate", lambda *args, **kwargs: fake_generate(*args, **kwargs, partial=50))
    assert "x-sitemap-partial" not in start(client, ["llms.txt"]).headers


def test_nothing_or_unknown_file_selected(client):
    for files in ([], ["robots.txt"], ["llms.txt", "../etc/passwd"]):
        response = client.post("/generate", json={"url": "https://example.com", "files": files})
        assert response.status_code == 422
        assert response.json()["status"] == "error"


def test_status_processing(client):
    task_id = tasks.create_task()
    assert client.get(f"/status/{task_id}").json() == {"status": "processing"}


def test_status_error_has_text(client, monkeypatch):
    def failing(url, work_dir, full=False, guess_scheme=False, sitemap=False):
        raise GenerationError("Сайт не отвечает.")

    monkeypatch.setattr(tasks, "generate", failing)
    task_id = client.post("/generate", json={"url": "https://example.com"}).json()["task_id"]
    response = client.get(f"/status/{task_id}")
    assert response.status_code == 200
    assert response.json() == {"status": "error", "error": "Сайт не отвечает."}


def test_unexpected_crash_becomes_error_not_500(client, monkeypatch):
    def crashing(url, work_dir, full=False, guess_scheme=False, sitemap=False):
        raise RuntimeError("boom")

    monkeypatch.setattr(tasks, "generate", crashing)
    task_id = client.post("/generate", json={"url": "https://example.com"}).json()["task_id"]
    body = client.get(f"/status/{task_id}").json()
    assert body["status"] == "error"
    assert "boom" not in body["error"]


def test_nonexistent_site_is_clear_error(client):
    response = client.post("/generate", json={"url": "https://no-such-site.example"})
    assert response.status_code == 422
    assert response.json()["status"] == "error"
    assert "Сайт не найден" in response.json()["error"]


def test_url_without_scheme_is_accepted_and_guessed(client, monkeypatch):
    calls = []

    def generate(url, work_dir, full=False, guess_scheme=False, sitemap=False):
        calls.append((url, guess_scheme))
        return fake_generate(url, work_dir, full)

    monkeypatch.setattr(tasks, "generate", generate)
    assert client.post("/generate", json={"url": "example.com"}).status_code == 200
    assert client.post("/generate", json={"url": "http://example.com"}).status_code == 200
    assert calls == [("https://example.com", True), ("http://example.com", False)]


def test_unknown_task(client):
    assert client.get(f"/status/{uuid.uuid4()}").status_code == 404
    assert client.get("/status/not-a-uuid").status_code == 404
    assert client.get("/status/..%2F..%2Fetc%2Fpasswd").status_code == 404


def test_too_many_tasks(client, monkeypatch):
    monkeypatch.setattr(config, "MAX_ACTIVE_TASKS", 1)
    tasks.create_task()
    response = client.post("/generate", json={"url": "https://example.com"})
    assert response.status_code == 429


# --- отчёт.txt и список до анализа (этап 13) ---

REPORT_RESULT = {
    "url": "https://example.com/",
    "advice": [
        {"title": "Сайт закрыт от поисковиков", "details": ["Файл robots.txt запрещает обход.", "Уберите строку."],
         "code": "", "group": "important"},
        {"title": "Нет описания", "details": ["Добавьте описание."], "code": '<meta name="description">\n<meta name="x">',
         "group": "possible"},
    ],
    "passed": ["Сайт открывается по https"],
    "skipped": ["Срок сертификата не проверили: нет ответа"],
}


def test_report_text_has_every_check():
    from datetime import date

    from app import analysis

    text = analysis.report_text(REPORT_RESULT, date(2026, 11, 22))
    assert text.startswith("Отчёт о проверке сайта https://example.com/\r\nДата проверки: 22.11.2026\r\n")
    for part in ("=== Важно исправить (1) ===", "1. Сайт закрыт от поисковиков", "Уберите строку.",
                 "=== Возможно, стоит поправить (1) ===", "Код:\r\n<meta name=\"description\">\r\n<meta name=\"x\">",
                 "=== Что в порядке (1) ===", "- Сайт открывается по https",
                 "=== Не проверили (1) ===", "- Срок сертификата не проверили: нет ответа"):
        assert part in text
    empty = analysis.report_text({**REPORT_RESULT, "advice": []}, date(2026, 11, 22))
    assert "Проблем не нашли." in empty and "Важно исправить" not in empty


def test_only_report_needs_no_crawl(client, monkeypatch):
    from app import analysis

    def no_crawl(*args, **kwargs):
        raise AssertionError("обход сайта для отчёта не нужен")

    monkeypatch.setattr(tasks, "generate", no_crawl)
    monkeypatch.setattr(analysis, "analyze", lambda url, guess_scheme=False: REPORT_RESULT)
    status = start(client, [config.REPORT_FILE])
    assert "filename*=utf-8''%D0%BE%D1%82%D1%87%D1%91%D1%82.txt" in status.headers["content-disposition"]
    assert status.content.decode("utf-8").startswith("Отчёт о проверке сайта https://example.com/")


def test_report_goes_into_archive_with_instruction(client, monkeypatch):
    from app import analysis

    monkeypatch.setattr(tasks, "generate", fake_generate)
    monkeypatch.setattr(analysis, "analyze", lambda url, guess_scheme=False: REPORT_RESULT)
    status = start(client, [config.REPORT_FILE, "llms.txt"])
    with zipfile.ZipFile(io.BytesIO(status.content)) as archive:
        assert archive.namelist() == ["llms.txt", config.REPORT_FILE, config.INSTRUCTION_NAME]
        assert "Сайт закрыт от поисковиков" in archive.read(config.REPORT_FILE).decode("utf-8")
        assert config.FILE_ABOUT[config.REPORT_FILE] in archive.read(config.INSTRUCTION_NAME).decode("utf-8")


def test_report_fails_with_analysis_error_text(client, monkeypatch):
    from app import analysis

    def blocked(url, guess_scheme=False):
        raise analysis.AnalysisError("Сайт защищён.")

    monkeypatch.setattr(analysis, "analyze", blocked)
    status = start(client, [config.REPORT_FILE])
    assert status.json() == {"status": "error", "error": "Сайт защищён."}


def test_mcp_check_uses_metadata_requests_and_packs_the_saved_result(client, monkeypatch):
    from app import analysis, mcp_check, probe

    methods = []

    def fetch(url, **options):
        assert url == "https://example.com/mcp?tenant=private"
        assert options["follow_redirects"] is False
        message = json.loads(options["json_body"])
        method = message["method"]
        methods.append(method)
        if method == "server/discover":
            assert options["request_headers"]["Mcp-Method"] == method
            result = {"supportedVersions": [mcp_check.MODERN], "capabilities": {"tools": {}}}
        else:
            assert method == "tools/list"
            result = {"tools": [{"name": "example", "inputSchema": {"type": "object"}}], "nextCursor": "page-2"}
        result["resultType"] = "complete"
        body = json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}).encode()
        return probe.Response(200, "application/json", body)

    monkeypatch.setattr(probe, "fetch", fetch)
    monkeypatch.setattr(analysis, "analyze", lambda url, guess_scheme=False: REPORT_RESULT)
    checked = client.post("/check-mcp", json={"url": "example.com/mcp?tenant=private"})
    assert checked.status_code == 200
    result = checked.json()
    assert [row["state"] for row in result["rows"]] == ["passed", "passed", "passed", "passed", "skipped"]
    assert result["address"] == "https://example.com/mcp"

    monkeypatch.setattr(tasks, "generate", fake_generate)
    for files in ([config.REPORT_FILE], [config.REPORT_FILE, config.LLMS_FILE]):
        started = client.post("/generate", json={"url": "example.com", "files": files, "mcp_check_id": result["id"]})
        download = client.get("/status/" + started.json()["task_id"])
        content = download.content
        if len(files) > 1:
            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                content = archive.read(config.REPORT_FILE)
        report = content.decode("utf-8")
        assert "Проверка MCP-сервера\r\nhttps://example.com/mcp" in report
        assert "tenant=private" not in report
    assert methods == ["server/discover", "tools/list"]


def test_mcp_check_uses_legacy_session_and_reads_matching_sse_event(client, monkeypatch):
    from app import mcp_check, probe

    methods = []

    def fetch(url, **options):
        message = json.loads(options["json_body"])
        method = message["method"]
        methods.append(method)
        headers = options["request_headers"]
        if method == "server/discover":
            return probe.Response(404, "", b"")
        if method == "notifications/initialized":
            assert "id" not in message
            assert headers["Mcp-Session-Id"] == "test-session"
            return probe.Response(202, "", b"")
        if method == "initialize":
            response_headers = {"mcp-session-id": "test-session"}
            result = {"protocolVersion": mcp_check.LEGACY[1], "capabilities": {"tools": {}}}
        else:
            assert method == "tools/list"
            assert headers["Mcp-Session-Id"] == "test-session"
            assert headers["MCP-Protocol-Version"] == mcp_check.LEGACY[1]
            response_headers, result = {}, {"tools": [{"name": "broken"}]}
        body = json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}).encode()
        match = options["stream_match"]
        assert not match(b": keepalive\r\n\r\ndata: " + body[:20])
        assert match(body[20:] + b"\r\n\r\n")
        return probe.Response(200, "text/event-stream", b"", response_headers)

    monkeypatch.setattr(probe, "fetch", fetch)
    result = client.post("/check-mcp", json={"url": "https://example.com/mcp"}).json()
    assert [row["state"] for row in result["rows"]] == ["passed", "passed", "passed", "issue"]
    assert methods == ["server/discover", "initialize", "notifications/initialized", "tools/list"]


def test_mcp_check_rejects_private_addresses_and_reports_authentication(client, monkeypatch):
    from app import probe

    requests = []

    def fetch(url, **options):
        requests.append(url)
        return probe.Response(401, "", b"")

    monkeypatch.setattr(probe, "fetch", fetch)
    assert client.post("/check-mcp", json={"url": "https://intranet.test/mcp"}).status_code == 422
    assert client.post("/check-mcp", json={"url": "https://user:pass@example.com/mcp"}).status_code == 422
    plain = client.post("/check-mcp", json={"url": "http://example.com/mcp"}).json()
    assert plain["rows"][0]["state"] == "issue"
    protected = client.post("/check-mcp", json={"url": "https://example.com/mcp"}).json()
    assert protected["rows"][1]["state"] == "skipped"
    assert "авторизац" in protected["rows"][1]["detail"]
    assert requests == ["https://example.com/mcp"]


def test_base_form_lists_files_without_marks(client):
    data = client.get("/form").json()
    assert [item["name"] for item in data["files"]] == list(config.AVAILABLE_FILES)
    assert not any(item["recommended"] or item["reason"] for item in data["files"])
    report = data["files"][-1]
    assert report["name"] == config.REPORT_FILE and "нейросет" in report["howto"]
    assert data["mcp"]["questions"] and data["instruction"] == config.INSTRUCTION_NAME
