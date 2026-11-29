"""Защита процесса llms-gen (app/sandbox/sitecustomize.py) — проверяем в настоящем отдельном процессе."""

import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from app import generator

CHECK = """
import socket
for host, port in [("127.0.0.1", 80), ("10.0.0.5", 443), ("169.254.169.254", 80), ("8.8.8.8", 22), ("8.8.8.8", 443)]:
    try:
        socket.getaddrinfo(host, port)
        print(host, port, "ok")
    except socket.gaierror:
        print(host, port, "blocked")
"""


def test_sandbox_blocks_internal_addresses_and_other_ports():
    out = subprocess.run(
        [sys.executable, "-c", CHECK], env=generator.llms_gen_env(), capture_output=True, text=True, check=True
    ).stdout.split("\n")
    assert out[:5] == [
        "127.0.0.1 80 blocked",
        "10.0.0.5 443 blocked",
        "169.254.169.254 80 blocked",
        "8.8.8.8 22 blocked",
        "8.8.8.8 443 ok",  # IP из интернета на обычном порту — можно (DNS не нужен, сети тоже)
    ]


def test_crawler_rejects_access_link_before_sending_request():
    result = subprocess.run(
        [sys.executable, "-c", "import requests; requests.get('http://example.com/?token=sample')"],
        env=generator.llms_gen_env(), capture_output=True, timeout=10,
    )
    assert result.returncode == generator.PRIVATE_URL_EXIT


def _local_site():
    hits = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            body = b"<html><head><title>Secret</title></head><body>internal admin page</body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, hits


def _run_llms_gen(url, output, env):
    command = generator.build_command(url, output, max_pages=3)
    return subprocess.run(command, env=env, capture_output=True, text=True, timeout=60)


def test_llms_gen_cannot_reach_internal_site(tmp_path):
    server, hits = _local_site()
    url = f"http://127.0.0.1:{server.server_port}/"
    try:
        # Без защиты llms-gen сходил бы на внутренний сайт — значит, проверка честная
        _run_llms_gen(url, tmp_path / "open.txt", {**generator.llms_gen_env(), "PYTHONPATH": ""})
        assert hits, "без защиты запрос должен был дойти"
        hits.clear()

        _run_llms_gen(url, tmp_path / "guarded.txt", generator.llms_gen_env())
        assert hits == []
        assert not (tmp_path / "guarded.txt").exists() or "internal" not in (tmp_path / "guarded.txt").read_text()
    finally:
        server.shutdown()
