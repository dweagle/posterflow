"""A lock every Posterflow process shares: IDarr runs wait for one another, whichever process each runs in."""

import fcntl
import subprocess  # nosec B404
import sys
import threading
from pathlib import Path

import pytest

from core.config import settings
from core.process_lock import held_by_one
from modules import idarr as idarr_module

BACKEND = Path(__file__).resolve().parent.parent
LOCK = "test_lock"
HOLDS_IT = (
    "import sys\n"
    "from core.process_lock import held_by_one\n"
    f"with held_by_one({LOCK!r}):\n"
    "    print('held', flush=True)\n"
    "    sys.stdin.read()\n"
)


def _is_held(name: str) -> bool:
    with open(settings.config_dir / "locks" / f"{name}.lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(lock, fcntl.LOCK_UN)
        return False


def _asks_for_it(name=LOCK):
    """A thread that asks for the lock, and the event set once it has it."""
    got = threading.Event()

    def ask():
        with held_by_one(name):
            got.set()

    thread = threading.Thread(target=ask, daemon=True)
    thread.start()
    return thread, got


@pytest.fixture
def other_process():
    """Another Posterflow process that holds the lock until its input closes."""
    process = subprocess.Popen([sys.executable, "-c", HOLDS_IT], cwd=BACKEND, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)  # nosec B603
    assert process.stdout.readline().strip() == "held"
    yield process
    process.kill()
    process.wait(timeout=10)


def test_the_first_lock_of_a_new_install_makes_its_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "config_dir", tmp_path / "config")
    with held_by_one(LOCK):
        assert _is_held(LOCK)
    assert (tmp_path / "config" / "locks" / f"{LOCK}.lock").is_file() and not _is_held(LOCK)


def test_a_second_thread_waits_until_the_first_lets_go():
    with held_by_one(LOCK):
        thread, got = _asks_for_it()
        assert not got.wait(0.3)
    assert got.wait(5)
    thread.join(5)
    assert not _is_held(LOCK)


def test_it_waits_for_another_process_and_gets_the_lock_when_that_one_lets_go(other_process):
    thread, got = _asks_for_it()
    assert not got.wait(0.5)

    other_process.stdin.close()  # it leaves the lock and ends

    assert got.wait(10)
    thread.join(5)


def test_a_process_that_dies_lets_go_of_the_lock(other_process):
    thread, got = _asks_for_it()
    assert not got.wait(0.3)

    other_process.kill()

    assert got.wait(10)
    thread.join(5)


def test_a_lock_of_another_name_is_not_waited_for(other_process):
    thread, got = _asks_for_it("another_lock")
    assert got.wait(5) and _is_held(LOCK)
    thread.join(5)


def test_the_lock_is_let_go_when_what_it_guarded_raises():
    with pytest.raises(RuntimeError):
        with held_by_one(LOCK):
            raise RuntimeError("boom")
    assert not _is_held(LOCK)


def test_an_idarr_run_holds_the_lock_for_as_long_as_it_runs(monkeypatch):
    seen = []
    monkeypatch.setattr(idarr_module, "_run_idarr_background_job_locked", lambda job_id, config: seen.append((job_id, config, _is_held(idarr_module.IDARR_RUN_LOCK))))

    idarr_module.run_idarr_background_job(7, {"source_dir": "/x"})

    assert seen == [(7, {"source_dir": "/x"}, True)]
    assert not _is_held(idarr_module.IDARR_RUN_LOCK)
