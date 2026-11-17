"""Проверка URL, который прислал пользователь."""

import ipaddress
import re
import socket
from urllib.parse import urlparse

from app import config

_SCHEME = re.compile(r"^[a-z][a-z0-9+.-]*://", re.IGNORECASE)


class UrlError(ValueError):
    """URL не подходит. Текст ошибки показывается пользователю."""


# Черновик текста агента, утверждает владелец (docs/TASKS.md, 6.1.4)
PORT_NOT_ALLOWED = "Укажите адрес сайта без номера порта (без «:8080» и т. п.)."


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


def check_public_host(host: str, port: int | None) -> None:
    """Хост существует и смотрит в интернет, а не во внутреннюю сеть сервера. Иначе UrlError."""
    try:
        infos = socket.getaddrinfo(host, port or 443, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError):
        raise UrlError("Сайт не найден. Проверьте, нет ли опечатки в адресе.") from None
    if not infos or not all(is_public_ip(info[4][0]) for info in infos):
        raise UrlError("Этот адрес недоступен для генерации.")


def scheme_given(raw: str) -> bool:
    """Пользователь сам написал схему (`https://`, `http://` или любую другую)."""
    return bool(_SCHEME.match((raw or "").strip()))


def validate_url(raw: str) -> str:
    """Возвращает очищенный URL или бросает UrlError с понятным текстом.

    Адрес без схемы (`priisk.pro`) получает `https://`; какую схему брать на самом деле,
    решает generator перед обходом.
    """
    url = (raw or "").strip()
    if not url:
        raise UrlError("Введите адрес сайта.")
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
    if not host or any(ch.isspace() for ch in url):
        raise UrlError("Адрес записан с ошибкой.")

    check_port(port)
    # Не даём ходить через сервис во внутреннюю сеть сервера.
    check_public_host(host, port)
    return url
