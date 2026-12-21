# aclarai-neo4j

Use this optional adapter to read a prepared Neo4j 5.26 partition into a private [aclarai](https://github.com/robbiemu/aclarai) workspace. It supports scoped evidence, candidate search and an independent writer for authorized applications. Exported chats work without Neo4j.

## Set up a reader

Use standard Python 3.11–3.14 on macOS or Linux. In a fresh virtual environment, run the following from the extracted 0.4.0 kit. Use a new directory separate from any vault and provide a restricted reader and existing partition when prompted.

```sh
python -m pip install --no-index --find-links ./wheels --only-binary=:all: --require-hashes -r requirements/neo4j.txt
mkdir ../graph-trial
cd ../graph-trial
aclarai init --backend neo4j
aclarai doctor --offline --require neo4j
```

Offline checks leave the connection untested. With authorized access, run `aclarai doctor` and `aclarai preview` before `aclarai backfill --batch 10 --cycles 1`. The host uses a reader. It maintains scratch Markdown and supports reviewed local edits. The Hindsight folder delivery and identity commands have no graph equivalent.

For the adapter alone, install `aclarai-neo4j==0.4.0` from the kit's wheel directory. It includes no database server. See below for administration and development.

## Database boundary

Choose a dedicated database and a trusted, fixed workspace and required tag set.
The connection principal must be authorized for that database. Keep database
credentials out of notes and model prompts. Use an actual read-only principal
for the host, with administrative and writer credentials held separately. A
client-side interface cannot restrict a user who can access Bolt directly.
Where the server lacks role isolation, keep the database and its credentials
inside a trusted boundary. The synthetic Community test uses a disposable
database and does not establish server-enforced role isolation.

The v1 partition key contains the provider, workspace and exact normalized tag
set. A wider or narrower configuration selects a different partition. Each
unit must also carry all required tags. Only adapter writers may mutate these
labels. Initialize each intentional partition once under deployment authority.
Uninitialized partitions report incomplete coverage.

The following application sketch assumes separately supplied credentials and validated contract objects. Only the partition owner should run setup or writes.

```python
from aclarai_contracts import Scope
from aclarai_neo4j import Provider, Writer

scope = Scope("neo4j", "example", ("approved",))
with Writer(scope, uri, setup_auth) as setup:
    setup.initialize()
with Writer(scope, uri, writer_auth) as writer:
    writer.put(evidence)
    writer.approve(assertion)
with Provider(scope, uri, reader_auth) as reader:
    answer = reader.evidence_for("hypothesis", "goal")
```

Supply the URI, credentials and contract objects at runtime. The optional
fourth argument is the database name, defaulting to `neo4j`. Initialization
creates three uniqueness constraints and a partition marker. Each write transaction
increments the partition generation. Reads verify a stable generation across
resolution. Search ranks literal term hits and conveys no judgment.
`resolve_evidence` verifies the exact unit, revision, span and transitive
sources. Assertion queries verify the stored citation list against all
surviving `CITES` edges and current evidence. Check answer status even when
there are no items. A verified empty result requires `complete`.

Use `put(correction, previous_revision=old_revision)` with a fresh revision.
Retries of an identical current value are safe. Old revisions cannot be reused.
`invalidate(ref)` withdraws an observation. `retract(assertion_id)` removes
a judgment from future answers without freeing its ID. A changed observation
holds dependent judgments until retraction and fresh review under a new ID.
A pending proposed test supplies no result. Model a completed rerun with a
fresh source identity and a separate reviewed `derived_from` assertion.

## Legacy profile

The original graph operations live under `aclarai_neo4j.legacy`. Install
`.[tools]` for the LlamaIndex agent tools. Historical graph operations assume
one workspace per database. They resolve both `ORIGINATES_FROM` and
`REFERENCES`. Historical links and similarity scores carry no v1 approval.
The legacy scheduler explicitly selects optional GDS operations for PageRank.
Serialize these jobs in a dedicated database. The legacy analytics use a shared
projection and temporary score property. A failed trending query can produce
an empty legacy report. Inspect the job result before publishing that report.
The typed, reviewed workflow preserves verified output on failed reads.
A direct query tool requires explicit enablement and assignment to an agent.
Use only a trusted caller and a restricted database principal. The typed
provider exposes neither arbitrary queries nor graph analytics.

For the legacy service workspace and container build procedure see the
[host repository](https://github.com/robbiemu/aclarai). The optional
`aclarai[neo4j]` extra adds the driver and this provider. A database and
an initialized partition must already exist. The diagnostic probe reads the
configured partition marker without creating any graph objects.

Changing a populated workspace requires a reviewed migration. Back up the
database first, inventory both historic paths, map scoped identities,
revisions, access tags and source spans, and hold missing or ambiguous
provenance. Load only reviewed records into a fresh partition, reconcile the
inventory and verify judgments before switching profiles. No automatic
backfill or graph synchronization occurs. To roll back, stop writers, restore
the previous package set and profile and leave the new labels untouched.
Restore a database backup separately if legacy records changed.

## Disposable tests

Use a fresh, authenticated Neo4j Community instance with HTTP disabled,
Bolt bound to 127.0.0.1 on an unused port, and temporary storage. Set
`ACLARAI_TEST_BOLT` to its direct Bolt URI and provide
`ACLARAI_TEST_PASSWORD` via the test process environment for user `neo4j`.
Never point these tests at an existing graph. They write synthetic records
and deliberately remove a citation edge.

```sh
python -m pip install pytest
PYTHONPATH="$HOST_TESTS" python -m pytest -q tests
```

The common fixture requires HOST_TESTS to point to the matching host tests directory. The separate
legacy suite runs from the host checkout in its full dependency environment
with `python -m pytest -m integration shared/tests/graph/test_disposable.py`.
Stop and discard the disposable instance after testing.
