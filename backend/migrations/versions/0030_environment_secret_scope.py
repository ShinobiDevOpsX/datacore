"""Each environment's secret location; endpoint secrets must sit inside it (KI-139, D-133).

Revision ID: 0030
Revises: 0029
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0030"
down_revision: str | None = "0029"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "environment", sa.Column("secret_scope", postgresql.JSONB(none_as_null=True), nullable=True)
    )
    # Existing environments keep working when all their endpoint secrets already share one
    # Infisical project and environment: that pair becomes the location (whole folder tree).
    # Environments whose endpoints disagree stay unset, and their endpoints are refused until
    # an organization-level admin sets the location. Values are copied in SQL, never read out.
    op.execute(
        """
        WITH refs AS (
            SELECT c.environment_id, r->>'project' AS project, r->>'environment' AS env
            FROM endpoint e JOIN cluster c ON c.id = e.cluster_id,
                 LATERAL (VALUES (e.secret_ref), (e.manage_secret_ref)) v(r)
            WHERE r IS NOT NULL AND jsonb_typeof(r) = 'object'
        ), one AS (
            SELECT environment_id, min(project) AS project, min(env) AS env
            FROM refs GROUP BY environment_id
            HAVING count(DISTINCT (project, env)) = 1
        )
        UPDATE environment SET secret_scope = jsonb_build_object(
            'project', one.project, 'environment', one.env, 'path', '/')
        FROM one WHERE one.environment_id = environment.id
        """
    )


def downgrade() -> None:
    op.drop_column("environment", "secret_scope")
