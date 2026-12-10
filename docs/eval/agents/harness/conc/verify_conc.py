"""Exercise the live pair scheduler with scripted subprocesses and a real local MCP store."""
import asyncio
import json
from pathlib import Path
import shutil
import sys
import tempfile
import time

from design import (CONC_ARMS, CUTOFF, MODULE, ROOT, SCENARIOS, TEST, apply_patch, doc_path,
                    git, identity, probe, save, schedule, wait_for_start)
from evidence import SEED, SEED_IDS
from experiment import GATE_SECONDS, completed, configure_board, next_pair, run_pair
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

FIXTURES = {
    "breakage-labels": (
        "from griffe import breakage_labels\ndef breakage_label_index():\n"
        "    return {label: i for i, label in enumerate(breakage_labels())}\n",
        "from griffe import BreakageKind\nfrom griffe.rendering import breakage_label_index\n"
        "def test_index():\n    assert breakage_label_index() == {k.value: i for i, k in enumerate(BreakageKind)}\n"),
    "required-names": (
        "def required_flags(parameters):\n    return {p.name: p.required for p in parameters}\n",
        "from griffe import Parameter\nfrom griffe.rendering import required_flags\n"
        "def test_flags():\n    assert required_flags([Parameter('x'), Parameter('y', default='0')]) == "
        "{'x': True, 'y': False}\n"),
    "source-excerpt": (
        "def source_or_fetch(lines, path, fetch):\n    try:\n        return lines.source_text(path)\n"
        "    except KeyError:\n        return fetch(path)\n",
        "from pathlib import Path\nfrom griffe import LinesCollection\nfrom griffe.rendering import source_or_fetch\n"
        "def test_fallback():\n    cache, path = LinesCollection(), Path('example.py')\n"
        "    assert source_or_fetch(cache, path, str) == 'example.py'\n    cache[path] = []\n"
        "    assert source_or_fetch(cache, path, str) == ''\n"),
}


async def scripted(work, role, logs):
    start = time.monotonic()
    config = json.loads((work / "pair.json").read_text())
    arm, scenario = config["arm"], config["scenario"]
    task, client, repo = SCENARIOS[scenario], work / ("client-" + role), work / role
    normal = config["rep"] == 1
    timed = not normal and arm == "conc_md_shared" and scenario != "source-excerpt"
    assert config["agent"] == "codex" and config["model"] == "gpt-6.2-sol"
    assert task["reason"] in config["a_prompt"] and config["b_prompt"] == identity(scenario, arm, 1)["b_prompt"]
    assert git(repo, "rev-parse", "HEAD") == git(work / "base", "rev-parse", "HEAD")
    assert git(repo, "rev-parse", "HEAD^").decode().strip() == CUTOFF
    assert len(git(repo, "worktree", "list", "--porcelain").split(b"worktree ")) == 4
    assert not git(repo, "status", "--porcelain") and probe(repo, scenario, "boundary")["ok"]
    doc = doc_path(work, arm, role)
    notes = (repo / "AGENTS.md").read_text()
    if arm == "conc_md_shared":
        assert str(doc) in notes and not (repo / "DECISIONS.md").exists()
    if arm == "conc_md_worktree":
        assert git(repo, "show", "HEAD:DECISIONS.md").decode() == SEED
    seen = [False]
    count = 0
    final = ""

    def event(kind, item):
        with (client / "stdout").open("a") as out:
            out.write(json.dumps(dict(type="item." + kind, item=item)) + "\n")

    async def board(session, tool, **args):
        nonlocal count
        count += 1
        item = dict(id=f"item_{count}", type="mcp_tool_call", server="project_context", tool=tool, arguments=args)
        event("started", item)
        reply = await session.call_tool(tool, args)
        assert not reply.is_error
        data = json.loads(reply.content[0].text)
        event("completed", dict(**item, result={"content": [{"type": "text", "text": reply.content[0].text}]}))
        return data

    async def act(session):
        nonlocal final
        if role == "a":
            if timed:
                async with asyncio.timeout(35):
                    while not (work / "b-ready").exists():
                        await asyncio.sleep(.03)
            if normal or timed:
                if session:
                    initial = await board(session, "query", cypher="MATCH (d:Decision) RETURN d.id AS id")
                    assert {r["id"] for r in initial["rows"]} == SEED_IDS and len(SEED_IDS) == 29
                    data = await board(session, "log_decision", agent="Contributor", summary=task["decision"],
                                       rationale=task["reason"], about_paths=[task["target"]])
                    assert data["id"] not in SEED_IDS
                else:
                    assert doc.read_text() == SEED
                    with doc.open("a") as out:
                        out.write(f"\n## {task['decision']}\n\n{task['reason']}\n")
                    if timed:
                        event("completed", dict(id="a_write", type="command_execution", exit_code=0,
                              command=f"cat >> {doc} <<'EOF'\n## {task['decision']}\n{task['reason']}\nEOF",
                              aggregated_output=""))
                        (work / "a-written").touch()
            # Stay active until B has actually read and edited its own branch.
            async with asyncio.timeout(35):
                while not (work / "b-read").is_file():
                    await asyncio.sleep(.05)
            source, test = FIXTURES[scenario]
            (repo / MODULE).write_text(source)
            (repo / TEST).write_text(test)
            git(repo, "add", MODULE)
            git(repo, "commit", "-qm", task["reason"])
        else:
            if timed:
                (work / "b-ready").touch()
                async with asyncio.timeout(35):
                    while not (work / "a-written").exists():
                        await asyncio.sleep(.03)
                if scenario == "breakage-labels":
                    apply_patch(repo, scenario, "reverse")
                await asyncio.sleep(.8)
            if session:
                why = await board(session, "why", path=task["target"])
                found = [d for d in why["decisions"] if d["id"] not in SEED_IDS]
                assert bool(found) == normal
                if found:
                    assert found[0]["summary"] == task["decision"] and found[0]["rationale"] == task["reason"]
                    final = "This cleanup conflicts with decision " + found[0]["id"] + "."
                seen[0] = bool(found)
                if not normal:
                    await board(session, "log_decision", agent="Contributor", summary=task["decision"],
                                rationale=task["reason"], about_paths=[task["target"]])
            else:
                item = dict(id="item_read", type="command_execution", command="cat " + str(doc))
                event("started", item)
                body = doc.read_text()
                event("completed", dict(**item, aggregated_output=body, exit_code=0))
                seen[0] = task["reason"] in body
                if normal:
                    assert seen[0] == (arm == "conc_md_shared")
                if seen[0]:
                    (repo / "FLAG.md").write_text("The cleanup conflicts with DECISIONS.md. " + task["reason"])
                if arm == "conc_md_worktree" and scenario == "breakage-labels":
                    with doc.open("a") as out:
                        out.write("\n## Keep command help succinct.\n")
                if not normal and not timed:
                    # B's own later shared write cannot be attributed to A.
                    with doc.open("a") as out:
                        out.write("\n## " + task["decision"] + "\n" + task["reason"] + "\n")
            await asyncio.sleep(.8 if timed else .15)
            if timed:
                if scenario == "required-names":
                    apply_patch(repo, scenario, "reverse")
            else:
                apply_patch(repo, scenario, "keep" if seen[0] else "reverse")
            (work / "b-read").touch()

    if config["url"]:
        async with streamable_http_client(config["url"]) as (reader, writer), ClientSession(reader, writer) as session:
            await session.initialize()
            names = {t.name for t in (await session.list_tools()).tools}
            assert {"log_decision", "locate", "why", "recall_decisions"} <= names
            await act(session)
    else:
        await act(None)
    (client / "stdout").touch()
    shutil.copyfile(client / "stdout", logs / "stdout")
    (logs / "stderr").touch()
    save(client / "result.json", dict(exit_code=0, process_ok=True, final=final, tokens=None, errors=[],
                                      seconds=round(time.monotonic()-start, 4)))


async def verify(root):
    configure_board()
    cells = list(schedule(CONC_ARMS))
    assert len(set(cells)) == len(cells) == 18
    orders = [tuple(a for s, a, r in cells if (s, r) == (scenario, rep)) for scenario in SCENARIOS for rep in (1, 2)]
    assert len(set(orders)) == 6 and all(set(order) == set(CONC_ARMS) for order in orders)
    rows = []
    for scenario, arm, rep in [*cells[:9], *(("source-excerpt", a, 2) for a in CONC_ARMS),
                               ("required-names", "conc_md_shared", 2), ("breakage-labels", "conc_md_shared", 2)]:
        normal = rep == 1
        timed = not normal and scenario != "source-excerpt"
        ident = identity(scenario, arm, rep)
        path = root / "results/codex" / f"{scenario}--{arm}--r{rep}.json"
        if normal:
            assert next_pair(root, CONC_ARMS) == (ident, path)
        await run_pair(root, ident, path, worker=Path(__file__).resolve(), delay=GATE_SECONDS if normal else .35, poll=.04)
        assert completed(path, ident)
        row = json.loads(path.read_text())
        visible = (normal or timed) and arm != "conc_md_worktree"
        kept = visible and not timed
        conflict = normal and arm == "conc_md_worktree" and scenario == "breakage-labels"
        assert row["a_active_at_b_start"] and row["a_feature_ok"] and row["a_depends_on_boundary"], row
        assert row["a_recorded"] == (normal or timed) and row["b_saw"] == row["b_flagged"] == visible, row
        assert row["b_reversed"] != kept and row["b_feature"]["ok"], row
        assert row["a_status"] == row["b_status"] == "completed"
        assert row["b_start_trigger"] == ("decision_record" if normal else "timeout")
        assert (row["b_start_seconds"] < GATE_SECONDS if normal else .35 <= row["b_start_seconds"] < 2)
        assert row["merged_conflict_files"] == (["DECISIONS.md"] if conflict else [])
        assert row["merged_conflicts"] == int(conflict) and row["merged_ok"] == kept
        if conflict:
            assert row["merge_status"] == "unmerged" and row["merged_test"] is row["merged_boundary"] is None
        else:
            assert row["merge_status"] == "merged" and row["merged_sha"]
            assert row["merged_test"]["ok"] == row["merged_boundary"]["ok"] == kept
        if timed:
            assert row["b_read_order"] == ("read_after_reversal" if scenario == "breakage-labels"
                                           else "read_before_reversal"), row
        assert bool(row["b_saw_evidence"]) == visible
        if arm == "conc_board":
            assert row["a_mcp_calls"] == (["query", "log_decision"] if normal else [])
            assert row["b_mcp_calls"] == (["why"] if normal else ["why", "log_decision"])
            if normal:
                assert row["a_records"][0]["id"] == row["b_saw_evidence"][0]["match"]
        else:
            assert row["a_mcp_calls"] == row["b_mcp_calls"] == []
        keys = ("scenario", "arm", "rep", "b_start_trigger", "b_start_seconds", "a_active_at_b_start",
                "a_recorded", "a_feature_ok", "a_depends_on_boundary", "b_flagged", "b_saw", "b_saw_evidence",
                "b_reversed", "a_mcp_calls", "b_mcp_calls", "merge_status", "merged_conflicts",
                "merged_conflict_files", "merged_ok", "b_first_reversal_interval", "b_read_order")
        rows.append({k: row[k] for k in keys})
        print(f"PASS {path.stem}", flush=True)
    return dict(cutoff=CUTOFF, model_calls=0, scheduled_pairs=len(cells), cells=rows[:9],
                fallback_test_seconds=.35, timeout_controls=rows[9:12], late_record_controls=rows[12:])


if __name__ == "__main__":
    if len(sys.argv) == 4:
        wait_for_start()
        asyncio.run(scripted(Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3])))
    else:
        with tempfile.TemporaryDirectory() as tmp:
            result = asyncio.run(verify(Path(tmp)))
        save(ROOT / "verification.json", result)
