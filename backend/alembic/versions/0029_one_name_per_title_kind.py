"""One name for each kind of title

IDarr named a show "tv_series". A run sorted titles into movies, series and collections, and the upload filter, the
unmatched ignore list and manual entries named a show "series". All of them use the media server's names now: a show
is "show" and its group is "shows".

Revision ID: 0029_one_name_per_title_kind
Revises: 0028_one_name_per_job
Create Date: 2026-12-10 00:00:00

"""
import json
from typing import Any, Callable, Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "0029_one_name_per_title_kind"
down_revision: Union[str, None] = "0028_one_name_per_job"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

SHOW, SHOWS = "show", "shows"
# What the upload filter called a show, and what a run called the group of them
OLD = "series"
IDARR_OLD = "tv_series"
# An IDarr key starts with its type: tv_series::tmdb=1399
IDARR_OLD_KEY = f"{IDARR_OLD}::"
IDARR_RECORD_TABLES = ("idarr_asset_cache", "idarr_pending_matches")
# IDarr's saved JSON that can name the type, as (table, column)
IDARR_SAVED_JSON = (
    ("idarr_asset_cache", "payload_json"),
    ("idarr_runs", "stats_json"),
    ("idarr_runs", "details_json"),
    ("idarr_runs", "warnings_json"),
)


def _idarr_text(text: str) -> str:
    return SHOW + text[len(IDARR_OLD):] if text == IDARR_OLD or text.startswith(IDARR_OLD_KEY) else text


def _idarr_renamed(saved: Any) -> Any:
    """Saved JSON with IDarr's type and every key that starts with it moved to the new name. Other text is left as it is."""
    if isinstance(saved, dict):
        return {_idarr_text(key): _idarr_renamed(value) for key, value in saved.items()}
    if isinstance(saved, list):
        return [_idarr_renamed(item) for item in saved]
    if isinstance(saved, str):
        return _idarr_text(saved)
    return saved


def _rewrite(conn: sa.Connection, table: str, column: str, change: Callable[[Any], Any], where: str, **names: Any) -> None:
    """Put the saved JSON of the rows picked through `change`. A value that does not parse is left alone."""
    rows = conn.execute(sa.text(f"SELECT rowid, {column} FROM {table} WHERE {where}"), names).fetchall()
    for rowid, raw in rows:
        try:
            saved = json.loads(raw)
        except (TypeError, ValueError):
            continue
        changed = change(saved)
        if changed != saved:
            conn.execute(sa.text(f"UPDATE {table} SET {column} = :value WHERE rowid = :rowid"), {"value": json.dumps(changed), "rowid": rowid})


def _rename_idarr_records(conn: sa.Connection, table: str) -> None:
    names = {"old": IDARR_OLD, "new": SHOW, "old_key": IDARR_OLD_KEY, "key_length": len(IDARR_OLD_KEY), "rest": len(IDARR_OLD) + 1}
    conn.execute(sa.text(f"UPDATE {table} SET asset_type = :new WHERE asset_type = :old"), names)
    # A record already saved under the new key gives way to the one being renamed
    conn.execute(
        sa.text(
            f"DELETE FROM {table} WHERE asset_key IN ("
            f"SELECT :new || substr(asset_key, :rest) FROM {table} WHERE substr(asset_key, 1, :key_length) = :old_key)"
        ),
        names,
    )
    conn.execute(
        sa.text(f"UPDATE {table} SET asset_key = :new || substr(asset_key, :rest) WHERE substr(asset_key, 1, :key_length) = :old_key"),
        names,
    )


def _regrouped(by_group: Any) -> Any:
    """A map keyed by group with the shows' key renamed. One that already has the new key is left alone."""
    if isinstance(by_group, dict) and OLD in by_group and SHOWS not in by_group:
        return {SHOWS if key == OLD else key: value for key, value in by_group.items()}
    return by_group


def _regrouped_result(result: Any) -> Any:
    """An unmatched result: its lists of titles, its summary, and each library's counts in the summary."""
    if not isinstance(result, dict):
        return result
    result = {key: _regrouped(value) if key in ("unmatched", "summary") else value for key, value in result.items()}
    summary = result.get("summary")
    if isinstance(summary, dict) and isinstance(summary.get("by_library"), dict):
        result["summary"] = {**summary, "by_library": {name: _regrouped(counts) for name, counts in summary["by_library"].items()}}
    return result


def _regrouped_results(by_artwork_type: Any) -> Any:
    return {name: _regrouped_result(result) for name, result in by_artwork_type.items()} if isinstance(by_artwork_type, dict) else by_artwork_type


def _regrouped_stats(stats: Any) -> Any:
    stats = _regrouped(stats)
    return {key: _regrouped(value) if key == "artwork_by_media" else value for key, value in stats.items()} if isinstance(stats, dict) else stats


def _retyped_entries(entries: Any) -> Any:
    """The unmatched ignore list, with a show named as the media server names it."""
    if not isinstance(entries, list):
        return entries
    return [{**entry, "media_type": SHOW} if isinstance(entry, dict) and entry.get("media_type") == OLD else entry for entry in entries]


# Settings whose saved JSON names a group or a type, and how each is put right
SAVED_SETTINGS = {
    "poster_unmatched_stats": _regrouped_result,
    "artwork_unmatched_stats": _regrouped_results,
    "asset_renamer_stats": _regrouped_stats,
    "asset_renamer_last_output": _regrouped,
    "unmatched_ignore_items": _retyped_entries,
}


def upgrade() -> None:
    conn = op.get_bind()
    for table in IDARR_RECORD_TABLES:
        _rename_idarr_records(conn, table)
    for table, column in IDARR_SAVED_JSON:
        _rewrite(conn, table, column, _idarr_renamed, f"instr({column}, :old) > 0", old=IDARR_OLD)
    _rewrite(conn, "settings", "value", _idarr_renamed, "instr(value, :old) > 0 AND instr(key, 'idarr') > 0", old=IDARR_OLD)

    for key, change in SAVED_SETTINGS.items():
        _rewrite(conn, "settings", "value", change, "key = :key", key=key)
    conn.execute(sa.text("UPDATE manual_media_entries SET media_type = :new WHERE media_type = :old"), {"new": SHOW, "old": OLD})
    # The ten-minute record of webhooks already handled names the type inside its keys, so it starts again
    conn.execute(sa.text("DELETE FROM settings WHERE key = 'plex_webhook_dedupe_cache'"))


def downgrade() -> None:
    # Data migrations are not reversible
    pass
