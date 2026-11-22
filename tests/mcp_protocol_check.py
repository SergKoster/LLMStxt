"""Проверка живого MCP-сервера (mcp.php, плагин, worker.js, mcp.mjs) по протоколу MCP: старые
клиенты (initialize) и новые (2026-07-28).

Запуск вручную, сервер должен уже работать (docs/ARCHITECTURE.md, этапы 8 и 11):
    python tests/mcp_protocol_check.py http://localhost:8081/mcp.php
    python tests/mcp_protocol_check.py http://127.0.0.1:8787/ https://сайт/ "что искать"

Печатает ответы инструментов; при ошибке протокола падает с AssertionError.
"""

import json
import sys
import urllib.error
import urllib.request

MODERN = "2026-07-28"
LEGACY = "2025-11-25"


def post(url, message, headers=None):
    data = json.dumps(message).encode()
    request = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream", **(headers or {})},
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            body = response.read()
            return response.status, json.loads(body) if body else None
    except urllib.error.HTTPError as exc:
        body = exc.read()
        return exc.code, json.loads(body) if body else None


def modern(url, method, params=None, msg_id=1, name=None, version=MODERN, header_version=None):
    params = dict(params or {})
    params["_meta"] = {
        "io.modelcontextprotocol/protocolVersion": version,
        "io.modelcontextprotocol/clientInfo": {"name": "check", "version": "1"},
        "io.modelcontextprotocol/clientCapabilities": {},
    }
    headers = {"MCP-Protocol-Version": header_version or version, "Mcp-Method": method}
    if name is not None:
        headers["Mcp-Name"] = name
    return post(url, {"jsonrpc": "2.0", "id": msg_id, "method": method, "params": params}, headers)


def legacy(url, method, params=None, msg_id=1):
    return post(url, {"jsonrpc": "2.0", "id": msg_id, "method": method, "params": params or {}}, {"MCP-Protocol-Version": LEGACY})


def call_text(result):
    assert result["result"]["isError"] is False, result
    return result["result"]["content"][0]["text"]


def check(url, calls):
    # --- Старый клиент ---
    status, body = post(url, {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {
        "protocolVersion": LEGACY, "capabilities": {}, "clientInfo": {"name": "check", "version": "1"}}})
    assert status == 200 and body["result"]["protocolVersion"] == LEGACY, body
    status, body = post(url, {"jsonrpc": "2.0", "method": "notifications/initialized"}, {"MCP-Protocol-Version": LEGACY})
    assert status == 202 and body is None, (status, body)
    status, body = legacy(url, "tools/list")
    assert status == 200 and "resultType" not in body["result"], body
    legacy_tools = [tool["name"] for tool in body["result"]["tools"]]
    status, body = legacy(url, "ping")
    assert status == 200 and body["result"] == {}, body
    status, body = legacy(url, "nope/nope")
    assert status == 200 and body["error"]["code"] == -32601, body

    # --- Новый клиент ---
    status, body = modern(url, "server/discover")
    assert status == 200 and MODERN in body["result"]["supportedVersions"] and body["result"]["resultType"] == "complete", body
    status, body = modern(url, "tools/list")
    assert status == 200 and body["result"]["cacheScope"] == "public" and body["result"]["ttlMs"] > 0, body
    tools = [tool["name"] for tool in body["result"]["tools"]]
    assert tools == legacy_tools, (tools, legacy_tools)
    assert all(tool["annotations"]["readOnlyHint"] for tool in body["result"]["tools"])
    status, body = modern(url, "tools/list", version="1900-01-01")
    assert status == 400 and body["error"]["code"] == -32022 and MODERN in body["error"]["data"]["supported"], body
    status, body = modern(url, "tools/list", header_version="2025-06-18")
    assert status == 400 and body["error"]["code"] == -32020, body
    status, body = modern(url, "tools/call", {"name": "list_pages", "arguments": {}}, name="get_page")
    assert status == 400 and body["error"]["code"] == -32020, body
    status, body = modern(url, "nope/nope")
    assert status == 404 and body["error"]["code"] == -32601, body
    status, body = modern(url, "tools/call", {"name": "delete_site", "arguments": {}}, name="delete_site")
    assert status == 200 and body["error"]["code"] == -32602, body

    # --- Ошибки запроса ---
    # Пакеты — только у клиентов 2025-03-26 (заголовка версии нет), этап 12.4
    status, body = post(url, [{"jsonrpc": "2.0", "id": 1, "method": "tools/list"}], {"MCP-Protocol-Version": LEGACY})
    assert status == 400, body
    status, body = post(url, [{"jsonrpc": "2.0", "id": 1, "method": "ping"}, {"jsonrpc": "2.0", "id": 2, "method": "ping"}])
    assert status == 200 and [item["id"] for item in body] == [1, 2], body
    # limit — строго по схеме, этап 12.5
    status, body = modern(url, "tools/call", {"name": "search_site", "arguments": {"query": "а", "limit": 21}}, name="search_site")
    assert status == 200 and body["result"]["isError"] is True, body
    status, body = post(url, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, {"Origin": "https://evil.example"})
    assert status == 403, body

    print("Инструменты:", ", ".join(tools))
    results = {}
    for name, args in calls:
        if name not in tools:  # инструмент выключен в анкете
            continue
        status, body = modern(url, "tools/call", {"name": name, "arguments": args}, name=name)
        assert status == 200, body
        results[(name, json.dumps(args, ensure_ascii=False))] = body["result"]
        text = body["result"]["content"][0]["text"]
        print(f"\n=== {name} {json.dumps(args, ensure_ascii=False)} (isError={body['result']['isError']}) ===\n{text[:1200]}")
    return tools, results


if __name__ == "__main__":
    # Второй аргумент — адрес сайта, если сервер работает не на нём (Cloudflare, Node, другой хостинг)
    target = sys.argv[1]
    site = sys.argv[2] if len(sys.argv) > 2 else target.rsplit("/", 1)[0] + "/"
    query = sys.argv[3] if len(sys.argv) > 3 else "доставка"
    check(target, [
        ("search_site", {"query": query}),
        ("list_pages", {}),
        ("get_contacts", {}),
        ("list_products", {}),
        ("list_articles", {}),
        ("get_page", {"url": site}),
        ("get_page", {"url": "https://example.org/"}),
    ])
    print("\nПротокол в порядке.")
