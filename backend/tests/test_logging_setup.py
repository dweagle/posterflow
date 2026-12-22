"""Setting up logging again, as the debug switch does, leaves a running job's log open."""
from loguru import logger

from core.logging import setup_logging


def test_setting_up_logging_again_keeps_a_running_jobs_log():
    lines: list[str] = []
    job_log = logger.add(lines.append, level="INFO", format="{message}")
    try:
        setup_logging()
        logger.info("a line after the setup")
    finally:
        logger.remove(job_log)
    assert any("a line after the setup" in line for line in lines)


def test_setting_up_logging_again_adds_no_second_writer():
    setup_logging()
    writers = len(logger._core.handlers)
    setup_logging()
    assert len(logger._core.handlers) == writers


def test_a_thread_can_hold_its_lines_and_write_them_later():
    from core.logging import LogTags, hold_lines, log_info, log_warning

    lines: list[str] = []
    sink = logger.add(lines.append, level="INFO", format="{level.name} {message}")
    held = []
    try:
        hold_lines(held.append)
        log_info(LogTags.RCLONE, "first", drive="A")
        log_warning(LogTags.RCLONE, "second")
        assert lines == []
        held[0]()  # written while the hold is still on, as another drive's turn would
        assert len(lines) == 1 and lines[0].startswith("INFO") and "first" in lines[0]
        hold_lines(None)
        held[1]()
        log_info(LogTags.RCLONE, "third")
    finally:
        hold_lines(None)
        logger.remove(sink)

    assert [line.split()[0] for line in lines] == ["INFO", "WARNING", "INFO"]
    assert ["first" in lines[0], "second" in lines[1], "third" in lines[2]] == [True, True, True]


def test_holding_lines_is_per_thread():
    import threading

    from core.logging import LogTags, hold_lines, log_info

    lines: list[str] = []
    sink = logger.add(lines.append, level="INFO", format="{message}")
    held = []
    try:
        hold_lines(held.append)
        other = threading.Thread(target=lambda: log_info(LogTags.RCLONE, "from another thread"))
        other.start()
        other.join()
    finally:
        hold_lines(None)
        logger.remove(sink)

    assert held == []
    assert any("from another thread" in line for line in lines)


def test_every_log_tag_the_code_names_is_one_there_is():
    """A tag that is not there fails only when its line runs, and a warning's line seldom does."""
    import re
    from pathlib import Path

    from core.logging import LogTags

    backend = Path(__file__).resolve().parents[1]
    missing = sorted(
        f"{path.relative_to(backend)} names LogTags.{name}"
        for path in backend.rglob("*.py")
        for name in set(re.findall(r"\bLogTags\.([A-Za-z_]\w*)", path.read_text()))
        if not hasattr(LogTags, name)
    )
    assert missing == []
