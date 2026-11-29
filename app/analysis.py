"""Анализ сайта перед генерацией: какие файлы рекомендовать и что на сайте стоит поправить.

Все запросы — через probe.fetch: только публичные адреса, редиректы проверяются, ответ
ограничен по размеру. Разбор ответов — в site_checks, он в сеть не ходит.
Найденные секретные ключи и содержимое служебных файлов не логируем и не отдаём наружу.
"""

import hashlib
import logging
from datetime import date, datetime, timezone
import threading
import uuid
from dataclasses import asdict, dataclass
from urllib.parse import urljoin, urlparse

from app import config, instructions, mcp, probe, site_checks
from app.deadline import RequestPool
from app.validation import display_url

log = logging.getLogger("llms.analysis")

# Тексты — черновик агента, утверждает владелец (docs/TASKS.md, 3.1 и 3.3.6).
NO_LLMS = "На сайте нет llms.txt."
LLMS_NOT_STANDARD = "У вас уже есть llms.txt, но он сделан не по стандарту."
LLMS_STANDARD = "У вас уже есть llms.txt, сделанный по стандарту. Новый можно сделать, если хотите."
NO_FULL = "На сайте нет llms-full.txt."
HAS_FULL = "У вас уже есть llms-full.txt. Новый можно сделать, если хотите."
# Черновик агента (docs/TASKS.md, 4.1.5)
NO_SITEMAP = "На сайте нет sitemap.xml."
NO_SITEMAP_ONE_PAGE = "На сайте нет sitemap.xml, но сайту из одной страницы карта почти ничего не даёт."
HAS_SITEMAP = "У вас уже есть sitemap.xml. Новый можно сделать, если хотите."
# Сайт, текст и ссылки которого рисуют скрипты (решение владельца 2026-11-19, этап 9.2)
JS_FULL = "Текст сайта рисуют скрипты, поэтому файл получится почти пустым."
JS_SITEMAP = "Ссылки на страницы рисуют скрипты, поэтому карта получится почти пустой."
# На Тильде свой файл в корень сайта не положить — не рекомендуем (решение владельца 2026-11-19)
ON_TILDA = "На Тильде свой файл в корень сайта не положить. Сделать можно, если хотите."
MAX_ROBOTS_SITEMAPS = 3  # сколько адресов из строк Sitemap: в robots.txt проверяем
BAD_CERTIFICATE = (
    "У сайта неправильный сертификат https://, поэтому мы не можем безопасно его открыть. "
    "Исправьте сертификат в панели хостинга или укажите адрес с http://."
)
CANT_READ = "Не удалось открыть главную страницу сайта. Проверьте адрес и попробуйте ещё раз."
BUSY = "Сервис сейчас занят. Попробуйте через минуту."

_slots = threading.BoundedSemaphore(config.MAX_CONCURRENT_ANALYSES)


class AnalysisError(Exception):
    """Анализ не удался. Текст показывается пользователю."""


class Busy(Exception):
    pass


@dataclass
class FileOffer:
    name: str
    recommended: bool
    reason: str
    about: str  # подсказка у галочки: что за файл и куда его положить на этой платформе
    howto: str = ""  # инструкция под «Скачать», если выбран только этот файл (этап 9.3.5)


def _fetch(url: str, max_bytes: int | None = None) -> probe.Response | Exception:
    """Запрос, который не бросает исключений: ошибка возвращается вместо ответа."""
    try:
        max_bytes = max_bytes or probe.MAX_BODY_BYTES
        return probe.fetch(url, timeout=config.ANALYSIS_REQUEST_TIMEOUT_SECONDS, max_bytes=max_bytes)
    except (probe.NoAnswer, probe.Unusable) as exc:
        return exc


def _conclusive(answer: probe.Response | Exception, statuses=(200, 404, 410)) -> bool:
    return isinstance(answer, probe.Response) and answer.status in statuses


def _site_file(answer: probe.Response | Exception) -> bytes | None:
    """Содержимое файла вроде /llms.txt, если он правда есть.

    Многие сайты на любой адрес отдают главную страницу с кодом 200 — это не файл.
    """
    if isinstance(answer, Exception) or answer.status != 200 or not answer.body.strip():
        return None
    if probe.is_html(answer):
        return None
    if len(answer.body) >= probe.MAX_BODY_BYTES:
        # Читаем не больше MAX_BODY_BYTES: последняя строка может быть обрезана — отбрасываем её
        return answer.body[: answer.body.rfind(b"\n") + 1]
    return answer.body


def _is_sitemap(answer: probe.Response | Exception) -> bool:
    """Ответ — настоящая карта сайта, а не главная, отданная на любой адрес."""
    if isinstance(answer, Exception) or answer.status != 200 or probe.is_html(answer):
        return False
    return site_checks.looks_like_sitemap(answer.url or "", answer.body)


def offer_files(
    llms_txt: bytes | None,
    llms_full: bytes | None,
    has_sitemap: bool = False,
    many_pages: bool = True,
    signals: mcp.Signals | None = None,
    platform: site_checks.Platform | None = None,
    root: str = "ваш-сайт/",
) -> list[FileOffer]:
    """Правила рекомендаций (ответы владельца 2–4 по этапу 3 и 1 по этапу 4, docs/TASKS.md).

    many_pages — с главной есть ссылки на другие страницы этого же сайта.
    signals.js_only — текст сайта рисуют скрипты (этап 9.2). platform и root — для подсказки,
    куда положить файл (этап 9.3).
    """
    signals = signals or mcp.Signals()
    platform = platform or site_checks.Platform()
    if platform.kind == site_checks.TILDA:
        llms = FileOffer(config.LLMS_FILE, False, ON_TILDA, "")
    elif llms_txt is None:
        llms = FileOffer(config.LLMS_FILE, True, NO_LLMS, "")
    elif site_checks.llms_txt_is_standard(llms_txt):
        llms = FileOffer(config.LLMS_FILE, False, LLMS_STANDARD, "")
    else:
        llms = FileOffer(config.LLMS_FILE, True, LLMS_NOT_STANDARD, "")
    if platform.kind == site_checks.TILDA:
        full = FileOffer(config.FULL_FILE, False, ON_TILDA, "")
    elif llms_full is None and signals.js_only:
        full = FileOffer(config.FULL_FILE, False, JS_FULL, "")
    elif llms_full is None:
        full = FileOffer(config.FULL_FILE, True, NO_FULL, "")
    else:
        full = FileOffer(config.FULL_FILE, False, HAS_FULL, "")
    if has_sitemap:
        sitemap = FileOffer(config.SITEMAP_FILE, False, HAS_SITEMAP, "")
    elif signals.js_only:
        sitemap = FileOffer(config.SITEMAP_FILE, False, JS_SITEMAP, "")
    elif many_pages:
        sitemap = FileOffer(config.SITEMAP_FILE, True, NO_SITEMAP, "")
    else:
        sitemap = FileOffer(config.SITEMAP_FILE, False, NO_SITEMAP_ONE_PAGE, "")
    report = FileOffer(config.REPORT_FILE, False, "", "")  # без пометок: решает сам человек (этап 13)
    offers = [llms, full, sitemap, report]  # MCP-сервер — на своей вкладке (этап 11), пометка — mcp.form
    for offer in offers:
        offer.about = instructions.about(offer.name, platform, root)
        offer.howto = instructions.note(offer.name, platform, root)
    return offers


def base_form() -> dict:
    """Что показать до анализа (этап 13, ответы владельца 1-A и 2-B): файлы без пометок и анкета MCP
    без подставленного по сайту — пометку MCP, гайд Wix и предупреждения страница не показывает."""
    platform = site_checks.Platform()
    files = [
        FileOffer(name, False, "", instructions.about(name, platform, ""), instructions.note(name, platform, "{site_root}"))
        for name in config.AVAILABLE_FILES
    ]
    return {
        "files": [asdict(offer) for offer in files],
        "mcp": mcp.form(mcp.Signals()),
        "instruction": config.INSTRUCTION_NAME,
        "sitemap_partial_note": config.SITEMAP_PARTIAL_NOTE,
        "almost_empty_note": config.ALMOST_EMPTY_NOTE,
    }


# Заголовки групп — как на странице (index.html)
REPORT_GROUPS = (
    (site_checks.IMPORTANT, "Важно исправить"),
    (site_checks.POSSIBLE, "Возможно, стоит поправить"),
)


def report_text(result: dict, day: date) -> str:
    """отчёт.txt: все проверки из ответа анализа полными текстами (этап 13). Переносы — CRLF."""
    lines = [f"Отчёт о проверке сайта {display_url(result['url'])}", f"Дата проверки: {day.strftime('%d.%m.%Y')}", ""]
    advice = result["advice"]
    if not advice:
        lines += ["Проблем не нашли.", ""]
    for group, title in REPORT_GROUPS:
        items = [item for item in advice if item["group"] == group]
        if not items:
            continue
        lines += [f"=== {title} ({len(items)}) ===", ""]
        for number, item in enumerate(items, 1):
            lines.append(f"{number}. {item['title']}")
            for part in item["details"]:
                lines += part.splitlines()  # все переносы — CRLF, как в остальном файле
            if item["code"]:
                lines += ["Код:", *item["code"].splitlines()]
            lines.append("")
    for title, items in (("Что в порядке", result["passed"]), ("Не проверили", result["skipped"])):
        if items:
            lines += [f"=== {title} ({len(items)}) ===", *[f"- {text}" for text in items], ""]
    return "\r\n".join(lines).rstrip() + "\r\n"


def wix_mcp(main_url: str) -> str:
    """Адрес встроенного MCP-сервера сайта на Wix, если он отвечает, иначе "" (этап 11.5.4)."""
    url = mcp.wix_mcp_url(main_url)
    try:
        answer = probe.fetch(url, timeout=config.ANALYSIS_REQUEST_TIMEOUT_SECONDS, max_bytes=16384, json_body=mcp.WIX_MCP_PROBE)
    except (probe.NoAnswer, probe.Unusable):
        return ""
    return url if mcp.is_mcp_answer(answer.status, answer.body) else ""


def https_state(main_url: str) -> str:
    """Открывается ли сайт по https: ok / none / bad_certificate. Для https-сайта запроса нет."""
    parsed = urlparse(main_url)
    if parsed.scheme == "https":
        return "ok"
    https_url = f"https://{parsed.hostname}/"
    answer = _fetch(https_url)
    if isinstance(answer, probe.BadCertificate):
        return "bad_certificate"
    if isinstance(answer, Exception):
        return "none"
    final = urlparse(answer.url or https_url)
    return "ok" if final.scheme == "https" else "none"  # https переадресует обратно на http


SERVICE_FILE_BYTES = 16384  # из служебных файлов читаем только начало: понять, что файл настоящий
IMAGE_HEAD_BYTES = 64 * 1024  # из картинки превью — только начало: тип и формат


def _service_file(answer: probe.Response | Exception, looks_real) -> bool:
    """Служебный файл открыт: ответ 200 и содержимое похоже на настоящий файл.

    Признак у каждого файла свой (site_checks.SERVICE_FILES): главная страница, которую сайт
    отдаёт на любой адрес, ни под один не подходит. Содержимое дальше не читаем и не передаём.
    """
    if isinstance(answer, Exception) or answer.status != 200:
        return False
    return looks_real(answer.body)


def image_state(url: str) -> str:
    """Что лежит по адресу картинки превью (site_checks.IMAGE_*)."""
    answer = _fetch(url, max_bytes=IMAGE_HEAD_BYTES)
    if isinstance(answer, (probe.NoAnswer, probe.BadCertificate)):
        return site_checks.IMAGE_BROKEN
    if isinstance(answer, Exception):
        return site_checks.IMAGE_UNKNOWN  # например, адрес во внутренней сети — наше ограничение
    if answer.status != 200:
        return site_checks.IMAGE_BROKEN
    return site_checks.image_kind(answer.content_type, answer.body)


def _script_keys(url: str) -> list[site_checks.KeyKind]:
    answer = _fetch(url, max_bytes=config.ANALYSIS_SCRIPT_MAX_BYTES)
    if isinstance(answer, Exception) or answer.status != 200 or probe.is_html(answer):
        return []
    return site_checks.find_secret_keys(answer.body.decode("utf-8", errors="ignore"))


def secret_key_findings(pages: list[site_checks.Page]) -> list[tuple[site_checks.KeyKind, str]]:
    """(вид ключа, где найден) по встроенным скриптам страниц и JS-файлам этого же сайта."""
    findings: list[tuple[site_checks.KeyKind, str]] = []

    def add(kinds, where):
        for kind in kinds:
            if (kind, where) not in findings:
                findings.append((kind, where))

    for page in pages:
        for text in page.inline_scripts:
            add(site_checks.find_secret_keys(text), page.url)
    scripts = site_checks.same_site_scripts(pages, config.ANALYSIS_MAX_SCRIPTS)
    with RequestPool(max_workers=config.ANALYSIS_PARALLEL_REQUESTS) as pool:
        for url, kinds in zip(scripts, pool.map(_script_keys, scripts)):
            add(kinds, url)
    return findings


def _open_main(url: str, guess_scheme: bool) -> tuple[str, probe.Response]:
    if guess_scheme:
        picked = probe.pick_scheme(url)
        if picked is None:
            raise AnalysisError(probe.NO_SCHEME)
        url = picked
    answer = _fetch(url)
    if isinstance(answer, probe.NoAnswer):
        raise AnalysisError(probe.NO_ANSWER)
    if isinstance(answer, probe.BadCertificate):
        raise AnalysisError(BAD_CERTIFICATE)
    if isinstance(answer, Exception):
        log.info("Главная %s не открылась: %s", display_url(url), type(answer).__name__)
        raise AnalysisError(CANT_READ)
    if answer.status != 200:
        raise AnalysisError(probe.text_for_status(answer.status) or CANT_READ)
    if not probe.is_html(answer):
        raise AnalysisError(probe.NOT_A_PAGE)
    return url, answer


def analyze(url: str, guess_scheme: bool = False) -> dict:
    """Результат для POST /analyze: адрес, предложение файлов и советы. Ошибка — AnalysisError."""
    if not _slots.acquire(blocking=False):
        raise Busy
    try:
        return _analyze(url, guess_scheme)
    finally:
        _slots.release()


def _analyze(url: str, guess_scheme: bool) -> dict:
    url, main_answer = _open_main(url, guess_scheme)
    main_url = main_answer.url or url
    main = site_checks.parse_page(main_url, main_answer.status, main_answer.body)
    links = site_checks.internal_links(main, config.ANALYSIS_MAX_PAGES - 1)

    root = urljoin(main_url, "/")
    missing_page = urljoin(root, f"/llms-check-{uuid.uuid4().hex[:12]}")
    raw_image = site_checks.preview_image(main)
    image_url = urljoin(main_url, raw_image) if raw_image else None
    with RequestPool(max_workers=config.ANALYSIS_PARALLEL_REQUESTS) as pool:
        llms_txt = pool.submit(_fetch, urljoin(root, "/llms.txt"))
        llms_full = pool.submit(_fetch, urljoin(root, "/llms-full.txt"))
        robots = pool.submit(_fetch, urljoin(root, "/robots.txt"))
        sitemaps = [pool.submit(_fetch, urljoin(root, path)) for path in ("/sitemap.xml", "/sitemap_index.xml")]
        missing = pool.submit(_fetch, missing_page)
        https = pool.submit(https_state, main_url)
        pages = [pool.submit(_fetch, link) for link in links]
        wordpress = site_checks.is_wordpress(main_answer.body)
        service_files = [
            (item, pool.submit(_fetch, urljoin(root, item.path), SERVICE_FILE_BYTES))
            for item in site_checks.SERVICE_FILES
            if wordpress or not item.wordpress_only
        ]
        host = urlparse(main_url).hostname or ""
        cert = pool.submit(probe.certificate_dates, host) if main_url.startswith("https://") else None
        image = pool.submit(image_state, image_url) if image_url else None

    robots_answer = robots.result()
    robots_txt = None
    if isinstance(robots_answer, probe.Response) and robots_answer.status == 200 and not probe.is_html(robots_answer):
        robots_txt = robots_answer.body.decode("utf-8", errors="ignore")

    sitemap_answers = [future.result() for future in sitemaps]
    has_sitemap = any(map(_is_sitemap, sitemap_answers))
    if not has_sitemap and robots_txt:
        # Карта может лежать по другому адресу — его пишут в robots.txt строкой «Sitemap:»
        listed = site_checks.robots_sitemaps(robots_txt)[:MAX_ROBOTS_SITEMAPS]
        with RequestPool(max_workers=config.ANALYSIS_PARALLEL_REQUESTS) as pool:
            sitemap_answers.extend(pool.map(_fetch, listed))
            has_sitemap = any(map(_is_sitemap, sitemap_answers))

    missing_answer = missing.result()
    missing_status = missing_answer.status if isinstance(missing_answer, probe.Response) else None

    other_pages = []
    seen_bodies = {hashlib.sha256(main_answer.body).digest()}
    for link, future in zip(links, pages):
        answer = future.result()
        if isinstance(answer, Exception):
            continue  # нет ответа — это не «битая страница», а сбой сети
        if answer.status == 200 and not probe.is_html(answer):
            continue  # ссылка вела на файл
        if answer.status == 200:
            digest = hashlib.sha256(answer.body).digest()
            if digest in seen_bodies:
                continue  # та же страница по другому адресу (/ и /index.html) — не дубль заголовка
            seen_bodies.add(digest)
        other_pages.append(site_checks.parse_page(link, answer.status, answer.body))
    all_pages = [main] + other_pages
    keys = secret_key_findings([page for page in all_pages if page.status == 200])
    open_files = [
        (item, urljoin(root, item.shown))
        for item, future in service_files
        if _service_file(future.result(), item.looks_real)
    ]

    now = datetime.now(timezone.utc)
    cert_dates = cert.result() if cert else None
    image_result = image.result() if image else site_checks.IMAGE_UNKNOWN
    is_https = main_url.startswith("https://")
    days_left = site_checks.certificate_days_left(cert_dates, now)
    service_answered = all(_conclusive(future.result(), (200, 401, 403, 404, 410)) for _, future in service_files)
    Check = site_checks.CheckResult

    def one(advice: site_checks.Advice | None) -> list[site_checks.Advice]:
        return [advice] if advice else []

    checks = [
        Check("secret_keys", one(site_checks.check_secret_keys(keys))),
        Check(
            "service_files", one(site_checks.check_service_files(open_files)),
            "" if service_answered else site_checks.SKIP_SERVICE_FILES,
        ),
        Check("php_errors", one(site_checks.check_php_errors(all_pages))),
        Check(
            "php_version",
            one(site_checks.check_php_version(
                main_answer.headers, date.today(), config.PHP_SECURITY_EOL, config.PHP_DISTRO_SUPPORT
            )),
            "" if site_checks.php_version(main_answer.headers) else site_checks.SKIP_PHP_VERSION,
        ),
        Check(
            "insecure_scripts", one(site_checks.check_insecure_scripts(all_pages)),
            "" if is_https else site_checks.SKIP_INSECURE_SCRIPTS,
        ),
        Check(
            "certificate", one(site_checks.check_certificate_expiry(cert_dates, now, config.CERT_WARN_DAYS)),
            "" if days_left is not None
            else site_checks.SKIP_CERTIFICATE if not is_https else site_checks.SKIP_CERTIFICATE_UNKNOWN,
            site_checks.PASSED["certificate"].format(days=days_left),
        ),
        Check("robots", one(site_checks.check_closed_in_robots(robots_txt)),
              "" if _conclusive(robots_answer) else site_checks.SKIP_ROBOTS),
        Check("noindex", one(site_checks.check_noindex(main, main_answer.headers))),
        Check("https", one(site_checks.check_https(https.result()))),
        Check(
            "broken_pages", one(site_checks.check_broken_pages(other_pages)),
            site_checks.SKIP_NO_LINKS if not links else "" if other_pages else site_checks.SKIP_LINKS_SILENT,
        ),
        Check("empty_without_js", one(site_checks.check_empty_without_js(main_answer.body))),
        # check_viewport (проверка 6) временно отключена по решению владельца (2026-11-12):
        # сайты с отдельной страницей для телефонов (lenta.ru) получали ложный совет.
        Check("titles", one(site_checks.check_titles(all_pages))),
        Check(
            "not_found", one(site_checks.check_not_found(missing_status)),
            "" if missing_status in (200, 404) else site_checks.SKIP_NOT_FOUND,
        ),
        Check(
            "preview", site_checks.check_preview(main, image_url, image_result),
            site_checks.SKIP_PREVIEW if image_url and image_result == site_checks.IMAGE_UNKNOWN else "",
        ),
    ]
    advice = [item for check in checks for item in check.advice]
    passed, skipped = site_checks.check_summary(checks)
    signals = mcp.site_signals([page for page in all_pages if page.status == 200] or [main], main_answer.body)
    platform = site_checks.detect_platform(main_url, main_answer.body, main_answer.headers)
    signals.code = platform.kind == site_checks.CODE
    signals.project = mcp.project_answer(platform)  # подставим в «Где сделан проект» (этап 14.2)
    if platform.kind == site_checks.WIX:
        signals.wix_mcp = wix_mcp(main_url)  # один запрос — только сайтам на Wix
    files = offer_files(
        _site_file(llms_txt.result()), _site_file(llms_full.result()), has_sitemap, many_pages=bool(links),
        signals=signals, platform=platform, root=root,
    )
    unknown = {
        config.LLMS_FILE: not _conclusive(llms_txt.result()),
        config.FULL_FILE: not _conclusive(llms_full.result()),
        config.SITEMAP_FILE: not has_sitemap and (
            not _conclusive(robots_answer) or not all(map(_conclusive, sitemap_answers))
        ),
    }
    for offer in files:
        if unknown.get(offer.name):
            offer.recommended = False
            offer.reason = f"Не удалось проверить, есть ли на сайте {offer.name}."
    return {
        "status": "done",
        "url": url,
        "platform": asdict(platform),  # вернётся в POST /generate: от неё зависит инструкция в архиве
        # адрес сайта для MCP: корень домена или папка (этап 12.1) — вернётся в POST /generate-mcp
        "site_base": mcp.site_base(main_url, platform.kind, main_answer.body),
        "files": [asdict(offer) for offer in files],
        # сначала важное, потом возможное; внутри группы — порядок проверок
        "advice": [asdict(item) for item in sorted(advice, key=lambda a: a.group != site_checks.IMPORTANT)],
        "passed": passed,  # что в порядке — блок «Что в порядке» (этап 11.2)
        "skipped": skipped,  # что проверить не удалось, с причиной — там же, серым
        "instruction": config.INSTRUCTION_NAME,  # имя инструкции в архиве — для подписи на странице
        "sitemap_partial_note": config.SITEMAP_PARTIAL_NOTE,  # пометка о неполной карте, {pages} — число страниц
        "almost_empty_note": config.ALMOST_EMPTY_NOTE,  # пометка, если файлы получились почти пустыми
        "mcp": mcp.form(signals),  # анкета MCP-сервера с подставленными ответами
    }
