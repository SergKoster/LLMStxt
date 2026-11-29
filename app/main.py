"""FastAPI-приложение: страница, POST /analyze, POST /generate, GET /status/{task_id}, POST /generate-mcp."""

import asyncio
import hashlib
import logging
import threading
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from urllib.parse import urlparse

from fastapi import BackgroundTasks, FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app import analysis, config, limits, mcp, mcp_check, probe, site_checks, tasks
from app.cleanup import cleanup_loop
from app.validation import UrlError, display_url, scheme_given, validate_url

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).parent / "static"
SITEMAP_PARTIAL_HEADER = "X-Sitemap-Partial"
ALMOST_EMPTY_HEADER = "X-Almost-Empty"  # файлы почти пустые: текст сайта рисуют скрипты (этап 9.2.5)
MAX_PLATFORM_NAME = 40
_MEDIA_TYPES = {".zip": "application/zip", ".xml": "application/xml; charset=utf-8"}

# Черновики текстов агента, утверждает владелец (docs/TASKS.md, 6.2.3, 6.3.2)
ALREADY_RUNNING = "Дождитесь, пока закончится предыдущая генерация, и попробуйте снова."
TOO_LARGE = "Запрос слишком большой."
BUSY = "Сервис сейчас занят. Попробуйте через минуту."

# Защитные заголовки для всех ответов
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",  # браузер не угадывает тип файла по содержимому
    "X-Frame-Options": "DENY",  # нашу страницу нельзя встроить в чужой сайт
    "Referrer-Policy": "no-referrer",  # адрес нашей страницы не уходит другим сайтам
}
# Страница берёт скрипты, стили и данные только с нашего сервиса. /docs (описание API от
# FastAPI) грузит свои скрипты с CDN, поэтому на него это правило не ставим.
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; "
    "form-action 'self'; frame-ancestors 'none'"
)
_NO_CSP_PATHS = ("/docs", "/redoc")


@asynccontextmanager
async def lifespan(app: FastAPI):
    config.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    cleaner = asyncio.create_task(cleanup_loop())
    yield
    cleaner.cancel()


app = FastAPI(title="Генератор llms.txt", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.update(SECURITY_HEADERS)
    if not request.url.path.startswith(_NO_CSP_PATHS):
        response.headers["Content-Security-Policy"] = CONTENT_SECURITY_POLICY
    if request.url.scheme == "https":  # за прокси с https: браузер больше не пойдёт к нам по http
        response.headers["Strict-Transport-Security"] = "max-age=31536000"
    return response


class BodyLimit:
    """Отказ POST-запросам с телом больше MAX_REQUEST_BODY_BYTES — ещё до чтения тела.

    Размер берём из Content-Length: без него запрос не принимаем (браузер его всегда шлёт),
    а больше заявленного uvicorn прочитать не даст.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["method"] == "POST":
            length = dict(scope["headers"]).get(b"content-length", b"")
            if not length.isdigit() or int(length) > config.MAX_REQUEST_BODY_BYTES:
                status = 413 if length.isdigit() else 411
                await _error(status, TOO_LARGE)(scope, receive, send)
                return
        await self.app(scope, receive, send)


app.add_middleware(BodyLimit)


class AnalyzeRequest(BaseModel):
    url: str


class GenerateRequest(BaseModel):
    url: str
    files: list[str] = [config.LLMS_FILE]  # что генерировать; по умолчанию — как в задании
    # На чём сделан сайт — из ответа /analyze: {kind, name}. От неё зависит инструкция в архиве (этап 9.3)
    platform: Any = None  # любой тип: непонятное значение — «не знаем», а не ошибка запроса
    mcp_check_id: str | None = None


class GenerateMcpRequest(BaseModel):
    """MCP-сервер — своя вкладка и своя генерация (этап 11)."""

    url: str
    mcp: Any = None  # ответы анкеты; проверяет mcp.parse_answers
    js_only: Any = False  # текст сайта рисуют скрипты (из анализа) — предупреждение в инструкции
    site_base: Any = None  # адрес сайта из анализа (корень или папка, этап 12.1); проверяет mcp.accept_base


def _platform(raw: Any) -> site_checks.Platform:
    """Платформа из запроса. Непонятное значение — «не знаем»: это только текст инструкции."""
    if not isinstance(raw, dict):
        return site_checks.Platform()
    kind, name = raw.get("kind"), raw.get("name")
    if kind not in site_checks.PLATFORM_KINDS:
        return site_checks.Platform()
    if not isinstance(name, str) or len(name) > MAX_PLATFORM_NAME or not name.isprintable():
        name = ""
    return site_checks.Platform(kind, name)


def _error(status_code: int, text: str) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"status": "error", "error": text})


def _user(request: Request) -> str:
    """IP пользователя. За своим прокси uvicorn берёт его из заголовка, который ставит прокси
    (--forwarded-allow-ips, переменная FORWARDED_ALLOW_IPS); заголовку от самого пользователя
    не верит."""
    return limits.user_key(request.client.host) if request.client else "unknown"


def _site(url: str) -> str:
    return limits.site_key(urlparse(url).hostname or "")


def _index_with_versions() -> str:
    """index.html, где к ссылкам на app.js и style.css дописан отпечаток их содержимого.

    Файл поменялся — поменялась ссылка, и браузер не возьмёт старую версию из кэша.
    """
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    for name in ("app.js", "style.css"):
        digest = hashlib.sha256((STATIC_DIR / name).read_bytes()).hexdigest()[:10]
        html = html.replace(f"/static/{name}", f"/static/{name}?v={digest}")
    return html


INDEX_HTML = _index_with_versions()  # статика меняется только с перезапуском сервиса


@app.get("/", include_in_schema=False)
def index() -> HTMLResponse:
    # no-cache: саму страницу браузер каждый раз сверяет с сервером, иначе не увидит новые ссылки
    return HTMLResponse(INDEX_HTML, headers={"Cache-Control": "no-cache"})


@app.post("/analyze")
def analyze_site(body: AnalyzeRequest, request: Request):
    """Смотрит сайт до генерации: какие файлы рекомендовать и что на сайте поправить.

    Обычная (не async) функция: FastAPI выполнит её в отдельном потоке, запросы к сайту
    не держат остальной сервис.
    """
    try:
        url = validate_url(body.url)
    except UrlError as exc:
        return _error(422, str(exc))

    user, site = _user(request), _site(url)
    try:
        limits.take(limits.ANALYZE, user, site)
    except limits.Limited as exc:
        return _error(429, str(exc))

    try:
        return analysis.analyze(url, guess_scheme=not scheme_given(body.url))
    except analysis.AnalysisError as exc:
        return _error(422, str(exc))
    except analysis.Busy:
        limits.give_back(limits.ANALYZE, user, site)  # анализ не начался — попытку не считаем
        return _error(429, analysis.BUSY)


@app.post("/check-mcp")
def check_mcp(body: AnalyzeRequest, request: Request):
    try:
        url = mcp_check.endpoint(body.url)
    except UrlError as exc:
        return _error(422, str(exc))
    if not mcp_check.SLOTS.acquire(blocking=False):
        return _error(429, BUSY)
    try:
        owner = _user(request)
        try:
            limits.take(limits.ANALYZE, owner, _site(url))
        except limits.Limited as exc:
            return _error(429, str(exc))
        result = mcp_check.check(url)
        return {**result, "id": mcp_check.save(owner, result)}
    finally:
        mcp_check.SLOTS.release()


@app.post("/generate")
def start_generation(body: GenerateRequest, background: BackgroundTasks, request: Request):
    try:
        url = validate_url(body.url)
    except UrlError as exc:
        return _error(422, str(exc))

    # Убираем повторы и приводим к одному порядку
    files = [name for name in config.AVAILABLE_FILES if name in body.files]
    if not files or set(body.files) - set(config.AVAILABLE_FILES):
        return _error(422, "Выберите, что сгенерировать.")
    user, site = _user(request), _site(url)
    try:
        limits.take(limits.GENERATE, user, site)
    except limits.Limited as exc:
        return _error(429, str(exc))

    try:
        task_id = tasks.create_task(owner=user)
    except tasks.AlreadyRunning:
        limits.give_back(limits.GENERATE, user, site)
        return _error(429, ALREADY_RUNNING)
    except tasks.TooManyTasks:
        limits.give_back(limits.GENERATE, user, site)
        return _error(429, BUSY)

    mcp_report = ""
    if body.mcp_check_id and config.REPORT_FILE in files:
        mcp_report = mcp_check.report(body.mcp_check_id, user) or (
            "Проверка MCP-сервера\nРезультат недоступен. Запустите проверку MCP заново."
        )
    background.add_task(
        tasks.run_task, task_id, url, files, not scheme_given(body.url), _platform(body.platform), mcp_report
    )
    return {"task_id": task_id, "status": tasks.PROCESSING}


def _wordpress_base(url: str) -> str:
    """Адрес установки WordPress без анализа: один запрос к введённому адресу, как в анализе.
    Не открылся, не страница или адрес установки с другого сайта — "" (тогда корень домена)."""
    try:
        answer = probe.fetch(url)
    except (probe.NoAnswer, probe.Unusable) as exc:
        log.info("%s не открылся для адреса WordPress: %s", display_url(url), type(exc).__name__)
        return ""
    if answer.status != 200 or not probe.is_html(answer):
        return ""
    found = mcp.wordpress_root(answer.body, answer.url or url)
    return mcp.accept_base(found, url) if found else ""


_mcp_network_slots = threading.BoundedSemaphore(config.MAX_CONCURRENT_ANALYSES)


@app.post("/generate-mcp")
def generate_mcp(body: GenerateMcpRequest):
    """Архив MCP-сервера — сразу в ответе: сайт не обходим, собираем из шаблонов за миллисекунды.

    Попытки генерации не тратит (решение владельца 2026-11-21, этап 11, ответ 5); файлов на диске
    не оставляет — после перезагрузки страница просто запрашивает архив заново.
    """
    try:
        url = validate_url(body.url)
    except UrlError as exc:
        return _error(422, str(exc))
    try:
        answers = mcp.parse_answers(body.mcp)
    except mcp.McpError as exc:
        return _error(422, str(exc))
    choose_scheme = not scheme_given(body.url) and not body.site_base
    base = mcp.accept_base(body.site_base, url)
    detect_wordpress = answers.platform != "wordpress" and answers.run in mcp.OUTSIDE_METHODS
    wordpress_site = False
    if choose_scheme or detect_wordpress or (not base and answers.platform == "wordpress"):
        if not _mcp_network_slots.acquire(blocking=False):
            return _error(429, BUSY)
        try:
            if choose_scheme:
                url = probe.pick_scheme(url) or url
            if detect_wordpress or (not base and answers.platform == "wordpress"):
                found = _wordpress_base(url)
                wordpress_site = bool(found)
                base = base or found
        finally:
            _mcp_network_slots.release()
    plan = mcp.plan(answers, wordpress_site)
    name, data = mcp.build(url, answers, plan, js_only=body.js_only is True, base=base)
    return Response(data, media_type="application/zip", headers={"Content-Disposition": f'attachment; filename="{name}"'})


@app.get("/form")
def base_form():
    """Файлы и анкета MCP до анализа — обе вкладки доступны сразу (этап 13)."""
    return analysis.base_form()


@app.get("/status/{task_id}")
def get_status(task_id: str):
    try:
        task_id = str(uuid.UUID(task_id))
    except ValueError:
        return _error(404, "Задача не найдена.")

    task = tasks.get_task(task_id)
    if task and task.status == tasks.PROCESSING:
        return {"status": tasks.PROCESSING}
    if task and task.status == tasks.ERROR:
        return {"status": tasks.ERROR, "error": task.error}

    # Задача готова — либо сервис перезапускался, а файл на диске остался.
    result = tasks.find_result(task_id)
    if result:
        path, download_name = result
        media_type = _MEDIA_TYPES.get(path.suffix, "text/plain; charset=utf-8")
        headers = {}
        if task and task.site_root:
            headers["X-Site-Root"] = task.site_root
        if task and task.sitemap_partial:
            # Карта сайта неполная — страница покажет пометку (сколько страниц вошло)
            headers[SITEMAP_PARTIAL_HEADER] = str(task.sitemap_partial)
        if task and task.almost_empty:
            headers[ALMOST_EMPTY_HEADER] = "1"  # страница покажет предупреждение
        return FileResponse(path, media_type=media_type, filename=download_name, headers=headers)
    return _error(404, "Задача не найдена или файл уже удалён. Сгенерируйте заново.")
