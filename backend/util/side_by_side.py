"""Several items of a job handled at once, their logic taking turns."""

import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from itertools import groupby
from typing import Any, Callable, Iterator, List, Optional, Sequence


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
             together: Optional[Callable[[Any], Any]] = None, name: str = "worker") -> None:
        """Run `handle` on every item in order: one after another, or `workers` at a time.
        Neighbors that `together` gives one key stay with one worker, in order. Once a handler
        raises, no new item starts; the ones under way finish and the first error is raised."""
        if workers < 2 or len(items) < 2:
            for item in items:
                handle(item)
            return
        queue = ([item] for item in items) if together is None else (list(group) for _key, group in groupby(items, key=together))
        stopped: List[BaseException] = []

        def work() -> None:
            with self._turn:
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
