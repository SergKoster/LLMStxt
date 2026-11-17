FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONUTF8=1 \
    LLMS_OUTPUT_DIR=/tmp/llms_outputs

WORKDIR /srv

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

RUN useradd --create-home appuser && mkdir -p /tmp/llms_outputs && chown appuser /tmp/llms_outputs
USER appuser

EXPOSE 8000

# Один процесс: задачи и счётчики лимитов хранятся в памяти (см. docs/ARCHITECTURE.md).
# --no-access-log: журнал запросов uvicorn пишет IP пользователей, а мы их не храним.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--no-access-log"]
