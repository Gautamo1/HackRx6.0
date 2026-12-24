"""Tests for the disposable test-database guard."""
import pytest

from _db_guard import assert_disposable_test_database


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://postgres@127.0.0.1:5432/hackrx_test",
        "postgres://u:p@localhost:5432/test",
        "postgresql://u:p@db.example.com:5432/hackrx_ci_test?sslmode=require",
    ],
)
def test_guard_accepts_test_marked_database_names(url):
    assert_disposable_test_database(url)


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://postgres@127.0.0.1:5432/hackrx",
        "postgresql://postgres@127.0.0.1:5432/prod",
        "postgresql://postgres@127.0.0.1:5432/contest",
        "postgresql://postgres@127.0.0.1:5432/",
    ],
)
def test_guard_rejects_production_looking_or_unmarked_database_names(url):
    with pytest.raises(ValueError, match="Refusing to run integration tests"):
        assert_disposable_test_database(url)


@pytest.mark.parametrize("url", ["sqlite:///tmp/test.db", "mysql://u:p@localhost/test", "not a url"])
def test_guard_rejects_non_postgres_urls(url):
    with pytest.raises(ValueError):
        assert_disposable_test_database(url)
