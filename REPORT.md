# E2b · Can the graph recover prior decisions?

## Freeze and evaluation protocol

The frozen product ranker, weights, evaluation arms, labels and splits are in commit `74342e2b729f656435272981e2df900740e8c0f2`. This entry precedes the first E2b evaluation of positions 81–120 in any repository. The earlier E2 temporal results on Flask and HTTPX were public. The independent repository, more-itertools v10.5.0, was pinned in `b01b516` before development scoring. Its older positions serve only as history for the repository holdout.

Development used positions 41–80 of Flask and HTTPX. One empty Flask diff left 79 file queries, of which 17 had a labeled prior decision (4 Flask and 13 HTTPX). The initial graph prototype tied frequent-file voting at Hit@5 (15/17). After adding symbol-name components and exposing all touch routes on importers, we compared three weights on the same development queries. The selection criterion was pooled decision Hit@5, then MRR. The metrics below are development scores.

| Graph weight relative to vector rank | Hit@1 | Hit@3 | Hit@5 | MRR |
| ---: | ---: | ---: | ---: | ---: |
| 0.5 | 3/17 | 14/17 | 15/17 | 0.468 |
| 1 | 9/17 | 15/17 | 15/17 | 0.698 |
| 2 (frozen) | 12/17 | 15/17 | 15/17 | 0.777 |

The primary endpoint is decision Hit@5 on more-itertools positions 81–120. The same positions on the two original repositories provide a temporal comparison with E2. The report will also show the original pair pooled and all three pooled. Paired comparisons count discordant Hit@5 outcomes on the same queries and use an exact two-sided sign test. All attempted positions, exclusions, positives and all arms will be retained regardless of outcome.
