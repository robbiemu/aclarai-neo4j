from types import SimpleNamespace

import pytest
from aclarai_contracts import Scope, Status
from neo4j.exceptions import AuthError

from aclarai_neo4j import Provider


@pytest.mark.parametrize(
    ("rows", "expected"),
    [([], Status.INCOMPLETE), ([[2]], Status.COMPLETE), (None, Status.DENIED)],
)
def test_read_only_probe(monkeypatch, rows, expected):
    calls = []

    class Session:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def execute_read(self, action):
            if rows is None:
                raise AuthError("redacted")
            return action(self)

        def run(self, statement, **_params):
            calls.append(statement)
            assert statement.startswith("MATCH") and "SET" not in statement
            return rows

    def driver(_uri, **options):
        assert options["max_transaction_retry_time"] == 0
        return SimpleNamespace(session=lambda **_kwargs: Session(), close=lambda: None)

    monkeypatch.setattr("aclarai_neo4j.provider.GraphDatabase.driver", driver)
    with Provider(
        Scope("neo4j", "test"), "bolt://127.0.0.1:1", ("a", "b"), diagnostic=True
    ) as reader:
        assert reader.check_connection() == {"partition": expected}
    assert len(calls) == (0 if rows is None else 2 if rows else 1)
