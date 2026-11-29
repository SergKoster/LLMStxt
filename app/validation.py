"""Проверка URL, который прислал пользователь."""

import ipaddress
import re
import socket
from urllib.parse import quote, urlparse, urlsplit

from app.sandbox.url_privacy import PRIVATE_URL_MESSAGE, private_url
from app import config

_SCHEME = re.compile(r"^[a-z][a-z0-9+.-]*://", re.IGNORECASE)


class UrlError(ValueError):
    """URL не подходит. Текст ошибки показывается пользователю."""


# Черновик текста агента, утверждает владелец (docs/TASKS.md, 6.1.4)
PORT_NOT_ALLOWED = "Укажите адрес сайта без номера порта (без «:8080» и т. п.)."

# Локальные адреса и чужие платформы (решение владельца 2026-11-19, этап 10.2–10.3).
# Те же тексты — в app.js (checkUrl), менять вместе.
LOCAL_COMPUTER = (
    "Это адрес сайта на вашем компьютере — из интернета его не видно. Сначала опубликуйте сайт, "
    "потом введите его адрес."
)
LOCAL_NETWORK = (
    "Это адрес внутри вашей домашней или рабочей сети — из интернета его не видно. Введите адрес "
    "опубликованного сайта."
)
LOCAL_FILE = (
    "Это путь к файлу на вашем компьютере. Сервис проверяет только опубликованные сайты — введите "
    "адрес сайта в интернете."
)
FOREIGN_PLATFORM = "Это ссылка на страницу {where}, а не адрес вашего сайта. Введите адрес самого сайта."
GITHUB_PAGES_HINT = " Если сайт опубликован через GitHub Pages, его адрес вида имя.github.io."
# Хост (и его поддомены) → где эта страница. *.github.io — настоящие сайты, их тут нет.
FOREIGN_HOSTS = (
    ("github.com", "в GitHub"), ("gitlab.com", "в GitLab"), ("t.me", "в Telegram"),
    ("vk.com", "во ВКонтакте"), ("ok.ru", "в Одноклассниках"), ("instagram.com", "в Instagram"),
    ("facebook.com", "в Facebook"), ("youtube.com", "на YouTube"), ("wildberries.ru", "на Wildberries"),
    ("ozon.ru", "на Ozon"), ("avito.ru", "на Авито"), ("docs.google.com", "в Google Документах"),
    ("drive.google.com", "на Google Диске"), ("disk.yandex.ru", "на Яндекс Диске"),
)
_FILE_PATH = re.compile(r"^(?:file:|[a-z]:[\\/]|\\\\|/)", re.IGNORECASE)  # C:\…, \\сервер\…, /home/…, file://


def check_not_local(raw: str, host: str | None) -> None:
    """Адрес не на компьютере пользователя и не в его сети — понятная ошибка вместо общей."""
    if _FILE_PATH.match(raw):
        raise UrlError(LOCAL_FILE)
    if not host:
        return
    host = host.lower().rstrip(".")
    if host == "localhost" or host.endswith(".localhost"):
        raise UrlError(LOCAL_COMPUTER)
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return
    if ip.is_loopback or ip.is_unspecified:
        raise UrlError(LOCAL_COMPUTER)
    if ip.is_private or ip.is_link_local:
        raise UrlError(LOCAL_NETWORK)


def check_not_foreign(host: str) -> None:
    """Ссылка на страницу в чужом сервисе (GitHub, ВКонтакте…), а не адрес своего сайта."""
    host = host.lower().rstrip(".")
    for suffix, where in FOREIGN_HOSTS:
        if host == suffix or host.endswith("." + suffix):
            text = FOREIGN_PLATFORM.format(where=where)
            raise UrlError(text + GITHUB_PAGES_HINT if suffix == "github.com" else text)


_NAT64 = ipaddress.ip_network("64:ff9b::/96")  # IPv6-запись IPv4-адреса для шлюза NAT64
_IPV4_COMPATIBLE = ipaddress.ip_network("::/96")  # устаревшая запись «::1.2.3.4», сайтам не нужна


def is_public_ip(address: str) -> bool:
    """IP смотрит в интернет: не localhost, не домашняя/офисная сеть, не служебные адреса облака.

    Если внутри IPv6 спрятан IPv4 (::ffff:10.0.0.1, 64:ff9b::a00:1), проверяем этот IPv4: через
    шлюз NAT64 такой адрес ведёт прямо во внутреннюю сеть. Та же копия правила — в
    sandbox/sitecustomize.py, менять вместе.
    """
    ip = ipaddress.ip_address(address.split("%", 1)[0])  # у IPv6 бывает «%интерфейс»
    if isinstance(ip, ipaddress.IPv6Address):
        if ip in _IPV4_COMPATIBLE:
            return False
        embedded = ip.ipv4_mapped or (ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF) if ip in _NAT64 else None)
        if embedded is not None:
            ip = embedded
    return ip.is_global and not ip.is_multicast


def check_port(port: int | None) -> None:
    """Только обычные порты сайтов (решение владельца): иначе через сервис можно
    «прозванивать» порты чужих серверов."""
    if port is not None and port not in config.ALLOWED_PORTS:
        raise UrlError(PORT_NOT_ALLOWED)


def is_test_host(host: str | None) -> bool:
    """Тестовый сайт стенда (config.TEST_HOSTS, этап 15): ему можно быть во внутренней сети."""
    suffix = config.TEST_HOSTS
    host = (host or "").lower().rstrip(".")
    return bool(suffix) and (host == suffix or host.endswith("." + suffix))


def check_public_host(host: str, port: int | None) -> None:
    """Хост существует и смотрит в интернет, а не во внутреннюю сеть сервера. Иначе UrlError."""
    try:
        infos = socket.getaddrinfo(host, port or 443, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError):
        raise UrlError("Сайт не найден. Проверьте, нет ли опечатки в адресе.") from None
    if not infos:
        raise UrlError("Этот адрес недоступен для генерации.")
    if is_test_host(host):
        return
    addresses = [info[4][0] for info in infos]
    if not all(is_public_ip(address) for address in addresses):
        # Имя ведёт на компьютер или во внутреннюю сеть (этап 10.2: понятный текст вместо общего)
        loopback = any(ipaddress.ip_address(a.split("%", 1)[0]).is_loopback for a in addresses)
        raise UrlError(LOCAL_COMPUTER if loopback else LOCAL_NETWORK)


def scheme_given(raw: str) -> bool:
    """Пользователь сам написал схему (`https://`, `http://` или любую другую)."""
    return bool(_SCHEME.match((raw or "").strip()))


def display_url(url: str) -> str:
    """Адрес для отчётов и журналов без данных входа, параметров и фрагмента."""
    parts = urlsplit(url)
    return parts._replace(netloc=parts.netloc.rsplit("@", 1)[-1], query="", fragment="").geturl()


def request_url(url: str) -> str:
    parts = urlsplit(url)
    host = parts.netloc
    if not host.isascii():
        host = host.encode("idna").decode("ascii")
    return parts._replace(
        netloc=host, path=quote(parts.path, safe="/%:@!$&'()*+,;=-._~"),
        query=quote(parts.query, safe="/?%:@!$&'()*+,;=-._~"), fragment="",
    ).geturl()


def validate_url(raw: str) -> str:
    """Возвращает очищенный URL или бросает UrlError с понятным текстом.

    Адрес без схемы (`priisk.pro`) получает `https://`; какую схему брать на самом деле,
    решает generator перед обходом.
    """
    url = (raw or "").strip()
    if not url:
        raise UrlError("Введите адрес сайта.")
    check_not_local(url, None)  # путь к файлу — до того, как к нему припишут https://
    if not scheme_given(url):
        url = f"https://{url}"
    if len(url) > config.MAX_URL_LENGTH:
        raise UrlError("Адрес слишком длинный.")
    if not url.lower().startswith(("http://", "https://")):
        raise UrlError("Адрес должен начинаться с http:// или https://")

    try:
        parsed = urlparse(url)
        host = parsed.hostname
        port = parsed.port
    except ValueError:
        raise UrlError("Адрес записан с ошибкой.") from None
    if parsed.username is not None or parsed.password is not None:
        raise UrlError("Укажите адрес сайта без логина и пароля.")
    if private_url(url):
        raise UrlError(PRIVATE_URL_MESSAGE)
    if not host or any(ch.isspace() for ch in url):
        raise UrlError("Адрес записан с ошибкой.")

    check_not_local(url, host)  # раньше проверки порта: localhost:5173 — не про порт
    check_not_foreign(host)
    check_port(port)
    # Не даём ходить через сервис во внутреннюю сеть сервера.
    check_public_host(host, port)
    return request_url(url)
