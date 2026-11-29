"""Хранилище задач в памяти и фоновая функция генерации."""

import logging
import os
import shutil
import threading
import time
import uuid
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urljoin

from datetime import date

from app import analysis, config, deadline, instructions
from app.generator import GenerationError, Produced, generate
from app.site_checks import Platform

log = logging.getLogger("llms.tasks")

PROCESSING = "processing"
DONE = "done"
ERROR = "error"


@dataclass
class Task:
    status: str = PROCESSING
    error: str = ""
    sitemap_partial: int | None = None  # карта сайта неполная: сколько в ней страниц
    almost_empty: bool = False  # файлы почти пустые: текст сайта рисуют скрипты (этап 9.2.5)
    expires: float = field(default_factory=lambda: time.monotonic() + config.GENERATION_TIMEOUT_SECONDS)
    site_root: str = ""
    owner: str = ""  # IP пользователя: одновременно у него может идти одна генерация
    created_at: float = field(default_factory=time.time)


_tasks: dict[str, Task] = {}
_lock = threading.Lock()
_slots = threading.Semaphore(config.MAX_CONCURRENT_GENERATIONS)


class TooManyTasks(Exception):
    """Очередь полна или кончается место на диске."""


class AlreadyRunning(Exception):
    """У этого пользователя уже идёт генерация."""


# Готовый результат задачи — всегда один файл в OUTPUT_DIR. Его имя говорит, что внутри.
_RESULTS = (
    (".txt", config.LLMS_FILE),
    (".full.txt", config.FULL_FILE),
    (".sitemap.xml", config.SITEMAP_FILE),
    (".report.txt", config.REPORT_FILE),
    (".zip", config.ARCHIVE_NAME),
)
_SUFFIX_BY_FILE = {name: suffix for suffix, name in _RESULTS}


def find_result(task_id: str) -> tuple[Path, str] | None:
    """Готовый файл задачи и имя, под которым его скачает пользователь."""
    for suffix, download_name in _RESULTS:
        path = config.OUTPUT_DIR / f"{task_id}{suffix}"
        if path.is_file():
            return path, download_name
    return None


def instruction_text(
    files: list[str],
    sitemap_partial: int | None = None,
    platform: Platform | None = None,
    root: str = "",
) -> str:
    """Файл-инструкция для архива: что за файлы внутри и куда их положить на этой платформе.

    Переносы строк CRLF — чтобы старый Блокнот Windows не склеил текст в одну строку.
    root — корень сайта («https://mysite.ru/»): в инструкции — настоящие адреса файлов на сайте.
    MCP-сервер — своя генерация со своей инструкцией (mcp.build, этап 11).
    """
    platform = platform or Platform()
    root = root or "ваш-сайт/"
    parts = []
    for name in files:
        about = instructions.about(name, platform, root)
        if name == config.SITEMAP_FILE and sitemap_partial:
            about += " " + config.SITEMAP_PARTIAL_NOTE.format(pages=sitemap_partial)
        parts.append(f"{name}\r\n{about}")
    phrase = instructions.ai_phrase(files, platform, root)
    if phrase:
        parts.append(phrase)
    return "\r\n\r\n".join(parts) + "\r\n"


def _pack(
    task_id: str,
    produced: dict[str, Path],
    files: list[str],
    sitemap_partial: int | None = None,
    platform: Platform | None = None,
    root: str = "",
) -> None:
    """Один выбранный файл отдаём как есть, несколько — одним zip-архивом."""
    if len(files) == 1:
        os.replace(produced[files[0]], config.OUTPUT_DIR / f"{task_id}{_SUFFIX_BY_FILE[files[0]]}")
        return
    archive = config.OUTPUT_DIR / f"{task_id}.zip"
    part = produced[files[0]].parent / "archive.part"  # чтобы не отдать недописанный архив
    with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED) as zf:
        for name in files:
            zf.write(produced[name], arcname=name)
        zf.writestr(config.INSTRUCTION_NAME, instruction_text(files, sitemap_partial, platform, root))
    deadline.remaining(config.GENERATION_TIMEOUT_SECONDS)
    os.replace(part, archive)


def output_size(directory: Path) -> int:
    """Сколько байт занимают готовые файлы и рабочие папки."""
    total = 0
    for path in directory.rglob("*") if directory.exists() else ():
        try:
            if path.is_file():
                total += path.stat().st_size
        except OSError:
            pass  # файл удалили, пока считали
    return total


def create_task(owner: str = "") -> str:
    if output_size(config.OUTPUT_DIR) >= config.MAX_OUTPUT_BYTES:
        log.warning("Папка с файлами заполнена до предела, новые генерации не принимаем")
        raise TooManyTasks
    with _lock:
        for task in _tasks.values():
            _expire(task)
        active = [task for task in _tasks.values() if task.status == PROCESSING]
        if owner and any(task.owner == owner for task in active):
            raise AlreadyRunning
        if len(active) >= config.MAX_ACTIVE_TASKS:
            raise TooManyTasks
        task_id = str(uuid.uuid4())
        _tasks[task_id] = Task(owner=owner)
        return task_id


def _expire(task: Task) -> None:
    if task.status == PROCESSING and time.monotonic() >= task.expires:
        task.status = ERROR
        task.error = str(deadline.Expired())


def get_task(task_id: str) -> Task | None:
    with _lock:
        task = _tasks.get(task_id)
        if task:
            _expire(task)
        return task


def _finish(
    task_id: str, status: str, error: str = "", sitemap_partial: int | None = None, almost_empty: bool = False,
    site_root: str = "",
) -> None:
    with _lock:
        task = _tasks.get(task_id)
        if task:
            _expire(task)
        if task and task.status == PROCESSING:
            task.site_root = site_root
            task.status = status
            task.error = error
            task.sitemap_partial = sitemap_partial
            task.almost_empty = almost_empty


REPORT_WAIT_SECONDS = 60  # сколько ждать свободного места для анализа, если сервис занят


def make_report(url: str, work_dir: Path, guess_scheme: bool, mcp_report: str = "") -> Path:
    """отчёт.txt: сайт проверяется заново (данным со страницы не верим), текст — analysis.report_text."""
    until = time.monotonic() + REPORT_WAIT_SECONDS
    while True:
        try:
            deadline.remaining(REPORT_WAIT_SECONDS)
            result = analysis.analyze(url, guess_scheme=guess_scheme)
            break
        except analysis.AnalysisError as exc:
            raise GenerationError(str(exc)) from None
        except analysis.Busy:
            if time.monotonic() >= until:
                raise GenerationError(analysis.BUSY) from None
            time.sleep(deadline.remaining(2))
    work_dir.mkdir(parents=True, exist_ok=True)
    path = work_dir / "report.txt"
    text = analysis.report_text(result, date.today())
    if mcp_report:
        text = text.rstrip() + "\r\n\r\n" + mcp_report.replace("\n", "\r\n") + "\r\n"
    path.write_text(text, encoding="utf-8", newline="")
    return path


def run_task(
    task_id: str,
    url: str,
    files: list[str],
    guess_scheme: bool = False,
    platform: Platform | None = None,
    mcp_report: str = "",
) -> None:
    """Фоновая функция: запускается через BackgroundTasks в отдельном потоке.

    platform — на чём сделан сайт (по анализу): от неё зависит инструкция в архиве.
    """
    work_dir = config.OUTPUT_DIR / f"{task_id}.work"
    task = get_task(task_id)
    if not task or task.status != PROCESSING:
        return
    token = deadline.end.set(task.expires)
    acquired = False
    try:
        if not _slots.acquire(timeout=deadline.remaining(config.GENERATION_TIMEOUT_SECONDS)):
            raise deadline.Expired
        acquired = True
        want_sitemap = config.SITEMAP_FILE in files
        if any(name in config.CRAWL_FILES for name in files):
            produced = generate(
                url, work_dir, full=config.FULL_FILE in files, guess_scheme=guess_scheme, sitemap=want_sitemap
            )
        else:
            produced = Produced()  # только отчёт: обход сайта не нужен
        if config.REPORT_FILE in files:
            produced[config.REPORT_FILE] = make_report(
                produced.site_url or url, work_dir, guess_scheme and not produced.site_url, mcp_report
            )
        sitemap_partial = produced.sitemap_partial if want_sitemap else None
        root = urljoin(produced.site_url or url, "/")  # схему могла выбрать генерация
        deadline.remaining(config.GENERATION_TIMEOUT_SECONDS)
        _pack(task_id, produced, files, sitemap_partial, platform, root)
    except (GenerationError, deadline.Expired) as exc:
        _finish(task_id, ERROR, str(exc))
    except Exception as exc:
        log.error("Неожиданная ошибка в задаче %s: %s", task_id, type(exc).__name__)
        _finish(task_id, ERROR, "Внутренняя ошибка сервиса. Попробуйте ещё раз.")
    else:
        _finish(task_id, DONE, sitemap_partial=sitemap_partial, almost_empty=produced.almost_empty, site_root=root)
    finally:
        deadline.end.reset(token)
        if acquired:
            _slots.release()
        shutil.rmtree(work_dir, ignore_errors=True)


def forget_old_tasks(max_age: float, now: float | None = None) -> int:
    """Удаляет из памяти завершённые задачи старше max_age секунд."""
    now = time.time() if now is None else now
    with _lock:
        old = [
            task_id
            for task_id, task in _tasks.items()
            if task.status != PROCESSING and now - task.created_at > max_age
        ]
        for task_id in old:
            del _tasks[task_id]
    return len(old)
