"""Several items of a job handled at once, their logic taking turns."""

import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from itertools import groupby
from typing import Any, Callable, ContextManager, Dict, Iterator, List, Optional, Sequence


# Items a job handles at once
WORKERS = 4


class SideBySide:
    """Runs a handler over a job's items several at a time. A worker holds the turn while its
    logic runs and gives it up around its slow calls (a wait on a server, drawing an image), so
    records, counters and logs are only ever touched by one."""

    def __init__(self) -> None:
        self._turn = threading.Condition(threading.Lock())
        self._mine = threading.local()

    @property
    def on_turn(self) -> bool:
        """Is the calling thread a worker that holds the turn?"""
        return getattr(self._mine, "on", False)

    def each(self, items: Sequence[Any], handle: Callable[[Any], None], *, workers: int,
             together: Optional[Callable[[Any], Any]] = None, name: str = "worker",
             around: Callable[[], ContextManager[Any]] = nullcontext) -> None:
        """Run `handle` on every item in order: one after another, or `workers` at a time.
        Neighbors that `together` gives one key stay with one worker, in order. Once a handler
        raises, no new item starts; the ones under way finish and the first error is raised.
        Each worker does all its items inside one `around()`."""
        if workers < 2 or len(items) < 2:
            with around():
                for item in items:
                    handle(item)
            return
        queue = ([item] for item in items) if together is None else (list(group) for _key, group in groupby(items, key=together))
        stopped: List[BaseException] = []

        def work() -> None:
            with around(), self._turn:
                self._mine.on = True
                try:
                    while not stopped:
                        unit = next(queue, None)
                        if unit is None:
                            return
                        for item in unit:
                            if stopped:
                                break
                            try:
                                handle(item)
                            except BaseException as e:
                                stopped.append(e)
                finally:
                    self._mine.on = False

        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix=name) as pool:
            for worker in [pool.submit(work) for _ in range(workers)]:
                worker.result()
        if stopped:
            raise stopped[0]

    @contextmanager
    def off_turn(self) -> Iterator[None]:
        """Let the other workers carry on while this one waits. Outside a worker nothing holds
        the turn and this does nothing."""
        if not self.on_turn:
            yield
            return
        self._mine.on = False
        self._turn.release()
        try:
            yield
        finally:
            self._turn.acquire()
            self._mine.on = True

    def wait(self) -> None:
        """Give the turn up until another worker calls notify()."""
        self._turn.wait()

    def notify(self) -> None:
        self._turn.notify_all()


class LogTurns:
    """Items handled side by side write their log lines in item order: the first unfinished item
    writes as it goes, the others hold theirs until the items before them are done."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._held: Dict[int, List[Callable[[], None]]] = {}
        self._done: set = set()
        self._turn = 0

    def write(self, position: int, line: Callable[[], None]) -> None:
        with self._lock:
            if position == self._turn:
                line()
            else:
                self._held.setdefault(position, []).append(line)

    def done(self, position: int) -> None:
        with self._lock:
            self._done.add(position)
            while self._turn in self._done:
                self._turn += 1
                for line in self._held.pop(self._turn, []):
                    line()

    def flush(self) -> None:
        """Write what is still held, in item order: a stopped batch never reaches some turns."""
        with self._lock:
            for position in sorted(self._held):
                for line in self._held.pop(position):
                    line()
