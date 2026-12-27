"""Time and fingerprint every gallery view, one request at a time.

`gallery run ENGINE LABEL` measures one engine, and `gallery compare ROUNDS`
alternates every engine and compares their answers with SQLite's.
"""

import hashlib
import json
import os
import subprocess  # nosec B404 - fixed commands, no shell
import sys
import time
from collections.abc import Sequence
from datetime import timedelta
from typing import Any

from tools.sqlite_poc import common


def _shapes(
    values: dict[str, Any], platforms: Sequence[int], collection_id: int | None
) -> dict[str, Any]:
    lists = [
        "genres",
        "franchises",
        "collections",
        "companies",
        "publishers",
        "developers",
        "age_ratings",
        "regions",
        "languages",
        "player_counts",
        "metadata_providers",
        "tags",
        "game_modes",
    ]
    shapes: dict[str, dict[str, Any]] = {"none": {}}
    for sort in [
        "name",
        "created_at",
        "updated_at",
        "fs_size_bytes",
        "first_release_date",
        "average_rating",
        "hltb_main_story",
        "player_count",
        "last_played",
        "rating",
    ]:
        shapes[f"sort-{sort}-asc"] = {"order_by": sort}
    for sort in ["name", "created_at", "average_rating"]:
        shapes[f"sort-{sort}-desc"] = {"order_by": sort, "order_dir": "desc"}
    shapes["ungrouped"] = {"group_by_meta_id": False}
    for flag in [
        "matched",
        "favorite",
        "duplicate",
        "last_played",
        "playable",
        "missing",
        "physical",
        "has_ra",
        "has_saves",
        "has_states",
        "verified",
        "has_soundtrack",
    ]:
        shapes[f"bool-{flag}-true"] = {flag: True}
    shapes["bool-matched-false"] = {"matched": False}
    for term in [
        "a",
        "as",
        "ast",
        "astr",
        "astra",
        "astral",
        "zz",
        "ph",
        "mario",
        "a b",
        "a|zz",
    ]:
        shapes[f"search-{term}"] = {"search_term": term}
    shapes["search-as-page2"] = {"search_term": "as", "offset": 72}
    shapes["search-as-name-desc"] = {
        "search_term": "as",
        "order_by": "name",
        "order_dir": "desc",
    }
    shapes["search-as-ungrouped"] = {"search_term": "as", "group_by_meta_id": False}
    shapes["platform-top"] = {"platform_ids": [platforms[0]]}
    shapes["platforms-5"] = {"platform_ids": platforms}
    if collection_id:
        shapes["collection-id"] = {"collection_id": collection_id}
    for name in lists:
        if values.get(name):
            shapes[f"list-{name}-1"] = {name: [values[name][0]], f"{name}_logic": "any"}
    shapes["range-release-year"] = {"release_year_min": 1990, "release_year_max": 2000}
    shapes["range-average-rating"] = {"average_rating_min": 70}
    if values.get("genres"):
        genre = {"genres": [values["genres"][0]], "genres_logic": "any"}
        shapes["combo-5platforms-genre"] = {"platform_ids": platforms, **genre}
        shapes["combo-search-a-genre"] = {"search_term": "a", **genre}
    shapes["combo-5platforms-matched"] = {"platform_ids": platforms, "matched": True}
    shapes["combo-search-as-matched"] = {"search_term": "as", "matched": True}
    shapes["combo-search-a-5platforms"] = {
        "search_term": "a",
        "platform_ids": platforms,
    }
    shapes["combo-5platforms-saves-states"] = {
        "platform_ids": platforms,
        "has_saves": True,
        "has_states": True,
    }
    return shapes


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value).encode()).hexdigest()[:12]


def run(engine: str, label: str) -> None:
    os.environ.update(common.environment(engine) | {"PYTEST_VERSION": "bench"})
    os.chdir(common.BACKEND)
    sys.path.insert(0, str(common.BACKEND))

    from fastapi.testclient import TestClient
    from main import app
    from sqlalchemy import func, select

    from handler.auth.base_handler import oauth_handler
    from handler.database.base_handler import sync_session
    from handler.redis_handler import sync_cache
    from models.collection import Collection
    from models.rom import Rom, RomUser
    from models.user import User

    with sync_session.begin() as session:
        user = session.scalars(
            select(User)
            .join(RomUser, RomUser.user_id == User.id)
            .group_by(User.id)
            .order_by(func.count().desc(), User.id)
            .limit(1)
        ).one()
        platforms = session.scalars(
            select(Rom.platform_id)
            .group_by(Rom.platform_id)
            .order_by(func.count().desc(), Rom.platform_id)
            .limit(5)
        ).all()
        collection_id = session.scalar(select(func.min(Collection.id)))
        claims = {
            "sub": user.username,
            "iss": "romm:oauth",
            "scopes": " ".join(user.oauth_scopes),
        }
    token = oauth_handler.create_access_token(
        data=claims, expires_delta=timedelta(hours=1)
    )
    headers = {"Authorization": f"Bearer {token}"}
    with TestClient(app) as client:
        filters = client.get("/api/roms/filters", headers=headers).json()
        values = {
            name: sorted(found, key=str) if isinstance(found, list) else found
            for name, found in filters.items()
        }
        view = {"limit": 72, "offset": 0, "order_by": "", "order_dir": "asc"}
        view["group_by_meta_id"] = True
        results = {}
        for name, extra in _shapes(values, platforms, collection_id).items():
            sync_cache.flushdb()
            started = time.perf_counter()
            response = client.get("/api/roms", params=view | extra, headers=headers)
            elapsed = (time.perf_counter() - started) * 1000
            body = response.json() if response.status_code == 200 else {}
            ids = body.get("rom_id_index") or []
            results[name] = {
                "ms": round(elapsed),
                "http": response.status_code,
                "total": body.get("total"),
                "ordered": _digest(ids),
                "members": _digest(sorted(ids)),
                "letters": _digest(sorted((body.get("char_index") or {}).items())),
            }
    common.save(f"gallery-{label}", results)


def compare(rounds: int) -> None:
    runs: dict[str, list[dict[str, Any]]] = {engine: [] for engine in common.ENGINES}
    for number in range(rounds):
        order = common.ENGINES if number % 2 else common.ENGINES[::-1]
        for engine in order:
            label = f"{engine}-{number}"
            module = [sys.executable, "-m", "tools.sqlite_poc.gallery"]
            subprocess.run(  # nosec B603
                [*module, "run", engine, label], cwd=common.BACKEND, check=True
            )
            path = common.RESULTS / f"gallery-{label}.json"
            runs[engine].append(json.loads(path.read_text()))
            path.unlink()

    summary: dict[str, dict[str, Any]] = {}
    for name in runs["sqlite"][0]:
        rows = {engine: [run[name] for run in runs[engine]] for engine in runs}
        first = {engine: rows[engine][0] for engine in rows}
        summary[name] = {
            **{
                f"{engine}_ms": common.middle(row["ms"] for row in rows[engine])
                for engine in rows
            },
            "failed": sum(
                row["http"] != 200 for found in rows.values() for row in found
            ),
            "differs": {
                part: [
                    engine
                    for engine in rows
                    if first[engine][part] != first["sqlite"][part]
                ]
                for part in ("total", "members", "ordered", "letters")
            },
        }
    common.save("gallery", summary)
    for engine in common.ENGINES:
        times = [row[f"{engine}_ms"] for row in summary.values()]
        slow = {
            n: r[f"{engine}_ms"] for n, r in summary.items() if r[f"{engine}_ms"] > 1000
        }
        print(f"{engine}: median {common.middle(times)} ms, over 1,000 ms: {slow}")
    print("failed:", sum(row["failed"] for row in summary.values()))
    for part in ("total", "members", "ordered", "letters"):
        differ = {
            n: r["differs"][part] for n, r in summary.items() if r["differs"][part]
        }
        print(f"different {part}: {differ}")


if __name__ == "__main__":
    if sys.argv[1] == "run":
        run(sys.argv[2], sys.argv[3])
    else:
        compare(int(sys.argv[2]))
