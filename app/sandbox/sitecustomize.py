"""Защита процесса llms-gen: соединения только с адресами из интернета и только на порты 80/443,
плюс предел памяти.

Этот файл не импортируется сервисом. generator.py кладёт его папку в PYTHONPATH процесса
llms-gen, а Python при старте сам выполняет файл с именем sitecustomize. Мы подменяем
socket.getaddrinfo — через него проходит каждое соединение requests, в том числе после
редиректов. Проверка идёт в момент соединения, поэтому не помогает и перепривязка DNS
(домен при нашей проверке смотрел в интернет, а к моменту обхода — на 127.0.0.1).

Запрещённый адрес выглядит для llms-gen как несуществующий сайт: страница просто пропускается.
Файл не зависит от остального кода сервиса — в процессе llms-gen его нет, поэтому правило
«адрес из интернета» здесь своя копия validation.is_public_ip; менять их нужно вместе.
"""

import ipaddress
import os
import socket
import sys

from url_privacy import PRIVATE_URL_EXIT, private_url

ALLOWED_PORTS = {80, 443, "http", "https", "80", "443"}

# Предел памяти процесса (байты) — из переменной, которую ставит generator.llms_gen_env.
# requests сам распаковывает сжатые ответы: 300 КБ от сайта превращаются в сотни мегабайт, и без
# предела llms-gen съедает память всего контейнера. С пределом падает только эта генерация.
_MEMORY_LIMIT = os.environ.get("LLMS_GEN_MEMORY_LIMIT")
if _MEMORY_LIMIT:
    try:
        import resource  # есть только в Linux/macOS; на Windows (локальный запуск) предела нет

        resource.setrlimit(resource.RLIMIT_AS, (int(_MEMORY_LIMIT), int(_MEMORY_LIMIT)))
    except (ImportError, ValueError, OSError):
        pass

_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_IPV4_COMPATIBLE = ipaddress.ip_network("::/96")

_original_getaddrinfo = socket.getaddrinfo


def _is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%", 1)[0])  # у IPv6 бывает «%интерфейс»
    if isinstance(ip, ipaddress.IPv6Address):
        if ip in _IPV4_COMPATIBLE:
            return False
        embedded = ip.ipv4_mapped or (ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF) if ip in _NAT64 else None)
        if embedded is not None:
            ip = embedded
    return ip.is_global and not ip.is_multicast


# Стенд проверки MCP (этап 15): копия правила config.TEST_HOSTS / validation.is_test_host
_TEST_HOSTS = os.environ.get("LLMS_TEST_HOSTS", "").strip().lower().strip(".")
if not (_TEST_HOSTS.endswith(".test") or _TEST_HOSTS == "test"):
    _TEST_HOSTS = ""


def _is_test_host(host) -> bool:
    name = (host.decode() if isinstance(host, bytes) else str(host or "")).lower().rstrip(".")
    return bool(_TEST_HOSTS) and (name == _TEST_HOSTS or name.endswith("." + _TEST_HOSTS))


def _guarded_getaddrinfo(host, port, *args, **kwargs):
    if port not in ALLOWED_PORTS:
        raise socket.gaierror(socket.EAI_NONAME, "llms-sandbox: порт не разрешён")
    infos = _original_getaddrinfo(host, port, *args, **kwargs)
    if infos and _is_test_host(host):
        return infos
    if not infos or not all(_is_public(info[4][0]) for info in infos):
        raise socket.gaierror(socket.EAI_NONAME, "llms-sandbox: адрес во внутренней сети")
    return infos


socket.getaddrinfo = _guarded_getaddrinfo

# urllib читает robots.txt, requests загружает страницы. Проверяем полный адрес
# до отправки, в том числе новый запрос, подготовленный библиотекой при перенаправлении.
def _check_urllib(event, args):
    if event == "urllib.Request" and private_url(args[0]):
        sys.exit(PRIVATE_URL_EXIT)


sys.addaudithook(_check_urllib)

from requests.adapters import HTTPAdapter

_original_send = HTTPAdapter.send


def _public_send(adapter, request, *args, **kwargs):
    if private_url(request.url) or "Authorization" in request.headers:
        sys.exit(PRIVATE_URL_EXIT)
    return _original_send(adapter, request, *args, **kwargs)


HTTPAdapter.send = _public_send
