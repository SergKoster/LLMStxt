"""Все варианты MCP стенда (этап 15): имя → тело /generate-mcp, как его отправляет страница.

Тела взяты из браузера (анализ своих тестовых сайтов + ответы анкеты), меняется только «Где будет
работать» и, для ветки с нейросетью, ответы про нейросеть. python tests/live/variants.py — скачать все.
"""

import json
import sys

from gen import main as download

SHOP = {"url": "http://shop.qa.test/", "js_only": False, "site_base": "http://shop.qa.test/"}
SHOP_MCP = {"ai": "no", "platform": "programmer", "topics": ["products", "articles", "contacts", "faq"],
            "storage": "pages", "actions": "no", "hidden": ["account", "orders", "drafts"], "hidden_other": ""}
WP = {"url": "http://wp.qa.test/", "js_only": False, "site_base": "http://wp.qa.test/"}
WP_MCP = {"ai": "no", "platform": "wordpress", "topics": ["products", "articles", "contacts"],
          "storage": "admin", "actions": "no", "hidden": ["account", "orders", "drafts"], "hidden_other": ""}
TENANT = {"url": "http://shop.qa.test/tenant/", "js_only": False, "site_base": "http://shop.qa.test/tenant/"}


def body(site, answers, **changes):
    return {**site, "mcp": {**answers, **changes}}


VARIANTS = {
    "shop-hosting": body(SHOP, SHOP_MCP, run="hosting"),            # В2б
    "shop-other": body(SHOP, SHOP_MCP, run="other_hosting"),        # В3б
    "shop-cloudflare": body(SHOP, SHOP_MCP, run="cloudflare"),      # В4а
    "shop-node": body(SHOP, SHOP_MCP, run="node", platform="self"), # В5а
    "wp-plugin": body(WP, WP_MCP, run="plugin"),                    # В1
    "wp-hosting": body(WP, WP_MCP, run="hosting"),                  # В2а
    "wp-cloudflare": body(WP, WP_MCP, run="cloudflare"),            # В4б
    "wp-other": body(WP, WP_MCP, run="other_hosting", platform="programmer"),  # В3: ответ «Делал программист», WordPress узнаётся по коду → API (этап 16)
    "wp-node": body(WP, WP_MCP, run="node", platform="self"),  # В5: как В3 → API (этап 16)
    "tenant-node": body(TENANT, SHOP_MCP, run="node", platform="self"),  # сайт в папке
    # В7: ветка с нейросетью — заготовки внутри проекта
    "ai-vercel": body(SHOP, SHOP_MCP, run="node", platform="self", ai="yes", project="vercel", actions="yes"),
    "ai-netlify": body(SHOP, SHOP_MCP, run="node", platform="self", ai="yes", project="netlify", actions="yes"),
    "ai-lovable": body(SHOP, SHOP_MCP, run="node", platform="self", ai="yes", project="lovable", actions="yes"),
    "wix-guide": body({"url": "https://www.izzywheels.com/", "js_only": False, "site_base": None},
                      {**SHOP_MCP, "platform": "wix"}, run="auto"),
}

if __name__ == "__main__":
    for name in sys.argv[1:] or VARIANTS:
        print("==", name)
        try:
            download(name, json.dumps(VARIANTS[name]))
        except Exception as error:  # noqa: BLE001 — показать и идти дальше
            print("   ОШИБКА:", error, getattr(error, "read", lambda: b"")()[:300])
