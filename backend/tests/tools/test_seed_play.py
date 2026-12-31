import random
from collections import Counter
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, cast

from tools.seeding.chance import Ids
from tools.seeding.library.roms import Game
from tools.seeding.users.accounts import PERSONAS, persona_rows
from tools.seeding.users.play import (
    play_session_rows,
    record_plays,
    regular_session_rows,
    rom_user_row,
)

NOW = datetime(2026, 12, 30, tzinfo=timezone.utc)
USERS = [1, 2, 3]


REGULAR = 4


def sessions(count: int = 300) -> list[dict[str, Any]]:
    return play_session_rows(
        random.Random(7),
        Ids({"play_sessions": 1}),
        count,
        USERS,
        {user: [] for user in USERS},
        range(1, 501),
        NOW,
    )


def regular(count: int = 20_000) -> list[dict[str, Any]]:
    return regular_session_rows(
        random.Random(7),
        Ids({"play_sessions": 1}),
        REGULAR,
        count,
        range(1, 501),
        NOW,
    )


def test_one_person_never_plays_two_games_at_once():
    rows = sessions() + regular()

    for user in [*USERS, REGULAR]:
        timeline = sorted(
            (row["start_time"], row["end_time"])
            for row in rows
            if row["user_id"] == user
        )
        for (_, ended), (started, _) in zip(timeline, timeline[1:], strict=False):
            assert ended <= started
    assert max(row["end_time"] for row in rows) <= NOW
    assert all(
        row["end_time"] - row["start_time"]
        == timedelta(milliseconds=row["duration_ms"])
        for row in rows
    )


def test_the_regular_has_favourites():
    rows = regular()
    hours: Counter[int] = Counter()
    for row in rows:
        hours[row["rom_id"]] += row["duration_ms"]

    assert len(rows) == 20_000
    assert {row["user_id"] for row in rows} == {REGULAR}
    assert sum(ms for _, ms in hours.most_common(5)) > sum(hours.values()) / 2


def test_each_persona_gets_one_account_built_from_its_entry():
    rows = persona_rows(Ids({"users": 10}), "hash", NOW)

    assert [row["username"] for row in rows] == [
        f"{name}_{10 + index}" for index, name in enumerate(PERSONAS)
    ]
    assert list(PERSONAS) == ["parent", "child", "regular"]
    for row, persona in zip(rows, PERSONAS.values(), strict=True):
        assert (row["role"], row["age_limit"]) == (persona.role, persona.age_limit)


def test_an_added_row_has_the_same_columns_as_a_random_one():
    rom_users: list[dict[str, Any]] = []
    record_plays(Ids({"rom_user": 1}), rom_users, sessions(count=1))
    game = cast(Game, SimpleNamespace(id=1, created=NOW))

    random_row = rom_user_row(
        random.Random(7), Ids({"rom_user": 1}), game, 1, True, NOW
    )

    assert set(rom_users[0]) == set(random_row)


def test_every_played_game_has_a_row_saying_when():
    plays = sessions()
    older = NOW - timedelta(days=900)
    kept = plays[0]
    rom_users = [
        {
            "id": 1,
            "rom_id": kept["rom_id"],
            "user_id": kept["user_id"],
            "last_played": older,
            "updated_at": older,
        }
    ]

    record_plays(Ids({"rom_user": 2}), rom_users, plays)

    latest: dict[tuple[int, int], datetime] = {}
    for play in plays:
        pair = (play["user_id"], play["rom_id"])
        latest[pair] = max(play["end_time"], latest.get(pair, play["end_time"]))
    recorded = {
        (row["user_id"], row["rom_id"]): row["last_played"] for row in rom_users
    }
    assert recorded == latest
    assert len(rom_users) == len(latest)
    assert len({row["id"] for row in rom_users}) == len(rom_users)
    assert {frozenset(row) for row in rom_users[1:]} == {frozenset(rom_users[1])}
