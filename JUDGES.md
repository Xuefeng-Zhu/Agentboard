# AgentBoard judge’s guide

AgentBoard gives parallel coding agents a shared Relate graph so the reason behind a decision reaches the next agent across files and Git worktrees.

## Check the evidence with stock Relate (1 minute)

From a fresh checkout with the stock [Relate 1.5.0 CLI](https://github.com/relatedb/relate/releases/tag/v1.5.0) on PATH, query the committed LinkShelf checkpoint directly. Use its normal open for this first command. Git omits the process markers that a read-only open requires, so Relate creates those and a local write-ahead log.

```bash
relate --csv -d demo/day2/board \
  "MATCH (a:File {path:'linkshelf/api.py'})-[:IMPORTS]->(s:File)<-[:ABOUT]-(d:Decision {id:'D-1298acfa'})
   RETURN a.path AS importer, s.path AS imported, d.id AS decision"
```

```text
importer,imported,decision
linkshelf/api.py,linkshelf/store.py,D-1298acfa
```

With AgentBoard installed as below, read the same checkpoint from the API author’s perspective. At the default depth of 0, the storage decision ID appears in the API rationale. Excerpts from the two commands follow.

```bash
agentboard why linkshelf/api.py --db demo/day2/board
```

```text
D-28da57ee (antigravity, active)  GET /bookmarks?tag=TAG filters by tag and combines with ?q=QUERY
  Building on D-b6994e22, D-d21730f7, and D-1298acfa: _Handler.do_GET parses optional q and tag query parameters from /bookmarks. Non-blank q calls store.search(query, tag=tag); blank/omitted q calls store.list(tag=tag). Empty or missing tag returns unfiltered results; response remains 200 JSON array of {id,url,title,tags,created_at} in insertion order.
```

Depth 1 follows the resolved import to `linkshelf/store.py` and adds the storage author’s decision and rationale as a result in their own right.

```bash
agentboard why linkshelf/api.py --depth 1 --db demo/day2/board
```

```text
D-1298acfa on linkshelf/store.py (dependency, 1 hop)  BookmarkStore.list(tag=None) and search(query, tag=None) filter by exact stripped tag
  Building on D-35ea096c and D-d21730f7: BookmarkStore.list(tag=None) strips tag and returns bookmarks in insertion order whose tags list contains that exact tag; None or blank tag returns all bookmarks. BookmarkStore.search(query, tag=None) also accepts optional tag and delegates to self.list(tag=tag) so T-9 can combine ?tag= and ?q= cleanly.
  linkshelf/api.py —IMPORTS [RESOLVED · import-path]→ linkshelf/store.py
```

## Run it (2 minutes)

Use Git and Python 3.12+. The scripted demo connects three MCP clients to a temporary board. Playwright and Chromium exercise the dashboard tests.

```bash
git clone https://github.com/Xuefeng-Zhu/Agentboard.git
cd Agentboard
python -m venv .venv
source .venv/bin/activate
python -m pip install -e .
python -m pip install pytest playwright
python -m playwright install chromium
python scripts/demo.py
python scripts/verify_demo_claims.py
python -m pytest -q
```

In a Linux ARM64 checkout with Python 3.12.16 and cached Chromium, all three demo clients connected, the verifier found 13 task-linked commits, and pytest passed all 137 tests. Setup time depends on network and browser downloads.

## Where each claim is proved

| Claim | Proof |
|---|---|
| Two agents, six pairs per arm. B saw A’s decision in 1/6 with per-worktree Markdown, 6/6 with one shared file and 6/6 with the board. Merge conflicts were 5/6, 0/6 and 0/6 respectively. | [Pair receipts](docs/eval/agents/results/concurrent-2/runs.json) |
| Three agents, 15 triples per arm. With per-worktree Markdown and the board respectively, B read A’s decision before editing and cited it in a flag in 0/15 and 14/15. Clean merges were 1/15 and 14/15. B still reversed A in 15/15 and 14/15. | [Triple receipts](docs/eval/agents/results/concurrent-3/runs.json) |
| Fresh Codex handoff with A’s decision supplied. B cited A’s reason in 0/6 with no notes, 6/6 with Markdown and 6/6 with the board. Reversals were 6/6, 2/6 and 4/6. | [Handoff flags and grades](docs/eval/agents/results/handoff-simulated/runs.json) |
| With a one-line recording instruction, Codex sol A recorded in 6/6 per arm. B flagged and reversed A in 6/6 per arm. With luna, A recorded in 5/6 and B flagged in 4/6 per arm. | [Sol pairs](docs/eval/agents/results/handoff-real-sol/runs.json) · [Luna pairs](docs/eval/agents/results/handoff-real-luna/runs.json) |
| At 30 decisions both stores delivered the reason in 6/6 handoffs. Median B input was 211,926 tokens for Markdown and 255,392 for the board (+20.5%, including cached input). | [Token medians and reversals](docs/eval/agents/results/handoff-30/summary.json) |
| GLM called the board in 0/6 unhinted handoffs. With a one-line lookup hint it called in 6/6, cited the reason in 5/6 and reversed A in 5/6. | [Without hint](docs/eval/agents/results/handoff-glm/summary.json) · [With hint](docs/eval/agents/results/handoff-glm-hint/summary.json) |
| Nine Griffe tasks, 81 Codex assignments. Against baseline, v1 had fewer detected shell searches on 8/9 tasks. Median paired changes were −35% in searches, −7% in estimated files read and +44% in uncached input. Base, v1 and Repowise each passed both probes in 24/27. | [Per-task comparisons](docs/eval/agents/results/e5-sol/summary.json) |
| On the same tasks, GLM scored compliant on 7/9 baseline and 8/9 or 6/9 across two complete board series. GLM v1 was faster on average (233 s against 254 s baseline), v3c slower (304 s). DeepSeek scored 4/9 baseline and 1/9 board. | [Grades and timings by series](docs/eval/agents/results/e5-vibe/summary.json) |
| Held-out coordination replay. 192 Flask, HTTPX and Ky commits in 24 windows yielded 576 paired cases and 2,880 schedules. Locks cut mean direct collisions from 3.26 to zero. Full coordination took 14.15 simulated ticks against 10.59 with locks. | [Held-out counts and means](docs/eval/coord/newer-summary.json) |
| Per eight-task schedule, removing prerequisites added 5.28 order violations. Removing impact warnings added 0.33 verified indirect collisions. | [Paired differences](docs/eval/coord/newer-summary.json) |
| In the frozen benchmark (74342e2), top-five decision recall on independent more-itertools queries was 10/13 for graph, vector, previous full and BM25, and 0/13 for frequency, grep and recency voting. Pooled across three repos, graph found 37/44, frequency 25/44 and grep 22/44. Removing the import hop changed 0/44 hit outcomes. | [Independent rankings](docs/eval/memory/more-itertools.json) · [Pooled and paired scores](docs/eval/memory/summary.json) |
| LinkShelf day one and day two respectively completed 7 and 5 tasks, linked 8 and 5 distinct commits and added 7 and 5 decisions in 713 and 720 seconds. One setup commit sits outside the task counts. | [Checkpoint](demo/day2/board/graph.json) · [Git log](demo/day2/commits.txt) · [Launcher times](demo/day2/timing.json) |
| Four of five day-two rationales name day-one decisions. The test decision names only day-two IDs. The graph records one explicit day-one supersession and 36 dependent files and symbols for the storage module. | [Day-two graph](demo/day2/board/graph.json) · [Verifier](scripts/verify_demo_claims.py) |
| Earlier run 8 finished seven tasks and recorded four decisions. Its board captured six of seven distinct task revisions, missing `6693e33`. | [Run-8 board](demo/realrun/board/graph.json) · [Git log](demo/realrun/commits.txt) |
| A second agent’s overlapping file claim is refused in full. The holder keeps its claim, and the losing agent acquires none of the requested files. | [Atomic refusal and uniqueness tests](tests/test_store.py#L13) |
| The scheduler checks prerequisites and claims the selected task’s files together. Expired leases allow another agent to take over. | [Scheduling and rollback tests](tests/test_take_next.py) · [Lease tests](tests/test_leases.py) |
| Declaring a missing interface field exposes a conflict to both tasks. Providing the field clears it. | [Contract mismatch and resolution](tests/test_contracts.py#L23) |
| Code lookup finds symbols and decisions. Impact and path queries return the imports or calls connecting files, with active claims along the route. | [Locate and outline tests](tests/test_v3_tools.py) · [Code graph tests](tests/test_codegraph.py) |
| The Git hook links commits to tasks and catches up on missed commits. The dashboard shows decisions, tasks and who holds a claim. | [Hook tests](tests/test_hooks.py) · [Dashboard tests](tests/test_dashboard.py) |

## Limits

The live comparisons are local, post-hoc, small samples, mostly Codex. A shared Markdown file tied the board for rationale citation in a shared-checkout handoff and for visibility and clean merges when two worktrees could reach one absolute path. In the 30-decision handoff, median input for B was 20.5% higher with the board, including cached input. We make no efficiency claim. The replays measure simulated schedules and retrieval of earlier edits. Only more-itertools was independent in the memory benchmark.

## What the receipts can establish

- The Griffe receipts include provider token totals and individual call names. They support comparisons of input and output totals. They do not break out the token cost of each tool response.
- Mean shell invocations plus MCP calls per Griffe assignment were 10.11 for baseline, 17.30 for board v1 and 15.41 for board v3c. [Baseline and v1](docs/eval/agents/results/e5-sol/runs.json) · [v3c](docs/eval/agents/results/e5-sol-v3c/runs.json)
- Rebuilding a historical LinkShelf checkout from its commits needs the Git objects. The repository ships the commit log, seed scripts, prompts and board checkpoint. [Day-two artifacts](demo/day2/)
