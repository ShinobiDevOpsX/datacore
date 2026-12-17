from alembic import context
from sqlalchemy import create_engine, pool

import app.auth.mfa_models
import app.auth.models
import app.modules.access.models
import app.modules.approvals.models
import app.modules.audit.models
import app.modules.employees.models
import app.modules.environments.models
import app.modules.migrations.models
import app.modules.monitoring.models
import app.modules.retention.models
import app.modules.settings.models
import app.modules.sql.models
import app.modules.transfers.models
import app.workers.models  # noqa: F401
from app.core.config import get_settings
from app.models.base import Base

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(
        url="postgresql+psycopg://", target_metadata=target_metadata, literal_binds=True
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(get_settings().database_dsn(), poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
