"""The lines the app and a job's own process send each other.

The job's process writes one JSON object per line on its standard output: a log line it wrote
({"log": {...}}), or the id of a job it queued ({"queued": id}). The app writes to the process's
standard input: `stop <job id>` asks that job to stop at its next checkpoint, and the input
closing means the app is gone. The process ends with 0 once the job has run (its row says how
it went), 1 when the job raised, or one of the EXIT_ codes below.
"""
import json
import os
import threading
from typing import Any, Optional, Tuple

LOG = "log"
QUEUED = "queued"
STOP = "stop"
EXIT_NOT_WAITING = 3  # the job's row was not waiting, so nothing ran
EXIT_APP_GONE = 4     # the app's end closed while the job ran

# The format a log writer is put up with for JobPipe.log: a line logged raw comes without the mark
_MARK = "\x00"
LOG_FORMAT = _MARK + "{message}"


class JobPipe:
    """The job's process's end: what it sends the app, on the file descriptor `out`."""

    def __init__(self, out: int) -> None:
        self._out = out
        self._lock = threading.Lock()
        self._open = True

    def _send(self, kind: str, value: Any) -> None:
        """One whole line at a time, whichever thread sends it. Nothing is sent once the app has stopped reading."""
        unsent = memoryview((json.dumps({kind: value}) + "\n").encode())
        with self._lock:
            if not self._open:
                return
            try:
                while unsent:
                    unsent = unsent[os.write(self._out, unsent):]
            except OSError:
                self._open = False

    def log(self, message: Any) -> None:
        """A log writer: each line this process logs goes to the app, which writes it."""
        record = message.record
        self._send(LOG, {
            "time": record["time"].timestamp(),
            "level": record["level"].name,
            "message": record["message"],
            "structural": bool(record["extra"].get("log_structural")),
            "raw": not str(message).startswith(_MARK),
        })

    def queued(self, job_id: int) -> None:
        """This process queued a job: the app starts it."""
        self._send(QUEUED, int(job_id))


def read(line: str) -> Optional[Tuple[str, Any]]:
    """The app's end: what one line from a job's process says, as (kind, value). None for a line
    that is not one of the pipe's."""
    try:
        said = json.loads(line)
    except ValueError:
        return None
    if not isinstance(said, dict) or len(said) != 1:
        return None
    kind, value = next(iter(said.items()))
    if kind == QUEUED and isinstance(value, int) and not isinstance(value, bool):
        return kind, value
    if kind == LOG and isinstance(value, dict) and isinstance(value.get("message"), str) and isinstance(value.get("level"), str):
        return kind, value
    return None


def stop_line(job_id: int) -> bytes:
    """What the app writes to ask a job to stop."""
    return f"{STOP} {int(job_id)}\n".encode()


def stop_asked(line: bytes) -> Optional[int]:
    """The id of the job a line from the app asks to stop, or None when the line asks nothing."""
    words = line.decode(errors="replace").split()
    if len(words) == 2 and words[0] == STOP and words[1].isdigit():
        return int(words[1])
    return None
