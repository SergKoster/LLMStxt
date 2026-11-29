"""Проверочные запросы к сайту: какую схему взять и почему обход не удался.

Пользователю показываются только тексты из этого файла, а не ответ сайта и не вывод llms-gen.
"""

import http.client
import logging
import socket
import ssl
import time
import urllib.error
import urllib.request
import urllib.robotparser
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from urllib.parse import urljoin, urlparse

from app import config, deadline, site_checks
from app.sandbox.url_privacy import PRIVATE_URL_MESSAGE, private_url
from app.validation import UrlError, check_port, check_public_host, display_url, is_public_ip, is_test_host, request_url

log = logging.getLogger("llms.probe")

try:  # тот же User-Agent, что у llms-gen: сайт должен ответить нам так же, как ему
    from llms_generator.crawler import ROBOTS_UA, USER_AGENT
except ImportError:  # pragma: no cover
    USER_AGENT, ROBOTS_UA = "llms-generator", "llms-generator"

MAX_BODY_BYTES = 256_000

# --- Тексты ошибок (утверждены владельцем, см. docs/TASKS.md) ---
BLOCKED = "Сайт защищён от автоматических программ и не отдаёт нам свои страницы, поэтому проверить его не получится."
# После удачного анализа не отдал страницы генератору файлов — тогда речь о файлах (этап 13)
BLOCKED_FILES = "Сайт защищён от автоматических программ и не отдаёт нам свои страницы. Сделать файл для этого сайта не получится."
ROBOTS = "Владелец сайта запретил автоматический обход в файле robots.txt. Мы соблюдаем этот запрет, поэтому файл сделать нельзя."
AUTH = "Сайт открывается только после входа по логину и паролю. Такие страницы мы прочитать не можем."
NOT_FOUND = "По этому адресу страницы нет. Проверьте адрес."
SERVER_ERROR = "Сайт сейчас работает с ошибкой. Попробуйте позже."
NO_ANSWER = "Сайт не ответил на запрос. Возможно, он временно недоступен. Попробуйте позже."
NO_SCHEME = "Не получилось открыть сайт ни по https://, ни по http://. Проверьте адрес."
NOT_A_PAGE = "По этому адресу находится не страница сайта, а файл. Укажите адрес страницы."
NO_TEXT = (
    "Сайт открылся, но текста на страницах нет: скорее всего, он появляется только после работы "
    "скриптов в браузере. Такой сайт мы прочитать не можем."
)


class NoAnswer(Exception):
    """Сайт не ответил вовремя или соединение не установилось."""


class Unusable(Exception):
    """Ответ получить нельзя по другой причине: редирект во внутреннюю сеть, ошибка TLS и т.п."""


class BadCertificate(Unusable):
    """Сайт отвечает по https, но его сертификат не проходит проверку."""


@dataclass
class Response:
    status: int
    content_type: str
    body: bytes
    headers: dict[str, str] = field(default_factory=dict)  # имена в нижнем регистре
    url: str = ""  # адрес после всех редиректов


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    """Редирект разрешён только на http/https и только на хост из интернета."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urlparse(urljoin(req.full_url, newurl))
        if private_url(target.geturl()):
            raise Unusable(PRIVATE_URL_MESSAGE)
        if target.scheme not in ("http", "https") or not target.hostname:
            raise Unusable(f"редирект на {target.scheme}")
        try:
            check_port(target.port)
            check_public_host(target.hostname, target.port)
        except UrlError:
            raise Unusable("редирект во внутреннюю сеть, на другой порт или несуществующий хост") from None
        return super().redirect_request(req, fp, code, msg, headers, request_url(newurl))


def safe_create_connection(address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None, *args, **kwargs):
    """Как socket.create_connection, но соединяется только с адресами из интернета.

    Адрес проверяется здесь, в момент соединения, а не только заранее: иначе домен может между
    проверкой и запросом «переехать» на 127.0.0.1 (перепривязка DNS), и запрос уйдёт во
    внутреннюю сеть сервера. Соединяемся с тем самым IP, который проверили, — второго запроса
    к DNS нет.
    """
    host, port = address[0], address[1]
    if port not in config.ALLOWED_PORTS:
        raise Unusable(f"порт {port} не разрешён")
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)  # gaierror — как обычно
    if not infos or not (is_test_host(host) or all(is_public_ip(info[4][0]) for info in infos)):
        raise Unusable("адрес во внутренней сети")
    error: OSError | None = None
    for family, sock_type, proto, _, sockaddr in infos:
        sock = socket.socket(family, sock_type, proto)
        try:
            if timeout is not socket._GLOBAL_DEFAULT_TIMEOUT:
                sock.settimeout(deadline.remaining(timeout))
            if source_address:
                sock.bind(source_address)
            sock.connect(sockaddr)
            return sock
        except OSError as exc:
            error = exc
            sock.close()
    raise error or OSError("не удалось соединиться")


class _SafeHTTPConnection(http.client.HTTPConnection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._create_connection = safe_create_connection


class _SafeHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._create_connection = safe_create_connection


class _SafeHTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(_SafeHTTPConnection, req)


class _SafeHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_SafeHTTPSConnection, req, context=self._context)


# ProxyHandler({}) — без прокси из настроек системы: через прокси адрес сайта решал бы уже он,
# и наша проверка IP не сработала бы.
_opener = urllib.request.build_opener(
    urllib.request.ProxyHandler({}), _SafeHTTPHandler, _SafeHTTPSHandler, _SafeRedirect
)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_direct_opener = urllib.request.build_opener(
    urllib.request.ProxyHandler({}), _SafeHTTPHandler, _SafeHTTPSHandler, _NoRedirect
)


def _headers(message) -> dict[str, str]:
    return {name.lower(): value for name, value in message.items()} if message else {}


def fetch(
    url: str,
    user_agent: str = USER_AGENT,
    timeout: float | None = None,
    max_bytes: int = MAX_BODY_BYTES,
    json_body: bytes | None = None,
    *,
    request_headers: dict[str, str] | None = None,
    follow_redirects: bool = True,
    stream_match: Callable[[bytes], bool] | None = None,
) -> Response:
    """GET-запрос (с json_body — POST с JSON). Любой HTTP-ответ (и 403, и 500) возвращается;
    без ответа — NoAnswer/Unusable.

    Тело читается не больше max_bytes — остальное не скачиваем. На всё тело — не дольше
    timeout секунд в сумме: таймаут сокета считается на каждый кусок, и сайт, который отдаёт
    ответ по байту, иначе держал бы запрос часами.
    """
    if private_url(url):
        raise Unusable(PRIVATE_URL_MESSAGE)
    headers = {"User-Agent": user_agent}
    if json_body is not None:
        headers.update({"Content-Type": "application/json", "Accept": "application/json, text/event-stream"})
    headers.update(request_headers or {})
    request = urllib.request.Request(request_url(url), data=json_body, headers=headers)
    timeout = deadline.remaining(timeout or config.REQUEST_TIMEOUT_SECONDS)
    read_until = time.monotonic() + timeout
    opener = _opener if follow_redirects else _direct_opener
    try:
        with opener.open(request, timeout=timeout) as resp:
            headers = _headers(resp.headers)
            content_type = headers.get("content-type", "")
            match = stream_match if content_type.split(";")[0].strip().lower() == "text/event-stream" else None
            body = _read_body(resp, max_bytes, read_until, match)
            return Response(resp.status, content_type, body, headers, resp.url)
    except urllib.error.HTTPError as exc:
        with exc:
            headers = _headers(exc.headers)
            return Response(exc.code, headers.get("content-type", ""), b"", headers, exc.url or url)
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, (TimeoutError, socket.timeout, ConnectionError)):
            raise NoAnswer(str(exc.reason)) from None
        if isinstance(exc.reason, ssl.SSLCertVerificationError):
            raise BadCertificate(str(exc.reason)) from None
        raise Unusable(str(exc.reason)) from None
    except (TimeoutError, ConnectionError) as exc:
        raise NoAnswer(str(exc)) from None
    except OSError as exc:  # обрыв посреди ответа и прочие сетевые сбои
        raise Unusable(str(exc)) from None


def certificate_dates(host: str, timeout: float | None = None) -> tuple[datetime, datetime] | None:
    """(с какого числа, до какого числа) действует сертификат https сайта, UTC. Не удалось узнать — None.

    Отдельное соединение по тем же правилам (только интернет, порт 443), без HTTP-запроса.
    """
    context = ssl.create_default_context()
    try:
        sock = safe_create_connection((host, 443), timeout or config.ANALYSIS_REQUEST_TIMEOUT_SECONDS)
        with context.wrap_socket(sock, server_hostname=host) as tls:
            cert = tls.getpeercert()
        starts = datetime.fromtimestamp(ssl.cert_time_to_seconds(cert["notBefore"]), tz=timezone.utc)
        expires = datetime.fromtimestamp(ssl.cert_time_to_seconds(cert["notAfter"]), tz=timezone.utc)
    except (OSError, Unusable, ssl.SSLError, ValueError, KeyError, TypeError):
        return None
    return starts, expires


def _read_body(resp, max_bytes: int, deadline: float, match: Callable[[bytes], bool] | None = None) -> bytes:
    """Тело ответа кусками (read1 отдаёт то, что уже пришло) с общим сроком deadline."""
    parts: list[bytes] = []
    size = 0
    while size < max_bytes:
        if time.monotonic() > deadline:
            raise NoAnswer("ответ идёт слишком медленно")
        chunk = resp.read1(min(65536, max_bytes - size))
        if not chunk:
            break
        parts.append(chunk)
        size += len(chunk)
        if match is not None and match(chunk):
            break
    return b"".join(parts)


def pick_scheme(url: str) -> str | None:
    """Для адреса, где схему подставили мы: https, если сайт по нему отвечает, иначе http.

    «Отвечает» — любой HTTP-ответ, даже ошибка: значит, сайт по https есть.
    Не открылся ни так, ни так — None.
    """
    rest = url.split("://", 1)[1]
    for scheme in ("https", "http"):
        candidate = f"{scheme}://{rest}"
        try:
            fetch(candidate)
            return candidate
        except (NoAnswer, Unusable) as exc:
            log.info("%s не открылся: %s", display_url(candidate), type(exc).__name__)
    return None


def _robots_forbid(url: str) -> bool:
    """robots.txt запрещает llms-gen эту страницу. Решаем так же, как llms-gen 0.3.2:
    нет файла, он недоступен или в нём только правила для `*` — запрета нет."""
    try:
        resp = fetch(urljoin(url, "/robots.txt"), user_agent="Python-urllib")
    except (NoAnswer, Unusable):
        return False
    if resp.status != 200:
        return False
    parser = urllib.robotparser.RobotFileParser()
    parser.parse(resp.body.decode("utf-8", errors="ignore").splitlines())
    return bool(parser.entries) and not parser.can_fetch(ROBOTS_UA, url)


def looks_like_html(body: bytes) -> bool:
    head = body[:512].lstrip().lower()
    return head.startswith((b"<!doctype html", b"<html")) or b"<html" in head


def is_html(resp: Response) -> bool:
    return "text/html" in resp.content_type.lower() or looks_like_html(resp.body)


def text_for_status(status: int) -> str | None:
    """Готовый текст для ответа сайта с ошибкой. 200 и непонятные коды — None."""
    if status == 401:
        return AUTH
    if status in (403, 429):
        return BLOCKED
    if status in (404, 410):
        return NOT_FOUND
    if status >= 500:
        return SERVER_ERROR
    return None


def diagnose(url: str) -> str | None:
    """Понятная причина, почему llms-gen не нашёл ни одной страницы. Не ясно — None."""
    try:
        resp = fetch(url)
    except NoAnswer:
        return NO_ANSWER
    except Unusable as exc:
        log.info("Проверка %s не дала ответа: %s", display_url(url), type(exc).__name__)
        return None

    if resp.status != 200:
        text = text_for_status(resp.status)
        return BLOCKED_FILES if text == BLOCKED else text
    if not is_html(resp):
        return NOT_A_PAGE
    if _robots_forbid(url):
        return ROBOTS
    if site_checks.looks_empty(resp.body):
        return NO_TEXT
    return None
