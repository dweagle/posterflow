"""A job's view of the badge records table."""

from __future__ import annotations

from collections.abc import MutableMapping
from typing import Any, Dict, Iterable, Iterator, List, Optional, Tuple

from sqlalchemy import bindparam, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from core.logging import LogTags, log_warning
from models.overlay import OverlayItem

# Records last read that stay in memory: the asks about one item, a few in a row, cost one read
RECENT = 2000
# Records read in one go, ahead of the items a job is about to check: a read apiece costs far
# more in a running app, where each one hands Python's lock to whichever thread is waiting
AHEAD = 500

Where = Tuple[str, Optional[str], Optional[str]]  # a record's server, library and kind

_TABLE = OverlayItem.__table__
# Built once: building a statement costs several times what running it does
_ONE = select(*(_TABLE.c[field] for field in OverlayItem.FIELDS)).where(_TABLE.c.instance == bindparam("name"), _TABLE.c.item_id == bindparam("item"))
_MANY = select(_TABLE.c.item_id, *(_TABLE.c[field] for field in OverlayItem.FIELDS)).where(
    _TABLE.c.instance == bindparam("name"), _TABLE.c.item_id.in_(bindparam("items", expanding=True)))
_WHERE = select(_TABLE.c.instance, _TABLE.c.item_id, _TABLE.c.library, _TABLE.c.item_type)
_UNREAD: Any = object()


class BadgeRecords(MutableMapping):
    """Every badged item's record, keyed "<instance>|<item id>". A record is read from the
    table when it is asked for, and only the last RECENT stay in memory; a job that knows
    which items come next reads theirs in one go (`read_ahead`). A look over all of them goes
    by `known`: where each record belongs, without the records, read once and this job's from
    then on, so a record another job adds later is not in it. Once a job has that look,
    whether an item has a record is answered from it. What is set or dropped here is the
    job's own view until the engine has written it to the table."""

    def __init__(self, db: Session) -> None:
        self._db = db
        self._own: Dict[str, Optional[Dict[str, Any]]] = {}  # set or dropped (None) here, not in the table yet
        self._recent: Dict[str, Optional[Dict[str, Any]]] = {}  # None: the item has no record
        self._ahead: Dict[str, Optional[Dict[str, Any]]] = {}  # the last read_ahead, kept until the next
        self._known: Optional[Dict[str, Where]] = None
        self._places: Dict[Where, Where] = {}  # one tuple per library and kind, shared by its records
        self._warned = False

    def _unreadable(self, exc: SQLAlchemyError) -> None:
        self._db.rollback()
        if not self._warned:  # once a job: every item asks
            self._warned = True
            log_warning(LogTags.OVERLAYS, f"Could not read the overlay state: {exc}")

    def _read(self, key: str) -> Optional[Dict[str, Any]]:
        name, _, item_id = key.partition("|")
        try:
            row = self._db.execute(_ONE, {"name": name, "item": item_id}).first()
        except SQLAlchemyError as exc:
            self._unreadable(exc)
            return None
        return OverlayItem.entry_of(name, row) if row is not None else None

    def _place(self, key: str, entry: Dict[str, Any]) -> Where:
        return self._shared((key.partition("|")[0], entry.get("library"), entry.get("item_type")))

    def _shared(self, where: Tuple[Any, Any, Any]) -> Where:
        name, library, kind = where
        where = (str(name), None if library is None else str(library), None if kind is None else str(kind))
        return self._places.setdefault(where, where)

    def __getitem__(self, key: str) -> Dict[str, Any]:
        entry = self._own.get(key, _UNREAD)
        if entry is _UNREAD:
            entry = self._ahead.get(key, _UNREAD)
        if entry is _UNREAD:
            entry = self._recent.get(key, _UNREAD)
        if entry is _UNREAD:
            if len(self._recent) >= RECENT:
                self._recent.clear()
            entry = self._recent[key] = self._read(key)
        if entry is None:
            raise KeyError(key)
        return entry

    def __contains__(self, key: object) -> bool:
        return key in self._known if self._known is not None else super().__contains__(key)

    def __setitem__(self, key: str, entry: Dict[str, Any]) -> None:
        self._own[key] = entry
        self._ahead.pop(key, None)
        self._recent.pop(key, None)
        if self._known is not None:
            self._known[key] = self._place(key, entry)

    def __delitem__(self, key: str) -> None:
        self._own[key] = None  # the table may still hold it
        self._ahead.pop(key, None)
        self._recent.pop(key, None)
        if self._known is not None:
            self._known.pop(key, None)

    def saved(self, keys: Iterable[str]) -> None:
        """The engine wrote these to the table: they are read from there from now on."""
        for key in keys:
            self._own.pop(key, None)

    def known(self) -> Dict[str, Where]:
        """Where every record belongs, by key. Read once, then kept in step with what this job sets and drops."""
        if self._known is None:
            known: Dict[str, Where] = {}
            try:
                for name, item_id, library, kind in self._db.execute(_WHERE):  # row by row: the rows are never all held
                    known[f"{name}|{item_id}"] = self._shared((name, library, kind))
            except SQLAlchemyError as exc:
                self._unreadable(exc)
                known = {}
            for key, entry in list(self._own.items()):
                known.pop(key, None)
                if entry is not None:
                    known[key] = self._place(key, entry)
            self._known = known
        return self._known

    def read_ahead(self, keys: Iterable[str]) -> None:
        """Read these items' records AHEAD at a time: asked for next, each is here, an item
        with no record too. They stay until the next call."""
        ahead: Dict[str, Optional[Dict[str, Any]]] = {}
        servers: Dict[str, List[str]] = {}
        for key in keys:
            name, _, item_id = key.partition("|")
            ahead[key] = None
            servers.setdefault(name, []).append(item_id)
        try:
            for name, ids in servers.items():
                for at in range(0, len(ids), AHEAD):
                    for row in self._db.execute(_MANY, {"name": name, "items": ids[at:at + AHEAD]}):
                        ahead[f"{name}|{row[0]}"] = OverlayItem.entry_of(name, row[1:])
        except SQLAlchemyError as exc:
            self._unreadable(exc)
            ahead = {}  # each is asked for by itself
        self._ahead = ahead

    def entries(self, keys: Iterable[str]) -> Dict[str, Dict[str, Any]]:
        """These records by key, without the ones that are gone by now."""
        found = ((key, self.get(key)) for key in list(keys))
        return {key: entry for key, entry in found if entry is not None}

    def items(self) -> List[Tuple[str, Dict[str, Any]]]:  # type: ignore[override]
        """Every record at once: only for a job that takes them all in turn."""
        return list(self.entries(self.known()).items())

    def __iter__(self) -> Iterator[str]:
        return iter(list(self.known()))

    def __len__(self) -> int:
        return len(self.known())
