"""Генератор MCP-сервера для сайта (этап 8, переделан в этапе 11 — docs/TASKS.md).

MCP-сервер — небольшая программа: ИИ-ассистенты (ChatGPT, Claude…) берут через неё свежие данные
сайта, только чтение. Её не обязательно класть на сайт — она может работать отдельно и сама
читать сайт по сети. Способы запуска (решение владельца 2026-11-21, ответ 16 этапа 11 — только
те, где сервер уверенно работает по нашей инструкции):
  plugin        — плагин WordPress (данные из базы WordPress);
  hosting       — mcp.php на хостинге сайта (WordPress — из базы, остальные — по страницам);
  other_hosting — mcp.php на другом PHP-хостинге (WordPress — через его API, остальные — по страницам);
  cloudflare    — worker.js в Cloudflare Workers (так же: API WordPress или страницы);
  node          — mcp.mjs на своём сервере с Node.js.
Сайту на Wix — гайд по встроенному MCP Wix; свой сервер тоже можно сделать (ответ 15).

Здесь — всё, что не ходит в сеть: признаки «нужен ли MCP», анкета, проверка ответов, выбор
способа, сборка файлов, промпты для нейросети пользователя и текст инструкции.
Тексты — черновики агента; владелец правит при тесте (2026-11-18, 2026-11-21).
"""

import io
import json
import re
import zipfile
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from urllib.parse import urljoin, urlparse

from app import config, site_checks

TEMPLATES_DIR = Path(__file__).parent / "mcp_templates"
PHP_FILE = "mcp.php"
WORKER_FILE = "worker.js"
NODE_FILE = "mcp.mjs"
PLUGIN_SLUG = "site-mcp"  # папка плагина WordPress и имя архива
PROMPTS_FILE = "ПРОМПТЫ.txt"
PROJECT_DIR = "для-нейросети"  # заготовки «внутри проекта» для ветки с нейросетью
ARCHIVE_NAME = "mcp-server.zip"
PLUGIN_ARCHIVE_NAME = f"{PLUGIN_SLUG}.zip"
SERVER_VERSION = "1.2.0"  # этап 12: сайт в папке, пакеты, PHP без mbstring
RATE_LIMIT_PER_MINUTE = 60  # запросов к серверу с одного IP в минуту (решил агент)
MAX_OTHER_CHARS = 500  # поле «Другое» в вопросе «Что показывать нельзя»
MAX_OTHER_LINES = 20
WIX_HELP_URL = "https://support.wix.com/en/article/ai-tools-connecting-wix-sites-to-ai-platforms"

# --- Признаки сайта ---

_PRODUCT_TYPES = {"Product", "Offer", "AggregateOffer", "ProductGroup"}
_ARTICLE_TYPES = {"Article", "BlogPosting", "NewsArticle", "Blog"}
_SERVICE_TYPES = {"Service", "OfferCatalog"}
# Начало пути своей ссылки, можно после языка («/ru/articles/»). Ссылки на чужие сайты не считаем:
# у cbr.ru ссылка на каталог RuStore — не каталог самого сайта.
_LANG = r"^/(?:[a-z]{2}(?:-[a-z]{2})?/)?"
_PRODUCT_PATHS = re.compile(_LANG + r"(product|products|catalog|catalogue|katalog|shop|tovar|tovary|magazin)(/|$)", re.I)
_ARTICLE_PATHS = re.compile(_LANG + r"(blog|news|novosti|stati|statya|articles?|journal|zhurnal)(/|$)", re.I)
_ACCOUNT_PATHS = re.compile(_LANG + r"(my-account|account|lk|cabinet|kabinet|login|profile|signin)(/|$)", re.I)
_CONTACT_PATHS = re.compile(_LANG + r"(contacts?|kontakty?|kontakti)(/|$|\.)", re.I)
_BOOKING_HOSTS = (
    ("yclients.com", "YCLIENTS"), ("dikidi.net", "Dikidi"), ("dikidi.ru", "Dikidi"), ("calendly.com", "Calendly"),
    ("sonline.su", "Sonline"), ("easyweek.io", "EasyWeek"), ("easyweek.ru", "EasyWeek"), ("simplybook.", "SimplyBook"),
)


@dataclass
class Signals:
    """Что нашли на главной и страницах по ссылкам с неё."""

    platform: str = ""  # wordpress / constructor / "" (не знаем)
    constructor: str = ""  # название конструктора
    woocommerce: bool = False
    products: bool = False
    articles: bool = False
    services: bool = False
    booking: str = ""  # название сервиса записи
    contacts: bool = False
    faq: bool = False
    account: bool = False
    js_only: bool = False  # текст и ссылки рисуют скрипты: признаки выше мы не видим (этап 9.2)
    code: bool = False  # сайт на своём коде (Lovable, Vercel, Netlify…) — site_checks.detect_platform
    project: str = ""  # где проект сайта на своём коде: lovable / vercel / netlify (этап 14.2)
    wix_mcp: str = ""  # адрес встроенного MCP Wix, если он ответил при анализе (этап 11.5.4)


def _host(url: str) -> str:
    return (urlparse(url).hostname or "").lower().removeprefix("www.")


def _own_paths(page: site_checks.Page) -> list[str]:
    """Пути ссылок страницы на этот же сайт (относительные ссылки — тоже)."""
    host = _host(page.url)
    paths = []
    for link in page.links:
        if link.startswith(("tel:", "mailto:", "javascript:", "#")):
            continue
        full = urljoin(page.url, link)
        if _host(full) == host:
            paths.append(urlparse(full).path)
    return paths


def site_signals(pages: list[site_checks.Page], main_body: bytes) -> Signals:
    """Признаки по главной (первая в списке) и остальным страницам. В сеть не ходит."""
    signals = Signals()
    main = pages[0]
    if site_checks.is_wordpress(main_body):
        signals.platform = "wordpress"
    else:
        signals.constructor = site_checks.constructor_name(main.url, main_body)
        if signals.constructor:
            signals.platform = "constructor"
    signals.js_only = site_checks.page_looks_empty(main)
    # Папка плагина, а не слово: «WooCommerce» может встретиться просто в тексте новости
    signals.woocommerce = b"/plugins/woocommerce/" in main_body[:524288].lower()

    types: set[str] = set()
    links: list[str] = []
    embeds: list[str] = []
    paths: list[str] = []
    for page in pages:
        types |= page.schema_types
        links += page.links
        embeds += page.frames + page.scripts + page.links
        paths += _own_paths(page)

    signals.products = bool(types & _PRODUCT_TYPES) or signals.woocommerce or any(_PRODUCT_PATHS.search(p) for p in paths)
    signals.articles = bool(types & _ARTICLE_TYPES) or any(_ARTICLE_PATHS.search(p) for p in paths)
    signals.services = bool(types & _SERVICE_TYPES)
    signals.faq = "FAQPage" in types
    signals.contacts = any(link.startswith(("tel:", "mailto:")) for link in links) or any(
        _CONTACT_PATHS.search(p) for p in paths
    )
    signals.account = any(_ACCOUNT_PATHS.search(p) for p in paths)
    for embed in embeds:
        host = (urlparse(embed if "//" in embed else "").hostname or "").lower()
        for marker, name in _BOOKING_HOSTS:
            if marker in host:
                signals.booking = name
                break
        if signals.booking:
            break
    return signals


# --- Встроенный MCP Wix (этап 11.3.1: проверен вживую на izzywheels.com 2026-11-22) ---

WIX_MCP_PROBE = json.dumps({
    "jsonrpc": "2.0", "id": 1, "method": "initialize",
    "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "llms-check", "version": "1"}},
}).encode()


def _wixsite_base(url: str) -> str:
    """Бесплатный сайт Wix: адрес — с папкой (имя.wixsite.com/сайт/); иначе ""."""
    parsed = urlparse(url)
    if not (parsed.hostname or "").lower().endswith(".wixsite.com"):
        return ""
    first = [part for part in parsed.path.split("/") if part][:1]
    return f"{parsed.scheme}://{parsed.netloc}/{first[0]}/" if first else ""


def wix_mcp_url(main_url: str) -> str:
    """Адрес встроенного MCP сайта на Wix: сайт/_api/mcp. У бесплатных сайтов адрес сайта — с папкой
    (имя.wixsite.com/сайт), тогда и MCP — в этой папке."""
    parsed = urlparse(main_url)
    return (_wixsite_base(main_url) or f"{parsed.scheme}://{parsed.netloc}/") + "_api/mcp"


# --- Где лежит сайт: в корне домена или в папке (этап 12.1, ответ владельца 1-B) ---

_LINK_TAG = re.compile(rb"<link\b[^>]*>", re.I)
_ATTR = re.compile(rb"""\b(rel|href)\s*=\s*["']([^"']*)["']""", re.I)


def wordpress_root(body: bytes, page_url: str) -> str:
    """Адрес установки WordPress из кода страницы: <link rel="https://api.w.org/" href="…/wp-json/">.
    WordPress пишет его на каждой странице. "" — ссылки нет."""
    for tag in _LINK_TAG.findall(body[:262144]):
        attrs = {name.lower(): value for name, value in _ATTR.findall(tag)}
        if attrs.get(b"rel", b"").strip().lower() != b"https://api.w.org/" or not attrs.get(b"href"):
            continue
        href = urlparse(urljoin(page_url, attrs[b"href"].decode("utf-8", "replace").strip()))
        if href.scheme not in ("http", "https") or not href.netloc:
            return ""
        path = href.path if href.path.endswith("/") else href.path + "/"
        for tail in ("index.php/wp-json/", "wp-json/"):  # «простые» ссылки: …/?rest_route=/ — путь как есть
            if path.endswith(tail):
                path = path[: -len(tail)]
                break
        return f"{href.scheme}://{href.netloc}{path or '/'}"
    return ""


def site_base(url: str, platform_kind: str = "", body: bytes = b"") -> str:
    """Адрес сайта, который читает MCP-сервер (правило владельца 1-B): корень домена, а папка —
    только когда сайт точно в ней: бесплатный Wix, WordPress с адресом установки в папке (по коду
    страницы) или адрес оканчивается на «/» и сайт не WordPress."""
    parsed = urlparse(url)
    root = f"{parsed.scheme}://{parsed.netloc}/"
    wix = _wixsite_base(url)
    if wix:
        return wix
    if platform_kind == site_checks.WORDPRESS:
        found = wordpress_root(body, url) if body else ""
        return found if found and _host(found) == _host(url) else root
    path = parsed.path
    if path.endswith("/") and path != "/" and "//" not in path:
        return root + path.lstrip("/")
    return root


def _answered_kind(answers: "Answers") -> str:
    """Платформа по ответу анкеты — когда адреса сайта из анализа нет."""
    return site_checks.WORDPRESS if answers.platform == "wordpress" else ""


def accept_base(base: object, url: str) -> str:
    """Адрес сайта из ответа /analyze, если ему можно верить: тот же сайт (www не важен), http(s),
    путь — папка (с «/» на конце), без параметров. Иначе "" — тогда адрес считается по одному url."""
    if not isinstance(base, str) or len(base) > 2000 or not base.isprintable():
        return ""
    parsed = urlparse(base)
    if parsed.scheme not in ("http", "https") or not parsed.netloc or parsed.query or parsed.fragment:
        return ""
    if parsed.username or parsed.password or _host(base) != _host(url) or parsed.port != urlparse(url).port:
        return ""
    if not parsed.path.startswith("/") or not parsed.path.endswith("/") or "//" in parsed.path or "/../" in parsed.path:
        return ""
    return base


def is_mcp_answer(status: int, body: bytes) -> bool:
    """Ответ на initialize похож на настоящий MCP-сервер."""
    if status != 200:
        return False
    text = body.decode("utf-8", errors="ignore")
    if not text.lstrip().startswith("{"):  # ответ потоком: строки «data: {…}»
        text = "\n".join(line[5:] for line in text.splitlines() if line.startswith("data:"))
    try:
        data = json.loads(text)
    except ValueError:
        return False
    result = data.get("result") if isinstance(data, dict) else None
    return isinstance(result, dict) and isinstance(result.get("protocolVersion"), str)


# --- Пометка во вкладке «MCP-сервер» ---

NOT_NEEDED = "Вашему сайту, скорее всего, не нужен: ассистенту нечего на нём искать — нет каталога, статей или записи."
FOUND = "Нашли на сайте {what}: ассистентам будет что искать."
JS_ONLY = "Не смогли разобрать сайт: текст рисуют скрипты."  # решение владельца 2026-11-19
WIX_HAS_MCP = "У вашего сайта уже есть MCP-сервер от Wix — ниже написано, как его подключить."


def offer(signals: Signals) -> tuple[bool, str]:
    """(рекомендуем ли, строка-причина)."""
    if signals.wix_mcp:
        return False, WIX_HAS_MCP
    if signals.js_only:
        return False, JS_ONLY
    found = []
    if signals.products:
        found.append("каталог товаров")
    if signals.articles:
        found.append("статьи")
    if signals.booking:
        found.append("онлайн-запись")
    if not found:
        return False, NOT_NEEDED
    what = found[0] if len(found) == 1 else ", ".join(found[:-1]) + " и " + found[-1]
    return True, FOUND.format(what=what)


# --- Анкета ---

AI_NOTE = "Делаете сайт с нейросетью? Скопируйте вопросы и отправьте ей:"
COPY_BUTTON = "Скопировать вопросы"
AI_INTRO = (
    "Помоги ответить на вопросы про мой сайт. Посмотри проект сайта и для каждого вопроса выбери "
    "вариант ответа и коротко объясни почему. Если по проекту не понять — так и напиши."
)
AI_SKIP = {"ai"}  # «делаете сайт с нейросетью?» самой нейросети не задаём
SIMPLEST = "проще всего"  # пометка у первого способа в вопросе «Где будет работать»
JS_WARNING = (
    "Текст вашего сайта рисуют скрипты, поэтому сервер, который читает страницы, почти ничего не найдёт. "
    "Сначала включите предварительную отрисовку — совет «ИИ-ассистенты не видят текст сайта» на вкладке "
    "«Проверка сайта»."
)

PLUGIN, HOSTING, OTHER_HOSTING, CLOUDFLARE, NODE, AUTO = "plugin", "hosting", "other_hosting", "cloudflare", "node", "auto"
METHODS = (PLUGIN, HOSTING, OTHER_HOSTING, CLOUDFLARE, NODE)
# Какие способы видит пользователь — по ответу «Как сделан сайт» (первый — «проще всего»; ответ 9)
RUN_BY_PLATFORM = {
    "wordpress": [PLUGIN, HOSTING, CLOUDFLARE],
    "wix": [CLOUDFLARE, OTHER_HOSTING],
    "constructor": [CLOUDFLARE, OTHER_HOSTING],
    "programmer": [HOSTING, CLOUDFLARE, OTHER_HOSTING, NODE],
    "self": [CLOUDFLARE, HOSTING, OTHER_HOSTING, NODE],
    "unknown": [HOSTING, CLOUDFLARE, OTHER_HOSTING],
}

# Черновик агента (docs/TASKS.md, этап 11), владелец правит при тесте. Вариант — [значение, текст]
# или [значение, текст, подсказка «?»]; у вопроса подсказка — в "hint".
QUESTIONS = [
    # Первым — по решению владельца 2026-11-19 (этап 10.7)
    {
        "id": "ai",
        "text": "Вы делаете или правите сайт с помощью нейросети (ChatGPT, Claude, Cursor, Lovable…)?",
        "hint": (
            "Ответьте «Да», если сайт собран в Lovable, Bolt и т. п. или вы просите нейросеть менять его код. "
            "Тогда дадим готовые сообщения для неё."
        ),
        "type": "radio",
        "options": [["yes", "Да"], ["no", "Нет"]],
    },
    {
        "id": "platform",
        "text": "Как сделан ваш сайт?",
        "type": "radio",
        "options": [
            ["wordpress", "WordPress", "Если вход в управление сайтом — по адресу вашсайт/wp-admin, это WordPress."],
            ["wix", "Wix"],
            ["constructor", "Тильда или другой конструктор", "Конструктор — сервис, где сайт собирают из готовых блоков в браузере, без кода."],
            ["programmer", "Делал программист"],
            ["self", "Делаю сам"],  # про нейросеть — первый вопрос (этап 10.7)
            ["unknown", "Не знаю"],
        ],
    },
    {
        # Этап 14.2 (ответ владельца A с «Другое»): заготовка «внутри проекта» — по ответу человека
        "id": "project",
        "text": "Где сделан проект вашего сайта?",
        "hint": (
            "Если проект на Lovable, Vercel или Netlify, положим в архив ещё и готовую функцию — нейросеть "
            "встроит её прямо в проект."
        ),
        "type": "radio",
        "show_if": {"ai": ["yes"], "platform": ["programmer", "self", "unknown"]},
        "options": [
            ["lovable", "Lovable"],
            ["vercel", "Vercel"],
            ["netlify", "Netlify"],
            ["other", "Другое — свой сервер или другой сервис (FastAPI, Django, Express, Replit…)"],
            ["unknown", "Не знаю"],
        ],
    },
    {
        "id": "run",
        "text": "Где будет работать MCP-сервер?",
        "hint": (
            "MCP-сервер — небольшая программа. Её не обязательно класть на сайт: она может работать отдельно "
            "и сама читать ваш сайт."
        ),
        "type": "radio",
        "options": [
            [PLUGIN, "Плагином WordPress — ставится в админке сайта",
             "Скачаете архив и загрузите его в админке: Плагины → Добавить новый → Загрузить плагин. Ничего больше настраивать не нужно."],
            [HOSTING, "Файлом на хостинге сайта",
             "Хостинг — компания, на компьютере которой лежит сайт (Beget, Timeweb, REG.RU…). Файл загружается через "
             "панель хостинга, в ту же папку, где лежит сайт."],
            [OTHER_HOSTING, "Файлом на другом хостинге",
             "Если у вас есть хостинг для другого сайта, сервер может работать там и читать этот сайт по сети."],
            [CLOUDFLARE, "Бесплатно в Cloudflare — свой хостинг не нужен",
             "Cloudflare — бесплатный сервис, где можно запустить небольшую программу. Нужна только регистрация, "
             "код вставляется прямо в браузере."],
            [NODE, "На своём сервере (Node.js)",
             "Для тех, у кого есть свой сервер (VPS) и кто умеет запускать на нём программы."],
            [AUTO, "Не знаю — выберите за меня"],
        ],
        "by_platform": RUN_BY_PLATFORM,
        "simplest": SIMPLEST,
    },
    {
        "id": "topics",
        "text": "Что ассистент должен уметь рассказывать вашим клиентам?",
        "hint": "Когда человек спросит ChatGPT или Claude о вашем сайте, ассистент возьмёт ответ отсюда.",
        "type": "checkbox",
        "required": True,  # хотя бы одна галочка (страница подсвечивает, если нет — этап 10.7)
        "options": [
            ["services", "Услуги и цены"],
            ["products", "Товары, цены и наличие"],
            ["articles", "Статьи и новости"],
            ["booking", "Свободное время для записи"],
            ["contacts", "Контакты, адрес, режим работы"],
            ["delivery", "Доставка, оплата, возврат"],
            ["faq", "Частые вопросы"],
        ],
    },
    {
        "id": "storage",
        "text": "Где вы меняете товары, услуги или расписание?",
        "type": "radio",
        "show_if": {"topics": ["services", "products", "booking"]},
        "options": [
            ["pages", "Прямо в тексте страниц"],
            ["admin", "В админке сайта", "Админка — закрытая часть сайта, где вы добавляете товары, записи и цены."],
            ["external", "В отдельной программе (1С, YCLIENTS, МойСклад, Google-таблица)"],
            ["unknown", "Не знаю"],
        ],
    },
    {
        "id": "actions",
        "text": "Должен ли ассистент что-то делать за клиента: оставить заявку, записать, оформить заказ?",
        "hint": (
            "Готовый сервер умеет только рассказывать. Чтобы ассистент записывал или принимал заказы, дадим "
            "заготовку и сообщения для нейросети — это сложнее и требует проверки."
        ),
        "type": "radio",
        "options": [["yes", "Да"], ["no", "Нет"]],
    },
    {
        "id": "hidden",
        "text": "Что ассистенту показывать нельзя?",
        "hint": "Ассистент и так видит только опубликованное. Здесь можно закрыть ещё и отдельные разделы.",
        "type": "checkbox",
        "options": [
            ["account", "Личный кабинет"],
            ["orders", "Заказы и данные клиентов"],
            ["stock", "Закупочные цены и остатки на складе"],
            ["drafts", "Черновики"],
        ],
        "always": ["orders", "drafts"],  # не показываем никогда: галочка стоит и не снимается
        "always_note": "не показываем никогда",
        "other": "Другое — адреса страниц или разделов, которые нельзя показывать, по одному на строку",
    },
]
_QUESTION = {q["id"]: q for q in QUESTIONS}


def prefill(signals: Signals) -> dict:
    """Ответы, которые подставляем по найденному: пользователь только подтверждает."""
    answers: dict = {}
    if signals.platform == "wordpress":
        answers["platform"] = "wordpress"
    elif signals.constructor == "Wix":
        answers["platform"] = "wix"
    elif signals.platform == "constructor":
        answers["platform"] = "constructor"
    elif signals.code:
        answers["platform"] = "self"  # Lovable, Vercel и т. п.: сайт на своём коде
    if "platform" in answers:
        answers["run"] = RUN_BY_PLATFORM[answers["platform"]][0]  # «проще всего»
    if signals.code:
        answers["ai"] = "yes"
    if signals.project:
        answers["project"] = signals.project
    topics = [
        name
        for name, found in (
            ("services", signals.services),
            ("products", signals.products),
            ("articles", signals.articles),
            ("booking", bool(signals.booking)),
            ("contacts", signals.contacts),
            ("faq", signals.faq),
        )
        if found
    ]
    if topics:
        answers["topics"] = topics
    if signals.booking:
        answers["storage"] = "external"
    elif signals.platform == "wordpress":
        answers["storage"] = "admin"
    answers["hidden"] = ["account"] if signals.account or signals.woocommerce else []
    return answers


def _option_texts(question: dict) -> list[str]:
    return [option[1] for option in question["options"] if option[0] != AUTO]


def ai_questions_text() -> str:
    """Все вопросы анкеты с вариантами — одним текстом, чтобы отправить своей нейросети."""
    parts = [AI_INTRO]
    number = 0
    for question in QUESTIONS:
        if question["id"] in AI_SKIP:
            continue
        number += 1
        how = "один вариант" if question["type"] == "radio" else "можно несколько"
        lines = [f"{number}. {question['text']} ({how})"]
        lines += [f"- {text}" for text in _option_texts(question)]
        if question.get("other"):
            lines.append("- Ещё перечисли адреса страниц или разделов, которые нельзя показывать.")
        parts.append("\n".join(lines))
    return "\n\n".join(parts)


WIX_INTRO = "У каждого сайта на Wix уже есть MCP-сервер — его сделал сам Wix, включать ничего не нужно."
WIX_OWN = (
    "Если нужен свой сервер. Встроенный сервер Wix показывает ассистенту всё опубликованное на сайте, и "
    "настроить это нельзя. Свой сервер показывает только то, что вы выберете в вопросах ниже, — например, "
    "без цен или без отдельных разделов."
)
CONNECT_STEPS = [
    "ChatGPT: в настройках откройте раздел приложений или коннекторов и добавьте свой по этому адресу "
    "(нужен платный тариф).",
    "Claude: в настройках откройте «Коннекторы» и добавьте свой коннектор по этому адресу.",
]


def wix_guide(mcp_url: str) -> dict:
    """Гайд по встроенному MCP Wix для вкладки (ответ владельца 6: не просто «уже есть»)."""
    return {
        "intro": WIX_INTRO,
        "address": mcp_url,
        "steps": [
            f"Адрес сервера вашего сайта: {mcp_url}",
            "Подключите его в ассистенте. " + " ".join(CONNECT_STEPS),
            "Проверьте: спросите ассистента о вашем сайте — например, «какие товары есть на сайте …?». "
            "Ассистент должен ответить по данным сайта.",
        ],
        "help": f"Подробнее — в справке Wix: {WIX_HELP_URL}",
        "own": WIX_OWN,
    }


def form(signals: Signals) -> dict:
    """Всё для вкладки «MCP-сервер»: пометка, анкета с подставленными ответами, подписи."""
    recommended, reason = offer(signals)
    return {
        "recommended": recommended,
        "reason": reason,
        "about": config.FILE_ABOUT[config.MCP_FILE],
        "questions": QUESTIONS,
        "prefill": prefill(signals),
        "ai_note": AI_NOTE,
        "copy_button": COPY_BUTTON,
        "ai_text": ai_questions_text(),
        "js_warning": JS_WARNING if signals.js_only else "",
        "wix": wix_guide(signals.wix_mcp) if signals.wix_mcp else None,
        "archive_note": ARCHIVE_NOTE,
        "plugin_note": PLUGIN_NOTE,
    }


# Подпись под «Скачать» на вкладке MCP (черновик агента)
ARCHIVE_NOTE = f"Инструкция — в файле {config.INSTRUCTION_NAME} внутри архива."
PLUGIN_NOTE = (
    "Этот архив — сам плагин WordPress: загрузите его в админке сайта, не распаковывая. "
    f"Инструкция — в файле {config.INSTRUCTION_NAME} внутри архива."
)


# --- Ответы ---

ANSWER_ERROR = "Ответьте на все вопросы про MCP-сервер."


class McpError(Exception):
    """Ответы не подходят. Текст показывается пользователю."""


@dataclass
class Answers:
    platform: str
    run: str  # один из METHODS (AUTO уже заменён на «проще всего»)
    topics: list[str]
    storage: str  # "" — вопрос не показывался
    actions: bool
    hidden: list[str]
    hidden_paths: list[str] = field(default_factory=list)
    ai: bool = False
    project: str = ""  # lovable / vercel / netlify / other / unknown; "" — вопрос не показывался (этап 14.2)


def _shown(question: dict, raw: dict) -> bool:
    """show_if: в каждом из названных вопросов отмечен один из нужных ответов (галочки — список,
    один вариант — строка)."""
    for other, values in question.get("show_if", {}).items():
        given = raw.get(other)
        if isinstance(given, str):
            given = [given]
        if not isinstance(given, list) or not set(given) & set(values):
            return False
    return True


def _choice(raw: dict, qid: str) -> str:
    value = raw.get(qid)
    allowed = [option[0] for option in _QUESTION[qid]["options"]]
    if not isinstance(value, str) or value not in allowed:
        raise McpError(ANSWER_ERROR)
    return value


def _choices(raw: dict, qid: str, required: bool) -> list[str]:
    value = raw.get(qid, [])
    allowed = [option[0] for option in _QUESTION[qid]["options"]]
    if not isinstance(value, list) or not all(isinstance(v, str) and v in allowed for v in value):
        raise McpError(ANSWER_ERROR)
    if required and not value:
        raise McpError(ANSWER_ERROR)
    return [v for v in allowed if v in value]  # без повторов, в порядке вопроса


def hidden_paths(text: str) -> list[str]:
    """Строки поля «Другое» → начала путей, которые MCP не отдаёт («/lk», «/prices/opt»).

    Принимаем и полные адреса, и пути; что не похоже на адрес — пропускаем.
    """
    paths = []
    for line in text.splitlines()[:MAX_OTHER_LINES]:
        line = line.strip()
        if not line:
            continue
        if "://" in line:
            path = urlparse(line).path
        elif line.startswith("/"):
            path = line
        elif "/" in line and "." in line.split("/", 1)[0]:  # site.ru/lk
            path = "/" + line.split("/", 1)[1]
        else:
            continue
        path = path.split("?", 1)[0].split("#", 1)[0].rstrip("/")
        if path and re.fullmatch(r"/[\w\-./%~]*", path) and path not in paths:
            paths.append(path)
    return paths


def parse_answers(raw) -> Answers:
    if not isinstance(raw, dict):
        raise McpError(ANSWER_ERROR)
    other = raw.get("hidden_other", "")
    if not isinstance(other, str) or len(other) > MAX_OTHER_CHARS:
        raise McpError(ANSWER_ERROR)
    chosen = _choices(raw, "hidden", required=False)
    always = _QUESTION["hidden"]["always"]
    hidden = [o[0] for o in _QUESTION["hidden"]["options"] if o[0] in chosen or o[0] in always]
    platform = _choice(raw, "platform")
    run = _choice(raw, "run")
    allowed = RUN_BY_PLATFORM[platform]
    if run == AUTO:
        run = allowed[0]
    elif run not in allowed:  # страница показывает только подходящие сайту способы
        raise McpError(ANSWER_ERROR)
    return Answers(
        platform=platform,
        run=run,
        topics=_choices(raw, "topics", required=True),
        storage=_choice(raw, "storage") if _shown(_QUESTION["storage"], raw) else "",
        actions=_choice(raw, "actions") == "yes",
        hidden=hidden,
        hidden_paths=hidden_paths(other),
        ai=_choice(raw, "ai") == "yes",
        project=_choice(raw, "project") if _shown(_QUESTION["project"], raw) else "",
    )


@dataclass
class Plan:
    method: str  # один из METHODS
    source: str  # wordpress (база WordPress) / wpapi (API WordPress, закрыт — страницы) / pages
    prompts: bool  # отдать промпты для нейросети пользователя
    project: list[str] = field(default_factory=list)  # заготовки «внутри проекта»: supabase / vercel / netlify
    # заготовки нет — что сказать нейросети в промптах (этап 14.2): "functions" — «Не знаю», где проект:
    # встроить как серверную функцию; "backend" — «Другое»: встроить в свой бэкенд; "" — ничего
    adapt: str = ""


_PROJECT_WRAPPERS = {"lovable": ["supabase"], "vercel": ["vercel"], "netlify": ["netlify"]}
_PROJECT_BY_NAME = {"Lovable": "lovable", "Vercel": "vercel", "Netlify": "netlify"}  # имя из анализа → ответ
_ADAPT = {"unknown": "functions", "other": "backend"}


def project_answer(platform: site_checks.Platform) -> str:
    """Ответ «Где сделан проект» по платформе из анализа; "" — не подставляем."""
    return _PROJECT_BY_NAME.get(platform.name, "") if platform.kind == site_checks.CODE else ""


# Способы, где сервер работает вне сайта и берёт данные WordPress через его API (этап 11, способы 3–5)
OUTSIDE_METHODS = (OTHER_HOSTING, CLOUDFLARE, NODE)


def plan(answers: Answers, wordpress_site: bool = False) -> Plan:
    """Что получит пользователь (таблица в docs/TASKS.md, этап 11). Заготовка — только по ответу
    анкеты «Где сделан проект» (этап 14.2), анализ лишь подставляет этот ответ.
    wordpress_site — сайт WordPress по его коду, хотя в анкете другой ответ (этап 16, ответ 3-A):
    тогда способы 3–5 тоже берут данные через API WordPress."""
    wordpress = answers.platform == "wordpress"
    if answers.run in (PLUGIN, HOSTING) and wordpress:
        source = "wordpress"
    elif wordpress or (wordpress_site and answers.run in OUTSIDE_METHODS):
        source = "wpapi"
    else:
        source = "pages"
    # Заготовка — одна и только для точно известной платформы (ответ владельца 4-A, этап 13)
    project = _PROJECT_WRAPPERS.get(answers.project, []) if answers.ai else []
    adapt = _ADAPT.get(answers.project, "") if answers.ai else ""
    return Plan(answers.run, source, answers.ai, project, adapt=adapt)


# --- Сборка файлов сервера ---

def tools_for(answers: Answers) -> list[str]:
    """Инструменты сервера по ответу «О чём рассказывать». Поиск и страница — всегда."""
    tools = ["search_site", "get_page", "list_pages"]
    if "contacts" in answers.topics:
        tools.append("get_contacts")
    if "products" in answers.topics:
        tools.append("list_products")
    if "articles" in answers.topics:
        tools.append("list_articles")
    return tools


def server_config(site_url: str, answers: Answers, source: str = "pages") -> dict:
    """site_url — адрес сайта (site_base): корень домена или папка с «/» на конце. Адрес страницы
    сводится к сайту по тому же правилу (для готового site_base ничего не меняется)."""
    return {
        "site_url": site_base(site_url),
        "source": source,
        "tools": tools_for(answers),
        "topics": answers.topics,
        "hide_account": "account" in answers.hidden,
        "hide_stock": "stock" in answers.hidden,
        "hidden_paths": answers.hidden_paths,
        "allowed_origins": [],
        "rate_limit_per_minute": RATE_LIMIT_PER_MINUTE,
        "log_calls": False,  # журнал вызовов (OWASP MCP08), включает владелец (ответ 6-B, этап 15)
        "server_version": SERVER_VERSION,
        "generated": date.today().isoformat(),
    }


def _template(name: str) -> str:
    """Текст шаблона с переносами LF: git на Windows может отдать файл с CRLF."""
    return (TEMPLATES_DIR / name).read_text(encoding="utf-8").replace("\r\n", "\n")


def _php_part(name: str) -> str:
    """Файл шаблона без открывающего <?php — части склеиваются в один файл."""
    return re.sub(r"^<\?php\s*\n", "", _template(name), count=1)


def _comment_safe(text: str) -> str:
    """Адрес сайта в комментарии в начале файла: «*/» закрыл бы комментарий."""
    return text.replace("*/", "* /")


def _settings_json(server: dict) -> str:
    settings = json.dumps(server, ensure_ascii=False, indent=4)
    if re.search(r"^\s*JSON\b", settings, re.M):  # не бывает: строки JSON в кавычках
        raise ValueError("Настройки ломают nowdoc")
    return settings


_PHP_PARTS = {
    "wordpress": ["wordpress.php"],
    "pages": ["pages.php"],
    "wpapi": ["wpapi.php", "pages.php"],  # wpapi.php берёт у pages.php чтение страниц
}


def render_php(source: str, server: dict) -> str:
    """Один файл mcp.php: настройки + чтение данных сайта + протокол MCP.

    Настройки — JSON внутри nowdoc (<<<'JSON'): PHP ничего в нём не подставляет и не выполняет,
    поэтому адреса из анкеты не могут стать кодом.
    """
    head = _template("header.php")
    head = head.replace("%SITE%", _comment_safe(server["site_url"])).replace("%DATE%", server["generated"])
    head = head.replace("%SETTINGS%", _settings_json(server))
    parts = [head] + [_php_part(name) for name in _PHP_PARTS[source]] + [_php_part("core.php")]
    return "\n".join(parts)


def render_plugin(server: dict) -> str:
    """Главный файл плагина WordPress: заголовок плагина, данные из WordPress, протокол, запуск по /mcp."""
    head = _template("plugin_header.php")
    head = head.replace("%SITE%", _comment_safe(server["site_url"])).replace("%DATE%", server["generated"])
    head = head.replace("%VERSION%", server["server_version"]).replace("%SETTINGS%", _settings_json(server))
    body = [_php_part("wordpress.php"), _php_part("core.php"), _php_part("plugin_boot.php")]
    return "\n".join([head, *body, "} // if (!function_exists('mcp_main')) — начало в заголовке плагина\n"])


_JS_WHERE = {
    "cloudflare": "для Cloudflare Workers",
    "node": "для своего сервера с Node.js",
    "supabase": "функция Supabase (Lovable)",
    "vercel": "функция Vercel",
    "netlify": "функция Netlify",
}


def render_js(wrapper: str, server: dict) -> str:
    """Один JS-файл: настройки + ядро (core.js) + запуск под место (wrap_*.js).

    Настройки — JSON: в JavaScript это обычное значение-объект, текст из анкеты кодом не станет.
    """
    head = _template("js_header.js")
    head = head.replace("%SITE%", _comment_safe(server["site_url"])).replace("%DATE%", server["generated"])
    head = head.replace("%WHERE%", _JS_WHERE[wrapper]).replace("%SETTINGS%", json.dumps(server, ensure_ascii=False, indent=2))
    return "\n".join([head, _template("core.js"), _template(f"wrap_{wrapper}.js")])


_PROJECT_FILES = {
    "supabase": f"{PROJECT_DIR}/Lovable-Supabase/supabase/functions/mcp/index.ts",
    "vercel": f"{PROJECT_DIR}/Vercel/api/mcp.js",
    "netlify": f"{PROJECT_DIR}/Netlify/netlify/functions/mcp.mjs",
}


def server_file(plan_: Plan) -> str:
    """Имя файла сервера в архиве."""
    if plan_.method == PLUGIN:
        return f"{PLUGIN_SLUG}/{PLUGIN_SLUG}.php"
    if plan_.method == CLOUDFLARE:
        return WORKER_FILE
    if plan_.method == NODE:
        return NODE_FILE
    return PHP_FILE


def build(
    site_url: str, answers: Answers, plan_: Plan, js_only: bool = False, base: str = ""
) -> tuple[str, bytes]:
    """Архив для скачивания: (имя архива, байты zip).

    Плагин WordPress — сам архив плагина (папка site-mcp внутри): его загружают в WordPress не
    распаковывая, инструкция лежит в той же папке. Остальное — файл сервера и ИНСТРУКЦИЯ.txt.
    base — адрес сайта из анализа (site_base); пусто — считается по одному site_url.
    """
    server = server_config(base or site_base(site_url, _answered_kind(answers)), answers, plan_.source)
    name = server_file(plan_)
    files: dict[str, str] = {}
    if plan_.method == PLUGIN:
        files[name] = render_plugin(server)
    elif plan_.method in (CLOUDFLARE, NODE):
        files[name] = render_js(plan_.method, server)
    else:
        files[name] = render_php(plan_.source, server)
    for wrapper in plan_.project:
        files[_PROJECT_FILES[wrapper]] = render_js(wrapper, server)
    folder = f"{PLUGIN_SLUG}/" if plan_.method == PLUGIN else ""
    if plan_.prompts:
        files[folder + PROMPTS_FILE] = prompts_text(server["site_url"], answers, plan_)
    files[folder + config.INSTRUCTION_NAME] = (
        instruction_text(site_url, answers, plan_, js_only, server["site_url"]) + "\r\n"
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, text in files.items():
            archive.writestr(path, text.encode("utf-8"))
    return (PLUGIN_ARCHIVE_NAME if plan_.method == PLUGIN else ARCHIVE_NAME), buffer.getvalue()


# --- Промпты для нейросети пользователя ---

_TOPIC_TEXT = {option[0]: option[1].lower() for option in _QUESTION["topics"]["options"]}
# Фраза промпта 1 о том, где лежат данные. Вопрос скрыт (нет товаров, услуг и записи) — фразы нет.
_STORAGE_TEXT = {
    "pages": " Я думаю, что данные лежат прямо на страницах сайта.",
    "admin": " Я думаю, что данные лежат в админке сайта (в базе данных).",
    "external": " Я думаю, что данные лежат в отдельной программе (1С, YCLIENTS, МойСклад, "
    "Google-таблица или похожей).",
    "unknown": " Где лежат данные, я не знаю — найди сам.",
    "": "",
}
_HIDDEN_TEXT = {
    "account": "личный кабинет",
    "orders": "заказы и данные клиентов",
    "stock": "закупочные цены и остатки на складе",
    "drafts": "черновики и неопубликованное",
}
_PROJECT_TEXT = {
    "supabase": "Lovable-Supabase — функция Supabase (у Lovable бэкенд на Supabase): положи её в "
    "supabase/functions/mcp/index.ts и обязательно выключи для неё проверку ключа — в supabase/config.toml "
    "раздел [functions.mcp] со строкой verify_jwt = false, иначе ассистенты получат ошибку 401",
    "vercel": "Vercel — функция для проекта на Vercel: api/mcp.js (у Next.js — app/api/mcp/route.js)",
    "netlify": "Netlify — функция для проекта на Netlify: netlify/functions/mcp.mjs",
}


def prompts_text(site_url: str, answers: Answers, plan_: Plan) -> str:
    """ПРОМПТЫ.txt: что по очереди отправить своей нейросети вместе с проектом и файлом сервера."""
    topics = ", ".join(_TOPIC_TEXT[t] for t in answers.topics)
    hidden = ", ".join(_HIDDEN_TEXT[h] for h in answers.hidden)
    if answers.hidden_paths:
        hidden += ", страницы " + ", ".join(answers.hidden_paths)
    storage = _STORAGE_TEXT[answers.storage]
    file_name = server_file(plan_).rsplit("/", 1)[-1]
    base = f"В архиве есть {file_name} — рабочий MCP-сервер, который читает мой сайт."
    if plan_.project:
        where = "; ".join(_PROJECT_TEXT[item] for item in plan_.project)
        base += (
            f" В папке {PROJECT_DIR} — та же программа, оформленная как функция проекта ({where}). "
            "Если мой сайт работает на одной из этих платформ, удобнее встроить сервер в проект."
        )
    elif plan_.adapt == "functions":
        base += (
            " Если мой проект умеет запускать серверные функции (например, Supabase, Vercel или Netlify), "
            "можно встроить этот сервер в проект как функцию с адресом /mcp."
        )
    elif plan_.adapt == "backend":
        base += (
            " У моего сайта свой сервер (бэкенд). Можно встроить этот MCP-сервер в него: сделай обработчик "
            "по адресу /mcp на языке моего проекта, который работает так же, как этот файл."
        )
    parts = [
        "Как пользоваться: откройте проект сайта в своей нейросети (ChatGPT, Claude, Cursor, Lovable…), "
        f"приложите файлы из архива и отправляйте промпты по одному, дожидаясь ответа.",
        "",
        "=== Промпт 1 — разобраться ===",
        f"Я хочу сделать MCP-сервер для своего сайта {site_url}, чтобы ИИ-ассистенты (ChatGPT, Claude) "
        f"могли брать с него свежие данные. {base} Посмотри мой проект и найди, где хранится то, о чём "
        f"ассистент должен рассказывать: {topics}.{storage} "
        "Ничего пока не меняй, просто расскажи, что нашёл и как MCP-сервер сможет это читать.",
        "",
        "=== Промпт 2 — сделать ===",
        (
            f"Проверь, что инструменты {file_name} находят на страницах всё, о чём ассистент должен "
            "рассказывать, и доработай, если чего-то не хватает: например, добавь отдельный инструмент "
            "для услуг с ценами."
            if answers.storage in ("pages", "")
            else f"Доработай {file_name} так, чтобы его инструменты брали данные прямо оттуда, где они "
            "хранятся, а не со страниц сайта."
        )
        + " Протокол MCP в файле уже сделан, меняй только части с данными (протокол: Streamable HTTP, "
        "версии 2026-07-28 и 2025-11-25). Если сервер должен работать в другом месте, чем задумано, — "
        "перенеси его туда, сохранив протокол.",
    ]
    if answers.actions:
        parts += [
            "",
            "Ещё ассистент должен уметь делать за клиента: оставить заявку, записать или оформить заказ. "
            "Добавь для этого отдельные инструменты. Обязательно: проверяй все данные от ассистента, "
            "ограничь число заявок с одного адреса, не давай отменять и менять чужие заказы и записи, "
            "ничего не списывай с карты без подтверждения человеком. Каждое действие пиши в журнал.",
        ]
    parts += [
        "",
        "=== Промпт 3 — проверить ===",
        f"Проверь {file_name} на безопасность: он открыт всему интернету без пароля. Он не должен отдавать "
        f"{hidden}, пароли, ключи и настройки сайта. Все запросы к базе — только на чтение"
        + (" (кроме инструментов для заявок)" if answers.actions else "")
        + ". Проверь, что есть ограничение частоты запросов и что сервер не ходит на чужие сайты по "
        "адресам из запроса. Напиши, как проверить сервер программой MCP Inspector.",
        "",
        "Проверка: откройте адрес сервера в браузере — он должен написать «MCP-сервер работает». Потом "
        "подключите адрес в ассистенте и задайте ему вопрос о сайте.",
    ]
    if answers.actions:
        parts += [
            "",
            "Важно: действия за клиента — это риск. Ассистента можно обмануть текстом на странице или "
            "в сообщении, и он отправит лишние заявки или заказы. Начните с одних заявок, без оплаты, и "
            "проверьте, что заявки приходят вам, а не теряются.",
        ]
    return "\r\n".join(parts) + "\r\n"


# --- Инструкция ---

_TOOL_TEXT = {
    "search_site": "ищет на сайте по словам",
    "get_page": "читает страницу сайта",
    "list_pages": "показывает список страниц",
    "get_contacts": "находит контакты",
    "list_products": "показывает товары с ценой и наличием",
    "list_articles": "показывает статьи и новости",
}
_HTTPS = "Адрес должен начинаться с https:// — без сертификата ассистенты не подключатся."
CADDY_EXAMPLE = "mcp.ваш-домен.ru {\r\n    reverse_proxy 127.0.0.1:8787\r\n}"
SYSTEMD_EXAMPLE = (
    "[Unit]\r\nDescription=MCP-сервер сайта\r\nAfter=network.target\r\n\r\n[Service]\r\n"
    "ExecStart=/usr/bin/node /opt/site-mcp/mcp.mjs\r\nRestart=always\r\nUser=www-data\r\n\r\n"
    "[Install]\r\nWantedBy=multi-user.target"
)


def _steps(lines: list[str]) -> list[str]:
    return [f"{number}. {line}" for number, line in enumerate(lines, 1)]


def _connect(address: str) -> str:
    return f"Подключите адрес {address} в ассистенте. " + " ".join(CONNECT_STEPS)


def _works(address: str) -> str:
    return (
        f"Откройте {address} в браузере. Должна появиться строка «MCP-сервер работает и читает сайт …». "
        "Если сервер пишет, что прочитать сайт не получилось, — в строке сказано почему."
    )


def method_steps(site_url: str, plan_: Plan) -> list[str]:
    """Шаги установки для выбранного способа (без общего пояснения про MCP). site_url — адрес сайта
    (site_base): у сайта в папке и адреса сервера — в этой папке."""
    root = urlparse(site_url)
    site = f"https://{root.netloc}{root.path.rstrip('/')}"
    if plan_.method == PLUGIN:
        address = f"{site}/mcp"
        return _steps([
            "В админке WordPress откройте «Плагины» → «Добавить новый» → «Загрузить плагин».",
            f"Выберите скачанный архив {PLUGIN_ARCHIVE_NAME} — распаковывать его не нужно — и нажмите "
            "«Установить», затем «Активировать».",
            _works(address) + f" Если открылась страница «не найдено», используйте адрес {site}/?site-mcp — "
            "он же написан в списке плагинов под названием плагина.",
            _connect(address),
        ]) + [_HTTPS, "Нужен PHP 7.4 или новее.", "Чтобы отключить сервер, деактивируйте или удалите плагин."]
    if plan_.method == HOSTING:
        address = f"{site}/{PHP_FILE}"
        where = (
            "в папку, где лежит WordPress (рядом с файлом wp-config.php)"
            if plan_.source == "wordpress"
            else "в корень сайта (туда, где лежит главная страница, обычно index.html или index.php)"
        )
        return _steps([
            f"Загрузите файл {PHP_FILE} {where} — через файловый менеджер в панели хостинга или по FTP.",
            _works(address) + " Если вместо строки скачался файл или видно текст программы — хостинг не "
            "запускает PHP, напишите в его поддержку.",
            _connect(address),
        ]) + [_HTTPS, "Нужен PHP 7.4 или новее.", f"Чтобы отключить сервер, удалите {PHP_FILE} с хостинга."]
    if plan_.method == OTHER_HOSTING:
        return _steps([
            f"Загрузите файл {PHP_FILE} на хостинг, где у вас есть другой сайт, — в его корневую папку или в "
            "отдельную папку, например mcp.",
            _works(f"адрес файла (например, https://другой-сайт/{PHP_FILE})") + " Если сайт прочитать не "
            "получилось, а сам сайт открывается, — хостинг не пускает запросы наружу: спросите его поддержку.",
            _connect("этого файла"),
        ]) + [_HTTPS, "Нужен PHP 7.4 или новее.", f"Чтобы отключить сервер, удалите {PHP_FILE} с хостинга."]
    if plan_.method == CLOUDFLARE:
        return _steps([
            "Зарегистрируйтесь на dash.cloudflare.com — это бесплатно, карта не нужна.",
            "В панели откройте раздел Workers (Workers & Pages), создайте новый Worker из шаблона «Hello World» "
            "и нажмите Deploy.",
            f"Нажмите «Edit code», удалите весь код и вставьте содержимое файла {WORKER_FILE}: откройте его "
            "Блокнотом, выделите всё (Ctrl+A), скопируйте (Ctrl+C) и вставьте (Ctrl+V). Нажмите Deploy.",
            "Cloudflare покажет адрес сервера вида https://имя.ваше-имя.workers.dev. " + _works("его"),
            _connect("сервера"),
        ]) + [
            "Бесплатный тариф Cloudflare — до 100 000 запросов в сутки, для сайта этого с запасом.",
            "Чтобы отключить сервер, удалите Worker в панели Cloudflare.",
        ]
    # NODE
    return _steps([
        f"Скопируйте {NODE_FILE} на сервер, например в /opt/site-mcp/. Нужен Node.js 18 или новее.",
        f"Запустите: node {NODE_FILE}. Сервер слушает 127.0.0.1:8787 (другой порт: PORT=9000 node {NODE_FILE}).",
        "Включите https через Caddy — он сам получит сертификат. В файле /etc/caddy/Caddyfile:\r\n"
        + CADDY_EXAMPLE,
        "Чтобы сервер запускался сам, создайте службу /etc/systemd/system/site-mcp.service:\r\n"
        + SYSTEMD_EXAMPLE + "\r\nи выполните: systemctl enable --now site-mcp",
        _works("https://mcp.ваш-домен.ru"),
        _connect("https://mcp.ваш-домен.ru"),
    ]) + [_HTTPS, "Чтобы отключить сервер, остановите службу: systemctl disable --now site-mcp."]


def instruction_text(site_url: str, answers: Answers, plan_: Plan, js_only: bool = False, base: str = "") -> str:
    """ИНСТРУКЦИЯ.txt для MCP-сервера (CRLF — для Блокнота)."""
    lines = [config.MCP_FILE, config.FILE_ABOUT[config.MCP_FILE], ""]
    if answers.platform == "wix":
        lines += [
            f"У сайта на Wix уже есть встроенный MCP-сервер: {wix_mcp_url(site_url)}. Свой сервер нужен, только "
            "если хотите сами решать, что показывать ассистенту.",
            "",
        ]
    if js_only:
        lines += [JS_WARNING, ""]
    lines += method_steps(base or site_base(site_url, _answered_kind(answers)), plan_)
    tools = "; ".join(_TOOL_TEXT[t] for t in tools_for(answers))
    lines += [
        "",
        f"Что умеет сервер: {tools}. Он только читает то, что и так открыто на сайте; ничего не меняет "
        "и не отправляет. Данные всегда свежие: сервер берёт их с сайта в момент запроса.",
    ]
    if plan_.source == "pages":
        lines.append(
            "Если на сайте есть sitemap.xml, сервер найдёт по нему все страницы, иначе — только те, на которые "
            "есть ссылки с главной."
        )
    if plan_.source == "wpapi":
        lines.append(
            "Записи, страницы и товары сервер берёт через открытое API WordPress. Если на сайте его закрыли "
            "(например, плагином безопасности), сервер будет читать страницы сайта."
        )
    if answers.storage == "external" or "booking" in answers.topics or answers.actions:
        lines.append(
            "Свободное время для записи, данные из 1С и других программ и действия за клиента готовый "
            "сервер не умеет — для этого нужна доработка. Проще всего сделать её с нейросетью."
        )
    if plan_.prompts:
        lines += ["", f"В файле {PROMPTS_FILE} — промпты для вашей нейросети: с ними она доделает сервер под ваш сайт."]
    return "\r\n".join(lines)
