"""The app's end of a job run in a process of its own (core/job_runner.py): it starts the
process, writes the lines the job logs as the app's own, and passes on a Stop.
"""
import os
import signal
import subprocess  # nosec B404 - starts this app's own job runner
import sys
import threading
from collections import deque
from pathlib import Path
from typing import Any, Callable, Deque, Dict, List, Optional

from loguru import logger

from core import job_pipe
from core.logging import log_debug, log_warning

BACKEND = Path(__file__).resolve().parent.parent
# The program a job runs in, started with the job's id
RUNNER = (sys.executable, "-m", "core.job_runner")
STOP_GRACE_SECONDS = 60  # a job asked to stop has this long to reach one of its checkpoints before its process is ended
KILL_GRACE_SECONDS = 5   # a process told to end has this long before it is killed
SAID_KEPT = 20           # the last lines a process wrote outside its pipe are kept, to explain an end nobody asked for


class _Lines:
    """Writes the lines a job logged as the app's own: console, main log file and Logs page,
    each with the time the job logged it."""

    def __init__(self) -> None:
        self._logged_at: Optional[float] = None
        self._log = logger.patch(self._stamp)

    def _stamp(self, record: Any) -> None:
        if self._logged_at is not None:
            record["time"] = type(record["time"]).fromtimestamp(self._logged_at, record["time"].tzinfo)

    def write(self, line: Dict[str, Any]) -> None:
        logged_at = line.get("time")
        self._logged_at = float(logged_at) if isinstance(logged_at, (int, float)) and not isinstance(logged_at, bool) else None
        log = self._log.bind(log_structural=True) if line.get("structural") else self._log
        if line.get("raw"):
            log = log.opt(raw=True)
        try:
            log.log(line["level"], line["message"])
        except ValueError:  # a level this app does not have
            log.info(line["message"])


class JobProcess:
    """One job's own process, as the app has it."""

    def __init__(self, job_id: int, on_queued: Callable[[], None]) -> None:
        self.job_id = job_id
        self.stop_asked = False  # the user asked this process's own job to stop
        self.said: Deque[str] = deque(maxlen=SAID_KEPT)  # the last lines it wrote outside its pipe
        self._on_queued = on_queued  # called when the job queued another job
        self._process: Optional[subprocess.Popen] = None
        self._lock = threading.Lock()
        self._stops: List[int] = []  # the stops asked before the process was up
        self._left = False  # the app is going down: the process is not started, or is ended
        self._timers: List[threading.Timer] = []
        self._lines = _Lines()

    def run(self) -> Optional[int]:
        """Start the process and stay with it until it has ended. Returns what it ended with:
        see core/job_pipe.py, below zero the signal that ended it, None when it was never started."""
        with self._lock:
            if self._left:
                return None
            self._process = process = subprocess.Popen(  # nosec B603
                [*RUNNER, str(self.job_id), "--piped"], cwd=BACKEND,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                start_new_session=True,  # a group of its own: what the job starts is ended with it
            )
            stops, self._stops = self._stops, []
            for job_id in stops:
                self._say(job_pipe.stop_line(job_id))
        outside = threading.Thread(target=self._pass_on, args=(process.stderr,), daemon=True, name=f"job_{self.job_id}_said")
        outside.start()
        try:
            for line in process.stdout:  # type: ignore[union-attr]
                self._take(line)
        finally:
            code = process.wait()
            # A program the job started may still hold the other pipe open: its lines are not waited for
            outside.join(KILL_GRACE_SECONDS)
            with self._lock:
                for timer in self._timers:
                    timer.cancel()
                for pipe in (process.stdin, process.stdout):
                    try:
                        pipe.close()  # type: ignore[union-attr]
                    except OSError:
                        pass
        return code

    def _take(self, line: bytes) -> None:
        """One line from the process's pipe. Nothing a line holds may end the reading: a process
        nobody reads from stops at its next line."""
        try:
            said = job_pipe.read(line.decode(errors="replace"))
            if said is None:
                return
            kind, value = said
            if kind == job_pipe.LOG:
                self._lines.write(value)
            elif kind == job_pipe.QUEUED:
                self._on_queued()
        except Exception as error:
            log_debug("QUEUE", f"Job {self.job_id}: a line from its process could not be taken: {error}")

    def _pass_on(self, outside: Any) -> None:
        """What the process writes outside its pipe (a print, a traceback, a program it started)
        goes where the app's own does, and the last of it is kept."""
        try:
            with outside:
                for line in outside:
                    text = line.decode(errors="replace")
                    self.said.append(text.rstrip())
                    sys.stderr.write(text)
                    sys.stderr.flush()
        except (OSError, ValueError):
            pass

    def _say(self, line: bytes) -> None:
        """Write to the process's input. Call with the lock held."""
        try:
            self._process.stdin.write(line)  # type: ignore[union-attr]
            self._process.stdin.flush()  # type: ignore[union-attr]
        except (OSError, ValueError):
            pass  # it has ended

    def _signal(self, how: int) -> None:
        """Signal the process and everything it started, if it is still there. Call with the lock held."""
        if self._process is not None and self._process.poll() is None:
            try:
                os.killpg(self._process.pid, how)
            except OSError:
                pass

    def _later(self, seconds: float, what: Callable[[], None]) -> None:
        timer = threading.Timer(seconds, what)
        timer.daemon = True
        self._timers.append(timer)
        timer.start()

    def stop(self, job_id: int) -> None:
        """Pass a Stop on: for this process's own job, or for a job it runs as a step of its own.
        Its own job has STOP_GRACE_SECONDS to stop by itself before the process is ended."""
        with self._lock:
            if job_id == self.job_id and not self.stop_asked:
                self.stop_asked = True
                self._later(STOP_GRACE_SECONDS, self._end)
            if self._process is None:
                self._stops.append(job_id)
            else:
                self._say(job_pipe.stop_line(job_id))

    def _end(self) -> None:
        with self._lock:
            if self._process is None or self._process.poll() is not None:
                return
            log_warning("QUEUE", f"Job {self.job_id} did not stop within {STOP_GRACE_SECONDS}s of being asked, so its process is ended", job_id=self.job_id)
            self._signal(signal.SIGTERM)
            self._later(KILL_GRACE_SECONDS, self._kill)

    def _kill(self) -> None:
        with self._lock:
            self._signal(signal.SIGKILL)

    def leave(self) -> None:
        """The app is going down: the process ends at once, as it does when the app is gone, and
        the job's row is left as it is for the app's next start."""
        with self._lock:
            self._left = True
            if self._process is None:
                return
            try:
                self._process.stdin.close()  # type: ignore[union-attr]
            except OSError:
                pass
            self._later(KILL_GRACE_SECONDS, self._kill)
