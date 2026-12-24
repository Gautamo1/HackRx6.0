"""Safety guard for destructive/disposable PostgreSQL test databases."""
from __future__ import annotations

import re
from urllib.parse import unquote, urlsplit

_TEST_DB_NAME = re.compile(r"(^|[-_])(test|tests|testing)([-_]|$)")


def assert_disposable_test_database(url: str) -> None:
    """Refuse a TEST_DATABASE_URL that does not look like a disposable DB.

    The DB integration tests run ``init_db`` and write rows. Requiring a test
    marker in the database name prevents an accidentally exported production
    URL from touching real data.
    """
    try:
        parsed = urlsplit(url)
    except ValueError as exc:
        raise ValueError("TEST_DATABASE_URL is not a valid URL.") from exc

    if parsed.scheme not in {"postgres", "postgresql"}:
        raise ValueError("TEST_DATABASE_URL must be a postgres:// or postgresql:// URL.")

    db_name = unquote((parsed.path or "").lstrip("/"))
    if not _TEST_DB_NAME.search(db_name.lower()):
        raise ValueError(
            f'Refusing to run integration tests against database "{db_name or "(none)"}". '
            "TEST_DATABASE_URL must point to a disposable database whose name includes a "
            "test marker (for example hackrx_test)."
        )
