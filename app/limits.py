"""Лимит попыток: сколько анализов и генераций можно запустить за час.

Два счётчика на каждое действие: по пользователю (IP) и по проверяемому сайту (от всех
пользователей вместе, чтобы через нас нельзя было нагружать чужой сайт). Числа — решение
владельца (docs/TASKS.md, этап 6).

Счётчики в памяти: сервис — один процесс (`--workers 1`), Redis по правилам проекта не берём.
После перезапуска счётчики обнуляются — для защиты от перегрузки этого достаточно.
IP хранится только здесь и только пока он нужен для окна лимита; в логи не пишется.
"""

import ipaddress
import math
import threading
import time
from collections import deque

from app import config

ANALYZE = "analyze"
GENERATE = "generate"

# Тексты утверждены владельцем (docs/TASKS.md, 6, ответ 3)
TOO_MANY_USER = "Вы сделали слишком много проверок подряд. Попробуйте снова через {minutes} мин."
TOO_MANY_SITE = "Этот сайт сейчас проверяли слишком часто. Попробуйте снова через {minutes} мин."


class Limited(Exception):
    """Лимит исчерпан. Текст показывается пользователю."""


class Window:
    """Не больше `limit` событий на ключ за последние `seconds` секунд."""

    def __init__(self, limit: int, seconds: float):
        self.limit = limit
        self.seconds = seconds
        self._hits: dict[str, deque[float]] = {}

    def _fresh(self, key: str, now: float) -> deque[float]:
        hits = self._hits.get(key, deque())
        while hits and now - hits[0] >= self.seconds:
            hits.popleft()
        return hits

    def wait(self, key: str, now: float) -> float:
        """Сколько секунд ждать до свободного места; 0 — место есть."""
        hits = self._fresh(key, now)
        if len(hits) < self.limit:
            return 0.0
        return hits[0] + self.seconds - now

    def add(self, key: str, now: float) -> None:
        hits = self._fresh(key, now)
        hits.append(now)
        self._hits[key] = hits

    def remove_last(self, key: str) -> None:
        hits = self._hits.get(key)
        if hits:
            hits.pop()

    def forget_old(self, now: float) -> None:
        """Убирает ключи, у которых не осталось событий в окне, — чтобы память не росла."""
        for key in list(self._hits):
            if not self._fresh(key, now):
                del self._hits[key]


def _windows() -> dict[str, tuple[Window, Window]]:
    """{действие: (окно по пользователю, окно по сайту)}."""
    hour = config.LIMIT_WINDOW_SECONDS
    return {
        ANALYZE: (Window(config.USER_ANALYSES_PER_HOUR, hour), Window(config.SITE_ANALYSES_PER_HOUR, hour)),
        GENERATE: (Window(config.USER_GENERATIONS_PER_HOUR, hour), Window(config.SITE_GENERATIONS_PER_HOUR, hour)),
    }


_lock = threading.Lock()
_state = _windows()


def reset() -> None:
    """Пустые счётчики с текущими числами из config (для тестов)."""
    global _state
    with _lock:
        _state = _windows()


def user_key(address: str) -> str:
    """Ключ пользователя для лимита: IPv4 — сам адрес, IPv6 — его блок /64.

    У пользователя IPv6 обычно целый блок /64, и адрес в нём можно менять хоть на каждый запрос.
    """
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return address
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped:
            return str(ip.ipv4_mapped)
        return str(ipaddress.ip_network(f"{ip}/64", strict=False))
    return str(ip)


def site_key(host: str) -> str:
    """mysite.ru и www.mysite.ru — один сайт."""
    return host.lower().rstrip(".").removeprefix("www.")


def _minutes(seconds: float) -> int:
    return max(1, math.ceil(seconds / 60))


def take(action: str, user: str, site: str, now: float | None = None) -> None:
    """Засчитывает попытку. Лимит исчерпан — Limited с готовым текстом, попытка не засчитана."""
    now = time.time() if now is None else now
    user_window, site_window = _state[action]
    with _lock:
        wait = user_window.wait(user, now)
        if wait:
            raise Limited(TOO_MANY_USER.format(minutes=_minutes(wait)))
        wait = site_window.wait(site, now)
        if wait:
            raise Limited(TOO_MANY_SITE.format(minutes=_minutes(wait)))
        user_window.add(user, now)
        site_window.add(site, now)


def give_back(action: str, user: str, site: str) -> None:
    """Возвращает попытку, если работа так и не началась (например, «сервис занят»)."""
    user_window, site_window = _state[action]
    with _lock:
        user_window.remove_last(user)
        site_window.remove_last(site)


def forget_old(now: float | None = None) -> None:
    now = time.time() if now is None else now
    with _lock:
        for windows in _state.values():
            for window in windows:
                window.forget_old(now)
