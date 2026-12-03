# LinkShelf, runs 13 and 14

`board/` is the checkpoint from the end of run 14, including the tasks and decisions already present at the end of run 13. Both sessions took place on November 29, 2026 UTC. “Day one” and “day two” refer to the initial build and the subsequent fresh sessions that extended it.

| Session | Inputs used by the original launcher | Work |
| --- | --- | --- |
| Day one, run 13 | [seed8.py](seed8.py) and [prompt9.md](prompt9.md) | Build LinkShelf. The run-13 launcher reused these earlier input files. |
| Day two, run 14 | [seed14.py](seed14.py) and [prompt14.md](prompt14.md) | Add tag filtering. The prompt asks each agent to recall prior decisions and mention their IDs in its rationale. |

The launchers substituted each client's name for `{NAME}` in the prompt. The seed scripts are historical inputs and write to the board in their working directory.

[commits.txt](commits.txt) is the output of `git log --reverse --format='%H %an %s'` in the final LinkShelf checkout. [timing.json](timing.json) preserves the launchers' Unix timestamps from just before the first agent starts until the launcher finishes waiting for the agents.

From the AgentBoard checkout, run `python scripts/verify_demo_claims.py`. The check uses task membership to separate the sessions, compares each task-to-commit link with the Git subject, and matches IDs in day-two rationale text against day-one decision nodes. It also queries the stored decision-to-decision edges.
