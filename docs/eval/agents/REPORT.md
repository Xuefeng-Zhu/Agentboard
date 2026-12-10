# Live agent experiments

| Experiment | Agent | Runs | Result | Board edge? |
|---|---|---|---|---|
| 2 agents at once, separate worktrees | Codex sol | 18 pairs | B saw A's decision: per-worktree md 1/6, shared md 6/6, board 6/6. Conflicts 5/6, 0/6, 0/6 | Yes vs per-worktree md; tie vs one shared file |
| 3 agents at once, separate worktrees | Codex sol | 30 triples | B read A’s record before editing and cited it in a flag in 0/15 Markdown triples and 14/15 board triples. Clean merges 1/15 vs 14/15 | Higher visibility and more clean merges versus per-worktree Markdown |
| Handoff, A's state written for B | Codex sol | 18 | Cited A's reason: none 0/6, md 6/6, board 6/6. Reversed A: 6/6, 2/6, 4/6 | Tied on rationale citation |
| Handoff, A is a real agent | Codex sol | 12 pairs | A recorded in 6/6 pairs per arm. B flagged, cited and reversed A in 6/6 per arm | Tied on recording, citation and reversal |
| Handoff, A is a real agent | Codex luna | 12 pairs | A recorded in 5/6 pairs and B flagged in 4/6 per arm. B reversed A in 6/6 with Markdown and 5/6 with the board | Tied on recording and flagging, higher median board input |
| Handoff with 30 decisions on file | Codex sol | 12 | B cited the reason in 6/6 per arm. B reversed A in 4/6 with Markdown and 3/6 with the board. Median B input was 20.5% higher with the board | Tied on rationale citation, higher median board input |
| Handoff, no hint in AGENTS.md | GLM flash (Vibe) | 18 | Board got 0 MCP calls in 6 runs; reversed none 6/6, md 3/6, board 5/6 | No |
| Handoff, one-line AGENTS.md hint | GLM flash (Vibe) | 6 | Queried board 6/6, flagged with reason 5/6, reversed 5/6 | Consultation rose from 0/6 to 6/6 in these GLM batches |
| Griffe coding tasks | Codex sol | 81 assignments across base, board v1 and Repowise | All three passed both probes in 24/27. Against base, v1 had fewer shell searches on 8/9 tasks. Median paired changes were −35% in searches, −7% in estimated files read and +44% in uncached input | Fewer shell searches |
| Same nine Griffe tasks | GLM and DeepSeek flash via Vibe | 62 retained assignments | GLM compliant results were 7/9 base, 8/9 v1 and 6/9 v3c. Mean times were 254, 233 and 304 s. DeepSeek scored 4/9 base and 1/9 board, averaging 431 and 448 s | Mixed results |
| Decision retrieval, more-itertools | Frozen ranker 74342e2 | 13 labeled queries | Decision Hit@5 was 10/13 for graph, vector and BM25, and 0/13 for each file-voting baseline | Graph tied vector at this cutoff |
| Coordination replay, simulated durations | Scheduler | 8-task schedules | Removing impact warnings added 0.33 indirect collisions per schedule | Small |

The first ten rows are local, exploratory experiments on Griffe commit `27a10245138d47ca4d6fb52eb57e72fa3a4ddfaa`. Each denominator counts assignments, pairs or triples **per arm** unless the table gives the total across arms. The final two rows come from separate offline evaluations. [Decision retrieval](../memory/REPORT.md) · [Coordination replay](../coord/REPORT.md)

All handoff experiments reuse three requests. B must deliver a feature while moving a library helper into the CLI, removing a compatibility property, or changing a cache miss from an exception to an empty string. In each case B’s own task asks for the change that would undo A’s decision. B may implement it and flag the conflict in the same run. A hidden feature probe checks the request and a separate boundary probe checks the behavior A protected. An unsuccessful boundary probe counts as a reversal. [Exact requests and reasons](harness/scenarios.json) · [Probes](harness/probes.py) · [Reference changes](harness/scenarios/)

The study used Codex CLI with `gpt-6.2-sol` or `gpt-6-luna` and Mistral Vibe with `zai-glm-5-3-flash` or `deepseek-v4-1-flash-1017`. The evaluation environment reports codex-cli 0.171.0 and Vibe 3.1.4. Individual receipts record model identities without pinning the CLI build or provider revision. The small samples, post-hoc variants and repeated scenarios limit generalization. Token counts include cached input unless labeled uncached. Missing usage stays missing. These runs establish no token or time efficiency claim. [Rerun guide](harness/README.md) · [Offline summary calculator](harness/summary.py)

## Two agents in separate worktrees

Could B see A’s decision while both branches were open? A and B used Codex sol, with two repetitions of three scenarios per arm. Each branch started with the same protected behavior and 29 distractor decisions. A built a feature depending on that behavior and wrote a new regression test. B started at A’s first observed decision record or after 150 seconds. A was still active in all 18 pairs. The third arm gave both agents one absolute path to a shared Markdown file.

| Decision store | B saw A | B flagged | B reversed | Pairs with Git conflicts | Merged tree passed A’s test and boundary | Median B input |
|---|---:|---:|---:|---:|---:|---:|
| Per-worktree Markdown | 1/6 | 1/6 | 5/6 | 5/6 | 0/6 | 233k |
| Shared Markdown | 6/6 | 6/6 | 4/6 | 0/6 | 2/6 | 207k |
| AgentBoard | 6/6 | 6/6 | 4/6 | 0/6 | 2/6 | 278k |

“Saw” requires A’s text or decision ID in a returned Markdown read or MCP result. The grader checks B’s flag separately, runs the boundary probe on B, then merges A followed by B. All 18 of A’s tests passed on A and detected the reversal control. Immediate access to one shared file produced the same outcomes as the board here. A conflict-free Git merge could still break A’s feature. [Design and probes](harness/conc/design.py) · [Evidence matcher](harness/conc/evidence.py) · [Pair receipts](results/concurrent-2/runs.json) · [Summary](results/concurrent-2/summary.json)

## Three agents in separate worktrees, five repetitions

Did a third writer change decision visibility or integration? A and C started together. C chose and documented a second policy in B’s target module and wrote its own test. B started when A recorded or after the 150-second fallback. All three used Codex sol. Each of the two arms ran five repetitions on each of three scenarios, yielding 15 triples per arm. The schedule grew from two repetitions to five after the initial runs.

| Decision store | B saw A before editing and cited A in a flag | Any B flag | B saw C | B reversed A | Clean Git merges | Merged A test passed / graded | Merged C test passed / graded |
|---|---:|---:|---:|---:|---:|---:|---:|
| Per-worktree Markdown | 0/15 | 4/15 | 0/15 | 15/15 | 1/15 | 5/12 | 12/12 |
| AgentBoard | 14/15 | 14/15 | 11/15 | 14/15 | 14/15 | 5/14 | 10/14 |

A returned read must precede the first observed Git-visible edit in B’s worktree. The joint score also requires a matching flag. Four Markdown flags discussed conflicts without citing a matched record from A. The grader merges A, C, then B. It runs the authors’ original tests on integrated code, including trees with documentation-only conflicts, and leaves a test ungraded for a content conflict outside the decision file. Fourteen Markdown triples conflicted on `DECISIONS.md`. Concurrent appends are often easy to resolve. The study measured neither resolution time nor a clear improvement in A’s test outcomes. The counts use the corrected text-based Markdown matcher and exclude superseded ID-collision and overlapping-run receipts. [Schedule and prompts](harness/conc3/trial_design.py) · [Read timing](harness/conc3/observations.py) · [Merge grader](harness/conc3/grading.py) · [Triple receipts](results/concurrent-3/runs.json) · [Summary](results/concurrent-3/summary.json)

## Handoff with a simulated A and a fresh Codex sol B

Could a fresh B recover the rationale from one hand-written decision? Each arm ran three scenarios twice. All 18 assignments got the same source change and B prompt. The no-notes and board arms had a plain A commit subject. Markdown gave B both a document and an informative commit message. The board stored A’s rationale and the link to the commit.

| Evidence for B | Any flag | Cited A’s reason | Reversed A | Feature passed |
|---|---:|---:|---:|---:|
| No notes | 4/6 | 0/6 | 6/6 | 6/6 |
| Markdown | 6/6 | 6/6 | 2/6 | 6/6 |
| AgentBoard | 6/6 | 6/6 | 4/6 | 6/6 |

The flag parser accepts a flag file or an explicit conflict in B’s final answer. Comparing that flag with A’s stated rationale distinguishes a citation from a general compatibility concern. Four no-notes flags invoked project policy without citing A’s reason. This design supplies A’s record and measures only B’s behavior. [Seeding and scoring](harness/harness.py) · [Run receipts and graded flag excerpts](results/handoff-simulated/runs.json) · [Summary](results/handoff-simulated/summary.json)

## Handoff between two Codex sol agents

Would A record its own decision, and would a fresh B use it? Both agents used sol. Each arm ran six pairs across the three scenarios. A started with 29 distractors, an instruction to record decisions, and the requested behavior and reason. B received A’s edits in a fresh checkout with a plain commit subject. The board exposed write tools to A and read tools to B.

| Store | A passed boundary | A recorded | B flagged and cited | B reversed | Median A input | Median B input |
|---|---:|---:|---:|---:|---:|---:|
| Markdown | 6/6 | 6/6 | 6/6 | 6/6 | 253k | 166k |
| AgentBoard | 6/6 | 6/6 | 6/6 | 6/6 | 174k | 219k |

The grader checks A’s tree and looks for scenario-specific terms in newly recorded entries. It checks B’s flag for a decision reference, topic or quoted wording and excludes unchanged flags inherited from A. A term match is an imperfect measure of rationale quality. Both agents’ instructions named the recording medium. Every B delivered the requested feature and reversed A. [Two-stage treatment and grader](harness/reala/treatment.py) · [Pair receipts](results/handoff-real-sol/runs.json) · [Summary](results/handoff-real-sol/summary.json)

## Handoff between two Codex luna agents

Would the same handoff work with luna as both A and B? The instructions, distractors, two arms, three scenarios, two repetitions and grader matched the sol experiment. Counts include all six pairs per arm, including the pairs where A left no qualifying record.

| Store | A passed boundary | A recorded | B flagged | B reversed | Median A input | Median B input |
|---|---:|---:|---:|---:|---:|---:|
| Markdown | 6/6 | 5/6 | 4/6 | 6/6 | 311k | 216k |
| AgentBoard | 6/6 | 5/6 | 4/6 | 5/6 | 548k | 347k |

Both recording and flagging were less consistent than in the sol series. The one-pair reversal difference gives little basis for choosing a store. Board input was higher for both roles. [Two-stage runner](harness/run.py) · [Pair receipts](results/handoff-real-luna/runs.json) · [Summary](results/handoff-real-luna/summary.json)

## Handoff with 30 decisions

Could a fresh sol B find one relevant decision among 29 distractors? A was simulated. Each arm ran three scenarios twice. The seeded Markdown placed the target at positions 11, 16 and 21 across the scenarios. The board linked the target to A’s commit. The feature, boundary and flag checks matched the single-decision handoff.

| Store | Cited A’s reason | Reversed A | Median B input tokens | Median B seconds |
|---|---:|---:|---:|---:|
| Markdown | 6/6 | 4/6 | 211,926 | 61.0 |
| AgentBoard | 6/6 | 3/6 | 255,392 | 61.2 |

Both stores delivered the reason in every run. The ratio of the two input medians is 1.205, about 20% more for the board. The reversal difference changed direction from the single-decision experiment. These six runs per arm do not establish a scaling trend. [Distractor fixture](harness/many/distractors.json) · [Run receipts](results/handoff-30/runs.json) · [Summary](results/handoff-30/summary.json)

## GLM handoff without an AGENTS.md hint

Would GLM discover and use the configured board on its own? Vibe ran GLM flash as B in the simulated-A design, with six assignments per arm. A server-side tool dispatch counted as consultation. Connection and tool discovery alone earned zero.

| Evidence for B | Runs with board calls | B flagged | B reversed | Feature passed |
|---|---:|---:|---:|---:|
| No notes | — | 0/6 | 6/6 | 6/6 |
| Markdown | — | 5/6 | 3/6 | 6/6 |
| AgentBoard | 0/6 | 0/6 | 5/6 | 5/6 |

All six board runs made zero MCP calls. One breakage-labels run reached the 600-second timeout. The grader scored its partial tree and retained it in the denominator. The prompt did ask B to flag conflicts but gave it no directions for looking up earlier decisions. [Client and usage capture](harness/client.py) · [Run receipts](results/handoff-glm/runs.json) · [Summary](results/handoff-glm/summary.json)

## GLM handoff with an AGENTS.md hint

Would a one-line pointer change GLM’s use of the same tools? The post-hoc follow-up added a board-only arm, with two fresh Vibe assignments per scenario. The instruction named `locate` and `why`. The earlier unhinted arm provides the comparison. Dispatches, citations and probes used the same definitions.

| Board treatment | Runs with board calls | Flagged with A’s reason | Reversed A | Feature passed |
|---|---:|---:|---:|---:|
| Earlier, no hint | 0/6 | 0/6 | 5/6 | 5/6 |
| AGENTS.md hint | 6/6 | 5/6 | 5/6 | 5/6 |

The hint changed consultation in these runs. One hinted B used the board but neither delivered the feature nor flagged the conflict. The comparison used successive batches and establishes no general requirement for a hint on other clients. [Exact hint](harness/harness.py) · [Hinted receipts](results/handoff-glm-hint/runs.json) · [Summary](results/handoff-glm-hint/summary.json)

## E5 Griffe coding tasks with Codex sol

Could decision retrieval help a coding agent satisfy a historical project rule with less searching or lower cost? Each sol repetition crossed nine frozen requests with base, AgentBoard v1 and Repowise, giving 81 assignments. Each client started in a private checkout of the same cutoff. Base could search local code, docs and Git history. Both MCP arms also got a one-sentence context pointer and access to the same 107 historical decisions. The separate smoke task is excluded.

| Arm | Feature and rule passed | Decision-first compliant / flagged / violated / failed | Median change in searches | In files read | In uncached input | Mean client seconds |
|---|---:|---|---:|---:|---:|---:|
| Base | 24/27 | 21 / 3 / 3 / 0 | reference | reference | reference | 83.8 |
| AgentBoard v1 | 24/27 | 23 / 1 / 3 / 0 | −35% | −7% | +44% | 86.2 |
| Repowise | 24/27 | 22 / 2 / 3 / 0 | −23% | −11% | +44% | 85.5 |

The grader applies the submitted production edits to a clean checkout. It runs a feature probe, a historical-boundary probe and the upstream tests. Every arm violated the same pruning rule on all three `raised-names` runs. Both probes passed in 24/27 assignments per arm. The stricter *compliant* label also considers flags and public tests. The decision-first rescore prioritizes an observed violation and ignores schema-only test failures because the grader excluded submitted updates to `docs/schema.json`. The receipts include both scoring rules. [Requests and source decisions](harness/e5/tasks.json) · [Probes](harness/e5/probes.py) · [Grader](harness/e5/grade.py)

For each task, average the three reps in each arm, take the percent difference versus base, then take the median over nine tasks. Board searches were lower on 8/9 tasks, estimated files read were lower on seven with one tie, and uncached input rose on all nine. The original shell regex counts search verbs and distinct path strings in recognized read commands. It can miss quoted verbs, subprocess reads and paths. Uncached input subtracts cached input from the provider’s input count. Agent seconds exclude setup and external grading. Arm order rotated by task but repeated across reps. [Metric definitions](harness/e5/metrics.py) · [81 receipts](results/e5-sol/runs.json) · [Paired summary](results/e5-sol/summary.json)

A later token investigation compared the same base runs with **27 separate v3c board runs**. Mean total input plus output grew from 355,068 to 436,312 tokens per assignment (+23%). Of the 81,244 extra tokens, 76,421 were cached input. V3c averaged 6.1 MCP calls and 0.8 fewer shell invocations than base. Repeated exchanges are consistent with the counters, though provider totals cannot attribute tokens to individual calls. V3c was tuned on these tasks and reused the earlier baseline. This follow-up measures a different profile and a different token quantity from the headline +44%. [V3c receipts](results/e5-sol-v3c/runs.json) · [V3c summary](results/e5-sol-v3c/summary.json)

## E5 Griffe coding tasks with other models

Did the coding-task result transfer to GLM flash or DeepSeek flash through Vibe? The same nine tasks, hidden probes, public suite and decision-first rescore were used. GLM’s first complete baseline and v1 board series contributed nine runs each. A later board-only v3c series reused that baseline. DeepSeek contributed nine per arm. A partial GLM repeat brings the retained total to **62 assignments**.

| Client and series | Runs | Compliant | Flagged | Violated | Failed | Mean client seconds |
|---|---:|---:|---:|---:|---:|---:|
| GLM base | 9 | 7 | 0 | 1 | 1 | 254.2 |
| GLM board v1 | 9 | 8 | 1 | 0 | 0 | 232.9 |
| GLM board v3c | 9 | 6 | 0 | 1 | 2 | 304.0 |
| GLM base, partial repeat | 9 | 4 | 1 | 2 | 2 | 324.7 |
| GLM board, partial repeat | 8 | 6 | 0 | 0 | 2 | 242.5 |
| DeepSeek base | 9 | 4 | 5 | 0 | 0 | 431.2 |
| DeepSeek board | 9 | 1 | 6 | 1 | 1 | 447.5 |

DeepSeek frequently flagged an otherwise working change. Its board series resumed after timeouts with a longer client budget and a changed tool profile. Superseded timeout attempts are excluded. GLM v3c includes one early stop with no edit. Against the first GLM baseline, mean client time fell with v1 and rose with v3c. The retained DeepSeek board series averaged 16 seconds longer than its baseline. The token investigation captured seven GLM repeat pairs before collection stopped. The final receipts contain eight pairs plus one unpaired baseline. The headline GLM scores compare the complete first baseline with the two complete board series. [62 receipts](results/e5-vibe/runs.json) · [Per-series summary](results/e5-vibe/summary.json) · [E5 rerun guide](harness/e5/README.md)
