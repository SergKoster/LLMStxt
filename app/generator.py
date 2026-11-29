"""Запуск команды llms-gen и перевод её ошибок на понятный язык."""

import logging
import os
import re
import shutil
import subprocess
import sys
import urllib.robotparser
from pathlib import Path
from urllib.parse import quote, urljoin, urlsplit, urlunsplit
from xml.sax.saxutils import escape

from app import config, deadline, probe, site_checks
from app.sandbox.url_privacy import PRIVATE_URL_EXIT, PRIVATE_URL_MESSAGE, contains_private_link, private_url
from app.validation import display_url

log = logging.getLogger("llms.generator")

SANDBOX_DIR = Path(__file__).parent / "sandbox"  # sitecustomize.py: защита процесса llms-gen
ROBOTS_USER_AGENT = "llms-generator"  # под этим именем llms-gen читает robots.txt
MAX_PAGES_WARNING = "Reached --max-pages limit"  # так llms-gen пишет, что обход упёрся в предел

# Адрес страницы в пункте llms.txt: «- [название](адрес)» или «- [название](адрес): описание»
_ENTRY_URL = re.compile(r"^- \[.*?\]\((https?://[^\s)]+)\)")


class GenerationError(Exception):
    """Генерация не удалась. Текст ошибки показывается пользователю."""


class Produced(dict):
    """Готовые файлы {имя: путь}.

    sitemap_partial — сколько страниц в карте сайта, если она неполная (обход упёрся в предел
    страниц). Карта полная или её не просили — None.
    site_url — адрес, по которому обходили сайт (схему могла выбрать генерация).
    almost_empty — файлы почти пустые: текст сайта рисуют скрипты (этап 9.2.5).
    """

    sitemap_partial: int | None = None
    site_url: str = ""
    almost_empty: bool = False


# Имена платформ, которые llms-gen берёт в заголовок файла из og:site_name вместо названия сайта
# (у Lovable в og:site_name всегда «Lovable»). Сравниваем заголовок целиком.
PLATFORM_TITLES = {
    "lovable", "tilda", "tilda publishing", "wix", "wix.com", "vercel", "netlify", "bolt", "bolt.new",
    "v0", "webflow", "squarespace", "github", "github pages", "replit", "framer",
}


def fix_platform_title(text: str) -> str:
    """Заголовок «# Lovable» → название главной страницы из первого пункта списка.

    Название — текст ссылки первого пункта (llms-gen ставит главную первой).
    """
    lines = text.split("\n")
    if not lines or not lines[0].startswith("# "):
        return text
    if lines[0][2:].strip().lower() not in PLATFORM_TITLES:
        return text
    for line in lines[1:]:
        found = re.match(r"^- \[(.+?)\]\(", line)
        if found and found.group(1).strip():
            lines[0] = "# " + found.group(1).strip()
            break
    return "\n".join(lines)


# --- Этап 10.6: чистка текста от llms-gen ---

# Абзац, который llms-gen пишет в каждый файл. Необязателен по стандарту и неправда: файл сам
# не обновляется (решение владельца 2026-11-19 — убрать).
BOILERPLATE = (
    "This file provides AI systems with a structured summary of this website. "
    "It is maintained automatically by llms-generator."
)
# Общие разделы llms-gen на русских сайтах (решение владельца 2026-11-19). «Optional» — особый
# раздел стандарта, его не трогаем; остальные названия взяты из адресов страниц.
RUSSIAN_SECTIONS = {"Home": "Главная", "Other": "Другое"}
_ENTRY = re.compile(r"^- \[(?P<title>.*?)\]\((?P<url>[^\s)]+)\)(?::\s*(?P<desc>.*))?$")
# Название страницы — имя файла с камеры или телефона (IMG_1234, DSC0001, MCM_2772): так WordPress
# называет страницы вложений. Через дефис не берём: «ISO-9001» — обычная страница.
_PHOTO_NAME = re.compile(r"^[A-Za-z]{2,6}_?\d{4,}(?:[_-]\d+)*$")
_TITLE_SPLIT = re.compile(r"\s+[|—–-]\s+")
_CYRILLIC = re.compile(r"[а-яё]", re.IGNORECASE)


def _is_photo_page(title: str) -> bool:
    return bool(_PHOTO_NAME.match(_TITLE_SPLIT.split(title.strip(), 1)[0]))


def tidy_llms_text(text: str) -> str:
    """Убирает английский абзац llms-gen, страницы-фотографии и описания-повторы; на русских
    сайтах переводит общие названия разделов.

    Работает и для llms-full.txt: у пункта там под ним идёт текст страницы — он уходит вместе
    с пунктом. Раздел, в котором не осталось пунктов, убирается.
    """
    lines = text.split("\n")
    title = lines[0][2:].strip() if lines and lines[0].startswith("# ") else ""
    entries = [m for m in (_ENTRY.match(line) for line in lines) if m]
    titles = [m.group("title") for m in entries]
    russian = sum(1 for t in titles + [title] if _CYRILLIC.search(t)) * 2 > len(titles) + 1
    descs = [m.group("desc") for m in entries if m.group("desc")]
    # Описание-повтор: совпадает с названием сайта или одно и то же у большинства страниц
    repeated = {d for d in descs if len(entries) >= 3 and descs.count(d) * 2 >= len(entries)}
    if title:
        repeated.add(title)

    result: list[str] = []
    skipping = False  # пропускаем пункт-фотографию и текст под ним (llms-full.txt)
    for line in lines:
        if line.strip() == BOILERPLATE:
            if result and result[-1] == "":
                result.pop()  # вместе с пустой строкой перед абзацем
            continue
        entry = _ENTRY.match(line)
        if line.startswith("#"):
            skipping = False
            if russian and line.startswith("## ") and line[3:].strip() in RUSSIAN_SECTIONS:
                line = "## " + RUSSIAN_SECTIONS[line[3:].strip()]
        elif entry:
            skipping = _is_photo_page(entry.group("title"))
            if skipping:
                continue
            if entry.group("desc") in repeated:
                line = f"- [{entry.group('title')}]({entry.group('url')})"
        elif skipping:
            continue
        result.append(line)

    # Разделы без пунктов (все пункты были фотографиями) — убрать
    cleaned: list[str] = []
    for index, line in enumerate(result):
        if line.startswith("## "):
            rest = result[index + 1:]
            following = next((item for item in rest if item.startswith("## ") or _ENTRY.match(item)), "")
            if not _ENTRY.match(following):
                continue
        cleaned.append(line)
    text = "\n".join(cleaned)
    return re.sub(r"\n{3,}", "\n\n", text)


def count_entries(text: str) -> int:
    """Сколько страниц-пунктов в llms.txt."""
    return sum(1 for line in text.splitlines() if _ENTRY_URL.match(line))


def looks_almost_empty(llms_txt: str, url: str) -> bool:
    """Файлы почти пустые: в llms.txt не больше одной страницы, а главная без скриптов пустая.

    Сайт из одной страницы с обычным текстом (priisk.pro) — не пустой: запрос к главной делаем,
    только когда страниц меньше двух.
    """
    if count_entries(llms_txt) > 1:
        return False
    try:
        main = probe.fetch(url)
    except deadline.Expired:
        raise
    except Exception:  # сайт не ответил — не гадаем
        return False
    return main.status == 200 and site_checks.looks_empty(main.body)


def find_llms_gen() -> str:
    """Ищет команду llms-gen: сначала рядом с текущим Python (venv), потом в PATH."""
    scripts_dir = Path(sys.executable).parent
    for name in ("llms-gen", "llms-gen.exe"):
        candidate = scripts_dir / name
        if candidate.exists():
            return str(candidate)
    return shutil.which("llms-gen") or "llms-gen"


def read_crawl_delay(url: str) -> float:
    """Пауза между запросами, которую сайт просит в robots.txt (Crawl-delay). Нет — 0.

    Запрос — через probe.fetch, с теми же проверками адреса, что и остальные.
    """
    try:
        resp = probe.fetch(urljoin(url, "/robots.txt"))
        if resp.status != 200:
            return 0.0
        parser = urllib.robotparser.RobotFileParser()
        parser.parse(resp.body.decode("utf-8", errors="ignore").splitlines())
        delay = parser.crawl_delay(ROBOTS_USER_AGENT)
        return float(delay) if delay else 0.0
    except deadline.Expired:
        raise
    except Exception:  # robots.txt нет, он сломан или сайт не ответил — считаем, что паузы нет
        return 0.0


def llms_gen_env() -> dict[str, str]:
    """Окружение процесса llms-gen.

    PYTHONPATH с папкой sandbox включает защиту из sandbox/sitecustomize.py: только интернет
    и предел памяти LLMS_GEN_MEMORY_LIMIT. NO_PROXY=* — без прокси из настроек системы: иначе
    адрес сайта решал бы прокси, а не наша проверка.
    """
    env = {
        **os.environ,
        "PYTHONUTF8": "1",
        "NO_PROXY": "*",
        "no_proxy": "*",
        "LLMS_GEN_MEMORY_LIMIT": str(config.LLMS_GEN_MEMORY_BYTES),
    }
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(SANDBOX_DIR), os.environ.get("PYTHONPATH")]))
    return env


def pick_max_pages(crawl_delay: float) -> int:
    """Сколько страниц успеем обойти за отведённое время.

    llms-gen сам соблюдает Crawl-delay сайта, а файл пишет только в конце. Если не
    ограничить число страниц, на сайте с большой паузой (habr.com — 10 с) обход не
    уложится в таймаут и пользователь не получит ничего.
    """
    per_page = max(config.REQUEST_DELAY_SECONDS, crawl_delay) + config.AVG_FETCH_SECONDS
    pages = int(config.CRAWL_TIME_BUDGET_SECONDS / per_page)
    return max(config.MIN_PAGES, min(config.MAX_PAGES, pages))


def build_command(url: str, output: Path, max_pages: int, full: bool = False) -> list[str]:
    command = [
        find_llms_gen(),
        url,
        "--depth", str(config.CRAWL_DEPTH),
        "--output", str(output),
        "--no-js",
        "--max-pages", str(max_pages),
        "--delay", str(config.REQUEST_DELAY_SECONDS),
        "--timeout", str(config.REQUEST_TIMEOUT_SECONDS),
    ]
    if full:
        command.append("--full")  # llms-gen положит llms-full.txt рядом с основным файлом
    return command


def fix_broken_entries(text: str) -> str:
    """Склеивает пункты списка, которые llms-gen разорвал на несколько строк.

    Если в заголовке или описании страницы есть перенос строки, llms-gen 0.3.2 пишет его
    как есть, и пункт `- [название](url): описание` разваливается — файл перестаёт быть
    валидным. Здесь каждая строка-хвост приклеивается обратно к своему пункту.
    """
    result: list[str] = []
    in_list = False  # внутри секции со ссылками (после первого "## ")
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            in_list = stripped.startswith("## ")
            result.append(stripped)
        elif not stripped or not in_list or stripped.startswith("- ["):
            result.append(line.rstrip())
        elif result and result[-1].startswith("- ["):
            result[-1] = f"{result[-1]} {stripped}"
        else:
            result.append(line.rstrip())
    return "\n".join(result) + "\n"


def _same_site(host_a: str, host_b: str) -> bool:
    strip = lambda host: host.lower().removeprefix("www.")  # noqa: E731
    return strip(host_a) == strip(host_b)


def _encode_url(url: str) -> str:
    """Адрес, как его требует протокол sitemaps.org: домен в punycode, в пути нет кириллицы и пробелов."""
    parts = urlsplit(url)
    host = parts.hostname.encode("idna").decode("ascii") if parts.hostname else ""
    netloc = f"{host}:{parts.port}" if parts.port else host
    safe = "/%:@!$&'()*+,;=-._~"
    return urlunsplit((parts.scheme, netloc, quote(parts.path, safe=safe) or "/", quote(parts.query, safe=safe + "?"), ""))


def sitemap_urls(llms_txt: str, site_url: str) -> list[str]:
    """Адреса для карты сайта из пунктов llms.txt: главная первой, без повторов и чужих сайтов."""
    host = urlsplit(site_url).hostname or ""
    entries = [m.group(1) for line in llms_txt.splitlines() if (m := _ENTRY_URL.match(line.strip()))]
    # Главную берём с той же схемой и доменом, что у прочитанных страниц (после переадресаций)
    candidates = [urljoin(entries[0] if entries else site_url, "/")] + entries
    result, seen = [], set()
    for url in candidates:
        parsed = urlsplit(url)
        if not parsed.hostname or not _same_site(parsed.hostname, host):
            continue
        encoded = _encode_url(url)
        key = encoded.rstrip("/")  # /about и /about/ — одна страница
        if key not in seen:
            seen.add(key)
            result.append(encoded)
    return result


def build_sitemap(urls: list[str]) -> str:
    """sitemap.xml по протоколу sitemaps.org. Дату изменения (lastmod) не пишем: настоящих дат мы не знаем."""
    lines = ['<?xml version="1.0" encoding="UTF-8"?>', '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
    lines += [f"  <url><loc>{escape(url)}</loc></url>" for url in urls]
    lines.append("</urlset>")
    return "\n".join(lines) + "\n"


def generate(
    url: str, work_dir: Path, full: bool = False, guess_scheme: bool = False, sitemap: bool = False
) -> Produced:
    """Создаёт в папке work_dir llms.txt, если full — ещё llms-full.txt, если sitemap — sitemap.xml.

    Карту сайта собираем из адресов страниц, которые llms-gen прочитал для llms.txt: свой
    обход не нужен, а страницы с запретом на поиск (noindex) llms-gen пропускает сам.

    guess_scheme — схему в url подставили мы, а не пользователь: сначала пробуем https, потом http.
    Возвращает Produced {имя файла: путь}. При неудаче бросает GenerationError;
    папку work_dir убирает тот, кто вызвал.
    """
    if private_url(url):
        raise GenerationError(PRIVATE_URL_MESSAGE)
    if guess_scheme:
        url = probe.pick_scheme(url)
        if url is None:
            raise GenerationError(probe.NO_SCHEME)
    work_dir.mkdir(parents=True, exist_ok=True)
    produced = Produced({config.LLMS_FILE: work_dir / config.LLMS_FILE})
    if full:
        produced[config.FULL_FILE] = work_dir / config.FULL_FILE
    max_pages = pick_max_pages(read_crawl_delay(url))
    command = build_command(url, produced[config.LLMS_FILE], max_pages, full)

    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=deadline.remaining(config.GENERATION_TIMEOUT_SECONDS),
            env=llms_gen_env(),
        )
    except subprocess.TimeoutExpired:
        raise GenerationError(
            f"Не уложились в {config.GENERATION_TIMEOUT_SECONDS} секунд: "
            "сайт слишком большой или отвечает слишком медленно."
        ) from None
    except OSError as exc:
        log.error("Не удалось запустить llms-gen: %s", type(exc).__name__)
        raise GenerationError("Генератор недоступен. Попробуйте позже.") from None

    deadline.remaining(config.GENERATION_TIMEOUT_SECONDS)
    missing = [name for name, path in produced.items() if not path.exists() or path.stat().st_size == 0]
    if result.returncode == PRIVATE_URL_EXIT:
        raise GenerationError(PRIVATE_URL_MESSAGE)
    if result.returncode != 0 or missing:
        log.warning("llms-gen завершился с кодом %s для %s", result.returncode, display_url(url))
        if "No pages found" in result.stderr:
            # Только сейчас, после неудачи, спрашиваем сайт сами, чтобы назвать причину.
            raise GenerationError(
                probe.diagnose(url)
                or "Не удалось прочитать страницы сайта. Возможно, сайт недоступен, "
                "запрещает обход или адрес указан неверно."
            )
        raise GenerationError("Не удалось сгенерировать файл для этого сайта.")

    for path in produced.values():
        text = tidy_llms_text(fix_platform_title(fix_broken_entries(path.read_text(encoding="utf-8"))))
        if contains_private_link(text):
            raise GenerationError(PRIVATE_URL_MESSAGE)
        path.write_text(text, encoding="utf-8", newline="\n")
    produced.site_url = url
    produced.almost_empty = looks_almost_empty(produced[config.LLMS_FILE].read_text(encoding="utf-8"), url)
    if sitemap:
        urls = sitemap_urls(produced[config.LLMS_FILE].read_text(encoding="utf-8"), url)
        produced[config.SITEMAP_FILE] = work_dir / config.SITEMAP_FILE
        produced[config.SITEMAP_FILE].write_text(build_sitemap(urls), encoding="utf-8", newline="\n")
        if MAX_PAGES_WARNING in result.stderr:
            produced.sitemap_partial = len(urls)
    return produced
