# E2 decision-memory backtest

**Held-out file retrieval.** AgentBoard full found a changed path in the top five on 55/80 commits (68.8%), with MRR 0.585 and macro Recall@5 of 45.5%. Grep hit 49/80, BM25 hit 54/80, and vector only hit 56/80. Full and grep both hit on 37 cases, only full hit on 18, only grep hit on 12, and neither hit on 13. Removing import impact left file Hit@5 unchanged. Full had 1/MRR of 1.71 against grep's 2.37. On the 70 lists with any hit for each method, the actual mean first-hit positions were 3.77 and 6.31.

**Held-out prior decisions.** Full returned a qualifying commit in the first five on 14/31 queries (45.2%), with MRR 0.304. It reached 24/31 at ten. The most-frequent-files baseline with file-to-commit voting hit 25/31 at five. The raw data support useful file suggestions here and show substantially weaker retrieval of earlier rationale than this simple baseline.

## Data and method

The offline command replays 120 first-parent changes per project. Positions 1–40 warm the board, 41–80 form the older development split, and 81–120 are held out. Within each split the ranking sees only the parent snapshot and prefix of decisions. The code and weights were frozen in commit `c81c7a0` before running the newer histories. There was no tuning sweep or model selection. The full commit message serves as the query. Ground truth is every changed path in the first-parent diff. The older split scored 79/80 queries after one empty Flask merge diff. All 80 newer messages and diffs qualified.

| Repository ending revision | Held-out dates | File cases | Changed path instances | Absent in parent | Queries with a relevant decision | Positive pairs |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Flask 3.1.0, `ab81496` | 2024-05-06 to 2024-11-13 | 40 | 179 | 11 | 10 | 20 |
| HTTPX 0.28.1, `26d48e0` | 2024-08-27 to 2024-12-06 | 40 | 129 | 2 | 21 | 99 |
| Pooled | | 80 | 308 | 13 | 31 | 119 |

Relevance requires a shared touched path and either a unique 7–40 digit hexadecimal commit reference or a shared changed, path-qualified Python function. All held-out positives came from changed functions. For example, Flask's `7b21d43` configures trusted hosts. The full arm ranked `10bdf61` first for that query. Both commits changed `src/flask/app.py::Flask.create_url_adapter`. File overlap alone is insufficient for a label. Commit messages, path vocabularies and full per-case rankings are included. [Raw results](docs/eval/memory/)

## Results

Each Hit@5 numerator counts queries. Hit@10 is the fraction with a hit, and Recall@5 is averaged across queries. MRR includes every emitted position, with a zero for a miss. Pooled metrics weight queries equally. Prior-decision metrics condition on at least one positive in visible history.

### Pooled · files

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

### Pooled · decisions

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

### Flask · files

| Arm | Hit@5 | Hit@10 | Recall@5 | MRR | 1/MRR |
| --- | ---: | ---: | ---: | ---: | ---: |
| AgentBoard full | 32/40 | 87.5% | 51.4% | 0.688 | 1.45 |
| Vector only | 31/40 | 82.5% | 51.2% | 0.626 | 1.60 |
| No impact hop | 32/40 | 87.5% | 51.6% | 0.688 | 1.45 |
| No vector | 25/40 | 75.0% | 45.5% | 0.574 | 1.74 |
| Grep | 25/40 | 67.5% | 37.4% | 0.457 | 2.19 |
| Most recent | 19/40 | 77.5% | 22.8% | 0.432 | 2.31 |
| Most frequent | 28/40 | 85.0% | 40.9% | 0.433 | 2.31 |
| BM25 | 29/40 | 77.5% | 45.5% | 0.571 | 1.75 |

### Flask · decisions

| Arm | Hit@5 | Hit@10 | Recall@5 | MRR |
| --- | ---: | ---: | ---: | ---: |
| AgentBoard full | 4/10 | 80.0% | 30.0% | 0.274 |
| Vector only | 5/10 | 50.0% | 35.0% | 0.245 |
| No impact hop | 4/10 | 70.0% | 30.0% | 0.273 |
| No vector | 1/10 | 50.0% | 10.0% | 0.100 |
| Grep | 7/10 | 100.0% | 56.7% | 0.429 |
| Most recent | 6/10 | 70.0% | 34.2% | 0.315 |
| Most frequent | 6/10 | 60.0% | 35.8% | 0.607 |
| BM25 | 0/10 | 10.0% | 0.0% | 0.010 |

### HTTPX · files

| Arm | Hit@5 | Hit@10 | Recall@5 | MRR | 1/MRR |
| --- | ---: | ---: | ---: | ---: | ---: |
| AgentBoard full | 23/40 | 70.0% | 39.6% | 0.482 | 2.07 |
| Vector only | 25/40 | 65.0% | 40.7% | 0.474 | 2.11 |
| No impact hop | 23/40 | 70.0% | 42.3% | 0.485 | 2.06 |
| No vector | 27/40 | 67.5% | 45.2% | 0.466 | 2.14 |
| Grep | 24/40 | 80.0% | 39.0% | 0.388 | 2.58 |
| Most recent | 19/40 | 65.0% | 28.5% | 0.364 | 2.75 |
| Most frequent | 25/40 | 72.5% | 39.0% | 0.418 | 2.39 |
| BM25 | 25/40 | 65.0% | 47.3% | 0.510 | 1.96 |

### HTTPX · decisions

| Arm | Hit@5 | Hit@10 | Recall@5 | MRR |
| --- | ---: | ---: | ---: | ---: |
| AgentBoard full | 10/21 | 76.2% | 12.7% | 0.318 |
| Vector only | 7/21 | 52.4% | 7.3% | 0.253 |
| No impact hop | 11/21 | 81.0% | 17.4% | 0.311 |
| No vector | 13/21 | 90.5% | 31.7% | 0.376 |
| Grep | 15/21 | 95.2% | 39.5% | 0.538 |
| Most recent | 12/21 | 81.0% | 27.0% | 0.338 |
| Most frequent | 19/21 | 90.5% | 51.7% | 0.607 |
| BM25 | 9/21 | 57.1% | 14.8% | 0.421 |

## Reproduction and verification

After installing this checkout, run the full backtest with `agentboard eval memory`. Run `agentboard eval memory --fast` for the first five newer Flask queries with identical history and `agentboard eval memory --split older` for development data. The CLI reads the pinned Git packs, rebuilds both boards in temporary storage, enforces native Relate SEARCH with the offline HashEmbedder, and writes complete JSON. [Commands and ranker definitions](README.md#evaluation)

The fast run took 32 seconds and reproduced the first five full Flask cases, including all eight rankings. The older split took 91 seconds. Two full executions took 136 s and 145 s on this host and produced byte-identical per-repo and pooled JSON with different Python hash seeds. An independent check against separate Git clones verified every newer parent, query, changed-path set and predicted file's presence in the parent. Every suggested decision preceded its query. Recomputing the metrics from the exported ranks reproduced each published score.

The suite passed 102 tests with three dependency deprecation warnings. This host's Chromium installation uses a separate shared-library directory. The exact test invocation was

```sh
source /workspace/tools/ab-env.sh
export NO_PROXY=127.0.0.1,localhost
export LD_LIBRARY_PATH="/workspace/tools/chromelibs/usr/lib/aarch64-linux-gnu${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
python -m pytest -q
```

## Limits

Two release windows mix maintenance, changelogs, tests and feature work. Messages can contain exact symbols or answer-like hints. Only paths present in the parent are candidates. All changed paths stay in the recall denominator, including additions. Function labels ignore trivia, ambiguous definitions and enclosing functions with nested definitions. They omit architectural relationships, cross-path renames and decisions outside the finite history. With 49/80 queries lacking a labeled prior, prior-decision performance describes a small subset. The reciprocal-MRR proxy is a ranking statistic. Human or agent effort, causal gains, and token savings remain unmeasured.
