"""Check both historical provenance edges in the queries sent to the driver."""

from unittest.mock import MagicMock, Mock

from aclarai_neo4j.legacy import queries
from aclarai_neo4j.legacy.evaluation import ClaimEvaluationGraphService


def test_block_reads_include_both_paths_without_duplicate_rows():
    manager = Mock()
    block = "synthetic ' source"
    queries.scored_claims(manager)
    queries.claims_for_blocks(manager, {"block_ids": [block]})
    queries.sentences_for_blocks(manager, {"block_ids": [block]})
    queries.claims_for_evaluation(manager, {"source_block_id": block})
    assert manager.execute_query.call_count == 4
    for call in manager.execute_query.call_args_list:
        query = call.args[0]
        assert ":ORIGINATES_FROM|REFERENCES]->" in query
        assert "RETURN DISTINCT" in query
        assert block not in query
    assert manager.execute_query.call_args.args[1] == {"source_block_id": block}


def test_score_writes_match_either_path_and_count_once():
    driver = MagicMock()
    run = driver.session.return_value.__enter__.return_value.run
    run.return_value.single.return_value = {"updated_count": 1}
    service = ClaimEvaluationGraphService(driver, Mock())
    assert service.update_decontextualization_score("claim", "block", 0.6)
    assert service.update_relationship_score("claim", "block", "entailed_score", 0.7)
    assert service.batch_update_decontextualization_scores(
        [{"claim_id": "claim", "block_id": "block", "score": 0.8}]
    )
    assert run.call_count == 3
    for call in run.call_args_list:
        assert "[r:ORIGINATES_FROM|REFERENCES]->" in call.args[0]
        assert "count(DISTINCT c)" in call.args[0]
