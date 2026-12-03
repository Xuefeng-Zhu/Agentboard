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

Given only a commit message, AgentBoard searches earlier decisions using the code graph and the decisions’ own vector ranks. The graph improved decision Hit@5 from **14/31 to 27/31** on the original Flask and HTTPX windows. On the independent repository, **more-itertools**, it tied previous full, vector only and BM25 at **10/13**. It put a relevant decision first on 9/13, one more than each of those methods.

| Prior-decision Hit@5 | File queries | Labeled decision queries | Graph | Previous full | Vector only | BM25 | Grep + voting | Frequent files + voting |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| more-itertools (independent) | 40 | 13 | 10/13 | 10/13 | 10/13 | 10/13 | 0/13 | 0/13 |
| Flask and HTTPX (original) | 80 | 31 | 27/31 | 14/31 | 12/31 | 9/31 | 22/31 | 25/31 |
| All three | 120 | 44 | 37/44 | 24/44 | 22/44 | 19/44 | 22/44 | 25/44 |

On more-itertools, frequent-file ranking found a changed file in the first five on all 13 labeled queries, yet its file-to-commit votes put the same prior first every time. The graph won 10 and lost zero against each of frequency and grep voting (exact two-sided p = 0.00195). Removing import expansion changed none of the 44 decision Hit@5 outcomes. For **file retrieval**, full and BM25 both hit 91/120, vector only hit 92/120 and grep hit 82/120.

Development used only older Flask and HTTPX commits. The product code and weights were frozen at `74342e2` before testing the independent repository. All 137 labeled decision pairs shared a changed Python function. This measures retrieval of prior changes. The effect on developer time or task success is open. [Full report, paired comparisons and limitations](REPORT.md) · [Raw cases and rankings](docs/eval/memory/)

### Reproduce the memory backtest

With this checkout installed, run from the repository root. The evaluator rebuilds temporary Relate stores from bundled Git packs using the offline hash embedder, with no keys, downloads or LLM calls. The full three-repository replay took under three minutes here. The fast command scores the first five newer Flask queries in about 17 seconds.

```sh
python -m agentboard.cli eval memory
python -m agentboard.cli eval memory --fast
python -m agentboard.cli eval memory --split older
```

The installed console command is `agentboard eval memory`. To compare an independent replay byte-for-byte with the published results, run

```sh
out=$(mktemp -d)
python -m agentboard.cli eval memory --output "$out"
for name in flask httpx more-itertools summary; do
  cmp "docs/eval/memory/$name.json" "$out/$name.json" || exit 1
done
```

## How it uses Relate

**In short:** AgentBoard's state is a graph, and agents need to ask graph questions about it: *which ready task has all its dependencies done and no claimed files?*, *what decisions touched this file, and were they superseded?*, *which task needs an interface nobody provides?* Relate gives us those as Cypher queries plus native vector search in one embedded store, with no database server to run. It lives in the repo as diffable JSON, so the agents' coordination history ships and reviews with the code it produced.

- **Mode:** Directory store with the `json` snapshot codec (`RELATE_SNAPSHOT_FORMAT=json`) at `.agentboard/board`.
- **Why:**
  - **Diffable git checkpoints:** Relate writes the full graph to `.agentboard/board/graph.json`, so agent coordination history can be reviewed in `git diff` (with `.gitattributes` + `git config diff.relate-json.textconv "jq ."`) and committed alongside code.
  - **Single writer server:** Relate allows one writer process per store, and connections are thread-affine. `agentboard serve` runs one MCP streamable-HTTP server backed by a dedicated DB worker thread (`agentboard/db_thread.py`) that owns the single Relate connection.
  - **Read-only dashboard beside the writer:** Because a Relate directory store supports concurrent read-only opens beside its writer, `agentboard status` (or any dashboard) can inspect `.agentboard/board` with `read_only=True` while `agentboard serve` is actively serving agents.
  - **Transactional constraints:** Claims and task acquisition use explicit Cypher transactions (`autocommit = False`) with uniqueness constraints (`agentboard/schema.cypher`), including a unique constraint on `(:CLAIMS).file_path` so two agents can never hold overlapping claims on the same file.
  - **Decision recall.** Relate's native cosine index searches `Decision.embedding`. Cypher follows code and import edges, scores decisions reached through them, and combines that evidence with each decision’s own semantic rank. Recall includes agents, files, tasks, supersession and commits. The writer backfills missing embeddings. Legacy read-only stores can use the Python cosine fallback.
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
- `GET /api/why?path=<file>` — direct decisions, graph-ranked related decisions, commits, active claim, and tasks for a file.
- `GET /api/recall?q=<query>&k=5` — graph-ranked decisions with fused scores and supporting context.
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
| `agentboard recall QUERY [-k N] [--ranker NAME] [--db PATH] [--json]` | Search prior decisions from the command line. |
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

- `recall_decisions(query, k=5)` ranks prior decisions by code-graph evidence and semantic rank. A decision can name files, symbols, a task, or the SHA of the commit it documents (`log_decision(..., about_commit=sha)`). File and symbol names in the query and the code linked to similar decisions supply starting nodes. Recall follows one incoming import hop and weights a matching function above a file touch.
- `why(path)` includes decisions about the file, its symbols and documented commits touching it. Its `related` field contains up to three ranked decisions on other files. The CLI exposes the full response with `agentboard why PATH --json`.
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
