"""180 секунд на все операции, включая ожидание очереди и составление отчёта."""

from types import SimpleNamespace

import pytest

from app import analysis, config, deadline, generator, tasks


@pytest.mark.parametrize("last_step", ["diagnosis", "report"])
def test_generation_shares_one_deadline(monkeypatch, last_step):
    now = 0

    def consume(seconds):
        nonlocal now
        now += seconds

    monkeypatch.setattr(deadline.time, "monotonic", lambda: now)

    def pick(url):
        consume(20)
        return url

    def delay(url):
        consume(10)
        return 0

    def crawl(command, **options):
        assert options["timeout"] == 145  # 5 в очереди, 20 на схему, 10 на robots.txt
        consume(140)
        return SimpleNamespace(returncode=1, stderr="No pages found")

    def last(*args, **kwargs):
        assert deadline.remaining(60) == 5
        consume(5)
        deadline.remaining(60)
        pytest.fail("Работа продолжилась после общего срока")

    monkeypatch.setattr(generator.probe, "pick_scheme", pick)
    monkeypatch.setattr(generator, "read_crawl_delay", delay)
    monkeypatch.setattr(generator.subprocess, "run", crawl)
    monkeypatch.setattr(generator.probe, "diagnose", last)
    files = [config.LLMS_FILE]
    if last_step == "report":
        def generated(*args, **kwargs):
            consume(170)
            return generator.Produced()

        monkeypatch.setattr(tasks, "generate", generated)
        monkeypatch.setattr(analysis, "analyze", last)
        files.append(config.REPORT_FILE)

    task_id = tasks.create_task("owner")
    consume(5)
    tasks.run_task(task_id, "https://example.com/", files, guess_scheme=True)
    task = tasks.get_task(task_id)
    assert task.status == tasks.ERROR and "180 секунд" in task.error
    assert tasks.find_result(task_id) is None
    assert tasks.create_task("owner") != task_id
    assert deadline.end.get() is None
