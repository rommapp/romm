from typing import Any

from sqlalchemy import Connection, insert, select, update
from tools.seeding.database import table

from models.audit_event import AuditAction, AuditActorKind

ACTOR = "seed run"


def start(conn: Connection, facts: dict[str, Any]) -> int:
    result = conn.execute(
        insert(table("audit_events")).values(
            actor_kind=AuditActorKind.SYSTEM,
            actor_name=ACTOR,
            action=AuditAction.CONFIG_UPDATE,
            data={**facts, "finished": False},
        )
    )
    key = result.inserted_primary_key
    assert key
    return int(key[0])


def finish(conn: Connection, marker_id: int, facts: dict[str, Any]) -> None:
    events = table("audit_events")
    conn.execute(
        update(events)
        .where(events.c.id == marker_id)
        .values(data={**facts, "finished": True})
    )


def latest(conn: Connection) -> dict[str, Any] | None:
    events = table("audit_events")
    facts: dict[str, Any] | None = conn.scalar(
        select(events.c.data)
        .where(events.c.actor_name == ACTOR)
        .order_by(events.c.id.desc())
        .limit(1)
    )
    return facts
