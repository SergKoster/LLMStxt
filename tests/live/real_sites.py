"""Реальные чужие сайты (этап 15, подшаг 15.8): сервер, который читает сайт по сети (Node.js —
то же ядро, что Cloudflare и «другой хостинг»), генерируется стендом и отвечает про настоящий сайт.

python tests/live/real_sites.py — генерирует архивы run/real-*.zip (без анализа, как разрешено с
этапа 13). Запуск и вопросы — в README.md стенда.
"""

import json

from gen import main as download

COMMON = {"ai": "no", "topics": ["products", "articles", "contacts", "faq"], "storage": "pages",
          "actions": "no", "hidden": ["account", "orders", "drafts"], "hidden_other": ""}
SITES = {
    "real-priisk": ("https://priisk.pro/", "programmer", "node"),            # главный тестовый сайт
    "real-tilda": ("https://structure-lab.tilda.ws/", "constructor", "cloudflare"),
    "real-wp": ("https://ma.tt/", "wordpress", "cloudflare"),               # WordPress → API
    "real-woo": ("https://woocommerce.com/", "wordpress", "cloudflare"),    # WooCommerce → Store API
    "real-js": ("https://quotes.toscrape.com/js/", "self", "node"),         # текст рисуют скрипты
    "real-plain": ("https://books.toscrape.com/", "programmer", "node"),    # каталог на обычном HTML
}

if __name__ == "__main__":
    for name, (url, platform, run) in SITES.items():
        print("==", name)
        try:
            download(name, json.dumps({"url": url, "mcp": {**COMMON, "platform": platform, "run": run}}))
        except Exception as error:  # noqa: BLE001
            print("   ОШИБКА:", error, getattr(error, "read", lambda: b"")()[:300].decode("utf-8", "replace"))
