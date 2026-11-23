"""Подключить MCP-сервер стенда к настоящему ассистенту (Claude Code) и задать вопрос (этап 15).

python tests/live/ask.py http://localhost:8092/mcp.php "вопрос" [модель]
Сервер подключается только на этот запуск (--strict-mcp-config), в настройки Claude Code ничего
не записывается. Ассистенту доступны только инструменты этого сервера.
"""

import json
import os
import subprocess
import sys
import tempfile


def ask(url: str, question: str, model: str = "haiku") -> str:
    config = {"mcpServers": {"site": {"type": "http", "url": url}}}
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as file:
        json.dump(config, file)
    env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE_CODE_") and k != "CLAUDECODE"}
    try:
        result = subprocess.run(
            ["claude", "-p", question, "--model", model, "--mcp-config", file.name, "--strict-mcp-config",
             "--allowedTools", "mcp__site", "--output-format", "json"],
            capture_output=True, text=True, encoding="utf-8", timeout=300, env=env, shell=os.name == "nt",
        )
    finally:
        os.unlink(file.name)
    try:
        return json.loads(result.stdout)["result"]
    except (ValueError, KeyError):
        return (result.stdout + result.stderr)[-2000:]


if __name__ == "__main__":
    print(ask(*sys.argv[1:]))
