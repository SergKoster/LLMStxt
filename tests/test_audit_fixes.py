"""Починки после аудита 2026-11-17: память llms-gen, медленный ответ, лимит по IPv6, адреса со спрятанным IPv4."""

import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app import config, generator, limits, probe
from app.validation import is_public_ip

REAL_GETADDRINFO = socket.getaddrinfo  # conftest подменяет DNS уже после импорта модуля


# --- 4. адреса со спрятанным IPv4 ---


@pytest.mark.parametrize(
    ("address", "public"),
    [
        ("64:ff9b::7f00:1", False),  # NAT64 → 127.0.0.1
        ("64:ff9b::a00:1", False),  # NAT64 → 10.0.0.1
        ("64:ff9b::a9fe:a9fe", False),  # NAT64 → 169.254.169.254
        ("64:ff9b::808:808", True),  # NAT64 → 8.8.8.8 — обычный сайт за шлюзом
        ("::127.0.0.1", False),  # устаревшая запись
        ("::8.8.8.8", False),
        ("::ffff:127.0.0.1", False),
        ("::ffff:8.8.8.8", True),
        ("fe80::1%eth0", False),
        ("2a00:1450:4010:c05::64", True),
    ],
)
def test_embedded_ipv4_is_checked(address, public):
    assert is_public_ip(address) is public


SANDBOX_CHECK = """
import socket
for host in ["64:ff9b::7f00:1", "::127.0.0.1", "64:ff9b::808:808"]:
    try:
        socket.getaddrinfo(host, 443)
        print(host, "ok")
    except socket.gaierror:
        print(host, "blocked")
"""


def test_sandbox_checks_embedded_ipv4_too():
    out = subprocess.run(
        [sys.executable, "-c", SANDBOX_CHECK], env=generator.llms_gen_env(), capture_output=True, text=True, check=True
    ).stdout.split("\n")
    assert out[:3] == ["64:ff9b::7f00:1 blocked", "::127.0.0.1 blocked", "64:ff9b::808:808 ok"]


# --- 1. предел памяти llms-gen ---


def test_llms_gen_gets_memory_limit():
    assert generator.llms_gen_env()["LLMS_GEN_MEMORY_LIMIT"] == str(config.LLMS_GEN_MEMORY_BYTES)


@pytest.mark.skipif(sys.platform == "win32", reason="предел памяти ставится только в Linux (на сервере)")
def test_sandbox_memory_limit_stops_huge_allocation():
    code = "data = bytearray(400 * 1024 * 1024)\nprint('allocated')"
    result = subprocess.run([sys.executable, "-c", code], env=generator.llms_gen_env(), capture_output=True, text=True)
    assert "allocated" not in result.stdout
    assert "MemoryError" in result.stderr


# --- 2. медленный ответ ---


@pytest.fixture
def trickling_site(monkeypatch):
    """Локальный сайт, который отдаёт ответ по байту в 0,2 с. Наш fetch на него пускаем только здесь."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", "1000")
            self.end_headers()
            try:
                for _ in range(1000):
                    self.wfile.write(b"a")
                    self.wfile.flush()
                    time.sleep(0.2)
            except OSError:
                pass  # мы оборвали соединение — так и надо

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(socket, "getaddrinfo", REAL_GETADDRINFO)
    monkeypatch.setattr(probe, "is_public_ip", lambda address: True)
    monkeypatch.setattr(config, "ALLOWED_PORTS", (80, 443, server.server_port))
    yield f"http://127.0.0.1:{server.server_port}/"
    server.shutdown()


def test_slow_answer_is_cut_by_total_timeout(trickling_site):
    start = time.monotonic()
    with pytest.raises(probe.NoAnswer):
        probe.fetch(trickling_site, timeout=1)
    assert time.monotonic() - start < 3  # раньше ждали бы 200 с — пока сайт не отдаст всё


# --- 3. лимит по IPv6-блоку ---


def test_ipv6_users_are_counted_by_64_block():
    assert limits.user_key("2a00:1450:4010:c05::64") == limits.user_key("2a00:1450:4010:c05:ffff:1:2:3")
    assert limits.user_key("2a00:1450:4010:c05::64") != limits.user_key("2a00:1450:4010:c06::64")
    assert limits.user_key("::ffff:93.184.216.34") == "93.184.216.34"
    assert limits.user_key("93.184.216.34") == "93.184.216.34"
    assert limits.user_key("testclient") == "testclient"


def test_changing_ipv6_address_does_not_reset_limit():
    for n in range(config.USER_ANALYSES_PER_HOUR):
        limits.take(limits.ANALYZE, limits.user_key(f"2a00:1450:4010:c05::{n + 1:x}"), f"site{n}.ru", now=0)
    with pytest.raises(limits.Limited):
        limits.take(limits.ANALYZE, limits.user_key("2a00:1450:4010:c05::ffff"), "other.ru", now=1)
