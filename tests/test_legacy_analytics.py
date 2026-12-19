"""Exercise the legacy graph adapter without server, graph tools or scheduler."""

from datetime import datetime, timezone
from unittest.mock import Mock

import pytest

from aclarai_neo4j.legacy import analytics, queries


def test_pagerank_query_order_and_cleanup():
    graph = Mock()
    graph.execute_query.side_effect = [
        [],
        [{"graphName": "concept_graph", "nodeCount": 5, "relationshipCount": 4}],
        [{"nodePropertiesWritten": 5, "ranIterations": 9}],
        [{"total_count": 5}],
        [{"name": "Alpha", "score": 0.95}, {"name": "Beta", "score": 0.89}],
        RuntimeError("simulated failure removing the temporary score"),
        [],
    ]
    assert analytics.project_concept_graph(graph)
    assert analytics.execute_pagerank(graph)
    assert analytics.ranked_concepts(graph, percent=50) == [
        ("Alpha", 0.95),
        ("Beta", 0.89),
    ]
    analytics.cleanup_pagerank(graph)
    calls = graph.execute_query.call_args_list
    assert len(calls) == 7
    expected = [
        "gds.graph.exists",
        "gds.graph.project",
        "gds.pageRank.write",
        "AS total_count",
        "LIMIT $limit",
        "REMOVE c.pagerank_score",
        "gds.graph.drop",
    ]
    for call, clause in zip(calls, expected, strict=True):
        assert clause.lower() in call.args[0].lower()
    assert calls[4].args[1] == {"limit": 2}
    assert "coalesce(c.name, c.text)" in calls[4].args[0]
    assert calls[5].kwargs == {"allow_dangerous_operations": True}


@pytest.mark.parametrize("reply", [[], [{}], RuntimeError("failure")])
def test_partial_or_failed_gds_responses(reply):
    graph = Mock()
    graph.execute_query.side_effect = [[], reply, reply, reply, reply]
    assert not analytics.project_concept_graph(graph)
    assert not analytics.execute_pagerank(graph)
    assert analytics.ranked_concepts(graph, percent=50) == []
    assert analytics.ranked_concepts(graph, count=3) == []


def test_zero_ranked_concepts_requires_no_second_query():
    graph = Mock()
    graph.execute_query.return_value = [{"total_count": 0}]
    assert analytics.ranked_concepts(graph, percent=25) == []
    graph.execute_query.assert_called_once()


def test_trend_windows_and_limits():
    graph = Mock()
    now = datetime(2024, 3, 7, tzinfo=timezone.utc)
    windows = analytics.mention_windows(now, 7)
    graph.execute_query.return_value = [
        {
            "concept_name": "New",
            "current_mentions": 6,
            "previous_mentions": 0,
            "growth_rate": 1000.0,
        },
        {
            "concept_name": "Old",
            "current_mentions": 5,
            "previous_mentions": 10,
            "growth_rate": -0.5,
        },
    ]
    rows = analytics.mention_deltas(graph, *windows, min_mentions=2)
    query, params = graph.execute_query.call_args.args
    assert "coalesce(c.name, c.text)" in query
    assert params == {
        "current_time": "2024-03-07T00:00:00+00:00",
        "window_start": "2024-02-29T00:00:00+00:00",
        "comparison_window_start": "2024-02-22T00:00:00+00:00",
        "min_mentions": 2,
    }
    assert rows == [("New", 6, 0, 1000.0), ("Old", 5, 10, -0.5)]
    assert analytics.select_trending(rows) == rows[:1]
    assert analytics.select_trending(rows, percent=1, count=2) == rows
    assert analytics.select_trending(rows, percent=100) == rows
    assert analytics.select_trending([]) == []
    graph.execute_query.side_effect = RuntimeError("offline")
    assert analytics.mention_deltas(graph, *windows, min_mentions=1) == []


def test_concepts_and_subject_links_are_parameterized():
    manager = Mock()
    name = "C's name"
    manager.execute_query.side_effect = [
        [{"name": name}],
        [{"name": "S"}],
        [],
        [{"c": {}, "s": {}}],
    ]
    assert queries.concepts_for_clustering(manager) == [(name, name)]
    assert queries.subject_name_for_cluster(manager, 12) == "S"
    assert not queries.ensure_subject_link(manager, name, "missing")
    assert queries.ensure_subject_link(manager, name, "S")
    names, subject, _, link = manager.execute_query.call_args_list
    assert "coalesce(c.text, c.name)" in names.args[0]
    assert subject.args[1] == {"cluster_id": 12}
    assert link.args[1] == {"concept_name": name, "subject_name": "S"}
    assert name not in link.args[0]
