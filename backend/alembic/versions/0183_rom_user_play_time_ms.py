"""Store each user's playtime per ROM on `rom_user`

Revision ID: 0183_rom_user_play_time_ms
Revises: 0182_play_session_duration_idx
Create Date: 2026-12-30 00:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

from utils.database import is_postgresql

revision = "0183_rom_user_play_time_ms"
down_revision = "0182_play_session_duration_idx"
branch_labels = None
depends_on = None

SESSION_TOTAL = (
    "COALESCE((SELECT SUM(p.duration_ms) FROM play_sessions p "
    "WHERE p.user_id = {row}.user_id AND p.rom_id = {row}.rom_id), 0)"
)


def _add(sign: str, row: str) -> str:
    return (
        f"UPDATE rom_user SET play_time_ms = play_time_ms {sign} {row}.duration_ms "  # nosec B608
        f"WHERE user_id = {row}.user_id AND rom_id = {row}.rom_id"
    )


MYSQL_TRIGGERS = {
    "trg_play_time_session_insert": (
        f"AFTER INSERT ON play_sessions FOR EACH ROW {_add('+', 'NEW')}"
    ),
    "trg_play_time_session_delete": (
        f"AFTER DELETE ON play_sessions FOR EACH ROW {_add('-', 'OLD')}"
    ),
    "trg_play_time_session_update": (
        "AFTER UPDATE ON play_sessions FOR EACH ROW\n"
        f"BEGIN\n  {_add('-', 'OLD')};\n  {_add('+', 'NEW')};\nEND"
    ),
    "trg_play_time_rom_user_insert": (
        "BEFORE INSERT ON rom_user FOR EACH ROW "
        f"SET NEW.play_time_ms = {SESSION_TOTAL.format(row='NEW')}"
    ),
}

POSTGRES_FUNCTIONS = {
    "play_time_from_session": f"""
        BEGIN
            IF TG_OP <> 'INSERT' THEN
                {_add('-', 'OLD')};
            END IF;
            IF TG_OP <> 'DELETE' THEN
                {_add('+', 'NEW')};
            END IF;
            RETURN NULL;
        END
    """,
    "play_time_for_rom_user": f"""
        BEGIN
            NEW.play_time_ms := {SESSION_TOTAL.format(row='NEW')};
            RETURN NEW;
        END
    """,
}

POSTGRES_TRIGGERS = {
    "trg_play_time_session": (
        "play_sessions",
        "AFTER INSERT OR UPDATE OR DELETE",
        "play_time_from_session",
    ),
    "trg_play_time_rom_user_insert": (
        "rom_user",
        "BEFORE INSERT",
        "play_time_for_rom_user",
    ),
}


def upgrade() -> None:
    conn = op.get_bind()
    columns = {column["name"] for column in sa.inspect(conn).get_columns("rom_user")}
    if "play_time_ms" not in columns:
        op.add_column(
            "rom_user",
            sa.Column(
                "play_time_ms", sa.BigInteger(), nullable=False, server_default="0"
            ),
        )

    if is_postgresql(conn):
        for name, body in POSTGRES_FUNCTIONS.items():
            op.execute(
                f"CREATE OR REPLACE FUNCTION {name}() RETURNS trigger AS $$ {body} $$ "
                "LANGUAGE plpgsql"
            )
        for name, (table, timing, function) in POSTGRES_TRIGGERS.items():
            op.execute(f"DROP TRIGGER IF EXISTS {name} ON {table}")
            op.execute(
                f"CREATE TRIGGER {name} {timing} ON {table} "
                f"FOR EACH ROW EXECUTE FUNCTION {function}()"
            )
    else:
        for name, body in MYSQL_TRIGGERS.items():
            op.execute(f"DROP TRIGGER IF EXISTS {name}")
            op.execute(f"CREATE TRIGGER {name} {body}")

    op.execute(
        "UPDATE rom_user SET updated_at = updated_at, "  # nosec B608
        f"play_time_ms = {SESSION_TOTAL.format(row='rom_user')} "
        "WHERE EXISTS (SELECT 1 FROM play_sessions p "
        "WHERE p.user_id = rom_user.user_id AND p.rom_id = rom_user.rom_id)"
    )


def downgrade() -> None:
    if is_postgresql(op.get_bind()):
        for name, (table, _, _) in POSTGRES_TRIGGERS.items():
            op.execute(f"DROP TRIGGER IF EXISTS {name} ON {table}")
        for name in POSTGRES_FUNCTIONS:
            op.execute(f"DROP FUNCTION IF EXISTS {name}()")
    else:
        for name in MYSQL_TRIGGERS:
            op.execute(f"DROP TRIGGER IF EXISTS {name}")
    op.drop_column("rom_user", "play_time_ms", if_exists=True)
