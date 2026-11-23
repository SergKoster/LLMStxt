#!/bin/sh
# Проверки по стандарту для всех вариантов стенда (этап 15). Итог каждого — run/res-ИМЯ.txt.
cd "$(dirname "$0")"
export PYTHONIOENCODING=utf-8
run() { python check.py "$2" "$3" --archive "run/$1.zip" $4 > "run/res-$1.txt" 2>&1; echo "$1: $(tail -1 run/res-$1.txt)"; grep '^FAIL' "run/res-$1.txt" | cut -c1-160; }
run wp-plugin http://localhost:8091/mcp wp
run wp-hosting http://localhost:8091/mcp.php wp
run shop-hosting http://localhost:8092/mcp.php shop
run shop-other http://localhost:8093/mcp.php shop
run wp-other http://localhost:8093/wp.php wppages
run shop-node http://localhost:8094/ shop
run shop-cloudflare http://localhost:8095/ shop
run wp-node http://localhost:8096/ wppages
run tenant-node http://localhost:8097/ tenant
run wp-cloudflare http://localhost:8099/ wpapi
run ai-vercel http://localhost:8101/ shop
run ai-netlify http://localhost:8102/ shop
run ai-lovable http://localhost:8103/ shop
