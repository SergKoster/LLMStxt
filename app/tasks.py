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

from app import config, instructions, mcp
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


@dataclass
class McpOrder:
    """Что пользователь ответил в анкете MCP-сервера и что ему за это положено."""

    answers: mcp.Answers
    plan: mcp.Plan


def instruction_text(
    files: list[str],
    sitemap_partial: int | None = None,
    mcp_section: str | None = None,
    platform: Platform | None = None,
    root: str = "",
) -> str:
    """Файл-инструкция для архива: что за файлы внутри и куда их положить на этой платформе.

    Переносы строк CRLF — чтобы старый Блокнот Windows не склеил текст в одну строку.
    mcp_section — готовый раздел про MCP-сервер (mcp.instruction_text). root — корень сайта
    («https://mysite.ru/»): в инструкции — настоящие адреса файлов на сайте.
    """
    platform = platform or Platform()
    root = root or "ваш-сайт/"
    parts = []
    for name in files:
        if name == config.MCP_FILE:
            parts.append(mcp_section or "")
            continue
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
    mcp_files: dict[str, str] | None = None,
    mcp_section: str | None = None,
    platform: Platform | None = None,
    root: str = "",
) -> None:
    """Один выбранный файл отдаём как есть, несколько — одним zip-архивом.

    MCP-сервер — всегда архивом: к mcp.php нужна инструкция. mcp_files — {имя: текст}.
    """
    if len(files) == 1 and config.MCP_FILE not in files:
        os.replace(produced[files[0]], config.OUTPUT_DIR / f"{task_id}{_SUFFIX_BY_FILE[files[0]]}")
        return
    archive = config.OUTPUT_DIR / f"{task_id}.zip"
    part = archive.with_name(archive.name + ".part")  # чтобы не отдать недописанный архив
    with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED) as zf:
        for name in files:
            if name == config.MCP_FILE:
                for mcp_name, text in (mcp_files or {}).items():
                    zf.writestr(mcp_name, text.encode("utf-8"))
            else:
                zf.write(produced[name], arcname=name)
        zf.writestr(config.INSTRUCTION_NAME, instruction_text(files, sitemap_partial, mcp_section, platform, root))
    os.replace(part, archive)


def mcp_files(url: str, order: McpOrder) -> tuple[dict[str, str], str]:
    """Файлы MCP-сервера для архива и раздел инструкции.

    Шаблон для промптов без готового файла — «страницы»: его проще всего перенести на другой хостинг.
    """
    server = mcp.server_config(url, order.answers)
    files = {mcp.PHP_FILE: mcp.render_php(order.plan.template or "pages", server)}
    if order.plan.prompts:
        files[mcp.PROMPTS_FILE] = mcp.prompts_text(server["site_url"], order.answers, order.plan)
    return files, mcp.instruction_text(url, order.answers, order.plan)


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
        active = [task for task in _tasks.values() if task.status == PROCESSING]
        if owner and any(task.owner == owner for task in active):
            raise AlreadyRunning
        if len(active) >= config.MAX_ACTIVE_TASKS:
            raise TooManyTasks
        task_id = str(uuid.uuid4())
        _tasks[task_id] = Task(owner=owner)
        return task_id


def get_task(task_id: str) -> Task | None:
    with _lock:
        return _tasks.get(task_id)


def _finish(
    task_id: str, status: str, error: str = "", sitemap_partial: int | None = None, almost_empty: bool = False
) -> None:
    with _lock:
        task = _tasks.get(task_id)
        if task:
            task.status = status
            task.error = error
            task.sitemap_partial = sitemap_partial
            task.almost_empty = almost_empty


def run_task(
    task_id: str,
    url: str,
    files: list[str],
    guess_scheme: bool = False,
    mcp_order: McpOrder | None = None,
    platform: Platform | None = None,
) -> None:
    """Фоновая функция: запускается через BackgroundTasks в отдельном потоке.

    Обход сайта (llms-gen) — только если выбран хотя бы один файл, которому он нужен.
    platform — на чём сделан сайт (по анализу): от неё зависит инструкция в архиве.
    """
    work_dir = config.OUTPUT_DIR / f"{task_id}.work"
    with _slots:
        try:
            want_sitemap = config.SITEMAP_FILE in files
            if any(name in config.CRAWL_FILES for name in files):
                produced = generate(
                    url, work_dir, full=config.FULL_FILE in files, guess_scheme=guess_scheme, sitemap=want_sitemap
                )
            else:
                produced = Produced()
            sitemap_partial = produced.sitemap_partial if want_sitemap else None
            extra, section = mcp_files(url, mcp_order) if mcp_order else ({}, None)
            root = urljoin(produced.site_url or url, "/")  # схему могла выбрать генерация
            _pack(task_id, produced, files, sitemap_partial, extra, section, platform, root)
        except GenerationError as exc:
            _finish(task_id, ERROR, str(exc))
        except Exception:
            log.exception("Неожиданная ошибка в задаче %s", task_id)
            _finish(task_id, ERROR, "Внутренняя ошибка сервиса. Попробуйте ещё раз.")
        else:
            _finish(task_id, DONE, sitemap_partial=sitemap_partial, almost_empty=produced.almost_empty)
        finally:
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
