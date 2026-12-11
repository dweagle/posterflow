"""Poster reminders — items flagged on a maker / artwork card to come back to later, with a note.
Backs the bell checkbox on the cards and the Reminders tab in Maker Tools.
"""
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from core.logging import log_user_action
from database import get_db
from models.poster_reminder import PosterReminder
from util.media_types import TMDB_TYPES

router = APIRouter(prefix="/api/maker-tools/reminders", tags=["poster-reminders"])

KINDS = ("poster", "artwork")
NOTE_MAX_CHARS = 2000


class ReminderInput(BaseModel):
    kind: str = "poster"
    media_type: str
    tmdb_id: Optional[int] = None
    tvdb_id: Optional[int] = None
    imdb_id: Optional[str] = None
    title: str
    year: Optional[str] = None
    poster_url: Optional[str] = None
    homepage: Optional[str] = None
    note: str = ""


class ReminderNoteInput(BaseModel):
    note: str = ""


class ReminderOut(BaseModel):
    """A reminder as the routes answer it."""
    id: int
    kind: Literal[*KINDS]
    media_type: Literal[*TMDB_TYPES]
    tmdb_id: Optional[int]
    tvdb_id: Optional[int]
    imdb_id: Optional[str]
    title: str
    year: str
    poster_url: Optional[str]
    homepage: Optional[str]
    note: str
    created_at: Optional[str]
    updated_at: Optional[str]


class ReminderDeleted(BaseModel):
    success: bool


def _clean_note(note: Optional[str]) -> str:
    text = (note or "").strip()
    if len(text) > NOTE_MAX_CHARS:
        raise HTTPException(status_code=400, detail=f"Note is too long (max {NOTE_MAX_CHARS} characters)")
    return text


def _reminder_out(r: PosterReminder) -> ReminderOut:
    return ReminderOut(
        id=r.id,
        kind=r.kind,
        media_type=r.media_type,
        tmdb_id=r.tmdb_id,
        tvdb_id=r.tvdb_id,
        imdb_id=r.imdb_id,
        title=r.title,
        year=r.year or "",
        poster_url=r.poster_url,
        homepage=r.homepage,
        note=r.note or "",
        created_at=r.created_at.isoformat() if r.created_at else None,
        updated_at=r.updated_at.isoformat() if r.updated_at else None,
    )


def _same_item(r: PosterReminder, payload: ReminderInput) -> bool:
    if payload.tmdb_id and r.tmdb_id:
        return r.tmdb_id == payload.tmdb_id
    if payload.tmdb_id or r.tmdb_id:
        return False
    return (r.title or "").strip().lower() == payload.title.strip().lower() and (r.year or "") == (payload.year or "")


@router.get("")
def list_reminders(db: Session = Depends(get_db)) -> List[ReminderOut]:
    rows = db.query(PosterReminder).order_by(PosterReminder.created_at.desc(), PosterReminder.id.desc()).all()
    return [_reminder_out(r) for r in rows]


@router.post("")
def upsert_reminder(payload: ReminderInput, db: Session = Depends(get_db)) -> ReminderOut:
    """Create a reminder, or update the note on the existing one for the same item + kind."""
    if payload.kind not in KINDS:
        raise HTTPException(status_code=400, detail="kind must be 'poster' or 'artwork'")
    if payload.media_type not in TMDB_TYPES:
        raise HTTPException(status_code=400, detail="media_type must be movie, tv or collection")
    title = payload.title.strip()
    if not title:
        raise HTTPException(status_code=400, detail="title is required")
    note = _clean_note(payload.note)
    tmdb_id = payload.tmdb_id if payload.tmdb_id and payload.tmdb_id > 0 else None
    payload.tmdb_id = tmdb_id

    existing = next(
        (r for r in db.query(PosterReminder)
         .filter(PosterReminder.kind == payload.kind, PosterReminder.media_type == payload.media_type).all()
         if _same_item(r, payload)),
        None,
    )
    if existing:
        existing.note = note
        # Freshen the identity fields too: a later flag may carry ids/poster the first one lacked.
        existing.tvdb_id = payload.tvdb_id or existing.tvdb_id
        existing.imdb_id = payload.imdb_id or existing.imdb_id
        existing.poster_url = payload.poster_url or existing.poster_url
        existing.homepage = payload.homepage or existing.homepage
        reminder = existing
        action = "Updated reminder"
    else:
        reminder = PosterReminder(
            kind=payload.kind,
            media_type=payload.media_type,
            tmdb_id=tmdb_id,
            tvdb_id=payload.tvdb_id,
            imdb_id=payload.imdb_id,
            title=title,
            year=(payload.year or "").strip() or None,
            poster_url=payload.poster_url or None,
            homepage=payload.homepage or None,
            note=note,
        )
        db.add(reminder)
        action = "Added reminder"
    db.commit()
    db.refresh(reminder)
    log_user_action(f"{action} ({payload.kind}): {title}" + (f" ({reminder.year})" if reminder.year else ""))
    return _reminder_out(reminder)


@router.put("/{reminder_id}")
def update_reminder_note(reminder_id: int, payload: ReminderNoteInput, db: Session = Depends(get_db)) -> ReminderOut:
    reminder = db.query(PosterReminder).filter(PosterReminder.id == reminder_id).first()
    if not reminder:
        raise HTTPException(status_code=404, detail="Reminder not found")
    reminder.note = _clean_note(payload.note)
    db.commit()
    db.refresh(reminder)
    log_user_action(f"Updated reminder ({reminder.kind}): {reminder.title}")
    return _reminder_out(reminder)


@router.delete("/{reminder_id}")
def delete_reminder(reminder_id: int, db: Session = Depends(get_db)) -> ReminderDeleted:
    reminder = db.query(PosterReminder).filter(PosterReminder.id == reminder_id).first()
    if not reminder:
        raise HTTPException(status_code=404, detail="Reminder not found")
    db.delete(reminder)
    db.commit()
    log_user_action(f"Removed reminder ({reminder.kind}): {reminder.title}")
    return ReminderDeleted(success=True)
