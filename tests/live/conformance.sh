#!/bin/sh
# Официальный тестер протокола MCP по всем серверам стенда (этап 15). Запуск:
#   docker compose run --rm -T tools sh conformance.sh http://shop.qa.test/mcp.php ...
# Сценарии, которые относятся к нашим серверам (остальные требуют особых тестовых инструментов
# или возможностей, которых у сервера сайта нет: ресурсы, промпты, журнал, картинки).
V=0.1.16
for url in "$@"; do
  for s in server-initialize ping tools-list; do
    printf '%s %s: ' "$url" "$s"
    npx --yes @modelcontextprotocol/conformance@$V server --url "$url" --scenario $s 2>&1 | grep -o 'Passed: [0-9]*/[0-9]*, [0-9]* failed' || echo "не запустился"
  done
done
