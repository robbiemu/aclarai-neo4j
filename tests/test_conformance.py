"""Tests run only against an explicit disposable loopback database."""

import os
from dataclasses import replace
from urllib.parse import urlparse
from uuid import uuid4

import pytest
from aclarai_contracts import Assertion, Evidence, Ref, Scope, Status

from aclarai_neo4j import Provider, Writer


@pytest.fixture
def stores():
    uri = os.getenv("ACLARAI_TEST_BOLT")
    if not uri:
        pytest.skip("requires a disposable test database")
    assert urlparse(uri).hostname == "127.0.0.1" and urlparse(uri).scheme == "bolt"
    args = (
        Scope("neo4j", str(uuid4()), ("allowed",)),
        uri,
        ("neo4j", os.environ["ACLARAI_TEST_PASSWORD"]),
    )
    with Provider(*args) as reader, Writer(*args) as writer:
        assert not reader.inventory().complete
        writer.initialize()
        yield reader, writer


def test_shared(stores):
    scenarios = pytest.importorskip("scenarios")
    reader, writer = stores
    data, assertions = scenarios.approved(reader.scope)
    for item in data:
        writer.put(item)
    for assertion in assertions:
        writer.approve(assertion)
    scenarios.verify(reader, assertions)
    assert reader.find_candidates("continuity", 1).items == data[:1]
    assert reader.evidence_for("H2' RETURN 1 //", "G").items == ()
    writer.invalidate(data[0].ref)
    assert reader.related_to("G").status == Status.STALE
    assert reader.evidence_for("H1", "G").status == Status.STALE
    assert reader.proposed_tests("G").items == assertions[-1:]
    assert not hasattr(reader, "approve")


def sample(scope, unit):
    return Evidence(
        Ref(scope, "experiment", unit, "r1"), "observed " + unit, tags=scope.tags
    )


def test_visibility_revisions_and_recovery(stores):
    reader, writer = stores
    e = sample(reader.scope, "source")
    for unauthorized in (
        replace(reader.scope, workspace="foreign"),
        replace(reader.scope, tags=("other",)),
    ):
        item = sample(unauthorized, "source")
        with pytest.raises(ValueError):
            writer.put(item)
        assert reader.resolve_evidence((item.ref,)).status == Status.DENIED
    with pytest.raises(ValueError):
        writer.put(replace(e, tags=()))
    writer.put(e)
    writer.put(e)
    with pytest.raises(ValueError):
        writer.put(replace(e, text="replacement"), "r1")
    a = Assertion(
        "first", "trial", "favors", "target", "goal", (e.ref,), "measured under load"
    )
    writer.approve(a)
    writer.approve(a)
    corrected = replace(e, ref=replace(e.ref, revision="r2"), text="correction")
    writer.put(corrected, "r1")
    with pytest.raises(ValueError):
        writer.put(e, "r2")
    assert reader.evidence_for("target", "goal").status == Status.STALE
    writer.retract(a.id)
    writer.retract(a.id)
    with pytest.raises(ValueError):
        writer.approve(a)
    second = replace(a, id="second", citations=(corrected.ref,))
    writer.approve(second)
    assert reader.evidence_for("target", "goal").items == (second,)
    assert reader.inventory().evidence == (corrected,)


def test_missing_citation_hidden_by_join(stores):
    reader, writer = stores
    units = tuple(sample(reader.scope, unit) for unit in ["a", "b"])
    for item in units:
        writer.put(item)
    assertion = Assertion(
        "x",
        "trial",
        "related_to",
        "goal",
        "goal",
        tuple(x.ref for x in units),
        "two trials",
    )
    writer.approve(assertion)
    assert reader.related_to("goal").items == (assertion,)
    with writer._driver.session(database="neo4j") as session:
        session.run(
            """MATCH (a:AclaraiAssertion {partition:$key,id:'x'})-[r:CITES]->(:AclaraiEvidence)
                         WITH r LIMIT 1 DELETE r""",
            key=writer._key,
        ).consume()
    result = reader.related_to("goal")
    assert result.status == Status.INCOMPLETE and not result.items


def test_underlying_source_invalidation(stores):
    reader, writer = stores
    source = sample(reader.scope, "source")
    observation = replace(
        sample(reader.scope, "observation"), kind="observation", sources=(source.ref,)
    )
    with pytest.raises(ValueError):
        writer.put(observation)
    writer.put(source)
    writer.put(observation)
    writer.invalidate(source.ref)
    assert reader.resolve_evidence((observation.ref,)).status == Status.STALE
    assert not reader.inventory().complete


def test_separate_completed_rerun(stores):
    reader, writer = stores
    source = sample(reader.scope, "original")
    measured = sample(reader.scope, "replication")
    for record in (source, measured):
        writer.put(record)
    lineage = Assertion(
        "follow-up",
        "replication",
        "derived_from",
        "original",
        "study",
        (source.ref, measured.ref),
        "A separately recorded run repeated the protocol.",
    )
    writer.approve(lineage)
    assert reader.derived_from("original", "study").items == (lineage,)
    assert reader.inventory().evidence == (source, measured)
