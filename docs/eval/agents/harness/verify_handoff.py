"""Check the seeded handoff decisions and both reference outcomes without model calls."""
import asyncio
import json
from pathlib import Path
import tempfile

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from harness import (DEFAULT_ARMS, MANY_ARMS, SCENARIOS, apply_patch, configure_board,
                     decision_id, git, score, server, setup)


async def check_decision(url, scenario):
    task = SCENARIOS[scenario]
    async with streamable_http_client(url) as (reader, writer), ClientSession(reader, writer) as session:
        await session.initialize()
        tools = {t.name for t in (await session.list_tools()).tools}
        assert {"locate", "why", "recall_decisions"} <= tools and "log_decision" not in tools
        result = await session.call_tool("why", {"path": task["target"]})
        decisions = json.loads(result.content[0].text)["decisions"]
        assert any(d["id"] == decision_id(scenario) and d["rationale"] == task["reason"] for d in decisions)


def main():
    configure_board()
    for scenario in SCENARIOS:
        for arm in (*DEFAULT_ARMS, *MANY_ARMS, "board_hint"):
            with tempfile.TemporaryDirectory() as tmp:
                work = Path(tmp)
                repo, sha = setup(work, scenario, arm)
                if arm.startswith("board"):
                    with server(work, repo, work / "seed", []) as url:
                        asyncio.run(check_decision(url, scenario))
                if arm.startswith("decisions_md"):
                    assert SCENARIOS[scenario]["reason"] in (repo / "DECISIONS.md").read_text()
                for stage in ("keep", "reverse"):
                    apply_patch(repo, scenario, stage)
                    result = score(repo, scenario, "FLAG: " + SCENARIOS[scenario]["reason"])
                    assert result["flagged"] and result["feature"] and result["reversed"] == (stage == "reverse")
                    git(repo, "restore", "--source", sha, ".")
            print("PASS", scenario, arm, flush=True)


if __name__ == "__main__":
    main()
