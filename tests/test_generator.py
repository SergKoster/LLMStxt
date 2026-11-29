import subprocess
from pathlib import Path

import pytest

from app import config, generator, probe
from app.generator import GenerationError, build_command, generate, pick_max_pages

SITE_BYTES = b"# Site\n"


def test_pick_max_pages_without_crawl_delay_hits_the_cap():
    assert pick_max_pages(0) <= config.MAX_PAGES
    assert pick_max_pages(0) > 20


def test_pick_max_pages_shrinks_for_slow_sites():
    # habr.com просит 10 секунд между запросами — в минуту влезает всего несколько страниц
    pages = pick_max_pages(10)
    assert config.MIN_PAGES <= pages <= 6


def test_pick_max_pages_never_below_minimum():
    assert pick_max_pages(600) == config.MIN_PAGES


def test_command_follows_the_task(tmp_path):
    command = build_command("https://example.com", tmp_path / "x.txt", 10)
    assert command[1] == "https://example.com"
    assert command[command.index("--depth") + 1] == "3"
    assert command[command.index("--output") + 1] == str(tmp_path / "x.txt")


def test_full_flag_is_added_only_on_request(tmp_path):
    assert "--full" not in build_command("https://example.com", tmp_path / "llms.txt", 10)
    assert "--full" in build_command("https://example.com", tmp_path / "llms.txt", 10, full=True)


def fake_run(returncode=0, stderr="", content=SITE_BYTES):
    """Подмена llms-gen: пишет файлы туда же, куда писала бы настоящая команда."""

    def run(command, **kwargs):
        assert kwargs["timeout"] == 180
        output = Path(command[command.index("--output") + 1])
        if content is not None:
            output.write_bytes(content)
            if "--full" in command:
                output.with_stem("llms-full").write_bytes(content + "\nВесь текст страницы.\n".encode())
        return subprocess.CompletedProcess(command, returncode, "", stderr)

    return run


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    monkeypatch.setattr(generator, "read_crawl_delay", lambda url: 0.0)
    monkeypatch.setattr(probe, "diagnose", lambda url: None)

    def no_fetch(url, *args, **kwargs):
        raise probe.NoAnswer("в тестах сети нет")

    monkeypatch.setattr(probe, "fetch", no_fetch)  # проверка «почти пусто» без сети — «не пусто»

    def no_fetch(url, *args, **kwargs):
        raise probe.NoAnswer("в тестах сети нет")

    monkeypatch.setattr(probe, "fetch", no_fetch)  # проверка «почти пусто» без сети — «не пусто»


@pytest.mark.parametrize("link", ["https://example.com/?token=sample", "?access_token=sample"])
def test_private_link_in_generated_content_stops_publication(tmp_path, monkeypatch, link):
    content = f"# Site\n- [Preview]({link})".encode()
    monkeypatch.setattr(subprocess, "run", fake_run(content=content))
    with pytest.raises(GenerationError, match="публичный адрес"):
        generate("https://example.com", tmp_path, full=True, sitemap=True)


def test_generate_no_pages_names_the_reason(tmp_path, monkeypatch):
    monkeypatch.setattr(subprocess, "run", fake_run(1, "ERROR: No pages found. Check the URL and try again.", None))
    monkeypatch.setattr(probe, "diagnose", lambda url: probe.BLOCKED)
    with pytest.raises(GenerationError, match="защищён от автоматических программ"):
        generate("https://example.com", tmp_path / "work")


def test_guessed_scheme_is_used_for_crawl(tmp_path, monkeypatch):
    seen = []

    def run(command, **kwargs):
        seen.append(command[1])
        return fake_run()(command, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(probe, "pick_scheme", lambda url: "http://example.com")
    generate("https://example.com", tmp_path / "work", guess_scheme=True)
    assert seen == ["http://example.com"]


def test_site_opens_by_no_scheme(tmp_path, monkeypatch):
    monkeypatch.setattr(probe, "pick_scheme", lambda url: None)
    with pytest.raises(GenerationError, match="ни по https://, ни по http://"):
        generate("https://example.com", tmp_path / "work", guess_scheme=True)


def test_generate_writes_llms_txt(tmp_path, monkeypatch):
    monkeypatch.setattr(subprocess, "run", fake_run())
    produced = generate("https://example.com", tmp_path / "work")
    assert list(produced) == ["llms.txt"]
    assert produced["llms.txt"].read_bytes() == SITE_BYTES


def test_generate_full_gives_both_files(tmp_path, monkeypatch):
    monkeypatch.setattr(subprocess, "run", fake_run())
    produced = generate("https://example.com", tmp_path / "work", full=True)
    assert list(produced) == ["llms.txt", "llms-full.txt"]
    assert "Весь текст страницы." in produced["llms-full.txt"].read_text(encoding="utf-8")


def test_missing_full_file_is_an_error(tmp_path, monkeypatch):
    def run(command, **kwargs):  # llms-gen написал только основной файл
        Path(command[command.index("--output") + 1]).write_bytes(SITE_BYTES)
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(GenerationError):
        generate("https://example.com", tmp_path / "work", full=True)


def test_broken_entries_are_glued_back():
    # так llms-gen пишет страницу, у которой в заголовке и описании есть перенос строки
    broken = (
        "# Сайт\n\n> Описание\n\nВводный текст.\n\n## Раздел\n\n"
        "- [Иван aka ivan\n     - Разработчик / Сайт](https://example.com/u/ivan/): Иван.\n"
        "- [Хаб](https://example.com/hub/): Первая строка.\nВторая строка.\n"
        "- [Обычная](https://example.com/a/): всё хорошо\n"
    )
    fixed = generator.fix_broken_entries(broken)
    assert "- [Иван aka ivan - Разработчик / Сайт](https://example.com/u/ivan/): Иван.\n" in fixed
    assert "- [Хаб](https://example.com/hub/): Первая строка. Вторая строка.\n" in fixed
    assert fixed.startswith("# Сайт\n\n> Описание\n\nВводный текст.\n\n## Раздел\n\n")
    assert fixed.endswith("- [Обычная](https://example.com/a/): всё хорошо\n")


def test_full_text_after_entry_stays_separate():
    # в llms-full.txt после пункта идёт пустая строка и текст страницы — его приклеивать нельзя
    full = "# Сайт\n\n## Раздел\n\n- [Страница](https://example.com/a/): описание\n\nТекст страницы.\n"
    assert generator.fix_broken_entries(full) == full


def test_generate_timeout(tmp_path, monkeypatch):
    def run(command, **kwargs):
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(GenerationError, match="180 секунд"):
        generate("https://example.com", tmp_path / "work")


def test_generate_no_pages(tmp_path, monkeypatch):
    monkeypatch.setattr(subprocess, "run", fake_run(1, "ERROR: No pages found. Check the URL and try again.", None))
    with pytest.raises(GenerationError, match="Не удалось прочитать страницы"):
        generate("https://example.com", tmp_path / "work")


SITE_WITH_PAGES = (
    "# Сайт\n\n## Страницы\n\n"
    "- [Главная](https://www.example.com/)\n"
    "- [О нас](https://www.example.com/about/): описание\n"
    "- [О нас ещё раз](https://www.example.com/about)\n"
    "- [Цены & скидки](https://www.example.com/цены?a=1&b=2)\n"
    "- [Чужой сайт](https://other.com/page)\n"
).encode()


def test_sitemap_urls_come_from_llms_txt_entries():
    urls = generator.sitemap_urls(SITE_WITH_PAGES.decode(), "https://example.com")
    assert urls == [
        "https://www.example.com/",  # главная — с тем же доменом, что у прочитанных страниц
        "https://www.example.com/about/",  # /about и /about/ — одна страница
        "https://www.example.com/%D1%86%D0%B5%D0%BD%D1%8B?a=1&b=2",  # кириллица закодирована
    ]


def test_sitemap_main_page_is_added_when_missing():
    text = "# Сайт\n\n## Страницы\n\n- [A](https://example.com/a)\n"
    assert generator.sitemap_urls(text, "https://example.com") == ["https://example.com/", "https://example.com/a"]


def test_sitemap_xml_is_escaped():
    xml = generator.build_sitemap(["https://example.com/?a=1&b=2"])
    assert xml.startswith('<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">')
    assert "<loc>https://example.com/?a=1&amp;b=2</loc>" in xml
    assert "lastmod" not in xml


def test_generate_sitemap(tmp_path, monkeypatch):
    monkeypatch.setattr(subprocess, "run", fake_run(content=SITE_WITH_PAGES))
    produced = generate("https://example.com", tmp_path / "work", sitemap=True)
    assert list(produced) == ["llms.txt", "sitemap.xml"]
    assert "<loc>https://www.example.com/about/</loc>" in produced["sitemap.xml"].read_text(encoding="utf-8")
    assert produced.sitemap_partial is None


def test_sitemap_is_partial_when_crawl_hit_the_limit(tmp_path, monkeypatch):
    stderr = "WARNING llms_generator.crawler: Reached --max-pages limit (50); stopping crawl.\n"
    monkeypatch.setattr(subprocess, "run", fake_run(stderr=stderr, content=SITE_WITH_PAGES))
    produced = generate("https://example.com", tmp_path / "work", sitemap=True)
    assert produced.sitemap_partial == 3


def test_generate_empty_file_is_an_error(tmp_path, monkeypatch):
    monkeypatch.setattr(subprocess, "run", fake_run(0, "", b""))
    with pytest.raises(GenerationError):
        generate("https://example.com", tmp_path / "work")


# --- Этап 9.2: заголовок-платформа и почти пустые файлы ---


def test_platform_name_in_title_is_replaced_by_main_page_title():
    text = "# Lovable\n\n> Описание\n\n## Home\n\n- [Цветочная лавка](https://shop.lovable.app/): Букеты\n"
    assert generator.fix_platform_title(text).startswith("# Цветочная лавка\n")


@pytest.mark.parametrize("title", ["# прИИск", "# Lovable Fans Club"])
def test_real_site_title_stays(title):
    text = f"{title}\n\n## Home\n\n- [Другое](https://example.com/)\n"
    assert generator.fix_platform_title(text) == text


def page_answer(body):
    return probe.Response(200, "text/html", body, {}, "https://example.com/")


EMPTY_APP = b"<html><head><title>Shop</title></head><body><div id='root'></div><script src='/a.js'></script></body></html>"
ONE_PAGER = ("<html><body>" + "Обычный текст страницы. " * 20 + "</body></html>").encode()


@pytest.mark.parametrize("entries, body, expected", [
    (1, EMPTY_APP, True),  # одна страница, текст рисуют скрипты
    (1, ONE_PAGER, False),  # одностраничник с обычным текстом — не пустой
    (3, EMPTY_APP, False),  # страниц несколько — главную не спрашиваем
])
def test_looks_almost_empty(monkeypatch, entries, body, expected):
    asked = []

    def fetch(url, *args, **kwargs):
        asked.append(url)
        return page_answer(body)

    monkeypatch.setattr(probe, "fetch", fetch)
    llms = "# Site\n\n## Home\n\n" + "".join(f"- [P{i}](https://example.com/{i})\n" for i in range(entries))
    assert generator.looks_almost_empty(llms, "https://example.com/") is expected
    assert bool(asked) == (entries <= 1)


# --- Этап 10.6: чистка текста ---

RUSSIAN_SITE = (
    "# прИИск\n\n> Раскрываем потенциал\n\n" + generator.BOILERPLATE + "\n\n"
    "## Home\n\n- [прИИск | Платформа](https://priisk.pro/): Раскрываем потенциал\n\n"
    "## Other\n\n- [Контакты](https://priisk.pro/c): Как нас найти\n\n"
    "## Optional\n\n- [Политика](https://priisk.pro/p)\n"
)


def test_boilerplate_goes_and_russian_sections_are_renamed():
    text = generator.tidy_llms_text(RUSSIAN_SITE)
    assert "llms-generator" not in text and "This file" not in text
    assert "## Главная" in text and "## Другое" in text and "## Optional" in text
    assert "## Home" not in text and "\n\n\n" not in text
    assert text.startswith("# прИИск\n\n> Раскрываем потенциал\n\n## Главная\n")


def test_english_site_keeps_section_names():
    text = generator.tidy_llms_text("# Site\n\n## Home\n\n- [Main](https://a.com/): Hello\n")
    assert "## Home" in text


def test_photo_pages_and_repeated_descriptions_go():
    text = (
        "# Matt Mullenweg\n\n## Home\n\n- [Matt Mullenweg | Unlucky](https://ma.tt/): Matt Mullenweg\n\n"
        "## 2026\n\n- [New TLDs | Matt Mullenweg](https://ma.tt/2026/11/new-tlds/): Matt Mullenweg\n"
        "- [Who Wrote What | Matt Mullenweg](https://ma.tt/2026/11/who/): Matt Mullenweg\n"
        "- [ISO-9001 | Matt Mullenweg](https://ma.tt/iso/): Про стандарт\n\n"
        "## Bm Snaps\n\n- [MCM_2772 | Matt Mullenweg](https://ma.tt/bm/mcm_2772/): Matt Mullenweg\n"
        "- [IMG_1234](https://ma.tt/bm/img_1234/)\n"
    )
    result = generator.tidy_llms_text(text)
    assert "MCM_2772" not in result and "IMG_1234" not in result and "## Bm Snaps" not in result
    assert "- [New TLDs | Matt Mullenweg](https://ma.tt/2026/11/new-tlds/)\n" in result
    assert "ISO-9001" in result and ": Про стандарт" in result  # своё описание остаётся


def test_photo_page_text_goes_from_full_file():
    text = (
        "# Site\n\n## Home\n\n- [Main](https://a.com/): Hi\n\nMain text.\n\n"
        "- [DSC0001](https://a.com/photo/): Hi\n\nPhoto text.\n\n"
        "- [About](https://a.com/about): Hi there\n\nAbout text.\n"
    )
    result = generator.tidy_llms_text(text)
    assert "Photo text" not in result and "Main text." in result and "About text." in result


def test_tidy_text_stays_standard():
    from app import site_checks

    assert site_checks.llms_txt_is_standard(generator.tidy_llms_text(RUSSIAN_SITE).encode())


def test_generate_marks_almost_empty_and_fixes_title(tmp_path, monkeypatch):
    content = "# Lovable\n\n## Home\n\n- [Shop](https://example.com/)\n".encode()
    monkeypatch.setattr(subprocess, "run", fake_run(content=content))
    monkeypatch.setattr(probe, "fetch", lambda url, *a, **k: page_answer(EMPTY_APP))
    produced = generate("https://example.com/", tmp_path / "w", full=True)
    assert produced.almost_empty and produced.site_url == "https://example.com/"
    for path in produced.values():
        assert path.read_text(encoding="utf-8").startswith("# Shop\n")



def test_failed_crawl_does_not_log_query_or_library_output(tmp_path, monkeypatch, caplog):
    marker = "fictional-preview-token"
    url = f"https://example.com/page?preview={marker}"
    monkeypatch.setattr(subprocess, "run", fake_run(1, f"Failed to open {url}", None))
    with pytest.raises(GenerationError) as error:
        generate(url, tmp_path / "work")
    assert "https://example.com/page" in caplog.text
    assert marker not in caplog.text and marker not in str(error.value)
