"""Exact-scope graph partitions, current evidence and reviewed assertions.

A partition revision brackets each read. All v1 mutations lock that partition
first. An interrupted or concurrent change can thus never verify an empty set.
"""

import json
from collections.abc import Callable
from typing import TypeVar

from aclarai_contracts import (
    Answer,
    Assertion,
    Evidence,
    Inventory,
    Ref,
    Scope,
    Status,
    from_dict,
    to_dict,
)
from neo4j import GraphDatabase, ManagedTransaction
from neo4j.exceptions import AuthError, DriverError, Neo4jError

T = TypeVar("T")
_ERRORS = (Neo4jError, DriverError, OSError)
_STATE = "MATCH (p:AclaraiPartition {key:$key, version:1}) "
_EVIDENCE = "MATCH (e:AclaraiEvidence {partition:$key}) "


def _encode(value) -> str:
    return json.dumps(
        to_dict(value), sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def _id(ref: Ref) -> str:
    return _encode([ref.source_id, ref.unit_id])


class _Held(ValueError):
    def __init__(self, status: Status = Status.INCOMPLETE):
        super().__init__("evidence verification " + status.value)
        self.status = status


class _Store:
    def __init__(
        self,
        scope: Scope,
        uri: str,
        auth: tuple[str, str],
        database: str = "neo4j",
        *,
        diagnostic: bool = False,
    ):
        if scope.provider != "neo4j":
            raise ValueError("expected neo4j scope")
        self.scope = scope
        self._key = _encode(scope)
        self._database = database
        options = (
            {
                "max_transaction_retry_time": 0,
                "connection_timeout": 5,
                "connection_acquisition_timeout": 5,
            }
            if diagnostic
            else {}
        )
        self._driver = GraphDatabase.driver(uri, auth=auth, **options)

    def close(self):
        self._driver.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _state(self, tx: ManagedTransaction, *, lock: bool = False) -> int:
        change = "SET p.generation = p.generation + 1 " if lock else ""
        rows = list(tx.run(_STATE + change + "RETURN p.generation", key=self._key))
        if len(rows) != 1 or not isinstance(rows[0][0], int):
            raise _Held()
        return rows[0][0]

    def _validate(self, evidence: Evidence):
        if evidence.ref.scope != self.scope or not set(self.scope.tags).issubset(
            evidence.tags
        ):
            raise _Held(Status.DENIED)
        if not evidence.valid:
            raise _Held(Status.STALE)
        if not evidence.text.strip() or (
            evidence.kind == "observation" and not evidence.sources
        ):
            raise _Held()

    def _resolve(
        self, tx: ManagedTransaction, refs: tuple[Ref, ...]
    ) -> tuple[Evidence, ...]:
        # Breadth-first, with a separate cycle check. Source revisions are exact,
        # even for intermediate observations that cite other observations.
        pending = set(refs)
        found: dict[Ref, Evidence] = {}
        while pending:
            if any(ref.scope != self.scope for ref in pending):
                raise _Held(Status.DENIED)
            ids = {_id(ref) for ref in pending}
            nodes = list(
                tx.run(
                    _EVIDENCE + "WHERE e.id IN $ids RETURN e",
                    key=self._key,
                    ids=list(ids),
                )
            )
            by_id = {row["e"]["id"]: row["e"] for row in nodes}
            if len(nodes) != len(ids) or by_id.keys() != ids:
                raise _Held()
            following = set()
            for ref in pending:
                node = by_id[_id(ref)]
                if node["active"] is not True:
                    raise _Held(Status.STALE)
                value = from_dict(Evidence, json.loads(node["payload"]))
                self._validate(value)
                if value.ref != ref or value.ref.revision != node["revision"]:
                    raise _Held(Status.STALE)
                if value.text != node["text"] or list(value.tags) != node["tags"]:
                    raise _Held()
                found[ref] = value
                following.update(value.sources)
            pending = following - found.keys()

        checked = set()

        def visit(ref, path):
            if ref in path:
                raise _Held()
            if ref not in checked:
                for source in found[ref].sources:
                    visit(source, path | {ref})
                checked.add(ref)

        for ref in refs:
            visit(ref, set())
        return tuple(found[ref] for ref in refs)


class Provider(_Store):
    """Read operations only. Supply a reader principal for the selected database."""

    def check_connection(self) -> dict[str, Status]:
        """Verify read access to the configured partition without initializing it."""
        return {"partition": self._read(lambda _tx: ()).status}

    def _read(
        self, operation: Callable[[ManagedTransaction], tuple[T, ...]]
    ) -> Answer[T]:
        def run(tx):
            before = self._state(tx)
            items = operation(tx)
            if self._state(tx) != before:
                raise _Held(Status.STALE)
            return Answer(Status.COMPLETE, items)

        try:
            with self._driver.session(database=self._database) as session:
                return session.execute_read(run)
        except _Held as exc:
            return Answer(exc.status, reason=str(exc))
        except (TypeError, ValueError, KeyError, RecursionError):
            return Answer(Status.INCOMPLETE, reason="invalid stored record")
        except AuthError:
            return Answer(Status.DENIED, reason="graph authentication failed")
        except _ERRORS:
            return Answer(Status.FAILED, reason="graph unavailable")

    def resolve_evidence(self, refs: tuple[Ref, ...]) -> Answer[Evidence]:
        return self._read(lambda tx: self._resolve(tx, refs))

    def _select(self, tx, terms=None, limit=None):
        query = _EVIDENCE + "WHERE e.active IS NULL OR e.active <> false "
        if terms is not None:
            query += """
            WITH e, size([term IN $terms WHERE toLower(e.text) CONTAINS term]) AS hits
            WHERE hits > 0 RETURN e.payload ORDER BY hits DESC, e.id LIMIT $limit"""
        else:
            query += "RETURN e.payload ORDER BY e.id"
        refs = tuple(
            from_dict(Evidence, json.loads(r[0])).ref
            for r in tx.run(query, key=self._key, terms=terms, limit=limit)
        )
        return self._resolve(tx, refs)

    def inventory(self) -> Inventory:
        answer = self._read(self._select)
        return Inventory(
            self.scope, answer.items, complete=answer.status == Status.COMPLETE
        )

    def find_candidates(self, query: str, limit: int) -> Answer[Evidence]:
        if not 0 < limit <= 1000:
            raise ValueError("limit must be between 1 and 1000")
        terms = sorted(set(query.lower().split()))
        return self._read(lambda tx: self._select(tx, terms, limit))

    def _lookup(self, predicate: str, target: str, scope: str) -> Answer[Assertion]:
        def lookup(tx):
            # Match assertion nodes first. Keep nodes with zero surviving links.
            rows = tx.run(
                """
            MATCH (a:AclaraiAssertion {partition:$key, predicate:$predicate, object:$target, scope:$scope})
            WHERE a.retracted IS NULL OR a.retracted <> true
            OPTIONAL MATCH (a)-[r:CITES]->(e)
            RETURN a,collect(CASE WHEN r IS NOT NULL THEN
                [e:AclaraiEvidence AND e.partition=$key, e.id, r.revision] END) AS links
            ORDER BY a.id
            """,
                key=self._key,
                predicate=predicate,
                target=target,
                scope=scope,
            )
            items = []
            for row in rows:
                node = row["a"]
                item = from_dict(Assertion, json.loads(node["payload"]))
                expected = {(True, _id(ref), ref.revision) for ref in item.citations}
                links = row["links"]
                required = "pending" if predicate == "proposed_test" else "reviewed"
                if (
                    item.id != node["id"]
                    or item.object != target
                    or item.predicate != predicate
                    or item.scope != scope
                    or item.status != required
                    or node["status"] != required
                    or node["retracted"] is not False
                    or len(links) != len(expected)
                    or set(map(tuple, links)) != expected
                ):
                    raise _Held()
                items.append(item)
            self._resolve(tx, tuple(ref for item in items for ref in item.citations))
            return tuple(items)

        return self._read(lookup)

    def evidence_for(self, target: str, scope: str) -> Answer[Assertion]:
        return self._lookup("favors", target, scope)

    def related_to(self, goal: str) -> Answer[Assertion]:
        return self._lookup("related_to", goal, goal)

    def derived_from(self, original: str, scope: str) -> Answer[Assertion]:
        return self._lookup("derived_from", original, scope)

    def proposed_tests(self, goal: str) -> Answer[Assertion]:
        return self._lookup("proposed_test", goal, goal)


class Writer(_Store):
    """Explicit graph authority. Never expose this object to a publication plugin."""

    def initialize(self):
        with self._driver.session(database=self._database) as session:
            for statement in (
                "CREATE CONSTRAINT aclarai_partition IF NOT EXISTS FOR (p:AclaraiPartition) REQUIRE p.key IS UNIQUE",
                "CREATE CONSTRAINT aclarai_unit IF NOT EXISTS FOR (e:AclaraiEvidence) REQUIRE (e.partition,e.id) IS UNIQUE",
                "CREATE CONSTRAINT aclarai_judgment IF NOT EXISTS FOR (a:AclaraiAssertion) REQUIRE (a.partition,a.id) IS UNIQUE",
            ):
                session.run(statement).consume()
            session.run(
                "MERGE (p:AclaraiPartition {key:$key}) ON CREATE SET p.generation=0, p.version=1",
                key=self._key,
            ).consume()

    def _write(self, operation):
        def run(tx):
            self._state(tx, lock=True)
            operation(tx)

        with self._driver.session(database=self._database) as session:
            session.execute_write(run)

    def put(self, evidence: Evidence, previous_revision: str | None = None):
        self._validate(evidence)
        ref = evidence.ref
        if any(r.identity == ref.identity for r in evidence.sources):
            raise ValueError("cannot derive a unit from itself")

        def put(tx):
            self._resolve(tx, evidence.sources)
            node = tx.run(
                _EVIDENCE + "WHERE e.id=$id RETURN e", key=self._key, id=_id(ref)
            ).single()
            payload = _encode(evidence)
            if node:
                old = node["e"]
                if old["payload"] == payload and old["active"] is True:
                    return
                if previous_revision != old["revision"] or ref.revision in old["seen"]:
                    raise _Held(Status.STALE)
            elif previous_revision is not None:
                raise _Held(Status.STALE)
            tx.run(
                """
            MERGE (e:AclaraiEvidence {partition:$key,id:$id})
            ON CREATE SET e.seen=[]
            SET e.payload=$payload,e.active=true,e.text=$text,e.tags=$tags,
                e.seen=e.seen+[$revision],e.revision=$revision
            """,
                key=self._key,
                id=_id(ref),
                payload=payload,
                text=evidence.text,
                tags=list(evidence.tags),
                revision=ref.revision,
            ).consume()

        self._write(put)

    def invalidate(self, ref: Ref):
        if ref.scope != self.scope:
            raise _Held(Status.DENIED)

        def invalidate(tx):
            if not tx.run(
                _EVIDENCE
                + "WHERE e.id=$id AND e.revision=$revision SET e.active=false RETURN true",
                key=self._key,
                id=_id(ref),
                revision=ref.revision,
            ).single():
                raise _Held(Status.STALE)

        self._write(invalidate)

    def approve(self, assertion: Assertion):
        if assertion.status != (
            "pending" if assertion.predicate == "proposed_test" else "reviewed"
        ):
            raise ValueError("invalid review state")

        def approve(tx):
            self._resolve(tx, assertion.citations)
            node = tx.run(
                "MATCH (a:AclaraiAssertion {partition:$key,id:$id}) RETURN a",
                key=self._key,
                id=assertion.id,
            ).single()
            payload = _encode(assertion)
            if node:
                if (
                    node["a"]["payload"] != payload
                    or node["a"]["retracted"] is not False
                ):
                    raise ValueError("assertion identity already used")
                return
            links = [
                {"id": _id(r), "revision": r.revision} for r in assertion.citations
            ]
            created = tx.run(
                """
            CREATE (a:AclaraiAssertion {partition:$key,id:$id,payload:$payload,
                predicate:$predicate,object:$target,scope:$scope,status:$status,retracted:false})
            WITH a UNWIND $links AS link
            MATCH (e:AclaraiEvidence {partition:$key,id:link.id,revision:link.revision,active:true})
            CREATE (a)-[:CITES {revision:link.revision}]->(e)
            RETURN count(e)
            """,
                key=self._key,
                id=assertion.id,
                payload=payload,
                predicate=assertion.predicate,
                target=assertion.object,
                scope=assertion.scope,
                status=assertion.status,
                links=links,
            ).single()
            if not created or created[0] != len(links):
                raise _Held()

        self._write(approve)

    def retract(self, assertion_id: str):
        def retract(tx):
            if not tx.run(
                "MATCH (a:AclaraiAssertion {partition:$key,id:$id}) SET a.retracted=true RETURN true",
                key=self._key,
                id=assertion_id,
            ).single():
                raise _Held()

        self._write(retract)
