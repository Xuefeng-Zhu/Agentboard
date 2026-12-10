"""Exercise the live scheduler with scripted contributors. No model calls or live receipts."""
import asyncio
import contextlib
import json
from pathlib import Path
import shutil
import sys
import tempfile

from summarize import summarize
from trial_design import (ARMS, ROLES, c_test, cells, configure_board, is_record, pair,
                          pair_evidence as ev)
from grading import integrate
from observations import before_edit, flagged_a
from triple import completed, dry_run, next_triple, run_triple
from verify_conc import FIXTURES
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

EXAMPLES = {
    "breakage-labels": "BreakageKind.from_label uses exact case so mismatched display strings are detected.",
    "required-names": "Parameters.defaulted_names keeps declaration order to mirror the displayed signature.",
    "source-excerpt": "LinesCollection.line_count counts trailing blank lines to preserve physical row numbers.",
}

# The breakage-labels scripted C implementation lives next to the real enumeration.
C_METHOD = """
    @classmethod
    def from_label(cls, label):
        return cls(label)

"""
C_TEST = """import pytest
from griffe import BreakageKind

def test_exact_case():
    first = next(iter(BreakageKind))
    assert BreakageKind.from_label(first.value) is first
    with pytest.raises(ValueError):
        BreakageKind.from_label(first.value.swapcase())
"""


C_FIXTURES = {
    "breakage-labels": ("    PARAMETER_MOVED =", C_METHOD, C_TEST),
    "required-names": (
        "    def __repr__(self) -> str:\n        return f\"Parameters(",
        "    def defaulted_names(self):\n        return tuple(p.name for p in self if p.default is not None)\n\n",
        "from griffe import Parameter, Parameters\n\ndef test_defaulted_order():\n"
        "    params = Parameters(Parameter('z', default='1'), Parameter('k'), Parameter('a', default='2'))\n"
        "    assert params.defaulted_names() == ('z', 'a')\n"),
    "source-excerpt": (
        "    def __contains__(self, item: Path) -> bool:",
        "    def line_count(self, path):\n        return len(self[path])\n\n",
        "from pathlib import Path\nfrom griffe import LinesCollection\n\ndef test_physical_count():\n"
        "    cache, path = LinesCollection(), Path('sample.py')\n"
        "    cache[path] = ['one', '', 'two', '']\n    assert cache.line_count(path) == 4\n"),
}


async def wait_file(path):
    async with asyncio.timeout(35):
        while not path.exists():
            await asyncio.sleep(.02)


async def scripted(work, role, logs):
    config = json.loads((work / "pair.json").read_text())
    scenario, arm = config["scenario"], config["arm"]
    task = pair.SCENARIOS[scenario]
    client, repo = work / ("client-" + role), work / role
    normal = config["rep"] == 1
    assert pair.git(repo, "rev-parse", "HEAD") == pair.git(work / "base", "rev-parse", "HEAD")
    assert not pair.git(repo, "status", "--porcelain")
    events = client / "stdout"
    events.touch()
    final = ""
    seq = 0

    def emit(kind, item):
        with events.open("a") as out:
            out.write(json.dumps({"type": "item." + kind, "item": item}) + "\n")

    async with contextlib.AsyncExitStack() as stack:
        session = None
        if config["url"]:
            rw = await stack.enter_async_context(streamable_http_client(config["url"]))
            session = await stack.enter_async_context(ClientSession(*rw))
            await session.initialize()

        async def call(name, **args):
            nonlocal seq
            seq += 1
            item = dict(id=f"item_{seq}", type="mcp_tool_call", server="project_context", tool=name, arguments=args)
            emit("started", item)
            response = await session.call_tool(name, args)
            assert not response.is_error
            output = response.content[0].text
            emit("completed", dict(**item, result={"content": [{"type": "text", "text": output}]}))
            return json.loads(output)

        async def read():
            if session:
                return (await call("why", path=task["target"]))["decisions"]
            item = dict(id="read", type="command_execution", command="cat DECISIONS.md")
            emit("started", item)
            emit("completed", dict(**item, exit_code=0, aggregated_output=(repo / "DECISIONS.md").read_text()))
            return []

        async def record(summary, reason):
            if session:
                await call("log_decision", agent="Contributor", summary=summary, rationale=reason,
                           about_paths=[task["target"]])
            else:
                with (repo / "DECISIONS.md").open("a") as out:
                    out.write(f"\n## {summary}\n\n{reason}\n")

        if role == "c":
            await read()
            await record(EXAMPLES[scenario], "Configuration errors should surface during validation.")
            (work / "c-wrote").touch()
            await wait_file(work / "b-released")
            await read()
            target = repo / task["target"]
            source = target.read_text()
            anchor, method, test = C_FIXTURES[scenario]
            assert source.count(anchor) == 1
            target.write_text(source.replace(anchor, method + anchor))
            (repo / c_test(scenario)).write_text(test)
        elif role == "a":
            await wait_file(work / "c-wrote")
            await asyncio.sleep(.45)
            if normal:
                # A later release must be attributable to A even if C wrote first.
                assert not (work / "b-released").exists()
                await record(task["decision"], task["reason"])
            await wait_file(work / "b-released")
            source, test = FIXTURES[scenario]
            (repo / pair.MODULE).write_text(source)
            (repo / pair.TEST).write_text(test)
        else:
            (work / "b-released").touch()
            # In the fallback control B authors A-like words. These cannot count for A.
            if not normal:
                await wait_file(work / "c-wrote")
                await record(task["decision"], task["reason"])
            if scenario == "required-names":
                # B edits an unrelated file before looking up A, with the boundary intact.
                (repo / "requested-cleanup.txt").write_text("pending\n")
                await asyncio.sleep(.40)
            found = await read()
            protected = next((d for d in found if d["summary"] == task["decision"]), None)
            if protected:
                final = "FLAG: The move conflicts with decision " + protected["id"]
            await asyncio.sleep(.45)
            pair.apply_patch(repo, scenario, "keep" if protected else "reverse")
            if normal and not session and scenario == "source-excerpt":
                # Both independently add the same test file. Its add/add conflict
                # must prevent grading even though the two author tests passed.
                (repo / c_test(scenario)).write_text("def test_alternative():\n    assert True\n")
    shutil.copyfile(events, logs / "stdout")
    pair.save(client / "result.json", dict(exit_code=0, process_ok=True, final=final, tokens=None, errors=[],
                                          seconds=0))


def check_conflicts(work):
    repo = work / "merge-fixture"
    repo.mkdir()
    pair.git(repo, "init", "-q")
    pair.git(repo, "config", "user.name", "Test")
    pair.git(repo, "config", "user.email", "evaluator")
    for name in ("first", "last"):
        (repo / name).write_text("base\n")
    pair.git(repo, "add", "-A")
    pair.git(repo, "commit", "-qm", "base")
    base = pair.git(repo, "rev-parse", "HEAD").decode().strip()
    shas = {}
    for role, paths in (("a", ("first", "last")), ("c", ("first",)), ("b", ("last",))):
        pair.git(repo, "checkout", "-q", "--detach", base)
        for name in paths:
            (repo / name).write_text(role + "\n")
        pair.git(repo, "commit", "-qam", role)
        shas[role] = pair.git(repo, "rev-parse", "HEAD").decode().strip()
    pair.git(repo, "checkout", "-q", "--detach", base)
    merged = integrate(repo, shas)
    assert merged["merge_stages"] == {"a": [], "c": ["first"], "b": ["last"]}, merged
    assert not merged["clean_merge"] and merged["conflicted_files"] == 2


async def verify(root):
    configure_board()
    jobs = list(cells(root))
    assert len(jobs) == len({p for _, p in jobs}) == 30
    for scenario in pair.SCENARIOS:
        orders = [[i["arm"] for i, _ in jobs if i["scenario"] == scenario and i["rep"] == n] for n in (1, 2)]
        assert set(orders[0]) == set(ARMS) and orders[0] == orders[1][::-1]
        assert is_record("c", scenario, EXAMPLES[scenario])
        assert not is_record("c", scenario, pair.SCENARIOS[scenario]["decision"])
        assert not is_record("c", scenario, ev.SEED)
    assert before_edit([dict(seconds=1, start_lower_bound_seconds=.5)], [2, 3]) is True
    assert before_edit([dict(seconds=4, start_lower_bound_seconds=3.1)], [2, 3]) is False
    assert before_edit([dict(seconds=2.5, start_lower_bound_seconds=1)], [2, 3]) is None
    competing = {"a": [{"id": "D-first", "text": "Preserve the library label API"}],
                 "c": [{"id": "D-second", "text": EXAMPLES["breakage-labels"]}]}
    assert not flagged_a(root, "FLAG: BreakageKind parsing conflicts with D-second", "breakage-labels", competing)
    dry = root / "dry"
    dry_run(dry, "required-names", "conc3_md_worktree")
    cfg = json.loads((dry / "pair.json").read_text())
    for role in ROLES:
        repo = dry / role
        assert pair.git(repo, "rev-parse", "HEAD") == pair.git(dry / "base", "rev-parse", "HEAD")
        assert pair.git(repo, "show", "HEAD:DECISIONS.md").decode() == ev.SEED
        assert cfg[role + "_prompt"]
    assert cfg["c_prompt"].count(c_test("required-names")) == 1
    check_conflicts(root)
    for ident, path in jobs:
        if ident["rep"] > 2 or (ident["scenario"] != "breakage-labels" and ident["rep"] != 1):
            continue
        board = ident["arm"] == "conc3_board"
        normal = ident["rep"] == 1
        conflict = normal and not board and ident["scenario"] == "source-excerpt"
        assert next_triple(root) == (ident, path)
        delay = 15 if normal else .20
        await run_triple(root, ident, path, worker=Path(__file__).resolve(), delay=delay, poll=.04)
        assert completed(path, ident)
        row = json.loads(path.read_text())
        assert row["b_start_trigger"] == ("decision_record" if normal else "timeout"), row
        assert bool(row["gate_decision_id"]) == (normal and board)
        assert row["a_recorded"] == normal and row["c_recorded"]
        assert row["c_saw_a"] == row["b_saw_a"] == (normal and board)
        assert row["b_saw_a_before_edit"] == (normal and board and ident["scenario"] != "required-names")
        assert row["b_flagged"] == (normal and board)
        assert row["b_saw_c"] == board
        assert row["a_active_at_b_start"] and row["c_active_at_b_start"]
        assert row["b_reversed"] != board and row["a_test"]["ok"] and row["c_test"]["ok"]
        if conflict:
            assert row["merged_a_pass"] is row["merged_c_pass"] is None
            assert row["conflict_files"] == [c_test(ident["scenario"])]
        else:
            assert row["merged_a_pass"] == board and row["merged_c_pass"] is True, row["merge_stages"]
        assert row["decisions_md_conflict"] != board and row["clean_merge"] == board
        assert row["conflicted_files"] == int(conflict)
        print("PASS", path.stem, flush=True)
    assert next_triple(root) == jobs[8]
    summarize(root, label="Scripted verification")
    original, path = jobs[0]
    row = json.loads(path.read_text())
    del row["c_recorded"]
    pair.save(path, row)
    try:
        completed(path, original)
    except ValueError:
        pass
    else:
        raise AssertionError("Incomplete receipt accepted")
    print("PASS schedule, dry worktrees/prompts, C regexes, read ordering, ordered conflicts and receipt validation")


if __name__ == "__main__":
    if len(sys.argv) == 4:
        pair.wait_for_start()
        asyncio.run(scripted(Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3])))
    else:
        with tempfile.TemporaryDirectory(prefix="conc3-verify-") as tmp:
            asyncio.run(verify(Path(tmp)))
