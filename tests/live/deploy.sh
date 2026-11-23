#!/bin/sh
# Поставить все сгенерированные варианты MCP на свои тестовые сайты стенда (этап 15) — то же, что
# пользователь делает по ИНСТРУКЦИЯ.txt: файл на хостинг, плагин в WordPress, Node.js, Cloudflare.
# Перед этим: docker compose up -d --build и python variants.py (архивы в run/).
set -e
cd "$(dirname "$0")"
export MSYS_NO_PATHCONV=1
NET=llms-live_qa
cp run/shop-hosting/mcp.php run/shop-www/mcp.php                  # В2: файл на хостинге сайта
cp run/shop-other/mcp.php run/other-www/mcp.php                   # В3: другой хостинг → магазин
cp run/wp-other/mcp.php run/other-www/wp.php                      # В3: другой хостинг → WordPress
docker cp run/wp-hosting/mcp.php llms-live-wp-1:/var/www/html/mcp.php   # В2: файл рядом с WordPress
docker exec llms-live-wp-1 chown www-data /var/www/html/mcp.php
docker compose run --rm -T wpcli wp plugin install /run-files/wp-plugin.zip --activate --force --skip-plugins=site-mcp  # В1: плагин
here=$(pwd -W 2>/dev/null || pwd)
for v in shop-node:8094 wp-node:8096 tenant-node:8097; do            # В5: Node.js
  n=${v%%:*}; p=${v##*:}
  docker rm -f live-$n >/dev/null 2>&1 || true
  docker run -d --name live-$n --network $NET -p $p:8787 -e HOST=0.0.0.0 -v "$here/run/$n:/srv:ro" -w /srv node:24-alpine node mcp.mjs >/dev/null
done
for v in shop-cloudflare:8095 wp-cloudflare:8099; do                 # В4: движок Cloudflare (wrangler dev)
  n=${v%%:*}; p=${v##*:}
  docker rm -f live-$n >/dev/null 2>&1 || true
  docker run -d --name live-$n --network $NET -p $p:8787 -e CI=1 -e WRANGLER_SEND_METRICS=false \
    -v "$here/run/$n:/srv" -v llms-live_npmcache:/root/.npm -w /srv node:24 \
    sh -c "npx --yes wrangler@4.166.0 dev worker.js --name site-mcp --ip 0.0.0.0 --port 8787 --compatibility-date 2026-11-01" >/dev/null
done
# В7: заготовки «внутри проекта» — как функции своих платформ (Vercel, Netlify — Node; Supabase — Deno)
fn() { find "run/$1" -path "*$2" | head -1; }
for v in "vercel:8101:$(fn ai-vercel /api/mcp.js)" "netlify:8102:$(fn ai-netlify /functions/mcp.mjs)"; do
  n=$(echo "$v" | cut -d: -f1); p=$(echo "$v" | cut -d: -f2); f=$(echo "$v" | cut -d: -f3-)
  docker rm -f live-ai-$n >/dev/null 2>&1 || true
  docker run -d --name live-ai-$n --network $NET -p $p:8787 -v "$here:/work:ro" -w /work node:24-alpine node serve_function.mjs "/work/$f" >/dev/null
done
docker rm -f live-ai-lovable >/dev/null 2>&1 || true
docker run -d --name live-ai-lovable --network $NET -p 8103:8000 -v "$here:/work:ro" -w /work denoland/deno:2.6.4   deno run --allow-net "/work/$(fn ai-lovable /functions/mcp/index.ts)" >/dev/null
echo "Поставлено. Адреса — в README.md стенда."
