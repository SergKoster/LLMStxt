"""Проверки сайта и llms.txt по уже скачанным ответам. В сеть этот модуль не ходит.

Каждая проверка возвращает Advice (проблема найдена) или None. Тексты советов — черновик
агента, утверждает владелец (docs/TASKS.md, 3.3.6).
"""

import base64
import json
import math
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import urldefrag, urljoin, urlparse

# Меньше стольких символов видимого текста при заготовке под JS-приложение — «страница пустая без JS».
EMPTY_TEXT_CHARS = 200

# id контейнеров, в которые JS-фреймворки (React, Vue, Next, Nuxt, Gatsby…) рисуют сайт
_JS_MOUNT_IDS = {"root", "app", "__next", "__nuxt", "___gatsby", "svelte"}

# Расширения ссылок, которые ведут на файлы, а не на страницы
_FILE_EXTENSIONS = (
    ".pdf", ".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg", ".ico", ".zip", ".rar", ".7z",
    ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".mp3", ".mp4", ".avi", ".mov", ".xml",
    ".txt", ".json", ".css", ".js", ".exe", ".apk", ".dmg",
)

# Роботы, для которых проверяем запрет в robots.txt: имена, по которым робот ищет свою группу
_SEARCH_ROBOTS = (("*",), ("googlebot",), ("yandexbot", "yandex"))


# Группы советов (решение владельца 2026-11-13, docs/TASKS.md, 4.2):
# «важное» — сервис проверяет надёжно и ошибка очевидна;
# «возможное» — сервис это видит, но владелец сайта мог сделать так нарочно.
IMPORTANT = "important"
POSSIBLE = "possible"


@dataclass
class Advice:
    """Найденная проблема: короткая строка и разворачиваемое «что сделать»."""

    title: str
    details: list[str]
    code: str = ""  # готовая строка для вставки, если есть
    group: str = IMPORTANT
    # Что попросить у нейросети, если у совета есть особая просьба (этап 9.4); иначе — общая
    # «найди причину и исправь». Само поле в ответ не уходит: из него собирается ai_prompt.
    ai_task: str = ""
    ai_prompt: str = ""  # готовый текст для нейросети пользователя; пусто — кнопки нет


@dataclass
class Page:
    """Разобранная HTML-страница."""

    url: str
    status: int
    title: str | None = None  # None — тега нет
    description: str | None = None
    has_viewport: bool = False
    robots_meta: list[str] = field(default_factory=list)  # content у meta robots/googlebot/yandex
    links: list[str] = field(default_factory=list)  # href как есть
    text_chars: int = 0  # видимый текст без пробелов
    has_scripts: bool = False
    has_js_mount: bool = False  # есть контейнер под JS-приложение
    scripts: list[str] = field(default_factory=list)  # src подключённых JS-файлов, как есть
    inline_scripts: list[str] = field(default_factory=list)  # текст встроенных <script>
    meta: dict[str, str] = field(default_factory=dict)  # og:* и twitter:* → content (первый)
    visible_text: str = ""  # видимый текст без <pre>/<code> (примеры кода — не ошибки сайта)
    schema_types: set[str] = field(default_factory=set)  # типы schema.org из JSON-LD и itemtype
    frames: list[str] = field(default_factory=list)  # src у <iframe>, как есть


class _Parser(HTMLParser):
    _HIDDEN = {"script", "style", "noscript", "template", "head", "svg"}
    _CODE = {"pre", "code", "samp", "kbd", "textarea"}
    MAX_VISIBLE_CHARS = 300_000

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.page = Page(url="", status=200)
        self._hidden_depth = 0
        self._in_title = False
        self._title: list[str] = []
        self._script: list[str] | None = None  # текст встроенного скрипта, пока он не закрыт
        self._script_is_jsonld = False
        self._code_depth = 0
        self._visible: list[str] = []
        self._visible_chars = 0

    def handle_starttag(self, tag, attrs):
        attrs = {name.lower(): (value or "") for name, value in attrs}
        if tag == "script":
            self.page.has_scripts = True
            if attrs.get("src", "").strip():
                self.page.scripts.append(attrs["src"].strip())
            else:
                self._script = []
                self._script_is_jsonld = attrs.get("type", "").strip().lower() == "application/ld+json"
        if tag == "iframe" and attrs.get("src", "").strip():
            self.page.frames.append(attrs["src"].strip())
        if attrs.get("itemtype"):  # микроразметка: itemtype="https://schema.org/Product"
            for item in attrs["itemtype"].split():
                self.page.schema_types.add(item.rstrip("/").rsplit("/", 1)[-1])
        if attrs.get("id", "").strip().lower() in _JS_MOUNT_IDS:
            self.page.has_js_mount = True
        if tag == "body":  # </head> можно не писать — с <body> текст точно видимый
            self._hidden_depth = 0
        if tag == "title" and self.page.title is None:
            self._in_title = True
        elif tag == "meta":
            name = attrs.get("name", "").strip().lower()
            content = attrs.get("content", "")
            if name == "description" and self.page.description is None:
                self.page.description = content.strip()
            elif name == "viewport":
                self.page.has_viewport = True
            elif name in ("robots", "googlebot", "yandex"):
                self.page.robots_meta.append(content.lower())
            # Теги превью: og:* пишут в property, twitter:* — в name, но часто путают
            key = (attrs.get("property") or name).strip().lower()
            if key.startswith(("og:", "twitter:")) and key not in self.page.meta:
                self.page.meta[key] = content.strip()
        elif tag == "a" and attrs.get("href"):
            self.page.links.append(attrs["href"].strip())
        if tag in self._HIDDEN:
            self._hidden_depth += 1
        if tag in self._CODE:
            self._code_depth += 1

    def handle_endtag(self, tag):
        if tag == "script" and self._script is not None:
            text = "".join(self._script)
            self.page.inline_scripts.append(text)
            if self._script_is_jsonld:
                self.page.schema_types.update(jsonld_types(text))
            self._script = None
        if tag == "title" and self._in_title:
            self._in_title = False
            self.page.title = " ".join("".join(self._title).split())
        if tag in self._HIDDEN and self._hidden_depth:
            self._hidden_depth -= 1
        if tag in self._CODE and self._code_depth:
            self._code_depth -= 1

    def handle_data(self, data):
        if self._script is not None:
            self._script.append(data)
        if self._in_title:
            self._title.append(data)
        elif not self._hidden_depth:
            self.page.text_chars += len("".join(data.split()))
            if not self._code_depth and self._visible_chars < self.MAX_VISIBLE_CHARS:
                self._visible.append(data)
                self._visible_chars += len(data)


def jsonld_types(text: str) -> set[str]:
    """Все "@type" из блока JSON-LD, включая вложенные (@graph, offers…). Сломанный JSON — пусто."""
    try:
        data = json.loads(text)
    except ValueError:
        return set()
    found: set[str] = set()
    stack = [data]
    while stack and len(found) < 100:
        item = stack.pop()
        if isinstance(item, dict):
            kind = item.get("@type")
            for name in kind if isinstance(kind, list) else [kind]:
                if isinstance(name, str):
                    found.add(name.rsplit("/", 1)[-1])
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return found


def parse_page(url: str, status: int, body: bytes) -> Page:
    parser = _Parser()
    try:
        parser.feed(body.decode("utf-8", errors="replace"))
        parser.close()
    except Exception:  # сломанный HTML — берём, что успели разобрать
        pass
    if parser._in_title:  # тег title не закрыт
        parser.page.title = " ".join("".join(parser._title).split())
    page = parser.page
    page.url, page.status = url, status
    page.visible_text = " ".join(" ".join(parser._visible).split())
    return page


def same_site_scripts(pages: list[Page], limit: int) -> list[str]:
    """Полные адреса JS-файлов этого же сайта со страниц (сначала с главной), без повторов.

    Чужие скрипты (счётчики, виджеты) не берём: ключ в них — не ключ владельца сайта.
    """
    result: list[str] = []
    for page in pages:
        host = urlparse(page.url).hostname or ""
        for src in page.scripts:
            url = urldefrag(urljoin(page.url, src)).url
            parsed = urlparse(url)
            if parsed.scheme in ("http", "https") and _same_site(parsed.hostname or "", host) and url not in result:
                result.append(url)
                if len(result) >= limit:
                    return result
    return result


def looks_empty(body: bytes) -> bool:
    """Текста на странице нет совсем, или почти нет, а сайт рисует JS-приложение.

    Общее правило для анализа (совет «пустая без скриптов») и для probe (ошибка NO_TEXT).
    """
    return page_looks_empty(parse_page("", 200, body))


def page_looks_empty(page: "Page") -> bool:
    """То же, что looks_empty, для уже разобранной страницы."""
    return page.text_chars == 0 or (page.text_chars < EMPTY_TEXT_CHARS and page.has_js_mount)


def _same_site(host_a: str, host_b: str) -> bool:
    strip = lambda host: host.lower().removeprefix("www.")  # noqa: E731
    return strip(host_a) == strip(host_b)


def internal_links(page: Page, limit: int) -> list[str]:
    """Ссылки со страницы на этот же сайт: без якорей, файлов и повторов, не больше limit."""
    base = urlparse(page.url)
    seen = {urldefrag(page.url).url.rstrip("/")}
    result = []
    for href in page.links:
        url = urldefrag(urljoin(page.url, href)).url
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            continue
        if not _same_site(parsed.hostname, base.hostname or ""):
            continue
        if parsed.path.lower().endswith(_FILE_EXTENSIONS):
            continue
        key = url.rstrip("/")
        if key in seen:
            continue
        seen.add(key)
        result.append(url)
        if len(result) >= limit:
            break
    return result


# --- Формат llms.txt (правила — docs/RESEARCH.md, раздел 2; смягчены по решению владельца 2026-11-12) ---

# Начало пункта со ссылкой. Что после ссылки (`: описание`, ` - описание`) — не проверяем.
_LINK_ITEM = re.compile(r"^[-*] \[[^\]]+\]\(https?://[^\s)]+\)")


def llms_txt_is_standard(body: bytes) -> bool:
    """Файл сделан по стандарту llmstxt.org — проверяем только основу.

    UTF-8; первая строка — заголовок `# `, и он единственный; пункт списка, который начинается
    со ссылки (`- [`), начинается с правильной ссылки `- [текст](http(s)://…)`.
    Подзаголовки `###` и пункты без ссылки разрешены: так пишут хорошие ручные файлы
    (react.dev, docs.stripe.com). Строки внутри блоков кода ``` не проверяются.
    """
    try:
        text = body.decode("utf-8").lstrip("﻿")  # BOM в начале файла
    except UnicodeDecodeError:
        return False
    meaningful = []
    in_code = False
    for line in text.splitlines():
        line = line.rstrip()
        if line.lstrip().startswith("```"):
            in_code = not in_code
            continue
        if line.strip() and not in_code:
            meaningful.append(line)
    if not meaningful or not meaningful[0].startswith("# "):
        return False
    if sum(1 for line in meaningful if line.startswith("# ")) != 1:
        return False
    for line in meaningful:
        if line.startswith(("- [", "* [")) and not _LINK_ITEM.match(line):
            return False
    return True


# --- Советы по сайту (проверки 1, 2, 5, 6, 7, 8 из docs/RESEARCH.md, раздел 4) ---


def _forbids_index(robots_content: str) -> bool:
    words = set(re.split(r"[\s,:]+", robots_content.lower()))  # и «googlebot: noindex»
    return bool(words & {"noindex", "none"})


def parse_robots(text: str) -> dict[str, list[tuple[bool, str]]]:
    """robots.txt → {имя робота в нижнем регистре: [(разрешено?, шаблон пути)]}.

    Свой разбор вместо urllib.robotparser: тот не понимает `*` и `$` в путях и считает
    `Disallow: /?` запретом всего сайта (так ложно «закрывались» lenta.ru и gosuslugi.ru).
    """
    groups: dict[str, list[tuple[bool, str]]] = {}
    agents: list[str] = []
    rules_started = False
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if ":" not in line:
            continue
        key, value = (part.strip() for part in line.split(":", 1))
        key = key.lower()
        if key == "user-agent":
            if rules_started:  # после правил начинается новая группа
                agents, rules_started = [], False
            agents.append(value.lower())
            groups.setdefault(value.lower(), [])
        elif key in ("allow", "disallow") and agents:
            rules_started = True
            for agent in agents:
                groups[agent].append((key == "allow", value))
    return groups


def robots_sitemaps(text: str) -> list[str]:
    """Адреса карт сайта из строк «Sitemap: …» в robots.txt (строка действует вне групп)."""
    result = []
    for line in text.splitlines():
        key, _, value = line.split("#", 1)[0].partition(":")
        value = value.strip()
        if key.strip().lower() == "sitemap" and value.startswith(("http://", "https://")) and value not in result:
            result.append(value)
    return result


def looks_like_sitemap(url: str, body: bytes) -> bool:
    """Это карта сайта: XML с <urlset> или <sitemapindex>, или сжатый файл .gz по адресу из robots.txt."""
    if url.lower().split("?", 1)[0].endswith(".gz"):
        return body[:2] == b"\x1f\x8b"
    head = body[:4096].lower()
    return b"<urlset" in head or b"<sitemapindex" in head


def _rule_matches(pattern: str, path: str) -> bool:
    regex = re.escape(pattern).replace(r"\*", ".*")
    if regex.endswith(r"\$"):
        regex = regex[:-2] + "$"
    return re.match(regex, path) is not None


def robots_allows(groups: dict[str, list[tuple[bool, str]]], names: tuple[str, ...], path: str) -> bool:
    """Пускает ли robots.txt робота на path — по правилам Google и Яндекса.

    Берётся группа с именем робота, иначе `*`. Из подходящих правил побеждает самое длинное,
    при равной длине — Allow. Пустой `Disallow:` ничего не запрещает.
    """
    rules = next((groups[name] for name in names if name in groups), groups.get("*", []))
    best: tuple[int, bool] | None = None
    for allow, pattern in rules:
        if not pattern or not _rule_matches(pattern, path):
            continue
        candidate = (len(pattern), allow)
        if best is None or candidate > best:  # длиннее, а при равенстве True (Allow) больше False
            best = candidate
    return best is None or best[1]


def check_closed_in_robots(robots_txt: str | None) -> Advice | None:
    """1а. robots.txt закрывает весь сайт для всех роботов, Google или Яндекса. Важное."""
    if robots_txt is None:
        return None
    groups = parse_robots(robots_txt)
    if all(robots_allows(groups, names, "/") for names in _SEARCH_ROBOTS):
        return None
    return Advice(
        "Сайт закрыт от поисковиков",
        [
            "Файл robots.txt запрещает поисковикам обходить сайт (строка «Disallow: /»). "
            "Уберите её или оставьте запрет только для служебных разделов."
        ],
    )


def check_noindex(main: Page, headers: dict[str, str]) -> Advice | None:
    """1б. Запрет на показ в поиске (noindex) на главной или в заголовке ответа.

    Возможное: так нарочно закрывают тестовую копию или закрытый сайт.
    """
    details = []
    if any(_forbids_index(content) for content in main.robots_meta):
        details.append(
            'На главной странице стоит запрет на попадание в поиск: <meta name="robots" content="noindex">. '
            "Удалите этот тег. В WordPress: «Настройки» → «Чтение» → снимите галочку "
            "«Попросить поисковые системы не индексировать сайт»."
        )
    if _forbids_index(headers.get("x-robots-tag", "")):
        details.append(
            "Сервер отдаёт заголовок X-Robots-Tag: noindex — он запрещает показывать сайт в поиске. "
            "Уберите его в настройках хостинга или попросите разработчика либо нейросеть, с которой "
            "делаете сайт."
        )
    if not details:
        return None
    return Advice("Главная страница скрыта от поиска", details, group=POSSIBLE)


def check_https(https_state: str) -> Advice | None:
    """2а. Нет HTTPS или сертификат с ошибкой. https_state: ok / none / bad_certificate."""
    if https_state == "none":
        return Advice(
            "Сайт не открывается по защищённому адресу https://",
            [
                "Браузеры помечают такие сайты как «Не защищено», и посетители уходят. "
                "Включите HTTPS в панели хостинга — у большинства хостингов бесплатный сертификат "
                "подключается одной кнопкой (Let's Encrypt)."
            ],
        )
    if https_state == "bad_certificate":
        return Advice(
            "Сертификат https:// не проходит проверку",
            [
                "Сертификат сайта устарел или выписан на другой адрес, поэтому браузер показывает "
                "предупреждение об опасности. Продлите или перевыпустите сертификат в панели хостинга."
            ],
        )
    return None


def check_broken_pages(pages: list[Page]) -> Advice | None:
    """2б. Ссылки с главной ведут на страницы с ошибкой (404/410/5xx)."""
    broken = [page.url for page in pages if page.status in (404, 410) or page.status >= 500]
    if not broken:
        return None
    return Advice(
        "Часть страниц открывается с ошибкой",
        ["Ссылки с главной ведут на страницы, которые не открываются. Исправьте ссылки или верните страницы:"]
        + broken,
    )


def check_empty_without_js(main_body: bytes) -> Advice | None:
    """5. Без скриптов на главной почти нет текста."""
    if not looks_empty(main_body):
        return None
    return Advice(
        "ИИ-ассистенты не видят текст сайта",
        [
            "Текст сайта появляется только после работы скриптов в браузере. Большинство ИИ-ассистентов "
            "и часть поисковиков читают сайт без скриптов — для них страница почти пустая. Поэтому и "
            "файлы llms.txt, llms-full.txt и карта сайта получатся почти пустыми.",
            "Что сделать: включите предварительную отрисовку страниц (pre-rendering или SSR), чтобы "
            "текст был в коде страницы сразу. Если делаете сайт с нейросетью — попросите её об этом, "
            "если сайт делал разработчик — его.",
        ],
        # Важное (решение владельца 2026-11-19, этап 9): проверка надёжная, а ИИ-ассистенты такой
        # сайт не видят вовсе
        ai_task=(
            "Без JavaScript на страницах моего сайта почти нет текста. Включи предварительную отрисовку "
            "страниц (pre-rendering или SSR — что проще для моего проекта), чтобы в HTML каждой страницы "
            "сразу были её текст, заголовок и описание, а ссылки между страницами были обычными "
            "тегами <a href>. Внешний вид и работу сайта не меняй."
        ),
    )


VIEWPORT_TAG = '<meta name="viewport" content="width=device-width, initial-scale=1">'


def check_viewport(main: Page) -> Advice | None:
    """6. Нет строки для телефонов."""
    if main.has_viewport:
        return None
    return Advice(
        "Сайт не настроен для телефонов",
        [
            "В коде страницы нет строки viewport, поэтому на телефоне сайт показывается мелко, "
            "как уменьшенная копия компьютерной версии. Добавьте эту строку внутрь <head>:"
        ],
        code=VIEWPORT_TAG,
        group=POSSIBLE,  # проверка отключена (решение владельца 2026-11-13: не возвращать)
    )


def _widespread(bad: list[str], pages: list[Page]) -> bool:
    """Проблема стоит совета: она на главной или хотя бы на половине страниц.

    Иначе у большого сайта всегда найдётся пара служебных страниц без описания — это мелочь.
    """
    return bool(bad) and (pages[0].url in bad or len(bad) * 2 >= len(pages))


def check_titles(pages: list[Page]) -> Advice | None:
    """7. Нет заголовка или описания, или заголовки одинаковые на разных страницах.

    pages[0] — главная; страницы-дубли (тот же текст по другому адресу) убирает вызывающий.
    """
    html_pages = [page for page in pages if page.status == 200]
    if not html_pages:
        return None
    no_title = [page.url for page in html_pages if not page.title]
    no_description = [page.url for page in html_pages if not page.description]
    by_title: dict[str, list[str]] = {}
    for page in html_pages:
        if page.title:
            by_title.setdefault(page.title, []).append(page.url)
    same = [url for urls in by_title.values() if len(urls) > 1 for url in urls]

    details = []
    if _widespread(no_title, html_pages):
        details.append(f"Нет заголовка (тег title) — страниц: {len(no_title)}. Это название сайта в поиске.")
    if _widespread(no_description, html_pages):
        details.append(
            f"Нет описания (meta description) — страниц: {len(no_description)}. "
            "Это подпись под ссылкой в поиске."
        )
    if _widespread(same, html_pages):
        details.append(f"Одинаковый заголовок у {len(same)} страниц — в поиске их не отличить.")
    if not details:
        return None
    details.append(
        "Задайте каждой странице свой заголовок и короткое описание. В конструкторах сайтов это "
        "обычно настройки SEO страницы."
    )
    # Возможное: иногда страницы служебные и в поиск не нужны
    return Advice("Нет заголовка или описания для поиска", details, group=POSSIBLE)


def check_not_found(status_of_missing_page: int | None) -> Advice | None:
    """8. Несуществующий адрес отвечает 200 вместо 404."""
    if status_of_missing_page != 200:
        return None
    return Advice(
        "Несуществующие страницы не отвечают ошибкой 404",
        [
            "Мы открыли адрес, которого на сайте нет, и сайт ответил как обычной страницей. "
            "Поисковики могут принять такие адреса за настоящие страницы. Настройте ответ 404 "
            "для несуществующих страниц в панели хостинга или попросите разработчика либо нейросеть, "
            "с которой делаете сайт."
        ],
        group=POSSIBLE,  # так нарочно настраивают одностраничные приложения на JS
        ai_task=(
            "Сделай так, чтобы адреса, которых на сайте нет, отвечали кодом 404, а не главной страницей. "
            "Если сайт — одностраничное приложение, настрой хостинг (например, файл _redirects, "
            "vercel.json или netlify.toml) так, чтобы настоящие страницы открывались как раньше."
        ),
    )


# --- Этап 5.1: секретные ключи и служебные файлы в открытом доступе ---
#
# Правила (docs/TASKS.md, 5.1): сам ключ нигде не показываем и не сохраняем — ни в ответе API,
# ни в логах; находка — только вид ключа и где он. Публичные по задумке ключи (Firebase `AIza…`,
# Supabase `anon`, Stripe `pk_…`) — не ошибка, их шаблоны сюда не попадают.


@dataclass
class KeyKind:
    name: str  # как называем ключ пользователю
    revoke: str  # где его отозвать — продолжение фразы «отзовите этот ключ …»
    pattern: re.Pattern


# Только секретные ключи с узнаваемым началом — чтобы не было ложных срабатываний
# (список выбрал агент по ответу 5 владельца). Границы (?<![\w-]) / (?![\w-]) — ключ не
# кусок более длинного слова.
KEY_KINDS = (
    KeyKind("OpenAI", "в личном кабинете OpenAI",
            re.compile(r"(?<![\w-])sk-(?:proj|svcacct|admin)-[A-Za-z0-9_-]{40,}|(?<![\w-])sk-[A-Za-z0-9]{20}T3BlbkFJ[A-Za-z0-9]{20}")),
    KeyKind("Anthropic (Claude)", "в личном кабинете Anthropic",
            re.compile(r"(?<![\w-])sk-ant-[a-z]+\d*-[A-Za-z0-9_-]{40,}")),
    KeyKind("Stripe", "в личном кабинете Stripe", re.compile(r"(?<![\w-])(?:sk|rk)_live_[A-Za-z0-9]{20,}")),
    KeyKind("Amazon Web Services", "в личном кабинете Amazon Web Services (раздел IAM)",
            re.compile(r"(?<![A-Z0-9])AKIA[0-9A-Z]{16}(?![A-Z0-9])")),
    KeyKind("GitHub", "в настройках GitHub (Settings → Developer settings)",
            re.compile(r"(?<![\w-])(?:ghp_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{60,})")),
    KeyKind("бота Telegram", "у @BotFather в Telegram (команда /revoke)",
            re.compile(r"(?<![\w:-])\d{8,10}:AA[A-Za-z0-9_-]{33}(?![\w-])")),
    KeyKind("Slack", "в настройках приложения Slack", re.compile(r"(?<![\w-])xox[bp]-[0-9A-Za-z-]{20,}")),
    KeyKind("SendGrid", "в личном кабинете SendGrid",
            re.compile(r"(?<![\w-])SG\.[A-Za-z0-9_-]{22}\.[A-Za-z0-9_-]{43}(?![\w-])")),
    KeyKind("приватный ключ", "там, где он был выпущен (сертификат, сервисный аккаунт Google и т. п.)",
            re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |ENCRYPTED )?PRIVATE KEY-----")),
)
SERVICE_ROLE = KeyKind("Supabase (service_role)", "в настройках проекта Supabase (Settings → API)", re.compile(
    r"(?<![\w-])eyJ[A-Za-z0-9_-]{10,}\.(eyJ[A-Za-z0-9_-]{10,})\.[A-Za-z0-9_-]{10,}"))

MIN_DISTINCT_CHARS = 10  # «sk-proj-xxxxxxxx…» в документации — пример, а не ключ


def _looks_random(secret: str) -> bool:
    return len(set(secret)) >= MIN_DISTINCT_CHARS


def _is_service_role(payload: str) -> bool:
    """В JWT роль service_role — полный доступ к базе Supabase в обход всех правил."""
    try:
        data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (ValueError, UnicodeDecodeError):
        return False
    return isinstance(data, dict) and data.get("role") == "service_role"


def find_secret_keys(text: str) -> list[KeyKind]:
    """Виды секретных ключей, найденных в тексте скрипта. Сами ключи не возвращаются."""
    found = []
    for kind in KEY_KINDS:
        if any(_looks_random(match.group()) for match in kind.pattern.finditer(text)):
            found.append(kind)
    if any(_is_service_role(match.group(1)) for match in SERVICE_ROLE.pattern.finditer(text)):
        found.append(SERVICE_ROLE)
    return found


def check_secret_keys(findings: list[tuple[KeyKind, str]]) -> Advice | None:
    """Секретный ключ виден в коде сайта. findings — (вид ключа, адрес файла или страницы)."""
    if not findings:
        return None
    details = [
        f"В коде сайта найден секретный ключ {kind.name} (файл {where}). Его может найти любой "
        "посетитель и пользоваться сервисом от вашего имени — например, за ваш счёт."
        for kind, where in findings
    ]
    revoke = []
    for kind, _ in findings:
        if kind.revoke not in revoke:
            revoke.append(kind.revoke)
    details.append(
        f"Что сделать: отзовите этот ключ и выпустите новый — {'; '.join(revoke)}. Новый ключ храните "
        "только на сервере, а не в коде страницы. Если сайт сделан через конструктор или ИИ, "
        "попросите его «перенести ключ на сервер»."
    )
    return Advice(
        "Секретный ключ виден в коде сайта",
        details,
        ai_task=(
            "Перенеси этот ключ из кода страницы на сервер (в серверную функцию), чтобы браузер его не "
            "видел. Сам ключ я отзову и выпущу новый — скажи, куда потом вписать новый ключ."
        ),
    )


_ENV_LINE = re.compile(r"^\s*(?:export\s+)?[A-Za-z_][A-Za-z0-9_]*\s*=", re.MULTILINE)
_GIT_HEAD = re.compile(rb"^(?:ref: refs/|[0-9a-f]{40}\s*$)")


def is_env_file(body: bytes) -> bool:
    """Ответ похож на настоящий .env: не HTML и есть строки вида ИМЯ=значение.

    Сайты, которые на любой адрес отдают главную, сюда не попадают — у них HTML.
    """
    head = body[:4096].lstrip().lower()
    if not head or head.startswith((b"<", b"{")):
        return False
    return bool(_ENV_LINE.search(body[:4096].decode("utf-8", errors="ignore")))


def is_git_head(body: bytes) -> bool:
    """Ответ похож на настоящий .git/HEAD: «ref: refs/heads/…» или хеш коммита."""
    return bool(_GIT_HEAD.match(body[:200].strip()))


def is_svn_db(body: bytes) -> bool:
    """.svn/wc.db — база SQLite с описанием всех файлов сайта."""
    return body.startswith(b"SQLite format 3\x00")


_PHPINFO_TITLE = re.compile(rb"<title>\s*PHP [\d.]+[^<]*phpinfo\(\)\s*</title>", re.IGNORECASE)
_PHPINFO_OLD_TITLE = re.compile(rb"<title>\s*phpinfo\(\)\s*</title>", re.IGNORECASE)
_PHP_VERSION_HEADING = re.compile(rb"PHP Version \d+\.\d+")


def is_phpinfo(body: bytes) -> bool:
    """Страница phpinfo().

    Новые версии PHP пишут заголовок «PHP 8.x.y - phpinfo()», старые (5.x и раньше) — просто
    «phpinfo()», а версию — строкой «PHP Version 5.2.6» на странице.
    """
    if _PHPINFO_TITLE.search(body):
        return True
    return bool(_PHPINFO_OLD_TITLE.search(body) and _PHP_VERSION_HEADING.search(body))


def is_server_status(body: bytes) -> bool:
    """Страница состояния Apache (mod_status)."""
    return b"Apache Server Status for" in body


def is_zip(body: bytes) -> bool:
    return body.startswith(b"PK\x03\x04")


_SQL_DUMP = re.compile(
    rb"^(?:-- MySQL dump|-- MariaDB dump|-- PostgreSQL database dump|-- phpMyAdmin SQL Dump|"
    rb"CREATE TABLE|INSERT INTO|DROP TABLE|SET NAMES|/\*!40)",
    re.MULTILINE | re.IGNORECASE,
)


def is_sql_dump(body: bytes) -> bool:
    """Копия базы данных: строки, с которых начинаются дампы MySQL/PostgreSQL."""
    head = body[:16384]
    return not head.lstrip().startswith(b"<") and bool(_SQL_DUMP.search(head))


_PHP_LOG_LINE = re.compile(
    rb"^\[[^\]\n]{5,40}\] PHP (?:Warning|Notice|Fatal error|Parse error|Deprecated|Stack trace)", re.MULTILINE
)


def is_php_log(body: bytes) -> bool:
    """Журнал ошибок PHP (wp-content/debug.log): строки «[дата] PHP Warning: …»."""
    return bool(_PHP_LOG_LINE.search(body[:16384]))


@dataclass(frozen=True)
class ServiceFile:
    """Файл, который не должен быть открыт всем. Проверяем по признаку «настоящий файл»."""

    path: str  # что запрашиваем
    shown: str  # какой адрес показываем пользователю
    sentence: str  # «По адресу {адрес} …»
    looks_real: object  # функция(body) -> bool
    backup: bool = False  # копия сайта или базы: после неё стоит сменить пароли
    wordpress_only: bool = False  # проверяем только на сайтах WordPress


# Этап 5.1 (.env, .git) и проверка 3 этапа 7. Только «самые опасные» и только несколько
# адресов: длинный перебор похож на атаку, и защита хостинга может забанить сервис.
SERVICE_FILES = (
    ServiceFile("/.env", "/.env", "открыт файл .env: в нём обычно лежат пароли и ключи.", is_env_file),
    ServiceFile("/.git/HEAD", "/.git/", "открыта папка .git: в ней весь исходный код сайта.", is_git_head),
    ServiceFile("/.svn/wc.db", "/.svn/", "открыта папка .svn: в ней весь исходный код сайта.", is_svn_db),
    ServiceFile("/phpinfo.php", "/phpinfo.php", "открыта страница phpinfo: на ней подробные настройки сервера.", is_phpinfo),
    ServiceFile("/info.php", "/info.php", "открыта страница phpinfo: на ней подробные настройки сервера.", is_phpinfo),
    ServiceFile(
        "/server-status", "/server-status",
        "открыта страница server-status: по ней видно, какие страницы сейчас открывают посетители и с каких адресов.",
        is_server_status,
    ),
    ServiceFile("/backup.zip", "/backup.zip", "открыт архив: в нём копия сайта, в том числе данные клиентов.", is_zip, backup=True),
    ServiceFile("/backup.sql", "/backup.sql", "открыта копия базы данных: в ней данные сайта, в том числе данные клиентов.", is_sql_dump, backup=True),
    ServiceFile("/dump.sql", "/dump.sql", "открыта копия базы данных: в ней данные сайта, в том числе данные клиентов.", is_sql_dump, backup=True),
    ServiceFile(
        "/wp-content/debug.log", "/wp-content/debug.log",
        "открыт файл debug.log: это журнал ошибок WordPress, в нём бывают пароли и личные данные.",
        is_php_log, wordpress_only=True,
    ),
)


def is_wordpress(body: bytes) -> bool:
    head = body[:262144].lower()
    return b"/wp-content/" in head or b"/wp-includes/" in head


def check_service_files(found: list[tuple[ServiceFile, str]]) -> Advice | None:
    """Служебные файлы сайта открыты всем. found — (файл, полный адрес для показа)."""
    if not found:
        return None
    details = [f"По адресу {url} {item.sentence}" for item, url in found]
    action = (
        "Что сделать: удалите эти файлы с сервера или закройте к ним доступ в настройках хостинга. "
        "Пароли и ключи из .env замените на новые — их могли уже скачать."
    )
    if any(item.backup for item, _ in found):
        action += " Если открыта копия базы данных или архив сайта, смените пароли администраторов сайта."
    details.append(action)
    return Advice("Служебные файлы сайта открыты всем", details)


# --- Этап 7: проверки безопасности сайта (только то, что видно любому посетителю) ---

# Сообщение PHP об ошибке, как его выводит display_errors: «Warning: … in /var/www/x.php on line 12»
# или «Fatal error: Uncaught … in /var/www/x.php:12». Путь к .php-файлу обязателен — без него
# слова «Warning:» на странице ничего не значат.
_PHP_ERROR = re.compile(
    r"\b(?:Warning|Fatal error|Parse error|Notice|Deprecated|Catchable fatal error)\s*:\s.{0,400}?"
    r"\sin\s+(?:/|[A-Za-z]:\\)\S+\.php(?:\s+on\s+line\s+|:)\d+",
    re.DOTALL,
)


def check_php_errors(pages: list[Page]) -> Advice | None:
    """7.1. Посетители видят сообщения об ошибках PHP (текст вне <pre>/<code>)."""
    page = next((page for page in pages if page.status == 200 and _PHP_ERROR.search(page.visible_text)), None)
    if page is None:
        return None
    return Advice(
        "На сайте видны технические ошибки",
        [
            f"На странице {page.url} посетители видят сообщение об ошибке PHP. Это выглядит как "
            "поломка, а по тексту ошибки можно узнать, как устроен сервер.",
            "Что сделать: отключите показ ошибок посетителям — в панели хостинга или в настройках PHP "
            "(параметр display_errors = Off) — и исправьте саму ошибку. Если сайт делал разработчик или "
            "нейросеть, сообщите, на какой странице ошибка.",
        ],
    )


_PHP_VERSION = re.compile(r"\bPHP/(\d+)\.(\d+)(\.\d+)?([^\s,;]*)", re.IGNORECASE)


def php_version(headers: dict[str, str]) -> tuple[str, str, str] | None:
    """(«7.4», «7.4.33», хвост сборки вроде «-1ubuntu2») из X-Powered-By или Server."""
    for name in ("x-powered-by", "server"):
        match = _PHP_VERSION.search(headers.get(name, ""))
        if match:
            short = f"{match.group(1)}.{match.group(2)}"
            return short, short + (match.group(3) or ""), match.group(4) or ""
    return None


def _version_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def check_php_version(headers: dict[str, str], today, eol: dict, distro_support: dict) -> Advice | None:
    """7.2. Версия PHP из заголовков ответа уже не получает исправлений уязвимостей.

    eol — {«8.2»: дата конца исправлений} с php.net; distro_support — {(«ubuntu», «8.1»): дата}:
    сборки дистрибутивов, которые сам дистрибутив ещё исправляет (тогда совета нет).
    """
    found = php_version(headers)
    if found is None:
        return None
    short, full, build = found
    known = sorted(eol, key=_version_key)
    if short in eol:
        if eol[short] >= today:
            return None
    elif _version_key(short) > _version_key(known[-1]):
        return None  # новее всех известных — значит, свежая
    elif _version_key(short) > _version_key(known[0]):
        return None  # неизвестная промежуточная версия — не гадаем
    for (marker, version), until in distro_support.items():
        if marker in build.lower() and version == short and until >= today:
            return None
    recommended = next(
        (version for version in known if (eol[version] - today).days > 365), known[-1]
    )
    return Advice(
        "Сайт работает на устаревшей версии PHP",
        [
            f"Сайт работает на PHP {full}. Эта версия больше не получает исправлений уязвимостей: "
            "если в ней найдут дыру, её уже никто не закроет.",
            f"Что сделать: в панели хостинга переключите PHP на версию {recommended} или новее. Сначала "
            "проверьте сайт на копии или спросите разработчика либо нейросеть — старые сайты иногда ломаются "
            "на новой версии.",
        ],
    )


def check_insecure_scripts(pages: list[Page]) -> Advice | None:
    """7.4. Страница по https подключает скрипты по http — браузер их блокирует."""
    for page in pages:
        if page.status != 200 or not page.url.lower().startswith("https://"):
            continue
        script = next((src for src in page.scripts if src.lower().startswith("http://")), None)
        if script:
            return Advice(
                "Часть сайта может не работать: скрипты подключены по http",
                [
                    f"Страница {page.url} открывается по https, но подключает скрипты по обычному http "
                    f"(например, {script}). Браузер такие скрипты блокирует, поэтому формы, кнопки или "
                    "счётчики могут не работать.",
                    "Что сделать: в коде сайта замените в адресах скриптов http:// на https://. Если скрипт "
                    "с чужого сайта по https не открывается, найдите ему замену.",
                ],
            )
    return None


def check_certificate_expiry(dates, now, warn_days: int) -> Advice | None:
    """7.5. Сертификат https скоро закончится. dates — (начало, конец) срока, now — datetime.

    «Скоро» — меньше warn_days дней, но не больше четверти срока жизни сертификата: короткие
    сертификаты (Let's Encrypt выдаёт и на 6 дней) продлеваются за пару дней до конца, и для
    них 14 дней — это нормально, а не поломка.
    """
    if dates is None:
        return None
    starts, expires = dates
    seconds = (expires - now).total_seconds()
    threshold = min(warn_days * 86400, (expires - starts).total_seconds() / 4)
    if seconds <= 0 or seconds > threshold:
        return None  # уже истёк — об этом совет «сертификат не проходит проверку»
    days = math.ceil(seconds / 86400)
    return Advice(
        "Сертификат сайта скоро закончится",
        [
            f"Сертификат https у сайта закончится через {days} дн. ({expires:%d.%m.%Y}). После этого "
            "браузеры будут показывать посетителям предупреждение «Подключение не защищено» вместо сайта.",
            "Что сделать: продлите сертификат в панели хостинга. Если он должен продлеваться сам "
            "(например, Let's Encrypt), выясните, почему продление не сработало: обычно оно проходит "
            "за 30 дней до конца срока.",
        ],
    )


# --- Этап 5.2: превью ссылки в мессенджерах ---

# Названия-заготовки из шаблонов (Vite, Create React App, Next.js, Lovable, v0). Сравниваем
# заголовок целиком, а не по куску слова: сайт вправе упоминать «React» или «Lovable».
_TEMPLATE_TITLES = {
    "react app", "vite app", "vite + react", "vite + react + ts", "vite + vue", "vite + vue + ts",
    "vite + svelte", "vite + svelte + ts", "vite + preact", "vite + preact + ts", "vite + lit",
    "create next app", "lovable app", "lovable generated project", "v0 app", "my v0 project",
}
_TEMPLATE_IMAGES = ("lovable.dev/opengraph-image",)  # картинка-заглушка Lovable


def preview_image(main: Page) -> str | None:
    """Адрес картинки превью как он записан на странице (og:image, иначе twitter:image)."""
    for key in ("og:image", "og:image:url", "og:image:secure_url", "twitter:image", "twitter:image:src"):
        if main.meta.get(key):
            return main.meta[key]
    return None


def template_leftovers(main: Page) -> list[str]:
    """Надписи из шаблона, которые остались в заголовке или превью."""
    found = []
    for value in (main.title, main.meta.get("og:title"), main.meta.get("og:description"), main.meta.get("twitter:title")):
        if value and " ".join(value.split()).lower() in _TEMPLATE_TITLES and value not in found:
            found.append(value)
    return found


def template_image(main: Page) -> bool:
    """Картинка превью — заглушка из шаблона."""
    image = (preview_image(main) or "").lower()
    return any(marker in image for marker in _TEMPLATE_IMAGES)


# Состояние картинки превью, которое выясняет analysis.py запросом к ней
IMAGE_OK = "ok"
IMAGE_WEBP = "webp"
IMAGE_BROKEN = "broken"  # не открылась или это не картинка
IMAGE_UNKNOWN = "unknown"  # проверить не получилось по нашей причине — молчим

OG_TAGS = (
    '<meta property="og:title" content="…">\n'
    '<meta property="og:description" content="…">\n'
    '<meta property="og:image" content="https://…">'
)


def image_kind(content_type: str, body: bytes) -> str:
    """Что лежит по адресу картинки: IMAGE_OK, IMAGE_WEBP или IMAGE_BROKEN (не картинка)."""
    if body[:4] == b"RIFF" and body[8:12] == b"WEBP" or "image/webp" in content_type.lower():
        return IMAGE_WEBP
    signatures = (b"\x89PNG", b"\xff\xd8\xff", b"GIF8", b"BM", b"<svg", b"<?xml")
    if content_type.lower().startswith("image/") or body.lstrip()[:5].startswith(signatures):
        return IMAGE_OK
    if body[4:12] in (b"ftypavif", b"ftypheic"):
        return IMAGE_OK
    return IMAGE_BROKEN


def check_preview(main: Page, image_url: str | None, image_state: str) -> list[Advice]:
    """Превью ссылки в мессенджерах (ответы 7–9 владельца по этапу 5).

    image_url — полный адрес картинки (уже собранный из того, что на странице), image_state —
    что по нему лежит. Важное: превью нет или картинка не открывается. Возможное: WebP, неполный
    адрес или http, заготовки шаблона.
    """
    result = []
    raw_image = preview_image(main)
    if not raw_image:
        reason = (
            "На странице нет тегов для превью."
            if not main.meta.get("og:title")
            else "На странице нет картинки для превью (тега og:image)."
        )
    elif image_state == IMAGE_BROKEN:
        reason = f"Картинка для превью не открывается — {image_url}."
    else:
        reason = ""
    if reason:
        result.append(Advice(
            "Ссылка на сайт приходит без превью",
            [
                "Когда ссылку на сайт отправляют в Telegram, WhatsApp или ВКонтакте, под ней не "
                f"появляется картинка с названием. {reason}",
                "Что сделать: добавьте в <head> главной страницы теги ниже, подставив свои название, "
                "описание и полный адрес картинки (лучше JPG или PNG размером 1200×630).",
            ],
            code=OG_TAGS,
        ))

    details = []
    if raw_image and image_state == IMAGE_WEBP:
        details.append("Картинка для превью в формате WebP — часть мессенджеров её не показывает. "
                       "Сохраните её в JPG или PNG.")
    if raw_image and not raw_image.lower().startswith("https://"):
        details.append("Адрес картинки неполный или без https — некоторые мессенджеры её не найдут. Укажите "
                       "полный адрес, начиная с https://.")
    for text in template_leftovers(main):
        details.append(f"В заголовке или превью осталась надпись из шаблона: «{text}». Замените её "
                       "на название своего сайта.")
    if template_image(main):
        details.append("Картинка для превью — заглушка из шаблона Lovable. Замените её на свою.")
    if details:
        result.append(Advice("Превью ссылки может выглядеть не так, как задумано", details, group=POSSIBLE))
    return result


# --- Этап 11.2: что на сайте в порядке и что проверить не удалось ---
# Решения владельца 2026-11-21: блок «Что в порядке» свёрнут; непроверенное — там же серым, с
# причиной. Тексты — черновик агента, владелец правит при тесте.

PASSED = {
    "secret_keys": "Секретных ключей в коде страниц не нашли",
    "service_files": "Служебные файлы сайта (.env, резервные копии и т. п.) закрыты",
    "php_errors": "Технических ошибок на страницах не видно",
    "php_version": "Версия PHP ещё получает исправления",
    "insecure_scripts": "Все скрипты подключены по защищённому https",
    "certificate": "Сертификат https действует ещё {days} дн.",
    "robots": "Поисковикам разрешено обходить сайт",
    "noindex": "Главная страница открыта для поиска",
    "https": "Сайт открывается по защищённому адресу https://, сертификат в порядке",
    "broken_pages": "Ссылки с главной ведут на рабочие страницы",
    "empty_without_js": "ИИ-ассистенты видят текст сайта",
    "titles": "У страниц есть заголовок и описание для поиска",
    "not_found": "Несуществующие страницы отвечают ошибкой 404, как положено",
    "preview": "Ссылка на сайт приходит в мессенджеры с картинкой и названием",
}

SKIP_SERVICE_FILES = "Служебные файлы не проверили: сайт не ответил на проверочные запросы"
SKIP_PHP_VERSION = "Версию PHP не проверили: сайт её не показывает (это хорошо) или работает не на PHP"
SKIP_INSECURE_SCRIPTS = "Скрипты по http не проверили: сайт не открывается по https"
SKIP_CERTIFICATE = "Срок сертификата не проверили: сайт не открывается по https"
SKIP_CERTIFICATE_UNKNOWN = "Срок сертификата не проверили: не удалось получить сертификат сайта"
SKIP_NO_LINKS = "Ссылки не проверили: на главной нет ссылок на другие страницы сайта"
SKIP_LINKS_SILENT = "Ссылки не проверили: страницы по ссылкам с главной не ответили"
SKIP_NOT_FOUND = "Ответ на несуществующую страницу не проверили: сайт не ответил на проверочный адрес"
SKIP_PREVIEW = "Картинку превью не смогли открыть — проверьте ссылку в Telegram сами"


@dataclass
class CheckResult:
    """Итог одной проверки: найденные советы, или «не проверили» с причиной, или «в порядке»."""

    name: str  # ключ в PASSED
    advice: list[Advice]
    skipped: str = ""  # почему не проверили; пусто — проверили
    passed_text: str = ""  # свой текст «в порядке» (с числом), иначе PASSED[name]


def check_summary(results: list[CheckResult]) -> tuple[list[str], list[str]]:
    """(в порядке, не проверили) — для блока «Что в порядке». Найденная проблема — ни туда, ни туда."""
    passed, skipped = [], []
    for result in results:
        if result.advice:
            continue
        if result.skipped:
            skipped.append(result.skipped)
        else:
            passed.append(result.passed_text or PASSED[result.name])
    return passed, skipped


def certificate_days_left(dates, now) -> int | None:
    """Сколько полных дней ещё действует сертификат (для строки «в порядке»)."""
    if dates is None:
        return None
    seconds = (dates[1] - now).total_seconds()
    return max(0, int(seconds // 86400)) if seconds > 0 else None


# --- Этап 9: платформа сайта и промпт для нейросети ---

# Виды платформ: от них зависит, куда положить файлы (docs/RESEARCH.md, раздел 7).
TILDA = "tilda"
WIX = "wix"
CONSTRUCTOR = "constructor"  # другой конструктор: свой файл в корень обычно не положить
WORDPRESS = "wordpress"
CODE = "code"  # свой код: Lovable, Bolt, Vercel, Netlify, GitHub Pages, JS-приложение
PLATFORM_KINDS = (TILDA, WIX, CONSTRUCTOR, WORDPRESS, CODE)
CONSTRUCTOR_KINDS = (TILDA, WIX, CONSTRUCTOR)

# Конструкторы: туда нельзя загрузить свою программу или файл. Признаки — адреса их серверов в
# коде страницы или <meta name="generator">.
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

# Хостинги сайтов на своём коде: по адресу и заголовкам ответа
_CODE_HOSTS = (("lovable.app", "Lovable"), ("vercel.app", "Vercel"), ("netlify.app", "Netlify"), ("github.io", "GitHub Pages"))
_CODE_HEADERS = (("x-vercel-id", "", "Vercel"), ("x-nf-request-id", "", "Netlify"), ("server", "github.com", "GitHub Pages"))
_LOVABLE_MARKERS = (b"/lovable-customization.js", b"lovable-badge")


@dataclass
class Platform:
    kind: str = ""  # одно из PLATFORM_KINDS или "" — не знаем
    name: str = ""  # название для текста: «Tilda», «Lovable»…


def _host_matches(host: str, suffix: str) -> bool:
    return host == suffix or host.endswith("." + suffix)


def constructor_name(main_url: str, body: bytes) -> str:
    """Название конструктора, на котором сделан сайт, или ""."""
    host = (urlparse(main_url).hostname or "").lower()
    for suffix, name in _CONSTRUCTOR_HOSTS:
        if _host_matches(host, suffix):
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


def detect_platform(main_url: str, body: bytes, headers: dict[str, str] | None = None) -> Platform:
    """На чём сделан сайт — по адресу, коду главной и заголовкам ответа (имена в нижнем регистре)."""
    if is_wordpress(body):
        return Platform(WORDPRESS, "WordPress")
    constructor = constructor_name(main_url, body)
    if constructor:
        kind = {"Tilda": TILDA, "Wix": WIX}.get(constructor, CONSTRUCTOR)
        return Platform(kind, constructor)
    host = (urlparse(main_url).hostname or "").lower()
    for suffix, name in _CODE_HOSTS:
        if _host_matches(host, suffix):
            return Platform(CODE, name)
    lower = body[:524288].lower()
    if any(marker in lower for marker in _LOVABLE_MARKERS):
        return Platform(CODE, "Lovable")
    for header, value, name in _CODE_HEADERS:
        given = (headers or {}).get(header, "").lower()
        if given and (not value or given == value):
            return Platform(CODE, name)
    if looks_empty(body):
        return Platform(CODE, "")  # JS-приложение: значит, сайт на своём коде
    return Platform()


AI_DEFAULT_TASK = (
    "Найди причину в моём проекте и исправь её. Перед изменениями коротко скажи, что собираешься поменять."
)


def ai_prompt(advice: Advice, site_url: str) -> str:
    """Текст для нейросети пользователя: что нашли на сайте и что сделать (этап 9.4)."""
    parts = [f"Мой сайт: {site_url}", f"Сервис проверки сайта нашёл проблему: «{advice.title}».", *advice.details]
    if advice.code:
        parts.append(f"Нужный код:\n{advice.code}")
    parts.append(advice.ai_task or AI_DEFAULT_TASK)
    parts.append(
        "Если для исправления нужно что-то сделать не в коде, а в панели хостинга или у регистратора "
        "домена, — объясни по шагам, что и где нажать."
    )
    return "\n\n".join(parts)
