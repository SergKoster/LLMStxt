"""Защита процесса llms-gen: соединения только с адресами из интернета и только на порты 80/443.

Этот файл не импортируется сервисом. generator.py кладёт его папку в PYTHONPATH процесса
llms-gen, а Python при старте сам выполняет файл с именем sitecustomize. Мы подменяем
socket.getaddrinfo — через него проходит каждое соединение requests, в том числе после
редиректов. Проверка идёт в момент соединения, поэтому не помогает и перепривязка DNS
(домен при нашей проверке смотрел в интернет, а к моменту обхода — на 127.0.0.1).

Запрещённый адрес выглядит для llms-gen как несуществующий сайт: страница просто пропускается.
Файл не зависит от остального кода сервиса — в процессе llms-gen его нет.
"""

import ipaddress
import socket

ALLOWED_PORTS = {80, 443, "http", "https", "80", "443"}

_original_getaddrinfo = socket.getaddrinfo


def _is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%", 1)[0])  # у IPv6 бывает «%интерфейс»
    return ip.is_global and not ip.is_multicast


def _guarded_getaddrinfo(host, port, *args, **kwargs):
    if port not in ALLOWED_PORTS:
        raise socket.gaierror(socket.EAI_NONAME, "llms-sandbox: порт не разрешён")
    infos = _original_getaddrinfo(host, port, *args, **kwargs)
    if not infos or not all(_is_public(info[4][0]) for info in infos):
        raise socket.gaierror(socket.EAI_NONAME, "llms-sandbox: адрес во внутренней сети")
    return infos


socket.getaddrinfo = _guarded_getaddrinfo
