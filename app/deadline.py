"""Общий срок фоновой генерации, включая запросы при составлении отчёта."""

import time
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar, copy_context

from app import config

end = ContextVar("generation_deadline", default=None)


class Expired(Exception):
    def __str__(self):
        return (f"Не уложились в {config.GENERATION_TIMEOUT_SECONDS} секунд: "
                "сайт слишком большой или отвечает слишком медленно.")


def remaining(limit: float) -> float:
    until = end.get()
    if until is None:
        return limit
    left = until - time.monotonic()
    if left <= 0:
        raise Expired
    return min(left, limit)


class RequestPool(ThreadPoolExecutor):
    """Передаёт срок задачи параллельным запросам анализа."""

    def submit(self, fn, /, *args, **kwargs):
        return super().submit(copy_context().run, fn, *args, **kwargs)
