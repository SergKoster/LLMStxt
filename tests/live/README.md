# Стенд проверки MCP (этап 15)

Свои тестовые сайты в Docker, к которым у нас есть полный доступ: на них ставим сгенерированные
MCP-серверы так, как это делает пользователь по `ИНСТРУКЦИЯ.txt`, и проверяем, что сервер работает
и соответствует стандартам (`docs/MCP_SECURITY.md`). Сайты — во внутренней сети Docker с адресами
`*.qa.test`; наш сервис в режиме стенда их пускает (`LLMS_TEST_HOSTS=qa.test`, в обычном
`docker-compose.yml` этого нет).

| Адрес | Что это | С компьютера |
|---|---|---|
| сервис | наш сервис в режиме стенда | http://localhost:8010 |
| `shop.qa.test` | магазин «Север» на обычном PHP-хостинге, папка `/tenant/` — отдельный сайт | http://localhost:8092 |
| `wp.qa.test` | WordPress + WooCommerce, вход: `qa` / `qa-stand-only` (только стенд) | http://localhost:8091 |
| `other.qa.test` | «другой хостинг» для `mcp.php` | http://localhost:8093 |

Контрольные данные (по ним сверяются ответы): `make_shop.py` (`CHECK`) и `wp-setup.sh`.

## Запуск (команды из папки `tests/live`, Git Bash)

1. Поднять стенд и наполнить WordPress (первый раз — несколько минут, качаются образы и WooCommerce):
   `docker compose up -d --build web shop other db wp`, затем
   `python make_shop.py` и `MSYS_NO_PATHCONV=1 docker compose run --rm --entrypoint sh wpcli /wp-setup.sh`.
2. Вручную, как пользователь: открыть http://localhost:8010, ввести `http://shop.qa.test/` или
   `http://wp.qa.test/`, «Проанализировать» → вкладка «MCP-сервер» → анкета → «Сгенерировать».
3. Скачать все варианты (тело запроса — как у страницы): `python variants.py` → `run/ИМЯ.zip`.
4. Поставить на свои сайты: `sh deploy.sh` (файл на хостинг, плагин в WordPress через wp-cli,
   Node.js, движок Cloudflare `wrangler dev`, заготовки Vercel / Netlify / Supabase-Deno).
5. Проверки по стандарту: `sh check_all.sh` (итог каждого — `run/res-ИМЯ.txt`). Между прогонами —
   минута: срабатывает лимит сервера 60 запросов в минуту.
6. Официальный тестер протокола: `MSYS_NO_PATHCONV=1 docker compose run --rm -T tools sh conformance.sh http://shop.qa.test/mcp.php …`.
7. Ручная проверка официальным MCP Inspector: `docker compose run --rm -T tools npx --yes
   @modelcontextprotocol/inspector@2.16.0 --cli http://shop.qa.test/mcp.php --transport http --method tools/list`.
8. Настоящий ассистент: `python ask.py http://localhost:8092/mcp.php "вопрос"` — Claude Code
   подключает сервер только на этот запуск. Нужно, чтобы `claude` в терминале был залогинен.
9. Реальные чужие сайты: `python real_sites.py` → `run/real-*.zip`; запуск — как в `deploy.sh`.

Остановить: `docker compose down` и `docker rm -f $(docker ps -aq --filter name=live-)`.

| Вариант | Где работает | Адрес сервера с компьютера |
|---|---|---|
| `wp-plugin` | плагин WordPress | http://localhost:8091/mcp |
| `wp-hosting` | `mcp.php` рядом с WordPress | http://localhost:8091/mcp.php |
| `shop-hosting` | `mcp.php` на хостинге магазина | http://localhost:8092/mcp.php |
| `shop-other`, `wp-other` | `mcp.php` на другом хостинге | http://localhost:8093/mcp.php, …/wp.php |
| `shop-node`, `wp-node`, `tenant-node` | Node.js | http://localhost:8094, 8096, 8097 |
| `shop-cloudflare`, `wp-cloudflare` | движок Cloudflare | http://localhost:8095, 8099 |
| `ai-vercel`, `ai-netlify`, `ai-lovable` | функции платформ | http://localhost:8101, 8102, 8103 |
