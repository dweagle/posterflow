from sqlalchemy import engine_from_config
from sqlalchemy import pool
from alembic import context
import sys
from pathlib import Path

# Add parent directory to path for imports
sys.path.append(str(Path(__file__).resolve().parents[1]))

from core.config import settings
from database import Base

# Import all models so Alembic can detect them for autogenerate
from models.setting import Setting  # noqa: F401
from models.drive import Drive  # noqa: F401
from models.artwork_drive import ArtworkDrive  # noqa: F401
from models.artwork import Artwork  # noqa: F401
from models.poster import Poster  # noqa: F401
from models.poster_border import PosterBorder  # noqa: F401
from models.job import Job  # noqa: F401
from models.schedule import Schedule  # noqa: F401
from models.idarr import IdarrRun, IdarrPendingMatch, IdarrAssetCache  # noqa: F401
from models.manual_media import ManualMediaEntry  # noqa: F401
from models.workflow import Workflow  # noqa: F401
from models.tool_profile import ToolProfile  # noqa: F401
from models.poster_override import PosterOverride  # noqa: F401
from models.poster_reminder import PosterReminder  # noqa: F401
from models.asset_upload import AssetUploadRecord  # noqa: F401
from models.server_poster import ServerPoster  # noqa: F401
from models.overlay import OverlayItem, OverlayMetadataCache  # noqa: F401

# this is the Alembic Config object
config = context.config

# Set sqlalchemy.url from our settings; Config treats % as interpolation, so escape it
config.set_main_option("sqlalchemy.url", settings.database_url.replace("%", "%%"))

# add your model's MetaData object here for 'autogenerate' support
target_metadata = Base.metadata

def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode."""
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()

def run_migrations_online() -> None:
    """Run migrations in 'online' mode."""
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        context.configure(
            connection=connection, target_metadata=target_metadata
        )

        with context.begin_transaction():
            context.run_migrations()

if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
