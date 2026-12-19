"""Synthetic tests on an explicitly selected, disposable loopback database only.

The optional GDS test needs its own fresh database. Never point these tests at
a user workspace. Discard the database after the run.
"""

import os
from datetime import datetime, timezone
from types import SimpleNamespace
from urllib.parse import urlparse
from uuid import uuid4

import pytest

from aclarai_neo4j.legacy import analytics, queries
from aclarai_neo4j.legacy.evaluation import ClaimEvaluationGraphService
from aclarai_neo4j.legacy.link_models import ClaimConceptLinkResult, RelationshipType
from aclarai_neo4j.legacy.linking import ClaimConceptNeo4jManager
from aclarai_neo4j.legacy.models import ClaimInput, ConceptInput, SentenceInput


@pytest.fixture
def store():
    uri = os.environ.get("ACLARAI_TEST_BOLT")
    if not uri:
        pytest.skip("requires a disposable Neo4j test database")
    address = urlparse(uri)
    if not address.port or uri != f"bolt://127.0.0.1:{address.port}":
        pytest.fail("expected a disposable loopback Bolt address with an explicit port")
    config = SimpleNamespace(
        neo4j=SimpleNamespace(
            user="neo4j",
            password=os.environ["ACLARAI_TEST_PASSWORD"],
            get_neo4j_bolt_url=lambda: uri,
        ),
        processing={"retries": {"max_attempts": 1}},
    )
    store = ClaimConceptNeo4jManager(config)
    with store.neo4j_manager:
        yield store


@pytest.mark.parametrize("path", ["ORIGINATES_FROM", "REFERENCES", "both"])
def test_source_reads_and_score_writes(store, path):
    manager = store.neo4j_manager
    block, claim, sentence = (str(uuid4()) for _ in range(3))
    manager.create_claims([ClaimInput("Observed", block, 0.8, 0.8, 0.8, claim)])
    manager.create_sentences([SentenceInput("Detail", block, sentence_id=sentence)])
    with manager.session() as session:
        if path != "ORIGINATES_FROM":
            session.run(
                """MATCH (unit)-[:ORIGINATES_FROM]->(b:Block {id:$block})
                   MERGE (unit)-[:REFERENCES]->(b)""",
                block=block,
            ).consume()
        if path == "REFERENCES":
            session.run(
                "MATCH ()-[r:ORIGINATES_FROM]->(:Block {id:$block}) DELETE r",
                block=block,
            ).consume()

    source = {"block_ids": [block]}
    pending = {"source_block_id": block}
    assert [r["id"] for r in queries.claims_for_blocks(manager, source)] == [claim]
    assert [r["id"] for r in queries.sentences_for_blocks(manager, source)] == [
        sentence
    ]
    assert [r["id"] for r in queries.claims_for_evaluation(manager, pending)] == [claim]
    assert store.get_claims_source_files([claim]) == {claim: block}

    scores = ClaimEvaluationGraphService(manager.driver, store.config)
    assert scores.update_relationship_score(claim, block, "entailed_score", 0.7)
    assert scores.update_coverage_score(claim, block, 0.6)
    assert scores.batch_update_decontextualization_scores(
        [{"claim_id": claim, "block_id": block, "score": 0.5}]
    )
    assert not queries.claims_for_evaluation(manager, pending)
    rows = manager.execute_query(
        """MATCH (:Claim {id:$claim})-[r]->(:Block {id:$block})
           RETURN type(r) AS edge, r.entailed_score AS entailment,
           r.coverage_score AS coverage, r.decontextualization_score AS context""",
        {"claim": claim, "block": block},
    )
    assert {row["edge"] for row in rows} == (
        {"ORIGINATES_FROM", "REFERENCES"} if path == "both" else {path}
    )
    for row in rows:
        assert (row["entailment"], row["coverage"], row["context"]) == (0.7, 0.6, 0.5)


@pytest.mark.skipif(
    os.environ.get("ACLARAI_TEST_GDS") != "1",
    reason="requires a fresh dedicated GDS database",
)
def test_gds_ranking_and_cleanup(store):
    manager = store.neo4j_manager
    assert not manager.execute_query("MATCH (c:Concept) RETURN c LIMIT 1")
    probe = "CALL gds.graph.exists('concept_graph') YIELD exists RETURN exists"
    assert manager.execute_query(probe) == [{"exists": False}]
    manager.execute_query(
        """CREATE (a:Concept {name:'A'}), (b:Concept {text:'B'}), (c:Concept {name:'C'}),
                  (a)-[:RELATED_TO]->(b), (b)-[:MENTIONS_CONCEPT]->(c),
                  (c)-[:SUPPORTS_CONCEPT]->(a)"""
    )
    try:
        assert analytics.project_concept_graph(manager)
        assert analytics.execute_pagerank(manager)
        all_scores = analytics.ranked_concepts(manager)
        assert {name for name, _ in all_scores} == {"A", "B", "C"}
        assert analytics.ranked_concepts(manager, percent=50) == all_scores[:1]
    finally:
        analytics.cleanup_pagerank(manager)
    assert manager.execute_query(probe) == [{"exists": False}]
    assert queries.count_ranked(manager) == [{"total_count": 0}]


def test_mention_windows_and_subject_links(store):
    manager = store.neo4j_manager
    text, name, subject = (str(uuid4()) for _ in range(3))
    cluster = uuid4().int % (2**61)
    now = datetime(2025, 5, 15, tzinfo=timezone.utc)
    windows = analytics.mention_windows(now, 7)
    manager.create_concepts([ConceptInput(text, text, text, "claim", text, text)])
    manager.execute_query(
        """CREATE (:Concept {name:$name})
           CREATE (:Subject {name:$subject, cluster_id:$cluster})""",
        {"name": name, "subject": subject, "cluster": cluster},
    )
    # Both current boundaries are inclusive. Only the previous lower boundary
    # falls in the comparison window.
    for when in windows:
        claim = str(uuid4())
        manager.create_claims([ClaimInput("Observation", claim, claim_id=claim)])
        assert store.create_claim_concept_relationship(
            ClaimConceptLinkResult(
                claim, text, RelationshipType.MENTIONS_CONCEPT, 0.9, classified_at=when
            )
        )
    assert (text, 2, 1, 1.0) in analytics.mention_deltas(
        manager, *windows, min_mentions=2
    )
    assert {(text, text), (name, name)} <= set(queries.concepts_for_clustering(manager))
    assert queries.subject_name_for_cluster(manager, cluster) == subject
    assert queries.ensure_subject_link(manager, name, subject)
    assert queries.ensure_subject_link(manager, name, subject)
    assert manager.execute_query(
        """MATCH (:Concept {name:$name})-[r:PART_OF]->(:Subject {name:$subject})
           RETURN count(r) AS links""",
        {"name": name, "subject": subject},
    ) == [{"links": 1}]
