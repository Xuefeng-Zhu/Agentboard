# AgentBoard

AgentBoard gives parallel coding agents a shared place to ask “who owns this file?” and “why was it built this way?” Agents take tasks and claim files in one Relate transaction over MCP. When a session ends, the next agent can recover its work, the relevant decisions and the reasons behind them from the repository.

## Try it in under two minutes

From this checkout in a Python 3.12+ virtual environment, install AgentBoard and run the scripted demo. It starts a local server against a temporary copy of the sample board. Three MCP clients connect without model accounts or API keys.

```bash
python -m pip install -e .
python scripts/demo.py
```

Expected lines from the demo, in order:

```text
✗ CONFLICT: backend/api/todos.py is held by [claude] on T-3 (Implement CRUD /api/todos endpoints)
backend=relate_vector_index embedder=hash-256
T-4 requires items[] from T-3. Click the red dashed edge to inspect.
T-3 now provides items[]. The conflict is cleared.
✓ Transferred tasks:  T-3 (Implement CRUD /api/todos endpoints)
✓ Transferred claims: backend/api/todos.py, backend/schemas.py
↳ Rejected history:  ['D-1 (superseded by D-3)']
```

Now ask why the API in the **real day-two run** combined tag filtering with text search:

```bash
agentboard why linkshelf/api.py --db demo/day2/board
```

The first result is Antigravity’s run-14 decision `D-28da57ee`. Its rationale starts with “Building on D-b6994e22, D-d21730f7, and D-1298acfa”. The first two IDs identify the day-one API and search decisions. The third identifies the day-two storage filter. These references are mentions in the author’s rationale. The same output shows an explicit `SUPERSEDES` relationship for a separate day-one blocker on this file.

## Use case

A team building LinkShelf had to agree on a bookmark record, an HTTP response shape and CLI behavior while editing the same working tree. When fresh sessions added tag filtering, they could ask which decisions applied to each file before changing the interface. The recorded work is inspectable locally.

| Recorded session | Agents | Completed tasks | Distinct Git commits linked to tasks | Decisions added | Of those, superseded |
| --- | ---: | ---: | ---: | ---: | ---: |
| Run 13 · day one · build LinkShelf | 3 | 7 | 8 | 7 | 1 |
| Run 14 · day two · add tag filtering | 3 | 5 | 5 | 5 | 0 |

Each session lasted about 12 minutes from first client launch to the launcher finishing its wait. The combined store includes one additional, unassigned skeleton commit. Four of the five day-two decisions mention day-one IDs directly. The test decision mentions only day-two IDs. Check the counts, every task-to-commit link and the ID mentions against the shipped evidence:

```bash
python scripts/verify_demo_claims.py
```

The final run-14 checkpoint also returns 36 dependent files and symbols for the storage module with `agentboard impact linkshelf/store.py --db demo/day2/board`. The seeds, prompts, launcher timings and full Git history are included with the checkpoint. [Run 13/14 evidence](demo/day2/)

**Run 8** is an older recording of the initial build. It finished seven tasks and logged four decisions. Its store predates the commit-hook fix and contains six distinct revisions from seven task commits. Git commit `6693e33` is missing, `38affc7` appears in short and full form, and `1804e0d` is linked to both T-3 and T-4. [Run-8 Git log](demo/realrun/commits.txt) · [Run-8 recording](demo/realrun/agentboard-realrun.mp4)

## Evaluation

Given only a commit message, AgentBoard placed a changed file in its first five suggestions on **55 of 80** held-out commits. Grep found one on **49 of 80**. The board gained seven hits over grep on Flask and lost one on HTTPX. For prior decisions, the strongest baseline started from frequently changed files. It surfaced a qualifying commit on **25 of 31** labeled queries. AgentBoard full did so on **14 of 31**.

### Reproduce the memory backtest

With AgentBoard installed from this checkout (`python -m pip install -e .`), run this command from the repository root. It rebuilds both boards and writes the raw rankings and summary. Two runs took 2m16s and 2m25s on the evaluation host. Git objects, the hash embedder and the Relate database are local. No account, model download, or network connection is needed after installation.

```sh
agentboard eval memory
```

For a five-query smoke test (32 seconds here) with the same parent snapshots, or to inspect the older development split, run

```sh
agentboard eval memory --fast
agentboard eval memory --split older
```

For an independent comparison against the published newer results, run

```sh
out=$(mktemp -d)
python -m agentboard.cli eval memory --output "$out"
for name in flask httpx summary; do cmp "docs/eval/memory/$name.json" "$out/$name.json" || exit 1; done
```

### Held-out results

**Changed files, pooled across 80 queries.** Hit@k counts a query once if any true path appears in its first k suggestions. Recall@5 averages the fraction of each commit's changed paths recovered. MRR averages the reciprocal rank of the first hit over the complete returned lists, with zero for a miss.

| Arm | Hit@5 | Hit@10 | Recall@5 | MRR | 1/MRR |
| --- | ---: | ---: | ---: | ---: | ---: |
| AgentBoard full | 55/80 | 78.8% | 45.5% | 0.585 | 1.71 |
| Vector only | 56/80 | 73.8% | 45.9% | 0.550 | 1.82 |
| No impact hop | 55/80 | 78.8% | 46.9% | 0.587 | 1.70 |
| No vector | 52/80 | 71.2% | 45.4% | 0.520 | 1.92 |
| Grep | 49/80 | 73.8% | 38.2% | 0.423 | 2.37 |
| Most recent | 38/80 | 71.2% | 25.7% | 0.398 | 2.51 |
| Most frequent | 53/80 | 78.8% | 39.9% | 0.426 | 2.35 |
| BM25 | 54/80 | 71.2% | 46.4% | 0.541 | 1.85 |

**Files opened before first hit.** The Groundwork-style `1/MRR` proxy is **1.71** for AgentBoard full and **2.37** for grep. The literal mean first-hit positions among successful lists were **3.77** and **6.31**, respectively. Both full and grep returned a hit somewhere on 70/80 queries. These are rankings in a replay. Agent file opens, time saved, and token usage were unmeasured.

**Prior decisions, pooled across 31 queries with evidence.** Each positive is an earlier first-parent commit that touched a common file and either has a unique SHA prefix in the query message (including a revert) or changed the same path-qualified Python function. A function change means its parsed definition changed, appeared, or disappeared. The labels omit ambiguous functions and edits to enclosing functions with nested definitions. On this split all 119 positive query–decision pairs came from shared functions. The other 49 queries had no positive in the replay window and remain in file scoring.

| Arm | Hit@5 | Hit@10 | Recall@5 | MRR |
| --- | ---: | ---: | ---: | ---: |
| AgentBoard full | 14/31 | 77.4% | 18.3% | 0.304 |
| Vector only | 12/31 | 51.6% | 16.3% | 0.250 |
| No impact hop | 15/31 | 77.4% | 21.5% | 0.299 |
| No vector | 14/31 | 77.4% | 24.7% | 0.287 |
| Grep | 22/31 | 96.8% | 45.0% | 0.503 |
| Most recent | 18/31 | 77.4% | 29.3% | 0.330 |
| Most frequent | 25/31 | 80.6% | 46.6% | 0.607 |
| BM25 | 9/31 | 41.9% | 10.0% | 0.289 |

**Hit@5 by repository.** The effect of the graph depends on the target. Adding graph expansion to vector retrieval found a prior decision in two more top-five lists overall. Its top-five file count fell by one, while its top-ten file count rose from 59 to 63. Removing the import impact hop alone left file Hit@5 unchanged.

| Arm | Flask files | HTTPX files | Flask decisions | HTTPX decisions |
| --- | ---: | ---: | ---: | ---: |
| AgentBoard full | 32/40 | 23/40 | 4/10 | 10/21 |
| Vector only | 31/40 | 25/40 | 5/10 | 7/21 |
| No impact hop | 32/40 | 23/40 | 4/10 | 11/21 |
| No vector | 25/40 | 27/40 | 1/10 | 13/21 |
| Grep | 25/40 | 24/40 | 7/10 | 15/21 |
| Most recent | 19/40 | 19/40 | 6/10 | 12/21 |
| Most frequent | 28/40 | 25/40 | 6/10 | 19/21 |
| BM25 | 29/40 | 25/40 | 0/10 | 9/21 |

The CLI prints all metrics for each repository. Both per-case files include the query, parent SHA, truth, shared-function or citation evidence, and every arm's complete rankings. File rankings contain zero-based IDs into `file_dictionary`, and decision rankings contain zero-based IDs into `history`. The first `prior_count` entries of `history` are visible to that query. [Flask cases](docs/eval/memory/flask.json) · [HTTPX cases](docs/eval/memory/httpx.json) · [All metrics and counts](docs/eval/memory/summary.json)

### What the replay measures

- **History and split.** Take the last 120 consecutive first-parent commits ending at Flask 3.1.0 and HTTPX 0.28.1. Replay 40 as warm-up, reserve 40 for development, and report the final 40 in each repo. Ranking constants were fixed before running the newer split. There was no parameter sweep. Merges contribute the diff against their first parent. One older Flask merge had an empty diff and was skipped for scoring. All 80 newer commits qualified. [Pinned input objects and licenses](agentboard/eval/corpus/)
- **Prediction boundary.** Index the base tree with AgentBoard's codegraph. For each query, search the previous decisions and the Git index of its parent. After predicting, read the target diff, advance the Git index, refresh changed code, and record a Decision with the full message as rationale. It links to its Commit, all touched files and surviving indexed changed functions. Earlier held-out commits become history for subsequent queries. The 308 changed-path instances include docs, tests, configs, releases and 13 paths absent from the parent. One commit changed only previously absent paths. Renames count as deletion plus addition.
- **AgentBoard arms.** The evaluation ranker starts from native `recall_decisions`, which supplies ten decisions and their `ABOUT` files. Each decision votes for its files by reciprocal rank, divided by the square root of its file count. The full arm expands five file seeds through historical co-changes and one incoming `IMPORTS` hop. Each hop has weight 0.5. Co-change uses shared-commit ratio and requires two shared commits. Importers share the seed's impact vote equally. The resulting top ten files vote back through `ABOUT` for prior decisions, added to the original reciprocal-rank votes. Vector only returns the seeds and their files. No impact keeps co-change and file-to-decision voting. No vector uses keyword overlap on stored decision messages and keeps both hops. The run fails if native vector recall falls back. [Ranking code](agentboard/eval/ranking.py)
- **Baselines.** Grep searches tracked nonbinary parent blobs for the query's case-insensitive whole words. It weights matches by term rarity and log occurrence count. Recent and frequent rank parent files by their last touch or touch count in visible history. These three file-first methods rank prior decisions by splitting each top-ten file's reciprocal-rank vote among its earlier commits. BM25 ranks past messages with `k1=1.2` and `b=0.75`, then uses the same direct file vote as vector only. Hash embedding is lexical and fixed at 256 dimensions.
- **Limits.** The sample covers two Python projects near releases. Commit messages are written after implementation and can name exact code or SHAs. Frequent release files can make file prediction easier. Shared-function labels approximate relevance and miss architectural decisions that span functions, paths or older history. Only 10 Flask and 21 HTTPX queries support prior-decision scoring. The small, temporally related samples limit generalization to live agents and other repositories.

## How it uses Relate

**In short:** AgentBoard's state is a graph, and agents need to ask graph questions about it: *which ready task has all its dependencies done and no claimed files?*, *what decisions touched this file, and were they superseded?*, *which task needs an interface nobody provides?* Relate gives us those as Cypher queries plus native vector search in one embedded store, with no database server to run. It lives in the repo as diffable JSON, so the agents' coordination history ships and reviews with the code it produced.

- **Mode:** Directory store with the `json` snapshot codec (`RELATE_SNAPSHOT_FORMAT=json`) at `.agentboard/board`.
- **Why:**
  - **Diffable git checkpoints:** Relate writes the full graph to `.agentboard/board/graph.json`, so agent coordination history can be reviewed in `git diff` (with `.gitattributes` + `git config diff.relate-json.textconv "jq ."`) and committed alongside code.
  - **Single writer server:** Relate allows one writer process per store, and connections are thread-affine. `agentboard serve` runs one MCP streamable-HTTP server backed by a dedicated DB worker thread (`agentboard/db_thread.py`) that owns the single Relate connection.
  - **Read-only dashboard beside the writer:** Because a Relate directory store supports concurrent read-only opens beside its writer, `agentboard status` (or any dashboard) can inspect `.agentboard/board` with `read_only=True` while `agentboard serve` is actively serving agents.
  - **Transactional constraints:** Claims and task acquisition use explicit Cypher transactions (`autocommit = False`) with uniqueness constraints (`agentboard/schema.cypher`), including a unique constraint on `(:CLAIMS).file_path` so two agents can never hold overlapping claims on the same file.
  - **Native vector index + 1-hop Cypher expansion:** AgentBoard uses **Relate's native `VECTOR INDEX` (`decision_embedding_idx`, cosine similarity) and Cypher 25 `SEARCH` clause** over typed `VECTOR<FLOAT32>` embeddings stored on `Decision.embedding`. `recall_decisions(query, k=5)` runs vector similarity search and expands 1 hop in the **same Cypher statement** to return each decision's deciding agent, `ABOUT` files/tasks, supersession status (`superseded_by`), and commits touching those files. Existing decisions without embeddings are automatically backfilled on startup. If the native query raises a Relate error, recall falls back to Python cosine scoring. This includes legacy read-only stores without a vector index.
- **Graph model:**
  - **Nodes:** `Interface{name}`, `Agent{name, last_seen}`, `Task{id, title, status, created_at}`, `File{path, lang, sha}`, `Symbol{id, name, kind, path, line}`, `Decision{id, summary, rationale, created_at, embedding}`, `Commit{sha, message, created_at}`, `Event{id, seq, ts, kind, agent, summary, details_json}`
  - **Code dependencies** include `(File)-[:IMPORTS]->(File)`, `(File)-[:DEFINES]->(Symbol)`, and `(Symbol)-[:CALLS]->(Symbol)`. Each edge records its confidence and extraction or resolution method.
  - **Relationships:** `(Task)-[:PROVIDES|REQUIRES {fields, agent, at}]->(Interface)`, `(Agent)-[:CLAIMS {file_path, since, expires_at, task_id}]->(File)`, `(Task)-[:ASSIGNED_TO]->(Agent)`, `(Task)-[:DEPENDS_ON]->(Task)`, `(Task)-[:TOUCHES]->(File)`, `(Agent)-[:DECIDED]->(Decision)-[:ABOUT]->(File|Task|Symbol)`, `(Decision)-[:SUPERSEDES]->(Decision)`, `(Task)-[:PRODUCED]->(Commit)-[:TOUCHES]->(File)`, `(Agent)-[:HANDED_OFF {at, note}]->(Agent)`

## Setup and run in your own repository

Install AgentBoard with Python 3.12 or later by running `pip install -e .` from this checkout. In the Git repository you want to explore, run

```bash
agentboard quickstart .
agentboard serve
```

Quickstart imports the last 100 non-merge commits into `.agentboard/board`, skips commits touching more than 30 files, and installs the post-commit hook. It prints up to eight file pairs that share at least two commits, example SHAs, and client configuration you can paste into Codex or Claude Code. The ratio is the fraction of commits touching the first file that also touched its partner. Rerun to add missing commits. Use `--limit`, `--max-files`, or `--db` to change the defaults, and `--json` for machine-readable output.

By default `agentboard serve` listens on `http://127.0.0.1:8765/`:
- **Browser dashboard:** `http://127.0.0.1:8765/`
- **MCP streamable HTTP:** `http://127.0.0.1:8765/mcp`

## Browser dashboard

The live dashboard defaults to Light Minimal. Both `agentboard serve` and `agentboard dashboard` serve it alongside `/mcp`. To watch the scripted demo with the dashboard, run `python scripts/demo.py --dashboard --slow`.

```bash
# Start the server + dashboard (or connect to an already running server)
agentboard dashboard

# Or run a read-only dashboard viewer on another port beside an active writer
agentboard dashboard --port 8766 --read-only
```

Open `http://127.0.0.1:8765/` for the default dashboard or `http://127.0.0.1:8766/` for the read-only command above.

- **Header:** displays the store mode (`Relate directory store: .agentboard/board`), live status indicator, and live entity counts.
- **Left panel:** agent cards (color-coded per agent) showing current tasks, claimed files with TTLs (click any file to inspect `why()`), and unassigned backlog tasks.
- **Center panel:** interactive HTML5 `<canvas>` force-directed coordination graph (`Agent`, `Task`, `File`, `Interface`, `Decision` nodes; `CLAIMS`, `ASSIGNED_TO`, `DEPENDS_ON`, `ABOUT`, `SUPERSEDES`, `PROVIDES`, `REQUIRES` edges). Claim conflicts flash red with a live banner; superseded decisions are greyed out with strikethrough and `SUPERSEDES` arrows.
- **Right panel:** **Impact**, **Path**, **Why**, and **Recall** search modes plus automatic lookup (file path → `/api/why?path=`, free text → `/api/recall?q=` with cosine scores) above a **Live Activity Feed** polling `/api/events?since=` every 1 second.

Read-only HTTP JSON endpoints (all serialized onto the single DB thread):
- `GET /api/snapshot` — agents, tasks (deps/status/owner), active claims with expiry, decisions with supersession links, commits, handoffs, files, interface declarations, contract conflicts, and store metadata.
- `GET /api/impact?target=<file-or-symbol>&min_confidence=RESOLVED` — dependents with confidence, claims, assignments, and decisions. The confidence filter is optional.
- `GET /api/path?source=<file-or-symbol>&target=<file-or-symbol>&max_hops=6` — tied shortest directed routes, evidence per hop, and claims along the routes.
- `GET /api/why?path=<file>` — direct decisions, semantically related decisions, commits, active claim, and tasks for a file.
- `GET /api/recall?q=<query>&k=5` — native Relate vector search + 1-hop graph expansion with similarity scores.
- `GET /api/events?since=<seq|ts>` — persisted append-only `Event` feed (`claim`, `conflict`, `contract`, `release`, `reclaim`, `decision`, `handoff`, `commit`, `task`, `take_next`).

### CLI commands

| Command | Description |
| --- | --- |
| `agentboard quickstart [REPO] [--limit N] [--max-files N] [--db PATH] [--json]` | Import Git history, install the hook, and see which files change together. |
| `agentboard index [--repo REPO] [--db PATH] [--json]` | Index staged Python, JavaScript, and TypeScript source blobs. |
| `agentboard impact TARGET [--agent NAME] [--min-confidence LEVEL] [--db PATH] [--json]` | Show dependents and the active work they affect. |
| `agentboard path SOURCE TARGET [--max-hops N] [--db PATH] [--json]` | Trace shortest directed dependency paths with evidence for each hop. |
| `agentboard init [--db PATH]` | Initialize a Relate JSON directory store at `.agentboard/board`. |
| `agentboard seed-demo --db /tmp/agentboard-demo [--reset]` | Seed a separate 3-agent demo board with 30-day claims. `--reset` clears the graph before seeding. |
| `agentboard why PATH [--db PATH] [--json]` | Read file decisions and rationale, newest first. JSON includes tasks, commits, claims and related decisions. |
| `agentboard status [--json] [--db PATH]` | Read-only board summary (safe to run alongside `agentboard serve`). |
| `agentboard next --agent NAME [--db PATH]` | Take a ready task and claim its files. Prints the scheduler result as JSON and uses the local MCP server when it owns the store. |
| `agentboard serve [--host HOST] [--port PORT] [--path PATH] [--db PATH] [--repo REPO] [--lease-seconds N]` | Run the MCP streamable-HTTP server and live browser dashboard owning the single writer connection. |
| `agentboard dashboard [--host HOST] [--port PORT] [--db PATH] [--read-only] [--open]` | Serve the live browser dashboard at `http://127.0.0.1:8765/` alongside `/mcp` (or report if already running). |
| `agentboard hook install [--repo PATH] [--db PATH]` | Idempotently install `.git/hooks/post-commit`, chaining any pre-existing hook (`post-commit.pre-agentboard`). |
| `agentboard hook post-commit [--repo PATH] [--url URL] [--db PATH]` | Record `HEAD` and catch up on missing first-parent commits. |

### Git post-commit hook

```bash
agentboard hook install
```

On each `git commit`, the hook invokes `agentboard hook post-commit`:

1. Reads up to 20 commits on the first-parent history of `HEAD` in one Git invocation. It records missing commits oldest first, stopping the search at the first stored SHA. Replaying a SHA preserves its original links and activity event.
2. Links each commit using its own message (`[T-3]`, `Task: T-3`, or a single plain ID such as `T-3`) and credits the Git author in the activity feed. For an untagged commit, a unique active task can be inferred from claims on the changed files. For catch-up or queued commits, the claim must also match the author. Unresolved commits have no task link.
3. Sends records to the MCP server when reachable and otherwise opens the store directly. If another writer holds the store lock, the hook saves the history in `board.pending.jsonl` for the writer to ingest.

### MCP tools

| Purpose | Tools |
| --- | --- |
| Coordinate work | `register_agent`, `heartbeat`, `reclaim_stale`, `plan_tasks`, `take_task`, `take_next`, `complete_task`, `handoff` |
| Inspect frequent co-changes and claim files | `co_changes`, `claim_files`, `release` |
| Check shared interfaces | `declare_interface`, `contract_conflicts` |
| Record and recall context | `log_decision`, `recall_decisions`, `record_commit`, `why` |
| Index code and trace dependencies | `index_code`, `impact`, `code_path` |
| Inspect the graph | `whats_blocking_me`, `board_snapshot`, `query` |

### Code graph + impact

Run `agentboard index --repo .` to index tracked Python, JavaScript and TypeScript files. A writable `serve` indexes an empty graph on startup and refreshes older index formats. The post-commit hook refreshes changed paths. AgentBoard parses the blobs in the Git index, so stage an edit before re-indexing it. Unchanged blobs keep their definitions. The index skips binary blobs containing NUL bytes and source files it cannot decode. When a file disappears, coordination history can still refer to its path.

`agentboard impact pkg/core.py --agent alice` lists dependent files and symbols up to three hops away, active claims, in-progress assignments, and decisions. Add `--min-confidence RESOLVED` to traverse only resolved or extracted edges. Each dependent shows the weakest edge on its strongest shortest impact route. Add `--json` for scripts. A symbol lookup follows callers. Use a unique name or a full ID such as `pkg/core.py::Engine.tick`. The same lookup is available through the `impact` MCP tool and the dashboard’s **Impact** search at `/api/impact?target=…`. Supplying an agent excludes that agent’s work. By default, a unique active claimant on the target file is excluded.

`agentboard path <source> <target> [--max-hops 6] [--json]` returns all tied shortest paths within the hop limit. It follows edges in their stored direction, from importer to module, file to definition, or caller to callee. Each hop includes its evidence, and active claims include the files that own symbols along the route. Use the same file paths or symbol IDs with the `code_path` MCP tool or the dashboard’s **Path** search. Select a result to highlight that route.

Files share their identity with existing claims, task declarations and decisions. A single Cypher query can therefore find active claims on transitive importers. Bind `$path` to a repo-relative path and `$now` to the current UTC timestamp in AgentBoard’s format.

```cypher
MATCH (:File {path: $path})<-[:IMPORTS*1..3]-(f:File)<-[c:CLAIMS]-(a:Agent)
WHERE c.expires_at > $now
RETURN DISTINCT f.path AS dependent, a.name AS agent, c.task_id AS task
```

Definitions and explicit relative imports are `EXTRACTED` via `tree-sitter` or the Python `ast` fallback. Absolute imports and calls matched to a single definition through a module or import binding are `RESOLVED` via `import-path`. Import binding resolution covers Python imports and named or namespace ES imports. A call matched only by its unique name in the same language family is `INFERRED` via `unique-name`. Ambiguous targets are skipped. Dynamic dispatch, shadowing and re-exports can limit static resolution. Use `log_decision(..., about_symbols=[...])` to attach rationale to a symbol. Dependency warnings on claims are advisory. Exact-path conflicts still block acquisition.

### Contract conflicts

Even with separate file claims, a UI can expect `items[]` while its API returns `bookmarks[]`. Both tasks call `declare_interface(agent, task_id, interface, provides=None, requires=None)` with the same interface name. Each supplied list replaces that task's fields for that role. Field names match exactly, including dots and brackets.

For example, the backend declares `provides=["bookmarks[]", "count"]` and the frontend declares `requires=["items[]", "count"]`. The declaration returns open issues in `conflicts` and cleared issues in `resolved_conflicts`. Calling `contract_conflicts(interface="GET /api/bookmarks")` returns the current issues. Omit the interface to check the whole board.

```json
[{
  "interface": "GET /api/bookmarks",
  "status": "mismatch",
  "consumer_task": "UI", "consumer_agent": "frontend",
  "provider_tasks": ["API"], "provider_agents": ["backend"],
  "missing": ["items[]"], "path": ["UI", "GET /api/bookmarks", "API"]
}]
```

Fields from all providers count. Provider tasks and agents are paired by position, and `path` traces the consumer through the interface to the first provider. With no provider, the status is `no_provider`, both provider lists are empty, and the path ends at the interface. Click the dashed red requirement in the dashboard to inspect it. Coordinate a decision or blocker before integrating, then redeclare the agreed fields to clear the conflict.

### Task scheduling over MCP

- `plan_tasks(tasks)` rejects a batch that would close a dependency cycle. The error gives the full cycle path and the transaction rolls back the batch.

- `take_next(agent)` takes the ready task with the most transitive dependents, breaking ties by task ID, and claims its declared files in the same transaction. The result explains which tasks are waiting on prerequisites or file claims.

### Leases and reclaim

Each named agent call renews the caller's lease. During long builds or edits, call `heartbeat(agent)` before the lease expires. The default is 600 seconds. Set `AGENTBOARD_LEASE_SECONDS` or override it with `agentboard serve --lease-seconds N`. Both `agentboard status` and `/api/snapshot` show each agent's UTC `last_seen` and whether it is stale. Agents in older stores get one lease period on their first writable open after upgrade.

`take_next(agent)` reclaims stale work before scheduling. Once an owner has been idle longer than its lease, its in-progress tasks return to the unassigned backlog and its file claims are released. Completed tasks keep their assignments. To run the same cleanup explicitly, call `reclaim_stale()` for all owners or `reclaim_stale(agent="name")` for one. The activity feed records the previous owner, idle time, task IDs and released paths. A pickup includes `reclaimed_from` and `idle_seconds` so the next agent can inspect partial work before continuing. A returning agent can call `take_next` for its next assignment.

### Semantic decision recall & `why(path)`

- **`recall_decisions(query, k=5)`** (Board method + MCP tool): embeds `query`, runs Relate's native `SEARCH d IN (VECTOR INDEX decision_embedding_idx FOR $vec LIMIT $k) SCORE AS score`, and expands 1 hop in the same Cypher statement to return the deciding `agent`, `about_paths`, `about_tasks`, `superseded` / `superseded_by`, and `commits` on those files.
- **`why(path)`**: returns direct decisions, commits, active claim, and tasks for `path`, plus up to 3 semantically related decisions about **other** files under `related` (each labelled `"label": "related"`).
- **Pluggable embedders (`agentboard/embeddings.py`)**:
  - Default: deterministic offline `HashEmbedder` (256-dim L2-normalized hashed word + char n-grams) — works out of the box with no API key.
  - Optional: `OpenAICompatEmbedder` activates automatically when `AGENTBOARD_EMBED_URL`, `AGENTBOARD_EMBED_MODEL`, and `AGENTBOARD_EMBED_KEY` (and optionally `AGENTBOARD_EMBED_DIM`) are set in the environment. If the embedder dimensionality changes, AgentBoard recreates the vector index and re-embeds existing decisions automatically on startup.

### MCP client configuration

**Claude Code** (`.mcp.json`):

```json
{
  "mcpServers": {
    "agentboard": {
      "type": "http",
      "url": "http://127.0.0.1:8765/mcp"
    }
  }
}
```

**Codex** (`~/.codex/config.toml`):

```toml
[mcp_servers.agentboard]
url = "http://127.0.0.1:8765/mcp"
```

**Gemini CLI** (`.gemini/settings.json`):

```json
{
  "mcpServers": {
    "agentboard": {
      "httpUrl": "http://127.0.0.1:8765/mcp"
    }
  }
}
```

## Where the data lives

The default board is a Relate JSON directory at `.agentboard/board`. Each shipped checkpoint contains `graph.json`, `manifest.json` and `.relate/schema/schema.cypher`. The working database also uses a write-ahead log and process markers. When the markers are absent from a shipped checkpoint, AgentBoard initializes a temporary copy and opens it read-only.

From the AgentBoard checkout, inspect the scripted sample, run 8, and the cumulative run-13/14 checkpoint respectively:

```bash
agentboard status --db .agentboard/board
agentboard status --db demo/realrun/board
agentboard status --db demo/day2/board
```

`scripts/verify_fresh_clone.sh` clones the current commit into a temporary directory, installs it, and exercises these reads and the demo.
