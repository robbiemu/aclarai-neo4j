"""Optional analytics for a dedicated legacy Neo4j workspace.

The caller owns the manager and decides when to run and publish each job. GDS
uses the legacy shared projection and temporary property, so serialize PageRank
jobs and call cleanup_pagerank in a finally block, even after a partial failure.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from . import queries

if TYPE_CHECKING:
    from .manager import Neo4jGraphManager

logger = logging.getLogger(__name__)

# Concept, current mentions, prior mentions, growth in descending query order.
MentionDelta = tuple[str, int, int, float]


def project_concept_graph(manager: Neo4jGraphManager) -> bool:
    """Reset the old projection, then verify the GDS projection response."""
    try:
        queries.drop_existing_projection(manager)
        rows = queries.project_concepts(manager)
        if not rows:
            logger.warning("GDS returned no projection")
            return False
        row = rows[0]
        logger.info(
            "Projected %s with %s nodes and %s relationships",
            row["graphName"],
            row["nodeCount"],
            row["relationshipCount"],
        )
        return True
    except Exception:
        logger.exception("Could not project the concept graph")
        return False


def execute_pagerank(manager: Neo4jGraphManager) -> bool:
    """Write temporary scores, retaining the legacy boolean success result."""
    try:
        rows = queries.write_pagerank(manager)
        if not rows:
            logger.warning("GDS returned no PageRank result")
            return False
        row = rows[0]
        logger.info(
            "PageRank wrote %s scores in %s iterations",
            row["nodePropertiesWritten"],
            row["ranIterations"],
        )
        return True
    except Exception:
        logger.exception("Could not execute PageRank")
        return False


def cleanup_pagerank(manager: Neo4jGraphManager) -> None:
    """Best-effort cleanup. Failure of either operation must not skip the other."""
    for target, operation in (
        ("temporary scores", queries.remove_pagerank),
        ("graph projection", queries.drop_projection),
    ):
        try:
            operation(manager)
        except Exception:
            logger.warning("Failed to remove %s", target, exc_info=True)


def _percent_limit(total: int, percent: float) -> int:
    return max(1, int(total * percent / 100))


def ranked_concepts(
    manager: Neo4jGraphManager,
    *,
    count: int | None = None,
    percent: float | None = None,
) -> list[tuple[str, float]]:
    """Select top PageRank results. Only a percentage requires a count query."""
    try:
        if count is not None:
            limit = count
        elif percent is not None:
            rows = queries.count_ranked(manager)
            if not rows or rows[0]["total_count"] <= 0:
                return []
            limit = _percent_limit(rows[0]["total_count"], percent)
        else:
            limit = 25
        rows = queries.top_concepts(manager, {"limit": limit})
        return [(row["name"], row["score"]) for row in rows]
    except Exception:
        logger.exception("Could not retrieve ranked concepts")
        return []


def mention_windows(
    now: datetime, window_days: int
) -> tuple[datetime, datetime, datetime]:
    """Return the end, start, and previous start of two adjacent windows."""
    span = timedelta(days=window_days)
    return now, now - span, now - span - span


def mention_deltas(
    manager: Neo4jGraphManager,
    current_time: datetime,
    window_start: datetime,
    comparison_window_start: datetime,
    *,
    min_mentions: int,
) -> list[MentionDelta]:
    """Match the ISO timestamps written by the legacy claim linker."""
    params = {
        "current_time": current_time.isoformat(),
        "window_start": window_start.isoformat(),
        "comparison_window_start": comparison_window_start.isoformat(),
        "min_mentions": min_mentions,
    }
    try:
        rows = queries.concept_mention_deltas(manager, params)
        return [
            (
                row["concept_name"],
                row["current_mentions"],
                row["previous_mentions"],
                row["growth_rate"],
            )
            for row in rows
        ]
    except Exception:
        logger.exception("Could not retrieve concept mention deltas")
        return []


def select_trending(
    deltas: list[MentionDelta],
    *,
    count: int | None = None,
    percent: float | None = None,
) -> list[MentionDelta]:
    """Preserve the growth and mention-count ordering of the graph query."""
    if count is None:
        count = _percent_limit(len(deltas), percent if percent is not None else 10.0)
    return deltas[:count]
