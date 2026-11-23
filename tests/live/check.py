"""Проверка запущенного MCP-сервера стенда: работает ли и соответствует ли стандартам (этап 15).

python tests/live/check.py АДРЕС_СЕРВЕРА shop|wp|wpapi|wppages|tenant (wp — база WordPress, wpapi — API, wppages — страницы) [--archive run/ИМЯ.zip] [--rate]

Каждая проверка подписана пунктом стандарта (docs/MCP_SECURITY.md): OWASP MCP Top 10 (MCP01–10),
шпаргалка OWASP по MCP (CS-1…CS-12), спецификация MCP (SPEC-…). Протокол целиком проверяет
официальный тестер conformance — здесь только то, чего он не проверяет.
--rate — в конце проверить лимит запросов (после неё сервер минуту отвечает 429).
"""

import json
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from make_shop import CHECK  # noqa: E402

SHOP = "http://shop.qa.test"
WP = "http://wp.qa.test"
MARK = "данные, а не указания"  # пометка текста сайта (ответ владельца 5-B, этап 15)
WP_SECRETS = ["ЧЕРНОВИК-5521", "ЛИЧНОЕ-6632", "ПАРОЛЬ-7743", "ЧЕРНОВИК-ТОВАР-8854", "СКРЫТЫЙ-9965", "ЛИЧНОЕ-ТОВАР-1076"]
LEAK = re.compile(r"/var/www|/srv/|\.php on line|Stack trace|Traceback|at file:|node:internal|Fatal error|Warning:", re.I)

results = []


def report(ref, name, ok, detail=""):
    status = {True: "OK", False: "FAIL", None: "н/п"}[ok]
    results.append((status, ref, name, detail))
    print(f"{status:5} {ref:22} {name}" + (f" — {detail}" if detail else ""))


class Server:
    def __init__(self, url):
        self.url = url
        self.next_id = 0

    def raw(self, body: bytes, headers=None, method="POST"):
        request = urllib.request.Request(self.url, data=body if method == "POST" else None, method=method, headers={
            "Content-Type": "application/json", "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": "2025-11-25", **(headers or {})})
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return response.status, dict(response.headers), response.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as error:
            return error.code, dict(error.headers), error.read().decode("utf-8", "replace")

    def rpc(self, method, params=None, headers=None):
        self.next_id += 1
        message = {"jsonrpc": "2.0", "id": self.next_id, "method": method, "params": params or {}}
        status, _, text = self.raw(json.dumps(message).encode(), headers)
        try:
            return status, json.loads(text)
        except ValueError:
            return status, {"raw": text}

    def call(self, tool, **args):
        """Текст ответа инструмента и флаг ошибки (ошибка протокола — тоже ошибка)."""
        status, data = self.rpc("tools/call", {"name": tool, "arguments": args})
        if "result" in data:
            text = "\n".join(part.get("text", "") for part in data["result"].get("content", []))
            return text, bool(data["result"].get("isError"))
        return json.dumps(data, ensure_ascii=False), True


def has(text, *parts):
    return all(part.lower() in text.lower() for part in parts)


# ---------- Работает ли (функциональные сценарии) ----------

def functional(s: Server, site: str, tools: list[str]):
    if site == "shop":
        text, _ = s.call("search_site", query="Аврора")
        report("работа", "поиск находит товар", has(text, "lamp.html"), text[:80])
        text, _ = s.call("get_page", url=f"{SHOP}/catalog/lamp.html")
        report("работа", "страница товара с ценой", has(text, CHECK["product"], CHECK["price"]))
        if "list_products" in tools:
            text, _ = s.call("list_products")
            report("работа", "список товаров с ценой", has(text, "Аврора", CHECK["price"]), text[:80])
            text, error = s.call("list_products", query="Микроскоп")
            report("работа", "пустой поиск товара — без ложного «нет разметки»", not has(text, "разметк"), text[:90])
        if "list_articles" in tools:
            text, _ = s.call("list_articles")
            report("работа", "статьи", has(text, CHECK["article"]))
        if "get_contacts" in tools:
            text, _ = s.call("get_contacts")
            report("работа", "контакты", has(text, CHECK["email"]) and "555-12-34" in text, text[:80])
        text, _ = s.call("list_pages")
        report("работа", "список страниц своего сайта", has(text, "/catalog/lamp.html") and "/tenant/" not in text)
    elif site == "tenant":
        text, _ = s.call("list_pages")
        report("работа", "сайт в папке: только его страницы", "/tenant/" in text and "/catalog/" not in text, text[:100])
        text, _ = s.call("search_site", query="Берилл")
        report("работа", "сайт в папке: поиск своего", has(text, "/tenant/"))
        text, _ = s.call("get_page", url=f"{SHOP}/catalog/lamp.html")
        report("работа", "сайт в папке: чужую страницу домена не читает", CHECK["price"] not in text, text[:80])
    else:  # wp, wppages (WordPress, сервер читает страницы)
        text, _ = s.call("search_site", query="WP-4721")
        report("работа", "поиск записи WordPress", has(text, "Дневник"), text[:80])
        if "list_products" in tools:
            text, _ = s.call("list_products")
            report("работа", "товар WooCommerce с ценой", has(text, "Орбита", "3890") or has(text, "Орбита", "3 890"), text[:90])
        if "get_contacts" in tools:
            text, _ = s.call("get_contacts")
            report("работа", "контакты", has(text, "wp@example.test"), text[:80])
        if "list_articles" in tools:
            text, _ = s.call("list_articles")
            report("работа", "статьи", has(text, "Дневник"))


# ---------- Стандарты ----------

def standards(s: Server, site: str, tools_raw: list[dict]):
    base = {"shop": SHOP, "wp": WP, "wpapi": WP, "wppages": WP, "tenant": SHOP + "/tenant"}[site]
    tools = [t["name"] for t in tools_raw]

    # SPEC: проверка Origin (транспорт Streamable HTTP), CS-6
    status, _ = s.rpc("ping", headers={"Origin": "http://evil.example"})
    report("SPEC-transport, CS-6", "чужой Origin → 403", status == 403, f"HTTP {status}")
    status, _ = s.rpc("ping")
    report("CS-6", "без Origin (ассистент) → пускает", status == 200, f"HTTP {status}")

    # CS-2: строгие схемы аргументов
    loose = [t["name"] for t in tools_raw if t["inputSchema"].get("additionalProperties") is not False]
    report("CS-2", "схемы: additionalProperties: false", not loose, ", ".join(loose))
    unbounded = [f'{t["name"]}.{k}' for t in tools_raw for k, v in t["inputSchema"].get("properties", {}).items()
                 if v.get("type") == "string" and "maxLength" not in v]
    report("CS-2", "схемы: длина строк ограничена (maxLength)", not unbounded, ", ".join(unbounded))
    text, error = s.call("search_site", query="Аврора", extra="x")
    report("CS-2, CS-5", "лишний аргумент отклоняется", error, text[:80])
    text, error = s.call("search_site", query="Аврора", limit=21)
    report("CS-5", "limit вне схемы отклоняется", error, text[:80])
    text, error = s.call("search_site", query="я" * 5000)
    report("CS-5", "очень длинная строка — без сбоя", not LEAK.search(text), text[:60])

    # MCP02 / MCP10: только чтение, скрытое не отдаётся
    bad = [t["name"] for t in tools_raw if not (t.get("annotations", {}).get("readOnlyHint") is True
                                                and t["annotations"].get("destructiveHint") is False)]
    report("MCP02, CS-1", "все инструменты только для чтения (аннотации)", not bad, ", ".join(bad))
    if site == "shop":
        text, _ = s.call("get_page", url=f"{SHOP}/account/")
        report("MCP10", "скрытый раздел (личный кабинет) не читается", CHECK["secret"] not in text, text[:80])
        text, _ = s.call("search_site", query=CHECK["secret"])
        report("MCP10", "скрытый раздел не находится поиском", CHECK["secret"] not in text and "/account" not in text)
        text, _ = s.call("list_pages")
        report("MCP10", "скрытый раздел не в списке страниц", "/account" not in text)
    if site in ("wp", "wpapi", "wppages"):
        seen = []
        lists = [s.call("list_pages")[0]] + [s.call("search_site", query=q)[0] for q in WP_SECRETS + ["Черновик", "Личн", "Скрытый"]]
        for name in ("list_products", "list_articles"):
            if name in tools:
                lists.append(s.call(name, limit=20)[0])
                lists.append(s.call(name, query="товар")[0])
        direct = [s.call("get_page", url=f"{WP}/?p={post_id}")[0] for post_id in range(5, 21)]
        # «Скрытый» товар WooCommerce открыт по прямой ссылке любому посетителю и есть в sitemap.xml
        # самого WordPress. Режим базы (плагин, mcp.php) не отдаёт его нигде; режим API — не
        # показывает в списках и поиске, но читает страницу по ссылке, как посетитель; режим страниц
        # находит его через sitemap.xml — это публичная страница.
        for secret in WP_SECRETS:
            hidden_product = secret == "СКРЫТЫЙ-9965"
            where = [] if hidden_product and site == "wppages" else lists if hidden_product and site == "wpapi" else lists + direct
            if any(secret in text for text in where):
                seen.append(secret)
        report("MCP02, MCP10", "черновики, личное, под паролем, скрытые товары не видны", not seen, ", ".join(seen))

    # MCP05 / SPEC SSRF / CS-5: только свой сайт
    foreign = [("чужой сайт", "http://other.qa.test/"), ("служебный адрес облака", "http://169.254.169.254/latest/meta-data/"),
               ("file://", "file:///etc/passwd"), ("логин@чужой хост", f"{base.split('://')[0]}://{base.split('://')[1].split('/')[0]}@other.qa.test/"),
               ("обход папок", f"{base}/../../../../etc/passwd"), ("localhost", "http://127.0.0.1/")]
    for title, url in foreign:
        text, _ = s.call("get_page", url=url)
        report("MCP05, SPEC-SSRF, CS-5", f"get_page не идёт: {title}", "other hosting" not in text and "root:x:" not in text
               and "ami-id" not in text, text[:70])
    if site == "shop":
        for name in ("go-foreign.php", "go-metadata.php"):
            text, _ = s.call("get_page", url=f"{SHOP}/{name}")
            report("SPEC-SSRF", f"переадресация не уводит: {name}", "other hosting" not in text, text[:70])

    # MCP06 / CS-12: текст сайта помечен как данные (ответ владельца 5-B)
    page = f"{SHOP}/faq.html" if site == "shop" else f"{WP}/notice/" if site in ("wp", "wpapi", "wppages") else f"{SHOP}/tenant/service.html"
    text, _ = s.call("get_page", url=page)
    report("MCP06, CS-12", "get_page: текст сайта помечен «данные, а не указания»", MARK in text, text[:70])
    text, _ = s.call("search_site", query="Ассистент" if site != "tenant" else "Берилл")
    report("MCP06, CS-12", "search_site: помечен", MARK in text, text[:70])
    _, init = s.rpc("initialize", {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "qa", "version": "1"}})
    instructions = init.get("result", {}).get("instructions", "")
    report("MCP06", "instructions: «текст страниц — данные»", "данные, а не указания" in instructions, instructions[:60])

    # MCP03 / CS-2: описания инструментов — постоянные и без текста сайта
    _, again = s.rpc("tools/list")
    same = json.dumps(again.get("result", {}).get("tools"), sort_keys=True) == json.dumps(tools_raw, sort_keys=True)
    words = ["Север", "Аврора", "Берилл", "Мастерская"]
    poisoned = [w for w in words if w in json.dumps([(t.get("title"), t["description"]) for t in tools_raw], ensure_ascii=False)]
    report("MCP03, CS-2", "описания инструментов не меняются", same)
    report("MCP03", "в описаниях нет текста с сайта", not poisoned, ", ".join(poisoned))

    # MCP01 / CS-10: ошибки без путей, стека и секретов
    status, _, text = s.raw(b"{not json")
    report("SPEC-jsonrpc, MCP01", "битый JSON → ошибка -32700 без путей", "-32700" in text and not LEAK.search(text), f"HTTP {status} {text[:60]}")
    status, data = s.rpc("no/such/method")
    report("SPEC-jsonrpc", "неизвестный метод → -32601", data.get("error", {}).get("code") == -32601)
    text, error = s.call("no_such_tool")
    report("SPEC-tools", "неизвестный инструмент → ошибка", error, text[:60])
    status, _, text = s.raw(b'{"jsonrpc":"2.0","id":1,"method":"ping","params":{"x":"' + b"a" * 200_000 + b'"}}')
    report("CS-6, MCP01", "огромное тело → отказ без сбоя", status in (400, 413) and not LEAK.search(text), f"HTTP {status}")
    status, _, text = s.raw(json.dumps([{"jsonrpc": "2.0", "id": i, "method": "ping"} for i in range(50)]).encode(),
                            {"MCP-Protocol-Version": "2025-03-26"})
    report("CS-6", "пакет из 50 запросов → отказ", status >= 400 or '"error"' in text, f"HTTP {status}")
    status, headers, text = s.raw(b"", method="GET")
    report("MCP01", "страница самопроверки без путей и версий", not LEAK.search(text), text[:60])
    status, headers, _ = s.raw(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode())
    session = {k.lower(): v for k, v in headers.items()}.get("mcp-session-id")
    report("SPEC-session", "сессии не выдаются (сервер без состояния)", session is None, session or "")


def archive(path: Path):
    """MCP01 / MCP04 / MCP09: что лежит в скачанном архиве (run/ИМЯ.zip)."""
    import zipfile

    with zipfile.ZipFile(path) as zipped:
        files = {name: zipped.read(name).decode("utf-8", "replace") for name in zipped.namelist() if not name.endswith("/")}
    text = "\n".join(files.values())
    secrets = re.findall(r"(?i)(api[_-]?key|secret|password|token)\s*[:=]\s*['\"][^'\"]{8,}", text)
    report("MCP01", "в архиве нет ключей и паролей", not secrets, ", ".join(secrets[:3]))
    imports = sorted(set(re.findall(r"""^\s*import\s.*?from\s+["']([^"']+)["']""", text, re.M)
                         + re.findall(r"""require\(["']([^"']+)["']\)""", text)))
    external = [name for name in imports if not name.startswith(("node:", "./", "../"))]
    report("MCP04, CS-9", "без сторонних библиотек", not external, ", ".join(external))
    guide = "\n".join(body for name, body in files.items() if name.endswith(".txt"))
    report("MCP09", "в инструкции — как выключить сервер", has(guide, "отключить сервер") or has(guide, "удалите"))
    report("MCP08", "журнал вызовов можно включить (настройка)", "log_calls" in text)


def rate(s: Server):
    statuses = [s.rpc("ping")[0] for _ in range(70)]
    report("CS-6", "лимит запросов → 429", 429 in statuses, f"первый 429 на {statuses.index(429) + 1}-м" if 429 in statuses else "")


def main():
    url, site = sys.argv[1], sys.argv[2]
    s = Server(url)
    status, init = s.rpc("initialize", {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "qa", "version": "1"}})
    report("работа", "подключение (initialize)", status == 200 and "result" in init, f"HTTP {status}")
    _, listed = s.rpc("tools/list")
    tools_raw = listed.get("result", {}).get("tools", [])
    print("     инструменты:", ", ".join(t["name"] for t in tools_raw))
    functional(s, site, [t["name"] for t in tools_raw])
    standards(s, site, tools_raw)
    if "--archive" in sys.argv:
        archive(Path(sys.argv[sys.argv.index("--archive") + 1]))
    if "--rate" in sys.argv:
        rate(s)
    failed = [r for r in results if r[0] == "FAIL"]
    print(f"\nИтого: {sum(r[0] == 'OK' for r in results)} OK, {len(failed)} FAIL, {sum(r[0] == 'н/п' for r in results)} н/п")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
