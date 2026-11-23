"""Скачать архив MCP со стенда так же, как кнопка «Скачать» (этап 15).

python tests/live/gen.py ИМЯ 'JSON-тело запроса /generate-mcp'
Тело — то, что страница отправила при «Сгенерировать» (видно в браузере). Архив — run/ИМЯ.zip,
распакованный — run/ИМЯ/.
"""

import io
import json
import shutil
import sys
import urllib.request
import zipfile
from pathlib import Path

SERVICE = "http://localhost:8010"
RUN = Path(__file__).parent / "run"


def main(name: str, body: str) -> None:
    request = urllib.request.Request(f"{SERVICE}/generate-mcp", json.dumps(json.loads(body)).encode(),
                                     {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=60) as response:
        data = response.read()
    (RUN / f"{name}.zip").write_bytes(data)
    folder = RUN / name
    shutil.rmtree(folder, ignore_errors=True)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        archive.extractall(folder)
        for item in archive.infolist():
            print(f"{item.file_size:>8}  {item.filename}")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
