# E1 coordination backtest

Exact file locks reduced direct collisions from **3.26 to zero per eight-task schedule**. They still admitted 0.95 verified indirect collisions and 5.54 prerequisite violations per schedule. AgentBoard with dependencies and workers that waited on warnings eliminated both in this replay. Mean makespan rose from 10.59 ticks with locks to 14.15 with full coordination.

The newer half is the held-out evaluation. Each split contributes 192 unique tasks, 576 paired cases and 2,880 schedules. Seed and worker-count repetitions reuse the same historical commits. All five arms finish all eight tasks in every schedule.

## Historical sample

| Repository | Pinned release | Older task dates | Newer task dates | Held-out task pairs | Share a path | Verified indirect | Prerequisite edges |
|---|---|---|---|---:|---:|---:|---:|
| pallets/flask | [3.1.0](https://github.com/pallets/flask/commit/ab8149664182b662453a563161aa89013c806dc9) | 2022-04-24 – 2023-04-20 | 2023-04-25 – 2024-11-08 | 224 | 73 | 33 | 92 |
| encode/httpx | [0.28.1](https://github.com/encode/httpx/commit/26d48e0634e6ee9cdc0533996db289ce4b430177) | 2022-12-20 – 2023-10-25 | 2023-11-02 – 2024-11-22 | 224 | 55 | 31 | 49 |
| sindresorhus/ky | [v1.7.5](https://github.com/sindresorhus/ky/commit/f9a9f3889752d033f06335868fc44877fca04953) | 2019-06-07 – 2021-05-25 | 2021-06-10 – 2024-09-02 | 224 | 77 | 57 | 98 |
| Total | | | | 672 | 205 | 121 | 239 |

Each pinned tip supplies 288 first-parent diffs and the parent tree for the earliest diff. The first 32 commits supply context. The next 256 alternate eight tasks with eight later commits reserved for confirmation. Older and newer each get eight non-overlapping task windows per repository. All historical file types count. The held-out set includes 47 first-parent merge diffs and one empty diff, all from Flask. Releases, window width, seed count, prerequisite rule and warning response were fixed before held-out scoring. There was no parameter search.

Each eligible task pair has one published witness per category. All 121 held-out indirect witnesses are extracted imports, and 11 of those witnesses also appear in a later co-change. The older split has 69 indirect witnesses. Of these, 60 are extracted imports, six are inferred calls and three are resolved imports. The latter nine all have a confirming later SHA. Counts describe the retained witnesses and can include the same file pair across different tasks.

## Held-out results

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

Values are arithmetic means per eight-task schedule with 95% percentile intervals. Bare zeros abbreviate 0.00 [0.00, 0.00]. A pair can count once in each of the direct and indirect columns. A prerequisite edge can be violated even by a completely serial schedule run in reverse order. Pooled paired differences preserve the seed, durations, worker count, and historical window.

Across the 576 held-out schedules per arm, Git admitted 1,878 direct collisions, 1,054 verified indirect collisions and 3,929 prerequisite violations. Locks admitted 0, 549 and 3,192 respectively. Removing dependencies from full coordination admitted 3,041 violations. Ignoring warnings admitted 188 verified indirect collisions and saved 277 simulated ticks in total. These totals include repeated replays of each historical window.

## Older and newer comparison

| Split | Arm | Direct | Indirect | Order violations | Makespan | Idle | Tasks/tick |
|---|---|---:|---:|---:|---:|---:|---:|
| older | git | 3.77 | 1.06 | 6.74 | 8.35 | 3.35 | 1.04 |
| older | locks | 0.00 | 0.41 | 5.48 | 11.49 | 13.79 | 0.75 |
| older | full | 0.00 | 0.00 | 0.00 | 14.96 | 24.58 | 0.59 |
| older | no_deps | 0.00 | 0.00 | 5.43 | 11.99 | 15.33 | 0.73 |
| older | no_impact | 0.00 | 0.10 | 0.00 | 14.84 | 24.19 | 0.60 |
| newer | git | 3.26 | 1.83 | 6.82 | 8.23 | 3.43 | 1.05 |
| newer | locks | 0.00 | 0.95 | 5.54 | 10.59 | 11.26 | 0.83 |
| newer | full | 0.00 | 0.00 | 0.00 | 14.15 | 22.43 | 0.63 |
| newer | no_deps | 0.00 | 0.00 | 5.28 | 11.89 | 15.36 | 0.75 |
| newer | no_impact | 0.00 | 0.33 | 0.00 | 13.66 | 20.97 | 0.65 |

## Reading a raw case

Window files record ordered task SHAs, parent SHAs, exact files, 32 context commits and eight later confirmation commits. A task index starts at zero. Each direct or indirect pair has one witness. An indirect witness gives the edge direction, relation and confidence, plus a later SHA when available. The scheduler can see the historical snapshot, task declarations and declared prerequisites. Only the scorer sees the confirmation commits.

For each seed, the shuffled priority and per-task durations are reused at all three worker counts. Each trace row contains the worker number, acquisition tick, edit-start tick and finish tick, in task-index order. Editing occupies the half-open interval from start to finish. Finishing tasks release their claims before workers acquire new tasks at the same tick. The baseline schedulers use an uncoordinated queue or an exact-path lock set. All three AgentBoard arms run the production plan, acquisition, and completion transactions on the historical Relate graph. A warning wait consumes worker capacity and keeps claims live. The fixed board clock keeps leases valid throughout each replay. Idle equals worker count × makespan minus editing ticks. Throughput equals eight divided by makespan. Each estimates array contains the mean, lower bound and upper bound.

In Flask window 10, seed 2973260060 with two workers, the full arm spent seven worker-ticks waiting on warnings. Its makespan was 15 ticks and idle was nine worker-ticks. Ignoring warnings yielded 11 ticks and one idle worker-tick. Both runs had zero direct collisions, verified indirect collisions and order violations. [Raw case](docs/eval/coord/newer-flask-10.json)

## Interpretation

Workers declare all changed paths before any work, including paths introduced by future tasks in the window. Task order and co-change history supply proxy prerequisites. File locks can therefore prevent all modeled same-path overlap. One-hop graph warnings cover every indirect edge eligible for scoring, and obedient workers can serialize every such overlap. The observed quantities of interest are the frequency of these opportunities, the incremental effect of each policy, and the throughput it costs.

All declared paths are treated as edited throughout each synthetic duration. Different edits to one file can merge cleanly. A co-change within the next eight commits corroborates a static dependency but does not establish interference, and a genuine dependency can lack such a co-change. Unindexed assets, dynamic dispatch, graph changes during a window, human overrides, task discovery and rework can all change outcomes in practice. Makespan and idle measure simulated work and exclude scheduler CPU, Git merge time and network latency.

Confidence intervals use 2,000 deterministic percentile bootstrap draws. Within a window, sampling units are whole seeds with all three worker counts. Across windows, units are whole windows with all seeds and worker counts, stratified by repository in pooled results. Neighboring blocks share code and history. With eight held-out windows per repository these intervals describe a small historical sample. They do not establish a population rate for all coding agents or repositories.

## Reproduction

From the worktree root, use Python 3.12+ in a virtual environment with Git and public GitHub access.

```bash
python -m pip install -c docs/eval/coord-constraints.txt -e . && agentboard eval coord
agentboard eval coord --split older
agentboard eval coord --fast --output /tmp/agentboard-coord-fast
git diff --exit-code -- docs/eval/coord
```

The held-out command took 9 min 4 s here, including fetch and indexing. The fast command took 55 s. Installation is additional. Runs used Python 3.12.16, Relate 1.5.0 and tree-sitter 0.26.1 on Linux ARM64. The older and newer runs shared the machine. [Newer summary](docs/eval/coord/newer-summary.json) · [Older summary](docs/eval/coord/older-summary.json)
