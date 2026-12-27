"""Grant deleting users to whoever could delete them through users write

Revision ID: 0180_users_delete_grants
Revises: 0179_hides_on_shared_folders
Create Date: 2026-12-26 00:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

revision = "0180_users_delete_grants"
down_revision = "0179_hides_on_shared_folders"
branch_labels = None
depends_on = None


GRANTS = sa.table(
    "permission_group_grants",
    sa.column("group_id", sa.Integer),
    sa.column("entity", sa.String),
    sa.column("action", sa.String),
    sa.column("own_only", sa.Boolean),
)
OVERRIDES = sa.table(
    "user_permission_overrides",
    sa.column("user_id", sa.Integer),
    sa.column("entity", sa.String),
    sa.column("action", sa.String),
    sa.column("granted", sa.Boolean),
    sa.column("own_only", sa.Boolean),
)
DELETE_USERS = {"entity": "users", "action": "delete", "own_only": False}


def upgrade() -> None:
    # An override that denies delete is left alone, so it takes effect.
    conn = op.get_bind()

    groups = sa.select(GRANTS.c.group_id).where(GRANTS.c.entity == "users")
    decided = set(conn.scalars(groups.where(GRANTS.c.action == "delete")))
    for group_id in conn.scalars(groups.where(GRANTS.c.action == "write")).all():
        if group_id not in decided:
            conn.execute(sa.insert(GRANTS).values(group_id=group_id, **DELETE_USERS))

    users = sa.select(OVERRIDES.c.user_id).where(OVERRIDES.c.entity == "users")
    decided = set(conn.scalars(users.where(OVERRIDES.c.action == "delete")))
    writers = users.where(
        OVERRIDES.c.action == "write", OVERRIDES.c.granted == sa.true()
    )
    for user_id in conn.scalars(writers).all():
        if user_id not in decided:
            conn.execute(
                sa.insert(OVERRIDES).values(
                    user_id=user_id, granted=True, **DELETE_USERS
                )
            )


def downgrade() -> None:
    # Grants added here can't be told from ones an admin gave, and the code before
    # this revision doesn't read them.
    pass
