# aclarai-neo4j changelog

## 0.4.0 · Optional graph integration

- Coordinate with contracts 0.4.0. Select the graph reader with `aclarai[neo4j]` and `init --backend neo4j` in a separate workspace.
- Retain existing partition, provenance and independent writer semantics. This update introduces no database migration.

## 0.2.0 · Coordinated beta

- Read and write exact partitions with independent principals and revision-aware assertions. Diagnose a configured partition without creating it.
- Preserve legacy provenance over ORIGINATES_FROM and REFERENCES. Legacy agent tools and graph analytics are optional.
- A populated legacy database requires reviewed migration and a separate backup.

The package version is independent of the shared interface level, which remains at 1. Use the matching [coordinated release](https://github.com/robbiemu/aclarai/releases) and its exact dependency set in a fresh environment.
