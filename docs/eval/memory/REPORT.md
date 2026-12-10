# E2b · Can the graph recover prior decisions?

**Independent result.** On more-itertools v10.5.0 the frozen graph ranker (74342e2) retrieved a qualifying prior decision in its first five on **10/13** labeled queries. Previous full, vector only and BM25 each also hit 10/13. The graph put a positive first on 9/13 versus 8/13 for each of those alternatives. Frequency, grep and recency voting each hit 0/13. Against each voting baseline the graph won 10 queries, lost zero and missed the same three (two-sided exact p = 0.00195). This establishes an advantage over file voting in this release window. It leaves the incremental Hit@5 benefit over message retrieval unproven on a new project.

**Original temporal holdouts.** On Flask and HTTPX the graph reached **27/31**, up from 14/31 for previous full. Frequent-file voting hit 25/31 and grep hit 22/31. The margin over frequency came entirely from two Flask queries (2 wins, 0 losses, p = 0.50). On HTTPX the graph and frequency hit exactly the same 19/21. At ten suggestions grep still led on the original pair, 30/31 versus 28/31 for the graph.

**All three repositories.** Decision Hit@5 was **37/44** for graph, 24/44 for previous full, 25/44 for frequency and 22/44 for grep. Of 120 file queries, 76 had no labeled prior. Removing the import hop changed none of the 44 decision Hit@5 outcomes. It reduced pooled Hit@3 from 37 to 36. The results support the combined ranker, with little measured contribution from import expansion at these cutoffs. Pooled file Hit@5 was 91/120 for both full versions and BM25, 92/120 for vector only, and 82/120 for grep.

A later replay at `754a4f4` hit 11/13 on the same more-itertools queries with or without the import hop. Vector and BM25 still hit 10/13. The tables below report the frozen benchmark.

## Freeze and evaluation protocol

The frozen product ranker, weights, evaluation arms, labels and splits are in commit `74342e2b729f656435272981e2df900740e8c0f2`. Commit `86d3b63` recorded that hash and the primary endpoint in this report before the first E2b evaluation of positions 81–120 in any repository. The earlier E2 temporal results on Flask and HTTPX were public. The independent repository, more-itertools v10.5.0, was pinned in `b01b516` before development scoring. Its older positions serve only as history for the repository holdout.

Development used positions 41–80 of Flask and HTTPX. One empty Flask diff left 79 file queries, of which 17 had a labeled prior decision (4 Flask and 13 HTTPX). The initial graph prototype tied frequent-file voting at Hit@5 (15/17). After adding symbol-name components and exposing all touch routes on importers, we compared three weights on the same development queries. The selection criterion was pooled decision Hit@5, then MRR. The metrics below are development scores.

| Graph weight relative to vector rank | Hit@1 | Hit@3 | Hit@5 | MRR |
| ---: | ---: | ---: | ---: | ---: |
| 0.5 | 3/17 | 14/17 | 15/17 | 0.468 |
| 1 | 9/17 | 15/17 | 15/17 | 0.698 |
| 2 (frozen) | 12/17 | 15/17 | 15/17 | 0.777 |

The primary endpoint is decision Hit@5 on more-itertools positions 81–120. The same positions on the two original repositories provide a temporal comparison with E2.

## Repositories and label coverage

All 120 newer positions had a query and a nonempty diff. The dates are committer dates at the ends of each scored block. The last column counts distinct positive query–prior pairs. All 137 pairs shared a changed Python function. None had a qualifying SHA reference.

| Repository and pinned revision | Scored dates | File queries | Changed path instances | Absent in parent | Decision queries | Positive pairs |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| more-itertools v10.5.0, `4998a25` | 2024-03-21 to 2024-09-05 | 40 | 82 | 0 | 13 | 18 |
| Flask 3.1.0, `ab81496` | 2024-05-06 to 2024-11-13 | 40 | 179 | 11 | 10 | 20 |
| HTTPX 0.28.1, `26d48e0` | 2024-08-27 to 2024-12-06 | 40 | 129 | 2 | 21 | 99 |
| All three | | 120 | 390 | 13 | 44 | 137 |

## Why the independent comparisons differ

On the 13 labeled more-itertools queries, frequent-file ranking put a changed path in its top five 13 times and grep did so 12 times. Turning those files into commit votes discarded much of that specificity. Frequency put the same historical commit, `5c1fb20`, first on all 13. The shared changed functions for all 18 positive pairs were concentrated in four files. A correct file therefore left many earlier commits to choose from. On all 40 file queries, both frequency and BM25 beat full, 37/40 versus 36/40.

Exactly two independent queries changed Hit@5 outcome between graph and previous full. On `8927b5c`, whose message names `sliding_window`, the graph placed prior `4b0fac9` second. Previous full placed it 41st and BM25 omitted it. Both commits changed the recipe and its test. On `35f8e41`, whose message names `all_equal`, the graph placed its first qualifying prior 23rd. Previous full and BM25 each found a positive first. Ten independent messages named functions that also appeared in the relevance evidence, giving lexical retrieval a strong signal. [Independent queries, labels and rankings](more-itertools.json)

## Held-out results

Each hit column gives the number of queries with at least one positive in the first 1, 3, 5 and 10 results, in that order. The column headers give the query denominators. R@5 is macro Recall@5. MRR uses the full returned list with zero for a miss. Each query counts equally in a pool.

### more-itertools · independent repository

| Retrieval arm | Decision hits @1 / 3 / 5 / 10 (of 13) | R@5 | MRR | File hits @1 / 3 / 5 / 10 (of 40) | R@5 | MRR |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Graph (product) | 9 / 10 / 10 / 10 | 76.9% | 0.741 | 18 / 32 / 36 / 40 | 77.6% | 0.646 |
| Previous full | 8 / 9 / 10 / 10 | 69.2% | 0.678 | 18 / 32 / 36 / 40 | 77.6% | 0.646 |
| Vector only | 8 / 9 / 10 / 10 | 69.2% | 0.673 | 18 / 31 / 36 / 38 | 77.8% | 0.638 |
| Graph without import hop | 9 / 10 / 10 / 10 | 76.9% | 0.740 | 18 / 32 / 36 / 40 | 77.6% | 0.646 |
| Previous without import hop | 8 / 9 / 10 / 10 | 69.2% | 0.678 | 19 / 32 / 36 / 40 | 78.5% | 0.659 |
| Previous without vectors | 2 / 8 / 9 / 9 | 57.7% | 0.408 | 19 / 27 / 35 / 39 | 73.3% | 0.608 |
| Grep + voting | 0 / 0 / 0 / 0 | 0.0% | 0.032 | 14 / 23 / 33 / 34 | 64.6% | 0.517 |
| BM25 | 8 / 9 / 10 / 10 | 65.4% | 0.660 | 24 / 32 / 37 / 37 | 82.6% | 0.722 |
| Most recent + voting | 0 / 0 / 0 / 0 | 0.0% | 0.030 | 18 / 29 / 34 / 40 | 75.3% | 0.612 |
| Most frequent + voting | 0 / 0 / 0 / 0 | 0.0% | 0.033 | 23 / 30 / 37 / 39 | 85.8% | 0.691 |

### Flask

| Retrieval arm | Decision hits @1 / 3 / 5 / 10 (of 10) | R@5 | MRR | File hits @1 / 3 / 5 / 10 (of 40) | R@5 | MRR |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Graph (product) | 3 / 8 / 8 / 9 | 60.8% | 0.514 | 24 / 30 / 32 / 35 | 51.4% | 0.688 |
| Previous full | 1 / 3 / 4 / 8 | 30.0% | 0.274 | 24 / 30 / 32 / 35 | 51.4% | 0.688 |
| Vector only | 1 / 3 / 5 / 5 | 35.0% | 0.245 | 19 / 30 / 31 / 33 | 51.2% | 0.626 |
| Graph without import hop | 3 / 7 / 8 / 9 | 60.8% | 0.506 | 24 / 30 / 32 / 35 | 51.4% | 0.688 |
| Previous without import hop | 1 / 3 / 4 / 7 | 30.0% | 0.273 | 24 / 30 / 32 / 35 | 51.6% | 0.688 |
| Previous without vectors | 0 / 1 / 1 / 5 | 10.0% | 0.100 | 20 / 24 / 25 / 30 | 45.5% | 0.574 |
| Grep + voting | 2 / 6 / 7 / 10 | 56.7% | 0.429 | 14 / 21 / 25 / 27 | 37.4% | 0.457 |
| BM25 | 0 / 0 / 0 / 1 | 0.0% | 0.010 | 18 / 25 / 29 / 31 | 45.5% | 0.571 |
| Most recent + voting | 1 / 4 / 6 / 7 | 34.2% | 0.315 | 13 / 17 / 19 / 31 | 22.8% | 0.432 |
| Most frequent + voting | 6 / 6 / 6 / 6 | 35.8% | 0.607 | 8 / 22 / 28 / 34 | 40.9% | 0.433 |

### HTTPX

| Retrieval arm | Decision hits @1 / 3 / 5 / 10 (of 21) | R@5 | MRR | File hits @1 / 3 / 5 / 10 (of 40) | R@5 | MRR |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Graph (product) | 14 / 19 / 19 / 19 | 48.3% | 0.784 | 15 / 22 / 23 / 28 | 39.6% | 0.482 |
| Previous full | 3 / 7 / 10 / 16 | 12.7% | 0.318 | 15 / 22 / 23 / 28 | 39.6% | 0.482 |
| Vector only | 3 / 7 / 7 / 11 | 7.3% | 0.253 | 15 / 22 / 25 / 26 | 40.7% | 0.474 |
| Graph without import hop | 14 / 19 / 19 / 19 | 48.3% | 0.776 | 15 / 22 / 23 / 28 | 39.6% | 0.482 |
| Previous without import hop | 3 / 7 / 11 / 17 | 17.4% | 0.311 | 15 / 22 / 23 / 28 | 42.3% | 0.485 |
| Previous without vectors | 4 / 8 / 13 / 19 | 31.7% | 0.376 | 12 / 24 / 27 / 27 | 45.2% | 0.466 |
| Grep + voting | 8 / 12 / 15 / 20 | 39.5% | 0.538 | 8 / 18 / 24 / 32 | 39.0% | 0.388 |
| BM25 | 8 / 9 / 9 / 12 | 14.8% | 0.421 | 17 / 23 / 25 / 26 | 47.3% | 0.510 |
| Most recent + voting | 3 / 9 / 12 / 17 | 27.0% | 0.338 | 9 / 17 / 19 / 26 | 28.5% | 0.364 |
| Most frequent + voting | 8 / 19 / 19 / 19 | 51.7% | 0.607 | 10 / 20 / 25 / 29 | 39.0% | 0.418 |

### Flask and HTTPX pooled

| Retrieval arm | Decision hits @1 / 3 / 5 / 10 (of 31) | R@5 | MRR | File hits @1 / 3 / 5 / 10 (of 80) | R@5 | MRR |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Graph (product) | 17 / 27 / 27 / 28 | 52.3% | 0.697 | 39 / 52 / 55 / 63 | 45.5% | 0.585 |
| Previous full | 4 / 10 / 14 / 24 | 18.3% | 0.304 | 39 / 52 / 55 / 63 | 45.5% | 0.585 |
| Vector only | 4 / 10 / 12 / 16 | 16.3% | 0.250 | 34 / 52 / 56 / 59 | 45.9% | 0.550 |
| Graph without import hop | 17 / 26 / 27 / 28 | 52.3% | 0.689 | 39 / 52 / 55 / 63 | 45.5% | 0.585 |
| Previous without import hop | 4 / 10 / 15 / 24 | 21.5% | 0.299 | 39 / 52 / 55 / 63 | 46.9% | 0.587 |
| Previous without vectors | 4 / 9 / 14 / 24 | 24.7% | 0.287 | 32 / 48 / 52 / 57 | 45.4% | 0.520 |
| Grep + voting | 10 / 18 / 22 / 30 | 45.0% | 0.503 | 22 / 39 / 49 / 59 | 38.2% | 0.423 |
| BM25 | 8 / 9 / 9 / 13 | 10.0% | 0.289 | 35 / 48 / 54 / 57 | 46.4% | 0.541 |
| Most recent + voting | 4 / 13 / 18 / 24 | 29.3% | 0.330 | 22 / 34 / 38 / 57 | 25.7% | 0.398 |
| Most frequent + voting | 14 / 25 / 25 / 25 | 46.6% | 0.607 | 18 / 42 / 53 / 63 | 39.9% | 0.426 |

### All three pooled

| Retrieval arm | Decision hits @1 / 3 / 5 / 10 (of 44) | R@5 | MRR | File hits @1 / 3 / 5 / 10 (of 120) | R@5 | MRR |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Graph (product) | 26 / 37 / 37 / 38 | 59.6% | 0.710 | 57 / 84 / 91 / 103 | 56.2% | 0.605 |
| Previous full | 12 / 19 / 24 / 34 | 33.3% | 0.414 | 57 / 84 / 91 / 103 | 56.2% | 0.605 |
| Vector only | 12 / 19 / 22 / 26 | 31.9% | 0.375 | 52 / 83 / 92 / 97 | 56.6% | 0.579 |
| Graph without import hop | 26 / 36 / 37 / 38 | 59.6% | 0.704 | 57 / 84 / 91 / 103 | 56.2% | 0.605 |
| Previous without import hop | 12 / 19 / 25 / 34 | 35.6% | 0.411 | 58 / 84 / 91 / 103 | 57.4% | 0.611 |
| Previous without vectors | 6 / 17 / 23 / 33 | 34.4% | 0.323 | 51 / 75 / 87 / 96 | 54.7% | 0.549 |
| Grep + voting | 10 / 18 / 22 / 30 | 31.7% | 0.364 | 36 / 62 / 82 / 93 | 47.0% | 0.454 |
| BM25 | 16 / 18 / 19 / 23 | 26.4% | 0.398 | 59 / 80 / 91 / 94 | 58.5% | 0.601 |
| Most recent + voting | 4 / 13 / 18 / 24 | 20.6% | 0.241 | 40 / 63 / 72 / 97 | 42.2% | 0.469 |
| Most frequent + voting | 14 / 25 / 25 / 25 | 32.8% | 0.437 | 41 / 72 / 90 / 102 | 55.2% | 0.514 |

## Paired Hit@5 comparisons

A win is a query on which only the product graph ranker hits. A loss means only the comparator hits. Both-hit and both-miss queries are ties. The two-sided exact sign test conditions on the number of discordant queries. The comparisons share queries, and nearby commits can be dependent. Treat the p-values as descriptive and unadjusted.

| Cohort | Target | Comparator | Eligible | Wins | Losses | Both hit | Both miss | Sign-test p |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| more-itertools | decisions | Most frequent + voting | 13 | 10 | 0 | 0 | 3 | 0.0019531 |
| more-itertools | decisions | Grep + voting | 13 | 10 | 0 | 0 | 3 | 0.0019531 |
| more-itertools | files | Most frequent + voting | 40 | 2 | 3 | 34 | 1 | 1 |
| more-itertools | files | Grep + voting | 40 | 4 | 1 | 32 | 3 | 0.375 |
| Flask | decisions | Most frequent + voting | 10 | 2 | 0 | 6 | 2 | 0.5 |
| Flask | decisions | Grep + voting | 10 | 1 | 0 | 7 | 2 | 1 |
| Flask | files | Most frequent + voting | 40 | 8 | 4 | 24 | 4 | 0.3877 |
| Flask | files | Grep + voting | 40 | 11 | 4 | 21 | 4 | 0.11847 |
| HTTPX | decisions | Most frequent + voting | 21 | 0 | 0 | 19 | 2 | 1 |
| HTTPX | decisions | Grep + voting | 21 | 5 | 1 | 14 | 1 | 0.21875 |
| HTTPX | files | Most frequent + voting | 40 | 4 | 6 | 19 | 11 | 0.75391 |
| HTTPX | files | Grep + voting | 40 | 7 | 8 | 16 | 9 | 1 |
| Flask and HTTPX pooled | decisions | Most frequent + voting | 31 | 2 | 0 | 25 | 4 | 0.5 |
| Flask and HTTPX pooled | decisions | Grep + voting | 31 | 6 | 1 | 21 | 3 | 0.125 |
| Flask and HTTPX pooled | files | Most frequent + voting | 80 | 12 | 10 | 43 | 15 | 0.83181 |
| Flask and HTTPX pooled | files | Grep + voting | 80 | 18 | 12 | 37 | 13 | 0.36159 |
| All three pooled | decisions | Most frequent + voting | 44 | 12 | 0 | 25 | 7 | 0.00048828 |
| All three pooled | decisions | Grep + voting | 44 | 16 | 1 | 21 | 6 | 0.00027466 |
| All three pooled | files | Most frequent + voting | 120 | 14 | 13 | 77 | 16 | 1 |
| All three pooled | files | Grep + voting | 120 | 22 | 13 | 69 | 16 | 0.17547 |

## What is ranked

The only query input from the target commit is its full message. Positions 1–40 warm the store. Each prediction uses the code indexed at the first parent and decisions from earlier positions, including earlier commits in the same scored block. After predicting, the evaluator reads the target diff and ingests that commit. Every nonempty message with a nonempty diff counts for file retrieval. A newly added path counts in the recall denominator even when it could not have been suggested.

A historical commit is represented by a decision documenting that commit, with the subject as summary and the full message as rationale. The replay records its touched files and links changed functions that resolve in the code index at ingestion. Shared touched paths alone do not qualify a prior decision. A positive requires a shared path and either a unique 7–40-character SHA reference in the target message or an edit to the same path-qualified Python function. The evaluator compares ASTs across the first-parent diff and ignores ambiguous or enclosing definitions with nested definitions. It scores decision retrieval only on queries with at least one such prior.

### Product ranker

1. Relate searches the decision cosine index (up to 200 candidates). The ten highest-ranked decisions with positive cosine seed their `ABOUT` files and symbols. Each distributes cosine divided by rank across its linked code nodes. Exact file paths, basenames, stems, symbol names and qualified IDs contribute three units of lexical evidence. Matching underscore-separated symbol components of at least four characters share one unit across matching symbols. The top 20 code nodes enter the traversal.
2. Cypher follows file `ABOUT` edges, documented commits that `TOUCHES` the file, and decisions about tasks that produced those commits. A file match weighs 1, a function or method in that file weighs 2, and the exact function weighs 6. The optional incoming `IMPORTS` hop shares half a seed’s weight among importers and follows the same routes there. Only the strongest route from each seed to each decision counts.
3. Relate sums those votes and divides by the largest graph vote for that query. The decision's semantic component is `2 / (1 + vector rank)`. The frozen score is `(semantic + 2 × normalized graph vote) / 3`. Missing components contribute zero. Final ties break by decision ID. Both graph arms called the product recall API at the freeze. The CLI, MCP, HTTP and related results in `why` shared that implementation. [Frozen ranking code](https://github.com/Xuefeng-Zhu/Agentboard/blob/74342e2b729f656435272981e2df900740e8c0f2/agentboard/decision_recall.py)

### Comparison arms

The previous full arm projects ten vector-retrieved decisions onto their files, expands five seeds through historical co-changes and incoming imports, then adds file-to-decision votes to the original reciprocal decision ranks. Its no-impact arm removes the incoming import expansion. Its no-vector arm starts from keyword overlap on earlier messages. Vector only returns the ten semantic seeds. E2b changes the decision ranker, so both new arms use the previous full arm’s file ranking.

Grep searches tracked nonbinary blobs in the parent index for query words, ranking files by term rarity and log match count. Most recent and most frequent rank parent paths by last touch or touch count in the visible prefix. Each of these three baselines lets its first ten paths vote for earlier decisions, splitting each path’s reciprocal-rank weight equally among its owners. BM25 ranks earlier messages (`k1=1.2`, `b=0.75`) and projects its ten best matching decisions onto files. The new ranker can return up to 200 decisions. Full-list MRR therefore gives it more chances to earn a small reciprocal rank on a deep hit. Hit@1/3/5/10 compare the same cutoffs. [Evaluation arms](../../../agentboard/eval/ranking.py)

## Limitations

- Only one repository was new to this experiment, and it contributed 13 decision queries. The two original release windows had already been examined in E2. Tuning used 17 labeled development queries. The all-repository pool combines these different levels of independence.
- The labels reward recovering a prior edit to the same function. The ranker can use past function edits as evidence, and commit messages sometimes give exact names. This is a realistic source of hints for maintenance work. It favors a narrower question than discovering architectural rationale from a developer’s free-form request.
- Historical replay gives every commit a message-backed decision and explicit touched paths. Real boards depend on what agents record. Function evidence is limited to indexed definitions, and reindexing a removed symbol can remove its decision link. The labels miss cross-file renames, equivalent behavior under different names, undocumented rationale and changes outside the 120-commit window.
- The file arm came from E2. Decision ablations isolate the import hop. The difference from previous full also includes lexical code seeding, function weighting, candidate depth and fusion, so the replay cannot apportion that gain to individual changes.
- No human or coding agent performed a task using these results. The measured benefit is retrieval rank. Task success, time saved and token savings remain unmeasured.

## Reproduction and checks

From the repository root, with AgentBoard’s dependencies installed, run the frozen evaluator in a separate checkout. It builds temporary boards from the bundled Git objects, uses the offline 256-dimensional HashEmbedder and requires native Relate vector search.

```sh
scratch=$(mktemp -d)
git clone -q . "$scratch/frozen"
git -C "$scratch/frozen" checkout -q 74342e2
(cd "$scratch/frozen" && python -m agentboard.cli eval memory --output "$scratch/newer")
diff -q docs/eval/memory/summary.json "$scratch/newer/summary.json"
(cd "$scratch/frozen" && python -m agentboard.cli eval memory --fast --output "$scratch/fast")
(cd "$scratch/frozen" && python -m agentboard.cli eval memory --split older --output "$scratch/older")
```

File ranks index each case file’s `file_dictionary`. Decision ranks index its `history` of full SHAs. [Published rankings and summaries](./)

The two full runs took 176 s and 166 s on the evaluation host. Their JSON was byte-identical with different Python hash seeds. The 17 s fast run reproduced all ten arms for the first five newer Flask queries. The older run took 56 s. A separate check against the bundled Git trees verified every evaluated parent, commit message, changed path set, predicted path’s presence in the parent, and predicted decision’s membership in the visible prefix. Recomputing hit counts, recall, MRR and paired outcomes from the ranks reproduced the summaries. Each original arm reproduced its E2 rankings on both splits.

The frozen suite recorded 105 passing tests and three dependency deprecation warnings. To run the suite in the frozen checkout with its dependencies installed, install pytest, Playwright and Chromium as shown in the current judge’s guide, then run `python -m pytest -q` there. [Judge’s guide](../../../JUDGES.md#run-it-2-minutes)
