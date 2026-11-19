"""Генератор MCP-сервера для сайта (этап 8, docs/TASKS.md).

MCP-сервер — один PHP-файл на хостинге пользователя: ИИ-ассистенты (ChatGPT, Claude…) берут
через него свежие данные сайта, только чтение. Здесь — всё, что не ходит в сеть:
признаки «нужен ли MCP» по уже скачанным страницам, анкета, проверка ответов, выбор шаблона,
сборка mcp.php, промпты для нейросети пользователя и текст инструкции.

Тексты — черновики агента; владелец отдельно их не утверждает, скажет при тесте (2026-11-18).
"""

import json
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from urllib.parse import urljoin, urlparse

from app import config, site_checks

TEMPLATES_DIR = Path(__file__).parent / "mcp_templates"
PHP_FILE = "mcp.php"
PROMPTS_FILE = "ПРОМПТЫ.txt"
SERVER_VERSION = "1.0.0"
RATE_LIMIT_PER_MINUTE = 60  # запросов к mcp.php с одного IP в минуту (решил агент)
MAX_OTHER_CHARS = 500  # поле «Другое» в вопросе 6
MAX_OTHER_LINES = 20

# --- Признаки сайта ---

# Конструкторы: туда нельзя загрузить свою программу. Признаки — адреса их серверов в коде
# страницы или <meta name="generator">.
_CONSTRUCTOR_MARKERS = (
    ("Tilda", (b"tildacdn.", b"tilda.ws/")),
    ("Wix", (b"static.wixstatic.com", b"static.parastorage.com")),
    ("Webflow", (b"data-wf-site=",)),
    ("Shopify", (b"cdn.shopify.com",)),
    ("Squarespace", (b"static1.squarespace.com",)),
)
_GENERATOR_NAMES = ("Tilda", "Wix", "Webflow", "Squarespace", "Craftum", "Flexbe", "Nethouse", "uKit", "Taplink")
_CONSTRUCTOR_HOSTS = (("taplink.cc", "Taplink"), ("taplink.ws", "Taplink"), ("tilda.ws", "Tilda"), ("wixsite.com", "Wix"))
_GENERATOR = re.compile(rb'<meta[^>]+name=["\']generator["\'][^>]*content=["\']([^"\']+)', re.I)
_GENERATOR_REVERSED = re.compile(rb'<meta[^>]+content=["\']([^"\']+)["\'][^>]*name=["\']generator["\']', re.I)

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


def _constructor(main_url: str, body: bytes) -> str:
    host = (urlparse(main_url).hostname or "").lower()
    for suffix, name in _CONSTRUCTOR_HOSTS:
        if host == suffix or host.endswith("." + suffix):
            return name
    head = body[:524288]
    lower = head.lower()
    for name, markers in _CONSTRUCTOR_MARKERS:
        if any(marker in lower for marker in markers):
            return name
    for pattern in (_GENERATOR, _GENERATOR_REVERSED):
        found = pattern.search(head)
        if found:
            generator = found.group(1).decode("utf-8", errors="ignore").lower()
            for name in _GENERATOR_NAMES:
                if name.lower() in generator:
                    return name
    return ""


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
        signals.constructor = _constructor(main.url, main_body)
        if signals.constructor:
            signals.platform = "constructor"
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


# --- Пункт в списке файлов ---

NOT_NEEDED = "Вашему сайту, скорее всего, не нужен: ассистенту нечего на нём искать — нет каталога, статей или записи."
ON_CONSTRUCTOR = "Сайт сделан на {name}: туда нельзя загрузить свою программу, поэтому MCP-сервер поставить не получится."
FOUND = "Нашли на сайте {what}: ассистентам будет что искать."


def offer(signals: Signals) -> tuple[bool, str]:
    """(рекомендуем ли, строка-причина)."""
    if signals.platform == "constructor":
        return False, ON_CONSTRUCTOR.format(name=signals.constructor)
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

QUESTIONS = [
    {
        "id": "platform",
        "text": "Как сделан ваш сайт?",
        "type": "radio",
        "options": [
            ["wordpress", "WordPress"],
            ["constructor", "На конструкторе (Tilda, Wix и т. п.)"],
            ["programmer", "Делал программист"],
            ["self", "Делаю сам или с нейросетью"],
            ["unknown", "Не знаю"],
        ],
    },
    {
        "id": "upload",
        "text": "Можете ли вы загружать файлы на хостинг (по FTP или через файловый менеджер в панели хостинга)?",
        "type": "radio",
        "options": [["yes", "Да"], ["no", "Нет"], ["unknown", "Не знаю"]],
    },
    {
        "id": "topics",
        "text": "О чём ассистент должен уметь рассказывать клиентам?",
        "type": "checkbox",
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
        "text": "Где хранятся товары, услуги или расписание?",
        "type": "radio",
        "show_if": {"topics": ["services", "products", "booking"]},
        "options": [
            ["pages", "Прямо на страницах сайта"],
            ["admin", "В админке сайта"],
            ["external", "В отдельной программе (1С, YCLIENTS, МойСклад, Google-таблица)"],
            ["unknown", "Не знаю"],
        ],
    },
    {
        "id": "actions",
        "text": "Должен ли ассистент что-то делать за клиента: оставить заявку, записать, оформить заказ?",
        "type": "radio",
        "options": [["yes", "Да"], ["no", "Нет"]],
    },
    {
        "id": "hidden",
        "text": "Что ассистенту показывать нельзя?",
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
    {
        "id": "ai",
        "text": "Вы делаете или правите сайт с помощью нейросети (ChatGPT, Claude, Cursor…)?",
        "type": "radio",
        "options": [["yes", "Да"], ["no", "Нет"]],
    },
]
_QUESTION = {q["id"]: q for q in QUESTIONS}


def prefill(signals: Signals) -> dict:
    """Ответы, которые подставляем по найденному: пользователь только подтверждает."""
    answers: dict = {}
    if signals.platform:
        answers["platform"] = signals.platform
    if signals.platform == "constructor":
        answers["upload"] = "no"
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
        lines += [f"- {text}" for _, text in question["options"]]
        if question.get("other"):
            lines.append("- Ещё перечисли адреса страниц или разделов, которые нельзя показывать.")
        parts.append("\n".join(lines))
    return "\n\n".join(parts)


def form(signals: Signals) -> dict:
    """Анкета для страницы: вопросы, подставленные ответы и подписи."""
    return {
        "questions": QUESTIONS,
        "prefill": prefill(signals),
        "ai_note": AI_NOTE,
        "copy_button": COPY_BUTTON,
        "ai_text": ai_questions_text(),
    }


# --- Ответы ---

ANSWER_ERROR = "Ответьте на все вопросы про MCP-сервер."
CANT_HOST = (
    "На вашем сайте MCP-сервер поставить не получится: {why}. Нужен хостинг, на который можно "
    "загрузить свой файл с программой."
)
WHY_CONSTRUCTOR = "конструктор не даёт загрузить на сайт свою программу"
WHY_NO_UPLOAD = "на ваш хостинг нельзя загрузить свой файл"


class McpError(Exception):
    """Ответы не подходят. Текст показывается пользователю."""


@dataclass
class Answers:
    platform: str
    upload: str
    topics: list[str]
    storage: str  # "" — вопрос не показывался
    actions: bool
    hidden: list[str]
    hidden_paths: list[str] = field(default_factory=list)
    ai: bool = False


def _shown(question: dict, raw: dict) -> bool:
    for other, values in question.get("show_if", {}).items():
        given = raw.get(other)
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
    return Answers(
        platform=_choice(raw, "platform"),
        upload=_choice(raw, "upload"),
        topics=_choices(raw, "topics", required=True),
        storage=_choice(raw, "storage") if _shown(_QUESTION["storage"], raw) else "",
        actions=_choice(raw, "actions") == "yes",
        hidden=hidden,
        hidden_paths=hidden_paths(other),
        ai=_choice(raw, "ai") == "yes",
    )


@dataclass
class Plan:
    template: str | None  # wordpress / pages / None — готовый файл не подойдёт
    prompts: bool  # отдать промпты для нейросети пользователя


def plan(answers: Answers) -> Plan:
    """Что получит пользователь (таблица в docs/TASKS.md, этап 8)."""
    can_host = answers.platform != "constructor" and answers.upload != "no"
    if not can_host and not answers.ai:
        why = WHY_CONSTRUCTOR if answers.platform == "constructor" else WHY_NO_UPLOAD
        raise McpError(CANT_HOST.format(why=why))
    if not can_host:
        return Plan(None, True)
    return Plan("wordpress" if answers.platform == "wordpress" else "pages", answers.ai)


# --- Сборка mcp.php ---

def tools_for(answers: Answers) -> list[str]:
    """Инструменты сервера по ответу на вопрос 3. Поиск и страница — всегда."""
    tools = ["search_site", "get_page", "list_pages"]
    if "contacts" in answers.topics:
        tools.append("get_contacts")
    if "products" in answers.topics:
        tools.append("list_products")
    if "articles" in answers.topics:
        tools.append("list_articles")
    return tools


def server_config(site_url: str, answers: Answers) -> dict:
    parsed = urlparse(site_url)
    return {
        "site_url": f"{parsed.scheme}://{parsed.netloc}/",
        "tools": tools_for(answers),
        "topics": answers.topics,
        "hide_account": "account" in answers.hidden,
        "hide_stock": "stock" in answers.hidden,
        "hidden_paths": answers.hidden_paths,
        "allowed_origins": [],
        "rate_limit_per_minute": RATE_LIMIT_PER_MINUTE,
        "server_version": SERVER_VERSION,
        "generated": date.today().isoformat(),
    }


def _php_part(name: str) -> str:
    """Файл шаблона без открывающего <?php — части склеиваются в один файл."""
    return re.sub(r"^<\?php\s*\n", "", _template(name), count=1)


def _template(name: str) -> str:
    """Текст шаблона с переносами LF: git на Windows может отдать файл с CRLF."""
    return (TEMPLATES_DIR / name).read_text(encoding="utf-8").replace("\r\n", "\n")


def render_php(template: str, server: dict) -> str:
    """Один файл mcp.php: настройки + чтение данных сайта + протокол MCP.

    Настройки — JSON внутри nowdoc (<<<'JSON'): PHP ничего в нём не подставляет и не выполняет,
    поэтому адреса из анкеты не могут стать кодом.
    """
    settings = json.dumps(server, ensure_ascii=False, indent=4)
    if re.search(r"^\s*JSON\b", settings, re.M):  # не бывает: строки JSON в кавычках
        raise ValueError("Настройки ломают nowdoc")
    head = _template("header.php")
    head = head.replace("%SITE%", server["site_url"]).replace("%DATE%", server["generated"])
    head = head.replace("%SETTINGS%", settings)
    return head + "\n" + _php_part(f"{template}.php") + "\n" + _php_part("core.php")


# --- Промпты для нейросети пользователя ---

_TOPIC_TEXT = {option[0]: option[1].lower() for option in _QUESTION["topics"]["options"]}
# Фраза промпта 1 о том, где лежат данные. Вопрос 4 скрыт (нет товаров, услуг и записи) — фразы нет.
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


def prompts_text(site_url: str, answers: Answers, plan_: Plan) -> str:
    """ПРОМПТЫ.txt: что по очереди отправить своей нейросети вместе с проектом и mcp.php."""
    topics = ", ".join(_TOPIC_TEXT[t] for t in answers.topics)
    hidden = ", ".join(_HIDDEN_TEXT[h] for h in answers.hidden)
    if answers.hidden_paths:
        hidden += ", страницы " + ", ".join(answers.hidden_paths)
    storage = _STORAGE_TEXT[answers.storage]
    base = (
        "В архиве есть заготовка mcp.php — рабочий MCP-сервер, который читает страницы сайта."
        if plan_.template
        else "В архиве есть заготовка mcp.php — пример MCP-сервера на PHP. Мой хостинг PHP-файлы, "
        "скорее всего, не запускает, поэтому её нужно перенести на то, что у меня есть."
    )
    parts = [
        "Как пользоваться: откройте проект сайта в своей нейросети (ChatGPT, Claude, Cursor…), "
        "приложите файл mcp.php из архива и отправляйте промпты по одному, дожидаясь ответа.",
        "",
        "=== Промпт 1 — разобраться ===",
        f"Я хочу сделать MCP-сервер для своего сайта {site_url}, чтобы ИИ-ассистенты (ChatGPT, Claude) "
        f"могли брать с него свежие данные. {base} Посмотри мой проект и найди, где хранится то, о чём "
        f"ассистент должен рассказывать: {topics}.{storage} "
        "Ничего пока не меняй, просто расскажи, что нашёл и как MCP-сервер сможет это читать.",
        "",
        "=== Промпт 2 — сделать ===",
        (
            "Проверь, что инструменты mcp.php находят на страницах всё, о чём ассистент должен "
            "рассказывать, и доработай, если чего-то не хватает: например, добавь отдельный инструмент "
            "для услуг с ценами."
            if answers.storage in ("pages", "")
            else "Доработай mcp.php так, чтобы его инструменты брали данные прямо оттуда, где они "
            "хранятся, а не со страниц сайта."
        )
        + " Протокол MCP в заготовке уже сделан, меняй только части с данными. "
        "Сервер должен работать по адресу вида https://мой-сайт/mcp.php (или другому, если у меня "
        "не PHP — тогда перепиши под мой хостинг, сохранив протокол: Streamable HTTP, версии "
        "2026-07-28 и 2025-11-25).",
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
        "Проверь mcp.php на безопасность: он открыт всему интернету без пароля. Он не должен отдавать "
        f"{hidden}, пароли, ключи и настройки сайта. Все запросы к базе — только на чтение"
        + (" (кроме инструментов для заявок)" if answers.actions else "")
        + ". Проверь, что есть ограничение частоты запросов и что сервер не ходит на чужие сайты по "
        "адресам из запроса. Напиши, как проверить сервер программой MCP Inspector.",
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


def instruction_text(site_url: str, answers: Answers, plan_: Plan) -> str:
    """Раздел инструкции про MCP-сервер (CRLF — для Блокнота)."""
    root = urlparse(site_url)
    address = f"https://{root.netloc}/{PHP_FILE}"
    lines = [config.MCP_FILE, config.FILE_ABOUT[config.MCP_FILE], ""]
    if plan_.template:
        where = (
            "в папку, где лежит WordPress (рядом с файлом wp-config.php)"
            if plan_.template == "wordpress"
            else "в корень сайта (туда, где лежит главная страница, обычно index.html или index.php)"
        )
        tools = "; ".join(_TOOL_TEXT[t] for t in tools_for(answers))
        lines += [
            f"1. Загрузите файл {PHP_FILE} {where} — по FTP или через файловый менеджер в панели хостинга.",
            f"2. Откройте в браузере {address}. Должна появиться строка «MCP-сервер сайта работает». "
            "Если вместо неё скачался файл или видно текст программы — хостинг не запускает PHP, "
            "напишите в его поддержку.",
            "3. Подключите этот адрес в ассистенте. ChatGPT: в настройках найдите раздел приложений "
            "или коннекторов и добавьте свой по адресу выше (нужен платный тариф). Claude: в настройках "
            "откройте «Коннекторы» и добавьте свой коннектор по этому адресу.",
            "Адрес должен начинаться с https:// — без сертификата ассистенты не подключатся.",
            "Нужен PHP 7.4 или новее.",
            "",
            f"Что умеет сервер: {tools}. Он только читает то, что и так открыто на сайте; ничего не меняет "
            "и не отправляет. Данные всегда свежие: сервер берёт их с сайта в момент запроса.",
        ]
        if plan_.template == "pages":
            lines.append("Если на сайте есть sitemap.xml, сервер найдёт по нему все страницы, иначе — только те, на которые есть ссылки с главной.")
        if answers.storage == "external" or "booking" in answers.topics or answers.actions:
            lines.append(
                "Свободное время для записи, данные из 1С и других программ и действия за клиента готовый "
                "файл не умеет — для этого нужна доработка. Проще всего сделать её с нейросетью."
            )
        lines.append(f"Чтобы отключить сервер, удалите {PHP_FILE} с хостинга.")
    if plan_.prompts:
        if plan_.template:
            lines.append("")
        lines.append(
            f"В файле {PROMPTS_FILE} — промпты для вашей нейросети: с ними она доделает {PHP_FILE} под ваш сайт."
        )
    return "\r\n".join(lines)
