# AgentBoard

AgentBoard lets parallel coding agents share task claims and design decisions through one embedded Relate graph. In the shipped LinkShelf checkpoint, the API imports the storage module. Run `agentboard why linkshelf/api.py --depth 1 --db demo/day2/board` after installation to see the import evidence and the storage author’s rationale for combining tag and text filters. The result also identifies a superseded API blocker. For a question without a starting file, decision recall uses Relate’s native vector index and the same code graph.

[Demo video (1:54)](https://youtu.be/zOWkJGoVuSI) · [Judge’s guide to the demo, evidence commands and experiment receipts](JUDGES.md)

![AgentBoard coordination graph showing LinkShelf files, task dependencies, and recent decisions](docs/img/dashboard.png)

*The LinkShelf run-14 checkpoint in the browser dashboard.*

## Try it in under two minutes

From this checkout in a Python 3.12+ virtual environment, install AgentBoard and run the scripted demo. It starts a local server against a temporary copy of the sample board. Three MCP clients connect without model accounts or API keys.

```bash
python -m pip install -e .
python scripts/demo.py
```

For a slow first run, raise the 60-second startup timeout with `python scripts/demo.py --startup-timeout 120` or set `AGENTBOARD_DEMO_STARTUP_TIMEOUT=120`.

Expected lines from the demo, in order:

```text
✗ CONFLICT: backend/api/todos.py is held by [claude] on T-3 (Implement CRUD /api/todos endpoints)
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

1. **Schedule work by dependency.** A team building LinkShelf had to agree on a bookmark record before building its HTTP and CLI interfaces. `take_next(agent)` picks a ready task and claims its declared files together.
2. **Read the decisions before editing.** When fresh sessions added tag filtering, the API had to preserve the storage layer’s search behavior. With the day-two checkpoint, `agentboard why linkshelf/api.py --depth 1 --db demo/day2/board` follows the API’s import of `linkshelf/store.py` to decision `D-1298acfa`, which explains how tag and text filters combine. If you know the behavior but have no starting path, use `agentboard recall "tag filtering" --db demo/day2/board`.

| Recorded session | Agents | Completed tasks | Distinct Git commits linked to tasks | Decisions added | Of those, superseded |
| --- | ---: | ---: | ---: | ---: | ---: |
| Run 13 · day one · build LinkShelf | 3 | 7 | 8 | 7 | 1 |
| Run 14 · day two · add tag filtering | 3 | 5 | 5 | 5 | 0 |

Each session lasted about 12 minutes from first client launch to the launcher finishing its wait. The combined store includes one additional, unassigned skeleton commit. Four of the five day-two decisions mention day-one IDs directly. The test decision mentions only day-two IDs. Check the counts, every task-to-commit link and the ID mentions against the shipped evidence:

```bash
python scripts/verify_demo_claims.py
```

The final run-14 checkpoint also returns 36 dependent files and symbols for the storage module with `agentboard impact linkshelf/store.py --db demo/day2/board`. The checkpoint includes the seeds, prompts, launcher timings and a chronological Git log with each commit’s SHA, author and subject. [Run 13/14 evidence](demo/day2/)

**Run 8** is an older recording of the initial build. It finished seven tasks and logged four decisions. Its store predates the commit-hook fix and contains six distinct revisions from seven task commits. Git commit `6693e33` is missing, `38affc7` appears in short and full form, and `1804e0d` is linked to both T-3 and T-4. [Run-8 Git log](demo/realrun/commits.txt)

## Evaluation

### Live agent experiments

In small local pilots (Codex gpt-6.2-sol, three Griffe scenarios, analyzed post hoc), we ran agents in separate worktrees to measure whether a new decision reached another agent before their branches merged. In the two-agent experiment, one shared Markdown file matched the board, while separate copies left five of six pairs with merge conflicts. In the three-agent experiment, whose only control was a separate Markdown file per worktree, B usually read A’s decision before editing, cited it in a flag and still made the requested change. In the single-checkout handoff, the board and a shared Markdown file tied on rationale citation. We make no efficiency claim. [Report, receipts and rerun instructions](docs/eval/agents/REPORT.md)

| Test (counts per arm) | Measure | Per-worktree DECISIONS.md in concurrency tests, Markdown in handoffs | AgentBoard |
|---|---|---|---|
| 2 agents at once, separate worktrees (6 pairs) | B saw A's decision | 1/6 | 6/6 |
| | Pairs with merge conflicts | 5/6 | 0/6 |
| 3 agents at once, separate worktrees (15 triples) | B read A’s record before editing and cited it in a flag | 0/15 | 14/15 |
| | Clean merges | 1/15 | 14/15 |
| | B still reversed A (its task asked) | 15/15 | 14/15 |
| Handoff to a fresh agent (6 per arm, including a no-notes control at 0/6) | B cited A's reason | 6/6 | 6/6 |
| Handoff with 30 decisions on file | Median B input tokens, including cached input | 211,926 | 255,392 (+20.5%) |

### Coordination on held-out repository history

Removing task prerequisites from full coordination added **5.28 order violations per eight-task schedule**. Exact file locks reduced direct collisions from 3.26 to zero. Mean makespan rose from 10.59 simulated ticks with locks to 14.15 with full coordination.

The held-out set contains **192 distinct task commits in 24 windows** from Flask, HTTPX and Ky. Each window runs with eight seeds, each at two, three and four workers. That gives 576 paired cases and 2,880 schedules across five arms. Every arm sees the same backlog, random priority and task durations for a given case. [Raw cases and summaries](docs/eval/coord/)

From this checkout in a Python 3.12+ virtual environment with Git and network access, reproduce the held-out tables with one command. It fetches three pinned public histories and uses embedded Relate without accounts or model calls.

```bash
python -m pip install -c docs/eval/coord-constraints.txt -e . && agentboard eval coord
```

```bash
agentboard eval coord --fast --output /tmp/agentboard-coord-fast
agentboard eval coord --split older
git diff --exit-code -- docs/eval/coord
```

The fast run uses the first two windows per repository and two of the eight seeds, retaining every worker count and arm. On the original evaluation host the authors timed the held-out command at 9 min 4 s including fetch and indexing, and the fast command at 55 s. Installation is additional.

**Held-out means per eight-task schedule, with 95% intervals.** Direct and indirect are counts of distinct overlapping task pairs. Violations count prerequisite edges. Makespan is elapsed simulated ticks. Idle is unused worker-ticks, including time waiting on warnings. Bare zeros abbreviate 0.00 [0.00, 0.00].

Each repository contributes 64 tasks and 192 paired cases. Across 672 distinct within-window task pairs, 205 share a path and 121 have a verified graph link. The order metric has 239 declared edges. Every case contributes to every mean, including windows with zero eligible pairs. All 121 published indirect witnesses are extracted imports. Eleven witnesses also have a co-change in their confirmation block.

| Repository | Arm | Direct | Indirect | Order violations | Makespan | Idle |
|---|---|---:|---:|---:|---:|---:|
| pallets/flask | git | 3.48 [1.81, 5.36] | 1.48 [0.51, 2.76] | 7.92 [5.28, 10.43] | 8.11 [7.82, 8.42] | 3.12 [2.81, 3.47] |
| pallets/flask | locks | 0 | 0.49 [0.15, 0.86] | 6.23 [4.17, 8.14] | 11.20 [9.09, 13.64] | 13.11 [6.77, 20.32] |
| pallets/flask | full | 0 | 0 | 0 | 14.47 [12.11, 17.08] | 23.40 [16.09, 31.11] |
| pallets/flask | no_deps | 0 | 0 | 5.98 [3.99, 7.77] | 12.04 [9.79, 14.59] | 15.77 [8.99, 23.48] |
| pallets/flask | no_impact | 0 | 0.01 [0.00, 0.03] | 0 | 14.30 [11.77, 16.96] | 22.90 [15.19, 30.78] |
| encode/httpx | git | 2.58 [2.02, 3.13] | 1.43 [0.77, 2.31] | 4.23 [3.48, 5.26] | 8.37 [8.03, 8.72] | 3.43 [2.99, 3.81] |
| encode/httpx | locks | 0 | 0.94 [0.55, 1.39] | 3.37 [2.71, 4.21] | 9.99 [9.11, 11.02] | 8.96 [6.53, 11.66] |
| encode/httpx | full | 0 | 0 | 0 | 12.37 [10.99, 13.83] | 16.71 [12.86, 20.95] |
| encode/httpx | no_deps | 0 | 0 | 3.18 [2.50, 3.99] | 11.29 [10.26, 12.32] | 13.13 [10.44, 15.99] |
| encode/httpx | no_impact | 0 | 0.66 [0.17, 1.29] | 0 | 11.56 [10.19, 13.26] | 14.24 [10.22, 19.16] |
| sindresorhus/ky | git | 3.72 [2.47, 5.08] | 2.58 [1.22, 4.11] | 8.31 [6.48, 10.17] | 8.20 [7.81, 8.53] | 3.73 [3.52, 3.93] |
| sindresorhus/ky | locks | 0 | 1.43 [0.55, 2.56] | 7.02 [5.43, 8.65] | 10.58 [9.24, 12.02] | 11.71 [8.10, 15.64] |
| sindresorhus/ky | full | 0 | 0 | 0 | 15.60 [12.56, 18.68] | 27.18 [18.57, 35.72] |
| sindresorhus/ky | no_deps | 0 | 0 | 6.68 [5.26, 8.10] | 12.34 [10.24, 14.45] | 17.19 [11.18, 23.40] |
| sindresorhus/ky | no_impact | 0 | 0.31 [0.00, 0.74] | 0 | 15.14 [12.32, 17.92] | 25.78 [17.69, 33.79] |

| Ablation (paired difference) | direct | indirect | violations | makespan | idle |
|---|---:|---:|---:|---:|---:|
| no_deps − full | 0 | 0 | 5.28 [4.37, 6.09] | -2.26 [-3.12, -1.38] | -7.07 [-9.69, -4.38] |
| no_impact − full | 0 | 0.33 [0.11, 0.59] | 0 | -0.48 [-0.87, -0.16] | -1.46 [-2.62, -0.51] |

| Parallelism cost (paired difference) | makespan | idle | throughput |
|---|---:|---:|---:|
| locks − git | 2.36 [1.52, 3.32] | 7.83 [5.16, 10.85] | -0.22 [-0.29, -0.16] |
| full − locks | 3.56 [2.58, 4.46] | 11.17 [8.19, 13.88] | -0.21 [-0.25, -0.16] |

**How to read the ablations and cost.** Git takes the first task in a seeded shuffle. Locks takes the first task with every exact path free. All three AgentBoard arms call the production scheduler on an in-memory Relate board. Full uses the `take_next` transaction to choose a ready task and claim its paths. The simulated worker holds those claims and delays edits until the holders named by one-hop warnings finish. `no_deps` omits prerequisite edges from the board and keeps that warning policy. `no_impact` keeps the task graph and ignores warnings. The paired differences above average over all three repositories. Throughput is eight divided by makespan, calculated in each replay and then averaged.

**What counts.** Each repository contributes 16 disjoint blocks of 16 first-parent commits ending at a pinned release. The first eight blocks form the older split. All policy choices were fixed before scoring the newer split. In each block, the first eight commits supply tasks and the next eight supply confirmation evidence. `index_code` reads the Git index at the parent of the first task. A prerequisite links a task to the most recent earlier writer in its window for each shared path or path that co-changed at least twice in the preceding 32 commits. Each task declares its complete first-parent diff, including docs, tests and both sides of renames. Empty diffs and merges stay in the denominator.

A direct collision requires a shared path during overlapping edits. An indirect collision requires distinct paths linked by a one-hop import or cross-file call in that snapshot, plus either `EXTRACTED` confidence or a later confirmation commit changing both paths. Each task pair counts at most once in each category. A dependency violation occurs when editing starts before a prerequisite finishes, even if the two edits never overlap. The raw data includes file paths, SHAs, eligible pairs, witnesses and every edit interval. [Window example](docs/eval/coord/newer-flask-08.json) · [Held-out summary](docs/eval/coord/newer-summary.json) · [Older summary](docs/eval/coord/older-summary.json)

**Uncertainty and limits.** The 95% percentile bootstrap uses 2,000 draws. Within a window it resamples seeds, keeping the three worker counts together. Repository intervals resample whole windows. Pooled intervals resample windows within each repository, keeping arms paired. Eight windows per repository give limited precision, and neighboring windows can be correlated. The file sets and inferred prerequisites are supplied in advance. Uniform random durations of one to four ticks stand in for editing time, and agents always honor the selected warnings. Zero collisions under these assumptions measures enforcement. Actual merge conflicts, semantic breakage, incomplete declarations, rework, and developer time saved remain unmeasured.

One Flask case illustrates the cost. At seed 2973260060 with two workers, waiting on warnings increased makespan from 11 to 15 ticks. Both schedules recorded zero verified indirect collisions. [Inspect the paired traces](docs/eval/coord/newer-flask-10.json) · [Detailed report](docs/eval/coord/REPORT.md)

### Memory retrieval on held-out commit messages

With the frozen ranker (74342e2) on the independent more-itertools release window, the graph retrieved a relevant prior decision in its top five for **10/13** labeled queries (decision Hit@5), tying previous full, vector only and BM25. Against each of the three file-voting baselines (frequency, grep and recency), the graph won 10 queries, lost 0 and missed the same three (two-sided exact p = 0.00195). Across all three repositories, decision Hit@5 was **37/44 for the graph, 25/44 for frequency and 22/44 for grep**.

Only more-itertools was an independent repository. The pool also includes the Flask and HTTPX windows examined in E2. All 137 labeled pairs shared a changed Python function. The replay measures retrieval of prior edits and leaves developer time and task success unmeasured. [Memory report](docs/eval/memory/REPORT.md) · [Raw rankings and summaries](docs/eval/memory/)

To reproduce the published memory scores offline, follow the frozen-checkout commands in [the memory report](docs/eval/memory/REPORT.md#reproduction-and-checks). To evaluate this checkout separately, run `python -m agentboard.cli eval memory --output /tmp/agentboard-memory-current`. Use `--fast` for five Flask queries or `--split older` for the development split.

## How it uses Relate

**In short:** AgentBoard's state is a graph, and agents need to ask graph questions about it: *which ready task has all its dependencies done and no claimed files?*, *what decisions touched this file, and were they superseded?*, *which task needs an interface nobody provides?* Relate gives us those as Cypher queries plus native vector search in one embedded store, with no database server to run. It lives in the repo as diffable JSON, so the agents' coordination history ships and reviews with the code it produced.

- **Mode:** Directory store with the `json` snapshot codec (`RELATE_SNAPSHOT_FORMAT=json`) at `.agentboard/board`.
- **Why:**
  - **Diffable git checkpoints:** Relate writes the full graph to `.agentboard/board/graph.json`, so agent coordination history can be reviewed in `git diff` (with `.gitattributes` + `git config diff.relate-json.textconv "jq ."`) and committed alongside code.
  - **Single writer server:** Relate allows one writer process per store, and connections are thread-affine. `agentboard serve` runs one MCP streamable-HTTP server backed by a dedicated DB worker thread (`agentboard/db_thread.py`) that owns the single Relate connection.
  - **Read-only access alongside the writer.** The built-in dashboard reads through the server’s DB worker. Use `agentboard status` or `agentboard dashboard --port 8766 --read-only` for a separate read-only connection.
  - **Transactional constraints:** Claims and task acquisition use explicit Cypher transactions (`autocommit = False`) with uniqueness constraints (`agentboard/schema.cypher`), including a unique constraint on `(:CLAIMS).file_path` so two agents can never hold overlapping claims on the same file.
  - **Decision recall.** Relate's native cosine index searches `Decision.embedding`. Cypher follows code and import edges, scores decisions reached through them, and combines that evidence with each decision’s own semantic rank. Recall includes agents, files, tasks, supersession and commits. The writer backfills missing embeddings. Legacy read-only stores can use the Python cosine fallback.
- **Graph model:**
  - **Nodes:** `Interface{name}`, `Agent{name, last_seen}`, `Task{id, title, status, created_at}`, `File{path, lang, sha}`, `Symbol{id, name, kind, path, line}`, `Decision{id, summary, rationale, created_at, embedding}`, `Commit{sha, message, created_at}`, `Event{id, seq, ts, kind, agent, summary, details_json}`
  - **Code dependencies** include `(File)-[:IMPORTS]->(File)`, `(File)-[:DEFINES]->(Symbol)`, and `(Symbol)-[:CALLS]->(Symbol)`. Each edge records its confidence and extraction or resolution method.
  - **Relationships:** `(Task)-[:PROVIDES|REQUIRES {fields, agent, at}]->(Interface)`, `(Agent)-[:CLAIMS {file_path, since, expires_at, task_id}]->(File)`, `(Task)-[:ASSIGNED_TO]->(Agent)`, `(Task)-[:DEPENDS_ON]->(Task)`, `(Task)-[:TOUCHES]->(File)`, `(Agent)-[:DECIDED]->(Decision)-[:ABOUT]->(File|Task|Symbol)`, `(Decision)-[:DOCUMENTS]->(Commit)`, `(Decision)-[:SUPERSEDES]->(Decision)`, `(Task)-[:PRODUCED]->(Commit)-[:TOUCHES]->(File)`, `(Agent)-[:HANDED_OFF {at, note}]->(Agent)`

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
- **Center panel.** An interactive SVG graph groups coordination nodes and shows claims, dependencies, interface conflicts and superseded decisions. The timeline and live activity feed show how work changed. Switch to Board for task cards.
- **Right panel.** Explore supports Impact, Path, Why and Recall. Auto sends file paths to Why and free text to graph-ranked Recall. The activity feed polls every second in normal mode.

Read-only HTTP JSON endpoints (all serialized onto the single DB thread):
- `GET /api/snapshot` — agents, tasks (deps/status/owner), active claims with expiry, decisions with supersession links, commits, handoffs, files, interface declarations, contract conflicts, and store metadata.
- `GET /api/impact?target=<file-or-symbol>&min_confidence=RESOLVED` — dependents with confidence, claims, assignments, and decisions. The confidence filter is optional.
- `GET /api/path?source=<file-or-symbol>&target=<file-or-symbol>&max_hops=6` — tied shortest directed routes, evidence per hop, and claims along the routes.
- `GET /api/why?path=<file>` — direct decisions, ranked recall, commits, active claim, and tasks for a file. Add `&depth=1` through `3` for decisions reached through imports or calls.
- `GET /api/recall?q=<query>&k=5` — graph-ranked decisions with fused scores and supporting context.
- `GET /api/events?since=<seq|ts>` — persisted append-only `Event` feed (`claim`, `conflict`, `contract`, `release`, `reclaim`, `decision`, `handoff`, `commit`, `task`, `take_next`).

### CLI commands

| Command | Description |
| --- | --- |
| `agentboard next --agent NAME [--db PATH]` | Take a ready task and claim its files. Prints the scheduler result as JSON and uses the local MCP server when it owns the store. |
| `agentboard why PATH [--depth N] [--db PATH] [--json]` | Read file decisions and rationale. Depth 1–3 adds decisions on dependencies and dependents with a route for each. The default is 0. |
| `agentboard recall QUERY [-k N] [--ranker NAME] [--db PATH] [--json]` | Search prior decisions from the command line. |
| `agentboard quickstart [REPO] [--limit N] [--max-files N] [--db PATH] [--json]` | Import Git history, install the hook, and see which files change together. |
| `agentboard index [--repo REPO] [--db PATH] [--json]` | Index staged Python, JavaScript, and TypeScript source blobs. |
| `agentboard impact TARGET [--agent NAME] [--min-confidence LEVEL] [--db PATH] [--json]` | Show callers and importers, decisions on them, and active work. |
| `agentboard path SOURCE TARGET [--max-hops N] [--db PATH] [--json]` | Trace shortest directed dependency paths with evidence for each hop. |
| `agentboard init [--db PATH]` | Initialize a Relate JSON directory store at `.agentboard/board`. |
| `agentboard seed-demo --db /tmp/agentboard-demo [--reset]` | Seed a separate 3-agent demo board with 30-day claims. `--reset` clears the graph before seeding. |
| `agentboard status [--json] [--db PATH]` | Read-only board summary (safe to run alongside `agentboard serve`). |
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

Set `AGENTBOARD_TOOL_PROFILE=read` to register only `locate`, `outline`, `recall_decisions`, `why`, `impact`, `code_path`, `co_changes`, and `query`. The default `full` profile registers all tools, and an explicit `--tool-profile` on `agentboard serve` overrides the environment.

| Purpose | Tools |
| --- | --- |
| Coordinate work | `register_agent`, `heartbeat`, `reclaim_stale`, `plan_tasks`, `take_task`, `take_next`, `complete_task`, `handoff` |
| Record and recover decision memory | `log_decision`, `why(path, depth=0)` (up to 3 hops), `recall_decisions`, `record_commit` |
| Inspect frequent co-changes and claim files | `co_changes`, `claim_files`, `release` |
| Check shared interfaces | `declare_interface`, `contract_conflicts` |
| Index code and trace dependencies | `index_code`, `impact`, `code_path` |
| Find symbols to edit for a task, ranked with line ranges, supporting evidence and neighboring symbol or file names | `locate(task, k=3)` |
| List a file’s classes, functions, and methods with signatures and line ranges | `outline(path)` |
| Inspect the graph | `whats_blocking_me`, `board_snapshot`, `query` |

### Task scheduling over MCP

- `plan_tasks(tasks)` rejects a batch that would close a dependency cycle. The error gives the full cycle path and the transaction rolls back the batch.

- `take_next(agent)` first resumes the agent’s oldest in-progress assignment and reports any files it could not reacquire. For a new assignment, it picks the ready task with the most transitive dependents, breaks ties by task ID and claims its declared files in one transaction.

### Semantic decision recall & `why(path)`

- `recall_decisions(query, k=5)` ranks prior decisions by code-graph evidence and semantic rank. A decision can name files, symbols, a task, or the SHA of the commit it documents (`log_decision(..., about_commit=sha)`). File and symbol names in the query and the code linked to similar decisions supply starting nodes. Recall follows one incoming import hop and weights a matching function above a file touch.
  MCP previews include up to 400 characters of rationale and three paths per decision. Use `agentboard recall` for the full ranked records.
- `why(path)` includes decisions about the file, its symbols and documented commits touching it. Its `related` field contains up to three ranked decisions on other files. With `depth=1` through `3`, `related_decisions` lists active decisions reached by import or call edges. `superseded_related_decisions` records historical matches and the IDs that replaced them. MCP includes every direct decision with up to 400 rationale characters, the latest five commits, and up to five matches per related list. Repeated decisions are referenced by ID. Use `agentboard why PATH --depth 1 --json` for the full response.
- **Pluggable embedders (`agentboard/embeddings.py`)**:
  - Default: deterministic offline `HashEmbedder` (256-dim L2-normalized hashed word + char n-grams) — works out of the box with no API key.
  - Optional: `OpenAICompatEmbedder` activates automatically when `AGENTBOARD_EMBED_URL`, `AGENTBOARD_EMBED_MODEL`, and `AGENTBOARD_EMBED_KEY` (and optionally `AGENTBOARD_EMBED_DIM`) are set in the environment. If the embedder dimensionality changes, AgentBoard recreates the vector index and re-embeds existing decisions automatically on startup.

### Code graph + impact

Before changing a file, run `agentboard why PATH --depth 1` to read decisions on the modules it imports, the symbols it calls, and the code that imports or calls it. Each result includes one shortest route. The edge endpoints tell you which module imports which, or which function calls which. Each edge also names the extraction or resolution method and its confidence. Raise the depth to 2 or 3 to follow a longer chain.

In the coordination replay with simulated durations, removing impact warnings added 0.33 verified indirect collisions per eight-task schedule, and in the frozen memory replay (74342e2) removing the import hop changed 0 of 44 decision Hit@5 outcomes. [Coordination report](docs/eval/coord/REPORT.md) · [Memory report](docs/eval/memory/REPORT.md)

Run `agentboard index --repo .` to index tracked Python, JavaScript and TypeScript files. A writable `serve` indexes an empty graph on startup and refreshes older index formats. The post-commit hook refreshes changed paths. AgentBoard parses the blobs in the Git index, so stage an edit before re-indexing it. Unchanged blobs keep their definitions. The index skips binary blobs containing NUL bytes and source files it cannot decode. When a file disappears, coordination history can still refer to its path.

`agentboard impact pkg/core.py --agent alice` lists dependent files and symbols up to three hops away, active claims, in-progress assignments, and decisions. Its `decisions_on_dependents` field highlights up to three active decisions with routes to callers or importers. Add `--min-confidence RESOLVED` to traverse only resolved or extracted edges. Each dependent shows the weakest edge on its strongest shortest impact route. Add `--json` for scripts. A symbol lookup follows callers. Use a unique name or a full ID such as `pkg/core.py::Engine.tick`. The same lookup is available through the `impact` MCP tool and the dashboard’s **Impact** search at `/api/impact?target=…`. Supplying an agent excludes that agent’s work. By default, a unique active claimant on the target file is excluded.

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

### Leases and reclaim

Writable coordination calls renew the acting agent’s lease. During long builds or edits, call `heartbeat(agent)` before the lease expires. The default is 600 seconds. Set `AGENTBOARD_LEASE_SECONDS` or override it with `agentboard serve --lease-seconds N`. Both `agentboard status` and `/api/snapshot` show each agent's UTC `last_seen` and whether it is stale. Agents in older stores get one lease period on their first writable open after upgrade.

`take_next(agent)` reclaims stale work before scheduling. Once an owner has been idle longer than its lease, its in-progress tasks return to the unassigned backlog and its file claims are released. Completed tasks keep their assignments. To run the same cleanup explicitly, call `reclaim_stale()` for all owners or `reclaim_stale(agent="name")` for one. The activity feed records the previous owner, idle time, task IDs and released paths. A pickup includes `reclaimed_from` and `idle_seconds` so the next agent can inspect partial work before continuing. A returning agent can call `take_next` for its next assignment.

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

## License

MIT. See [LICENSE](LICENSE).
