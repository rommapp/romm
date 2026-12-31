from sqlalchemy import create_engine
from tools.seeding import marker
from tools.seeding.database import table


def test_a_seed_counts_as_finished_only_once_it_says_so():
    engine = create_engine("sqlite://")
    table("audit_events").create(engine)

    with engine.begin() as conn:
        assert marker.latest(conn) is None

        first = marker.start(conn, {"seed": 1337})
        assert marker.latest(conn) == {"seed": 1337, "finished": False}

        marker.finish(conn, first, {"seed": 1337})
        assert marker.latest(conn) == {"seed": 1337, "finished": True}

        marker.start(conn, {"seed": 7})
        assert marker.latest(conn) == {"seed": 7, "finished": False}
