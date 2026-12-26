"""Runs under the upgraded checkout: loads every mapped table and prints what fails."""

import json
import sys


def main() -> int:
    sys.path.insert(0, ".")
    import sqlalchemy as sa
    from sqlalchemy.orm import Session

    from models import load_all_models
    from models.base import BaseModel
    from utils.database import get_db_url

    load_all_models()
    failures = {}
    with Session(sa.create_engine(get_db_url())) as session:
        for mapper in sorted(
            BaseModel.registry.mappers, key=lambda m: m.class_.__name__
        ):
            try:
                session.execute(sa.select(mapper.class_)).unique().all()
            except Exception as exc:
                session.rollback()
                failures[mapper.class_.__name__] = (
                    f"{type(exc).__name__}: {str(exc)[:600]}"
                )
            session.expunge_all()
    print("ORM_PROBE" + json.dumps(failures))
    return bool(failures)


if __name__ == "__main__":
    sys.exit(main())
