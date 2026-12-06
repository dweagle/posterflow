"""move Streaming overlays saved with the Plex logo to the media server's logo

On no service defaulted to the Plex logo, so an overlay saved before the server's own logo
was a choice holds it. The server's logo is the same one on Plex and follows Jellyfin and Tofa.

Revision ID: 0027_streaming_server_logo
Revises: 0026_poster_border_shape
Create Date: 2026-12-06 00:00:00

"""
import json
from typing import Any, Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "0027_streaming_server_logo"
down_revision: Union[str, None] = "0026_poster_border_shape"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _follow_server(holder: Any) -> bool:
    options = holder.get("options") if isinstance(holder, dict) else None
    if not isinstance(options, dict) or options.get("fallback") != "plex":
        return False
    options["fallback"] = "server"
    return True


def upgrade() -> None:
    conn = op.get_bind()
    settings = sa.table("settings", sa.column("key", sa.String), sa.column("value", sa.String))
    row = conn.execute(sa.select(settings.c.value).where(settings.c.key == "overlays_config")).fetchone()
    try:
        config = json.loads(row[0]) if row and row[0] else None
    except (TypeError, ValueError):
        return
    types = config.get("types") if isinstance(config, dict) else None
    streaming = types.get("streaming") if isinstance(types, dict) else None
    if not isinstance(streaming, dict):
        return
    # Settings saved before overlays were named hold the options on the type itself.
    holders = streaming["overlays"] if isinstance(streaming.get("overlays"), list) else [streaming]
    if any([_follow_server(holder) for holder in holders]):
        conn.execute(settings.update().where(settings.c.key == "overlays_config").values(value=json.dumps(config)))


def downgrade() -> None:
    # Data migrations are not reversible
    pass
