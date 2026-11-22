"""Куда положить файл — под платформу сайта (этап 9.3, ресёрч — docs/RESEARCH.md, раздел 7).

Тексты — черновик агента, владелец правит при тесте (решение 2026-11-19). Платформа —
site_checks.Platform; root — корень сайта со схемой и «/» на конце: «https://mysite.ru/».
"""

from app import config
from app.site_checks import CODE, CONSTRUCTOR, TILDA, WIX, WORDPRESS, Platform

LLMS_FILES = (config.LLMS_FILE, config.FULL_FILE)

_CHECK = "Проверьте: откройте {url} — должен открыться текст файла, а не страница сайта."
_SITEMAP_TAIL = (
    "Добавьте в robots.txt строку «Sitemap: {url}» и отправьте карту в Яндекс.Вебмастер и "
    "Google Search Console."
)


def _upload(name: str, platform: Platform, url: str) -> str:
    """Куда загрузить файл, если на этой платформе это можно."""
    if platform.kind == WORDPRESS:
        return (
            f"Загрузите файл в папку, где лежит WordPress (рядом с файлом wp-config.php), — через "
            f"файловый менеджер в панели хостинга или по FTP. Файл откроется по адресу {url}."
        )
    if platform.kind == CODE:
        return (
            f"Положите файл в папку public вашего проекта и опубликуйте сайт заново — файл откроется "
            f"по адресу {url}."
        )
    return (
        f"Положите файл в корень сайта — в ту же папку на хостинге, где лежит главная страница "
        f"(index.html или index.php), чтобы он открывался по адресу {url}."
    )


# Что делать с отчётом (этап 13, черновик агента)
REPORT_HOWTO = (
    "Отправьте файл своей нейросети (ChatGPT, Claude, Cursor…) и попросите помочь исправить то, что нашли."
)


def howto(name: str, platform: Platform, root: str) -> str:
    """Куда положить файл name на этом сайте. Для MCP-сервера — пусто: у него своя инструкция."""
    if name == config.REPORT_FILE:
        return REPORT_HOWTO
    if name not in config.CRAWL_FILES:
        return ""
    url = root + name
    kind, title = platform.kind, platform.name
    if name in LLMS_FILES:
        if kind == TILDA:
            return (
                "На Тильде свой файл в корень сайта положить нельзя — так устроена Тильда. Файл "
                "заработает, только если перенести сайт на свой хостинг (экспорт проекта в настройках Тильды)."
            )
        if kind == WIX and name == config.LLMS_FILE:
            return (
                "На Wix свой файл загрузить нельзя, но Wix сам делает llms.txt для сайтов с премиум-доменом. "
                "Его текст можно заменить на текст этого файла в панели сайта: раздел «SEO» → «LLMs.txt»."
            )
        if kind == WIX:
            return "На Wix свой файл в корень сайта загрузить нельзя."
        if kind == CONSTRUCTOR:
            return (
                f"На конструкторе {title} свой файл в корень сайта обычно положить нельзя. Поищите в "
                f"справке {title}, можно ли добавить файл {name}."
            )
        return _upload(name, platform, url) + " " + _CHECK.format(url=url)
    # sitemap.xml
    if kind in (TILDA, WIX):
        return f"{title} делает карту сайта сама — её адрес обычно {url}. Свою загрузить нельзя."
    if kind == CONSTRUCTOR:
        return (
            f"Конструкторы обычно делают карту сайта сами — проверьте адрес {url}. Если её там нет, "
            f"поищите в справке {title}, можно ли добавить свою."
        )
    text = _upload(name, platform, url) + " " + _SITEMAP_TAIL.format(url=url)
    if kind == WORDPRESS:
        text = f"WordPress обычно делает карту сайта сам: {root}wp-sitemap.xml. Если её нет — " + text[0].lower() + text[1:]
    return text


def wants_ai_phrase(platform: Platform) -> bool:
    """Фраза для нейросети — сайтам на своём коде и тем, чью платформу не знаем (ответ владельца 7)."""
    return platform.kind in (CODE, "")


def ai_phrase(names: list[str], platform: Platform, root: str) -> str:
    """Готовая просьба к нейросети пользователя: положить файлы и опубликовать сайт."""
    names = [name for name in names if name in config.CRAWL_FILES]
    if not names or not wants_ai_phrase(platform):
        return ""
    files = ", ".join(names)
    many = len(names) > 1
    addresses = ", ".join(root + name for name in names)
    return (
        "Если делаете сайт с нейросетью, отправьте ей вместе с "
        + ("файлами" if many else "файлом")
        + f": «Положи {'файлы' if many else 'файл'} {files} в папку public моего проекта (если её нет — в "
        "папку, из которой сайт отдаёт файлы как есть, рядом с index.html) и опубликуй сайт заново. "
        + ("Они должны открываться по адресам " if many else "Он должен открываться по адресу ")
        + f"{addresses}»."
    )


def about(name: str, platform: Platform, root: str) -> str:
    """Подсказка у галочки: что за файл и куда его положить."""
    where = howto(name, platform, root)
    return f"{config.FILE_ABOUT[name]} {where}" if where else config.FILE_ABOUT[name]


def note(name: str, platform: Platform, root: str) -> str:
    """Инструкция под «Скачать», когда выбран один файл (ответ владельца 5)."""
    return " ".join(part for part in (howto(name, platform, root), ai_phrase([name], platform, root)) if part)
