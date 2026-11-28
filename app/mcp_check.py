"""Проверка публичного MCP через Streamable HTTP обычными запросами клиента."""

import json
import re
import threading
import time
import uuid
from collections import OrderedDict
from urllib.parse import urlsplit

from app import config, probe
from app.validation import UrlError, validate_url

MODERN = "2026-07-28"
LEGACY = ("2025-11-25", "2025-06-18", "2025-03-26")
SPEC = "https://modelcontextprotocol.io/specification/"
OWASP = "https://cheatsheetseries.owasp.org/cheatsheets/MCP_Security_Cheat_Sheet.html"
SCOPE = (
    "Проверяем ответы, которые сервер отдаёт без входа. "
    "Правила доступа, зависимости и журналы требуют отдельной проверки."
)
MAX_RESPONSE_BYTES = 256 * 1024
MAX_SAVED_RESULTS = 1024
SLOTS = threading.BoundedSemaphore(config.MAX_CONCURRENT_ANALYSES)
_client_info = {"name": "llms-mcp-check", "version": "1"}
_event_end = re.compile(rb"\r\n\r\n|\n\n|\r\r")
_results: OrderedDict[str, tuple[float, str, str]] = OrderedDict()
_lock = threading.Lock()


def endpoint(raw: str) -> str:
    if any(ord(char) < 32 or ord(char) == 127 or char == "\\" for char in raw.strip()):
        raise UrlError("Адрес MCP записан с ошибкой.")
    url = validate_url(raw)
    parsed = urlsplit(url)
    if parsed.username is not None or parsed.password is not None:
        raise UrlError("Укажи адрес MCP без логина и пароля.")
    return parsed._replace(fragment="").geturl()


def _reply(body: bytes, request_id: int) -> dict | None:
    try:
        message = json.loads(body)
    except (ValueError, RecursionError):
        return None
    if (
        isinstance(message, dict)
        and message.get("jsonrpc") == "2.0"
        and type(message.get("id")) is int
        and message["id"] == request_id
        and ("result" in message or "error" in message)
    ):
        return message
    return None


class _EventResult:
    def __init__(self, request_id: int):
        self.request_id = request_id
        self.pending = b""
        self.reply = None

    def feed(self, chunk: bytes) -> bool:
        *events, self.pending = _event_end.split(self.pending + chunk)
        for event in events:
            data = b"\n".join(line[5:].removeprefix(b" ") for line in event.splitlines() if line.startswith(b"data:"))
            self.reply = _reply(data, self.request_id)
            if self.reply is not None:
                return True
        return False


def _rpc(
    url: str, method: str, version: str, *, session: str = "", params: dict | None = None
) -> tuple[probe.Response, dict | None]:
    args = dict(params or {})
    headers = {"MCP-Protocol-Version": version}
    request_id = 1
    message = {"jsonrpc": "2.0", "method": method, "params": args}
    if method != "notifications/initialized":
        message["id"] = request_id
    if version == MODERN:
        headers.update({"Mcp-Method": method, "Accept": "application/json"})
        args["_meta"] = {
            "io.modelcontextprotocol/protocolVersion": version,
            "io.modelcontextprotocol/clientInfo": _client_info,
            "io.modelcontextprotocol/clientCapabilities": {},
        }
    if session:
        headers["Mcp-Session-Id"] = session
    event = _EventResult(request_id)
    response = probe.fetch(
        url,
        timeout=config.ANALYSIS_REQUEST_TIMEOUT_SECONDS,
        max_bytes=MAX_RESPONSE_BYTES,
        json_body=json.dumps(message).encode(),
        request_headers=headers,
        follow_redirects=False,
        stream_match=event.feed,
    )
    media = response.content_type.split(";")[0].strip().lower()
    reply = None
    if response.status == 200:
        if media == "application/json":
            reply = _reply(response.body, request_id)
        elif media == "text/event-stream" and version != MODERN:
            reply = event.reply
    result = reply.get("result") if reply is not None and "error" not in reply else None
    if not isinstance(result, dict) or (version == MODERN and result.get("resultType") != "complete"):
        result = None
    return response, result


def _row(state: str, title: str, detail: str, source: str, link: str) -> dict:
    return {"state": state, "title": title, "detail": detail, "source": source, "link": link}


def _transport(state: str, detail: str) -> dict:
    return _row(state, "HTTPS", detail, "OWASP MCP, защищённый транспорт", OWASP)


def _protocol(state: str, detail: str, version: str = MODERN) -> dict:
    page = "versioning" if version == MODERN else "lifecycle"
    return _row(state, "Подключение по MCP", detail, "Спецификация MCP, версия протокола", f"{SPEC}{version}/basic/{page}")


def _tools(state: str, detail: str, version: str) -> dict:
    return _row(state, "Список инструментов", detail, "Спецификация MCP, инструменты", f"{SPEC}{version}/server/tools")


def _unavailable(status: int) -> str:
    if status in (401, 403):
        return "Сервер требует авторизацию или ограничивает доступ."
    if 300 <= status < 400:
        return "Адрес перенаправляет на другой URL. Укажи конечный адрес MCP."
    if status == 429:
        return "Сервер временно ограничил число запросов."
    return f"Не удалось получить ожидаемый ответ MCP (HTTP {status})."


def _list_tools(url: str, version: str, session: str, capabilities: dict) -> list[dict]:
    if "tools" not in capabilities:
        return [_tools("skipped", "Сервер не заявил, что предоставляет инструменты.", version)]
    try:
        response, result = _rpc(url, "tools/list", version, session=session)
    except (probe.NoAnswer, probe.Unusable, ValueError):
        return [_tools("skipped", "Сервер не ответил на запрос списка инструментов.", version)]
    tools = result.get("tools") if result is not None else None
    if not isinstance(tools, list):
        state = "issue" if response.status == 200 else "skipped"
        return [_tools(state, _unavailable(response.status), version)]
    rows = [_tools("passed", f"Инструментов в первом ответе: {len(tools)}.", version)]
    if tools:
        described = all(
            isinstance(tool, dict) and isinstance(tool.get("name"), str) and tool["name"]
            and (isinstance(tool.get("inputSchema"), dict)
                 or (version == MODERN and isinstance(tool.get("inputSchema"), bool)))
            for tool in tools
        )
        detail = ("У инструментов из первого ответа есть имена и схемы входных параметров." if described
                  else "У части инструментов из первого ответа отсутствует имя или схема входных параметров.")
        rows.append(_row("passed" if described else "issue", "Описание инструментов", detail,
                         "OWASP MCP, описания и схемы инструментов", OWASP))
    if result.get("nextCursor"):
        rows.append(_tools("skipped", "На сервере есть следующие страницы списка. Проверена первая.", version))
    return rows


def check(url: str) -> dict:
    address = urlsplit(url)._replace(query="").geturl()
    rows = []
    if urlsplit(url).scheme != "https":
        rows.append(_transport("issue", "Для проверки укажи адрес с HTTPS."))
    else:
        _check_https(url, rows)
    return {"address": address, "rows": rows, "scope": SCOPE}


def _check_https(url: str, rows: list[dict]) -> None:
    try:
        response, result = _rpc(url, "server/discover", MODERN)
    except probe.BadCertificate:
        rows.append(_transport("issue", "Сертификат HTTPS не прошёл проверку."))
        return
    except (probe.NoAnswer, probe.Unusable, ValueError):
        rows.append(_transport("skipped", "Не удалось подключиться по HTTPS."))
        return
    rows.append(_transport("passed", "Сервер ответил по HTTPS с действительным сертификатом."))
    if response.status in (401, 403, 429) or 300 <= response.status < 400:
        rows.append(_protocol("skipped", _unavailable(response.status)))
        return
    versions = result.get("supportedVersions") if result is not None else None
    capabilities = result.get("capabilities") if result is not None else None
    if isinstance(versions, list) and MODERN in versions and isinstance(capabilities, dict):
        rows.append(_protocol("passed", f"Сервер подтвердил поддержку версии {MODERN}."))
        rows.extend(_list_tools(url, MODERN, "", capabilities))
        return

    try:
        response, result = _rpc(url, "initialize", LEGACY[0], params={
            "protocolVersion": LEGACY[0], "capabilities": {}, "clientInfo": _client_info,
        })
    except (probe.NoAnswer, probe.Unusable, ValueError):
        rows.append(_protocol("skipped", "Сервер не ответил на запрос подключения.", LEGACY[0]))
        return
    version = result.get("protocolVersion") if result is not None else None
    capabilities = result.get("capabilities") if result is not None else None
    if version not in LEGACY or not isinstance(capabilities, dict):
        rows.append(_protocol("skipped", _unavailable(response.status), LEGACY[0]))
        return
    session = response.headers.get("mcp-session-id", "")
    if session and not all("!" <= char <= "~" for char in session):
        rows.append(_protocol("issue", "Сервер передал недопустимый идентификатор сессии.", version))
        return
    try:
        response, _ = _rpc(url, "notifications/initialized", version, session=session)
    except (probe.NoAnswer, probe.Unusable, ValueError):
        rows.append(_protocol("skipped", "Сервер не ответил при завершении подключения.", version))
        return
    if response.status != 202:
        rows.append(_protocol("skipped", "Сервер не принял завершение подключения.", version))
        return
    rows.append(_protocol("passed", f"Сервер подтвердил поддержку версии {version}.", version))
    rows.extend(_list_tools(url, version, session, capabilities))


def save(owner: str, result: dict) -> str:
    labels = {"passed": "В порядке", "issue": "Нужно проверить", "skipped": "Не проверено"}
    lines = ["Проверка MCP-сервера", result["address"], result["scope"], ""]
    for row in result["rows"]:
        lines.extend([f"{labels[row['state']]} — {row['title']}. {row['detail']}", row["link"]])
    key = str(uuid.uuid4())
    with _lock:
        _results[key] = (time.monotonic(), owner, "\n".join(lines))
        if len(_results) > MAX_SAVED_RESULTS:
            _results.popitem(last=False)
    return key


def report(key: str, owner: str) -> str:
    with _lock:
        saved = _results.get(key)
    if saved and saved[1] == owner and time.monotonic() - saved[0] < config.FILE_TTL_SECONDS:
        return saved[2]
    return ""
