"""Legacy graph operations for summaries, ingestion and scheduled jobs."""

import logging
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from .provenance import PROVENANCE

logger = logging.getLogger(__name__)


def retrieve_shared_claims(manager, params):
    query = """
            MATCH (c:Concept)-[r:SUPPORTS_CONCEPT|MENTIONS_CONCEPT]-(claim:Claim)
            WHERE c.name IN $concept_names
            WITH claim, collect(DISTINCT c.name) AS related_concepts
            WHERE size(related_concepts) > 1
            RETURN claim.text as text, claim.aclarai_id as aclarai_id,
                   related_concepts
            ORDER BY size(related_concepts) DESC
            LIMIT 10
            """
    return manager.execute_query(query, params, read_only=True)


def retrieve_common_summaries(manager, params):
    query = """
            MATCH (c:Concept)-[r:MENTIONED_IN]-(summary:Summary)
            WHERE c.name IN $concept_names
            WITH summary, collect(DISTINCT c.name) AS related_concepts
            WHERE size(related_concepts) > 1
            RETURN summary.text as text, summary.aclarai_id as aclarai_id,
                   related_concepts
            ORDER BY size(related_concepts) DESC
            LIMIT 5
            """
    return manager.execute_query(query, params, read_only=True)


def get_canonical_concepts(manager):
    query = """
            MATCH (c:Concept)
            RETURN c.id as id, c.text as text,
                   c.aclarai_id as aclarai_id,
                   c.version as version, c.timestamp as timestamp
            ORDER BY c.timestamp DESC
            """
    return manager.execute_query(query)


def scored_claims(manager):
    query = """
            MATCH (c:Claim)-[:PROVENANCE]->(b:Block)
            WHERE c.entailed_score IS NOT NULL
              AND c.coverage_score IS NOT NULL
              AND c.decontextualization_score IS NOT NULL
            RETURN DISTINCT c.id as id, c.text as text, c.entailed_score as entailed_score,
                   c.coverage_score as coverage_score, c.decontextualization_score as decontextualization_score,
                   c.version as version, c.timestamp as timestamp,
                   coalesce(b.aclarai_id, b.id) as source_block_id, b.text as source_block_text
            ORDER BY c.timestamp DESC
            """.replace("PROVENANCE", PROVENANCE)
    return manager.execute_query(query)


def claims_for_blocks(manager, params):
    query = """
            MATCH (c:Claim)-[:PROVENANCE]->(b:Block)
            WHERE coalesce(b.aclarai_id, b.id) IN $block_ids
            RETURN DISTINCT c.id as id, c.text as text, c.entailed_score as entailed_score,
                   c.coverage_score as coverage_score, c.decontextualization_score as decontextualization_score,
                   c.version as version, c.timestamp as timestamp,
                   coalesce(b.aclarai_id, b.id) as source_block_id
            """.replace("PROVENANCE", PROVENANCE)
    return manager.execute_query(query, params)


def sentences_for_blocks(manager, params):
    query = """
            MATCH (s:Sentence)-[:PROVENANCE]->(b:Block)
            WHERE coalesce(b.aclarai_id, b.id) IN $block_ids
            RETURN DISTINCT s.id as id, s.text as text, s.ambiguous as ambiguous,
                   s.verifiable as verifiable, s.version as version, s.timestamp as timestamp,
                   coalesce(b.aclarai_id, b.id) as source_block_id
            """.replace("PROVENANCE", PROVENANCE)
    return manager.execute_query(query, params)


def fetch_claim_nodes(manager):
    query = """
            MATCH (c:Claim)
            RETURN c.id as id, c.text as text, 'claim' as node_type
            """
    return manager.execute_query(query)


def fetch_summary_nodes(manager):
    query = """
            MATCH (s:Summary)
            RETURN s.id as id, s.text as text, 'summary' as node_type
            """
    return manager.execute_query(query)


def get_block_from_graph(manager, aclarai_id) -> dict[str, Any] | None:
    cypher_query = """
    MATCH (b:Block {id: $aclarai_id})
    RETURN b.id as id, b.text as text, b.hash as hash,
           b.version as version, b.last_updated as last_updated,
           b.needs_reprocessing as needs_reprocessing
    """

    def _execute() -> Optional[Dict[str, Any]]:
        with manager.session() as session:
            result = session.run(cypher_query, aclarai_id=aclarai_id)
            record = result.single()
            return dict(record) if record else None

    return manager._retry_with_backoff(_execute)


def create_block_in_graph(manager, block, file_path) -> None:
    current_time = datetime.now(timezone.utc).isoformat()
    cypher_query = """
    MERGE (b:Block {id: $aclarai_id})
    ON CREATE SET
        b.text = $text, b.hash = $hash, b.version = $version,
        b.last_updated = datetime($last_updated),
        b.needs_reprocessing = true, b.source_file = $source_file
    """
    params = {
        "aclarai_id": block["aclarai_id"],
        "text": block["semantic_text"],
        "hash": block["content_hash"],
        "version": block["version"],
        "last_updated": current_time,
        "source_file": str(file_path),
    }

    def _execute():
        with manager.session() as session:
            session.run(cypher_query, **params)

    manager._retry_with_backoff(_execute)


def update_block_in_graph(manager, block, new_version, file_path) -> None:
    current_time = datetime.now(timezone.utc).isoformat()
    cypher_query = """
    MATCH (b:Block {id: $aclarai_id})
    SET b.text = $text, b.hash = $hash, b.version = $version,
        b.last_updated = datetime($last_updated),
        b.needs_reprocessing = true, b.source_file = $source_file
    """
    params = {
        "aclarai_id": block["aclarai_id"],
        "text": block["semantic_text"],
        "hash": block["content_hash"],
        "version": new_version,
        "last_updated": current_time,
        "source_file": str(file_path),
    }

    def _execute():
        with manager.session() as session:
            session.run(cypher_query, **params)

    manager._retry_with_backoff(_execute)


def claims_for_evaluation(manager, params) -> list[dict[str, Any]]:
    query = """MATCH (claim:Claim)-[r:PROVENANCE]->(block:Block {id: $source_block_id})
        WHERE r.entailed_score IS NULL OR claim.needs_reprocessing = true
        RETURN DISTINCT claim.id AS id, claim.text AS text""".replace(
        "PROVENANCE", PROVENANCE
    )
    return manager.execute_query(query, params)


def drop_existing_projection(manager):
    query = """
        CALL gds.graph.exists('concept_graph')
        YIELD exists
        WITH exists
        WHERE exists
        CALL gds.graph.drop('concept_graph')
        YIELD graphName
        RETURN graphName
        """
    return manager.execute_query(query)


def project_concepts(manager):
    query = """
        CALL gds.graph.project(
            'concept_graph',
            'Concept',
            {
                SUPPORTS_CONCEPT: {orientation: 'REVERSE'},
                MENTIONS_CONCEPT: {orientation: 'REVERSE'},
                RELATED_TO: {orientation: 'UNDIRECTED'}
            }
        )
        YIELD graphName, nodeCount, relationshipCount
        RETURN graphName, nodeCount, relationshipCount
        """
    return manager.execute_query(query)


def write_pagerank(manager):
    query = """
        CALL gds.pageRank.write('concept_graph', {
            writeProperty: 'pagerank_score',
            maxIterations: 20,
            dampingFactor: 0.85
        })
        YIELD nodePropertiesWritten, ranIterations
        RETURN nodePropertiesWritten, ranIterations
        """
    return manager.execute_query(query)


def top_concepts(manager, params):
    query = """
            MATCH (c:Concept)
            WHERE c.pagerank_score IS NOT NULL
            RETURN coalesce(c.name, c.text) as name, c.pagerank_score as score
            ORDER BY score DESC, name ASC
            LIMIT $limit
            """
    return manager.execute_query(query, params)


def count_ranked(manager):
    query = """
            MATCH (c:Concept)
            WHERE c.pagerank_score IS NOT NULL
            RETURN count(c) as total_count
            """
    return manager.execute_query(query)


def remove_pagerank(manager):
    query = """MATCH (c:Concept) WHERE c.pagerank_score IS NOT NULL REMOVE c.pagerank_score"""
    return manager.execute_query(query, allow_dangerous_operations=True)


def drop_projection(manager):
    query = """CALL gds.graph.drop('concept_graph') YIELD graphName RETURN graphName"""
    return manager.execute_query(query)


def concept_mention_deltas(manager, params):
    query = """
        MATCH (c:Concept)
        OPTIONAL MATCH (c)<-[r_current:SUPPORTS_CONCEPT|MENTIONS_CONCEPT]-(claim_current:Claim)
        WHERE r_current.classified_at >= $window_start AND r_current.classified_at <= $current_time
        OPTIONAL MATCH (c)<-[r_prev:SUPPORTS_CONCEPT|MENTIONS_CONCEPT]-(claim_prev:Claim)
        WHERE r_prev.classified_at >= $comparison_window_start AND r_prev.classified_at < $window_start

        WITH c,
             count(DISTINCT r_current) as current_mentions,
             count(DISTINCT r_prev) as previous_mentions

        WHERE current_mentions >= $min_mentions OR previous_mentions >= $min_mentions

        WITH c, current_mentions, previous_mentions,
             CASE
                WHEN previous_mentions = 0 AND current_mentions > 0 THEN 1000.0  // New concept, high growth
                WHEN previous_mentions > 0 THEN toFloat(current_mentions - previous_mentions) / previous_mentions
                ELSE 0.0
             END as growth_rate

        RETURN coalesce(c.name, c.text) as concept_name, current_mentions, previous_mentions, growth_rate
        ORDER BY growth_rate DESC, current_mentions DESC
        """
    return manager.execute_query(query, params)


def get_stored_embedding_hash(manager, concept_name) -> str | None:
    """
    Get the stored embedding hash for a concept from Neo4j.
    Args:
        concept_name: Name of the concept
    Returns:
        Stored embedding hash or None if not found
    """
    try:
        with manager.session() as session:
            result = session.run(
                "MATCH (c:Concept {name: $name}) RETURN c.embedding_hash as hash",
                name=concept_name,
            )
            record = result.single()
            if record and record["hash"] is not None:
                return str(record["hash"])  # Ensure it's a string
            else:
                logger.debug(
                    f"concept_refresh._get_stored_embedding_hash: No concept found with name: {concept_name}",
                    extra={
                        "service": "aclarai-scheduler",
                        "filename.function_name": "concept_refresh._get_stored_embedding_hash",
                        "concept_name": concept_name,
                    },
                )
                return None
    except Exception as e:
        logger.error(
            f"concept_refresh._get_stored_embedding_hash: Failed to query concept hash for {concept_name}: {str(e)}",
            extra={
                "service": "aclarai-scheduler",
                "filename.function_name": "concept_refresh._get_stored_embedding_hash",
                "concept_name": concept_name,
                "error": str(e),
            },
        )
        # Return None to force update on error
        return None


def update_neo4j_metadata(manager, concept_name, embedding_hash) -> None:
    """
    Update Neo4j concept metadata with new embedding hash and timestamp.
    Args:
        concept_name: Name of the concept
        embedding_hash: New embedding hash
    """
    try:
        with manager.session() as session:
            result = session.run(
                """
                MATCH (c:Concept {name: $name})
                SET c.embedding_hash = $hash,
                    c.last_updated = datetime()
                RETURN c.name as name
                """,
                name=concept_name,
                hash=embedding_hash,
            )
            record = result.single()
            if record:
                logger.info(
                    f"concept_refresh._update_neo4j_metadata: Updated Neo4j metadata for concept: {concept_name}",
                    extra={
                        "service": "aclarai-scheduler",
                        "filename.function_name": "concept_refresh._update_neo4j_metadata",
                        "concept_name": concept_name,
                        "embedding_hash": embedding_hash,
                    },
                )
            else:
                logger.warning(
                    f"concept_refresh._update_neo4j_metadata: Concept not found in Neo4j: {concept_name}",
                    extra={
                        "service": "aclarai-scheduler",
                        "filename.function_name": "concept_refresh._update_neo4j_metadata",
                        "concept_name": concept_name,
                    },
                )
    except Exception as e:
        logger.error(
            f"concept_refresh._update_neo4j_metadata: Failed to update Neo4j metadata for {concept_name}: {str(e)}",
            extra={
                "service": "aclarai-scheduler",
                "filename.function_name": "concept_refresh._update_neo4j_metadata",
                "concept_name": concept_name,
                "error": str(e),
            },
        )
        raise


def get_concept_details(manager, concept_name) -> dict[str, Any] | None:
    """
    Query concept details from the knowledge graph.

    Returns:
        dict: Concept details
    """
    query = """
    MATCH (c:Concept {name: $concept_name})
    RETURN c.id as id, c.name as text, c.aclarai_id as aclarai_id, c.version as version
    LIMIT 1
    """

    try:
        with manager.driver.session() as session:
            result = session.run(query, concept_name=concept_name)
            record = result.single()
            return dict(record) if record else None
    except Exception as e:
        logger.error(
            f"concept_summary_refresh._get_concept_details: Failed to query concept details for '{concept_name}'",
            extra={
                "service": "aclarai-scheduler",
                "filename.function_name": "concept_summary_refresh._get_concept_details",
                "concept_name": concept_name,
                "error": str(e),
            },
        )
        return None


def concept_has_claims(manager, concept_name) -> bool:
    """
    Check if a concept has any supporting claims.

    Args:
        concept_name: Name of the concept to check

    Returns:
        bool: True if the concept has claims, False otherwise
    """
    query = """
    MATCH (c:Concept {name: $concept_name, is_canonical: true})
    MATCH (c)-[:SUPPORTS_CONCEPT|MENTIONS_CONCEPT]-(claim:Claim)
    RETURN count(claim) > 0 as has_claims
    """

    try:
        with manager.driver.session() as session:
            result = session.run(query, concept_name=concept_name)
            record = result.single()
            return record["has_claims"] if record else False
    except Exception as e:
        logger.error(
            f"concept_summary_refresh._concept_has_claims: Failed to check claims for concept '{concept_name}'",
            extra={
                "service": "aclarai-scheduler",
                "filename.function_name": "concept_summary_refresh._concept_has_claims",
                "concept_name": concept_name,
                "error": str(e),
            },
        )
        # If we can't check, assume it has claims to be safe
        return True


def subject_by_cluster(manager, params):
    query = """
            MATCH (s:Subject {cluster_id: $cluster_id})
            RETURN s.name as name
            LIMIT 1
            """
    return manager.execute_query(query, params)


def link_concept_subject(manager, params):
    query = """
            MATCH (c:Concept {name: $concept_name})
            MATCH (s:Subject {name: $subject_name})
            MERGE (c)-[:PART_OF]->(s)
            RETURN c, s
            """
    return manager.execute_query(query, params)


def concept_data(manager):
    query = """
        MATCH (c:Concept)
        RETURN coalesce(c.text, c.name) as name
        ORDER BY name
        """
    return manager.execute_query(query)


def canonical_names(manager) -> list[str]:
    """
    Query all canonical concepts from the knowledge graph.

    Returns:
        List[str]: List of canonical concept names
    """
    query = """
    MATCH (c:Concept {is_canonical: true})
    RETURN c.name as name
    ORDER BY c.name
    """

    try:
        with manager.driver.session() as session:
            result = session.run(query)
            concepts = [record["name"] for record in result]
            return concepts
    except Exception as e:
        logger.error(
            "concept_summary_refresh._get_canonical_concepts: Failed to query canonical concepts",
            extra={
                "service": "aclarai-scheduler",
                "filename.function_name": "concept_summary_refresh._get_canonical_concepts",
                "error": str(e),
            },
        )
        return []


def concepts_for_clustering(manager) -> list[tuple[str, str]]:
    """The legacy vector cache uses concept names as both keys and display names."""
    return [(row["name"], row["name"]) for row in concept_data(manager)]


def subject_name_for_cluster(manager, cluster_id: int) -> str | None:
    rows = subject_by_cluster(manager, {"cluster_id": cluster_id})
    return rows[0]["name"] if rows else None


def ensure_subject_link(manager, concept_name: str, subject_name: str) -> bool:
    """Report whether the MERGE matched both endpoints."""
    return bool(
        link_concept_subject(
            manager, {"concept_name": concept_name, "subject_name": subject_name}
        )
    )
