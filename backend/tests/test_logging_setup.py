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
