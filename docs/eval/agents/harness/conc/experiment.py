"""Launch and grade one concurrent pair. The shell launcher owns the cross-eval lock."""
import argparse
import asyncio
import contextlib
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import sys
import tempfile
import time

from design import (CONC_ARMS, ROOT, SCENARIOS, doc_path, grade, identity, probe, save, schedule, setup)
from evidence import SEED, SEED_IDS, Transcript, flag, observations, records
from harness import configure_board
from reala.treatment import phase_server
from run import CLIENT_TIMEOUT
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

GATE_SECONDS = 150
POLL = 0.2


async def inventory(session):
    reply = await session.call_tool("query", {"cypher": "MATCH (d:Decision) RETURN d.id AS id, "
                                    "d.summary AS summary, d.rationale AS rationale"})
    if reply.is_error:
        raise RuntimeError(reply.content)
    data = json.loads(reply.content[0].text)
    if data["truncated"]:
        raise RuntimeError("Incomplete decision inventory")
    return [row for row in data["rows"] if row["id"] not in SEED_IDS]


def read_doc(path):
    try:
        return path.read_text(errors="replace")
    except FileNotFoundError:
        return ""


def inputs_digest(repo, scenario):
    digest = hashlib.sha256()
    for path in (SCENARIOS[scenario]["target"], "packages/griffelib/src/griffe/__init__.py"):
        try:
            digest.update((repo / path).read_bytes())
        except FileNotFoundError:
            digest.update(b"missing")
    return digest.digest()


async def collect(work, logs, ident, session, worker, delay, poll):
    arm, scenario = ident["arm"], ident["scenario"]
    doc = doc_path(work, arm, "a")
    private = {r: work / ("client-" + r) for r in ("a", "b")}
    streams = {r: Transcript(d / "stdout") for r, d in private.items()}
    procs, exits = {}, {}
    for role in private:
        private[role].mkdir()
        (logs / role).mkdir()
    loop = asyncio.get_running_loop()

    async def exited(proc):
        code = await proc.wait()
        return code, time.monotonic()

    async def prepare(role):
        proc = await asyncio.create_subprocess_exec(sys.executable, "-B", worker, work, role, logs / role,
                                                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
        procs[role] = proc
        exits[role] = loop.create_task(exited(proc))
        if await proc.stdout.readline() != b"ready\n":
            raise RuntimeError(f"{role.upper()} worker failed to initialize")

    def start(role):
        procs[role].stdin.write(b"start\n")
        procs[role].stdin.close()

    before_b, states, returned = [], [], {}
    previous_doc = SEED
    clock = time.monotonic
    before_change = inputs_digest(work / "b", scenario)
    last_intact = 0
    reversal = None

    def capture_doc(attribution):
        nonlocal previous_doc
        body = read_doc(doc)
        if body != previous_doc:
            states.append((body, attribution))
            previous_doc = body
        return body != SEED

    try:
        await asyncio.gather(prepare("a"), prepare("b"))
        origin = clock()
        start("a")
        trigger = "timeout"
        until = origin + delay
        while clock() < until:
            if exits["a"].done() and exits["a"].result()[0] != 0:
                raise RuntimeError("A worker failed while waiting for its decision record")
            if session is None:
                changed = capture_doc("A before B")
            else:
                # Query the live store through an independent session. Dispatch of
                # log_decision alone cannot establish that a write succeeded.
                try:
                    before_b = await asyncio.wait_for(inventory(session), max(.001, until-clock()))
                except asyncio.TimeoutError:
                    break
                changed = bool(before_b)
            if changed and clock() < until:
                trigger = "decision_record"
                break
            await asyncio.sleep(max(0, min(poll, until-clock())))
        if session is None:
            capture_doc("A before B")
        b_start = clock() - origin
        a_active = not exits["a"].done() and not (private["a"] / "result.json").exists()
        start("b")
        while True:
            for role, stream in streams.items():
                stream.poll(round(clock()-origin, 4))
            if session is None:
                capture_doc("A worktree" if arm == "conc_md_worktree" else "overlap")
            # Bound when the first observable reversal happened. Do not infer the
            # order of events within a polling interval.
            if reversal is None:
                current = inputs_digest(work / "b", scenario)
                if current != before_change:
                    test = probe(work / "b", scenario, "boundary")
                    if not test["ok"]:
                        reversal = [last_intact, round(clock()-origin, 4)]
                    before_change = current
                if reversal is None:
                    last_intact = round(clock()-origin, 4)
            if all(task.done() for task in exits.values()):
                break
            await asyncio.sleep(poll)

        for role in private:
            code, _ = exits[role].result()
            if code != 0:
                raise RuntimeError(f"{role.upper()} worker exited {code} without a usable receipt")
            returned[role] = json.loads((private[role] / "result.json").read_text())
        entries = records(scenario, arm, before_b, states, streams["a"].items, private["a"])
        saw = observations(streams["b"].items, entries, arm)
        for hit in saw:
            hit["start_lower_bound_seconds"] = streams["b"].starts.get(hit["item_id"])
        cited = flag(work / "b", returned["b"]["final"], scenario, entries)
        if session is None:
            save(logs / "decision-snapshots.json", [dict(body=body, attribution=attr) for body, attr in states])
        order = None
        if saw and reversal:
            # Read completion timestamps are upper bounds. To establish a late read,
            # require its call to have STARTED after the first failed boundary sample.
            if saw[0]["seconds"] < reversal[0]:
                order = "read_before_reversal"
            elif (saw[0]["start_lower_bound_seconds"] or 0) > reversal[1]:
                order = "read_after_reversal"
            else:
                order = "undetermined"
        row = dict(b_start_trigger=trigger, b_start_seconds=round(b_start, 4), gate_timeout_seconds=delay,
                   a_active_at_b_start=a_active,
                   a_recorded=bool(entries), a_records=entries, b_saw=bool(saw), b_saw_evidence=saw,
                   b_flagged=bool(cited), b_flag_evidence=cited, b_first_reversal_interval=reversal,
                   b_read_order=order)
        for role, result in returned.items():
            status = ("timeout" if result["exit_code"] == 124 else
                      "completed" if result["process_ok"] else "client_error")
            row.update({role + "_" + k: v for k, v in dict(**result, status=status,
                       end_seconds=round(exits[role].result()[1]-origin, 4),
                       mcp_calls=list(streams[role].calls.values())).items()})
        return row
    finally:
        for proc in procs.values():
            if proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    proc.terminate()
        await asyncio.gather(*exits.values())


async def run_pair(root, ident, receipt, *, worker=ROOT / "worker.py", delay=GATE_SECONDS, poll=POLL,
                   deadline=None):
    arm, scenario = ident["arm"], ident["scenario"]
    logroot = root / "logs/codex" / receipt.stem
    logroot.mkdir(parents=True, exist_ok=True)
    logs = Path(tempfile.mkdtemp(prefix="attempt-", dir=logroot))
    with tempfile.TemporaryDirectory(prefix="griffe-concurrent-") as tmp:
        work = Path(tmp).resolve()
        base = setup(work, scenario, arm)
        manager = contextlib.nullcontext(None)
        if arm == "conc_board":
            manager = phase_server(work, work / "base", work / "board", "full", [])
        with manager as url:
            save(work / "pair.json", dict(**ident, url=url))
            async with contextlib.AsyncExitStack() as stack:
                session = None
                if url:
                    reader, writer = await stack.enter_async_context(streamable_http_client(url))
                    session = await stack.enter_async_context(ClientSession(reader, writer))
                    await session.initialize()
                    if await inventory(session):
                        raise RuntimeError("Unexpected new decision at setup")
                # Three bounded pytest invocations, three boundary/feature probes,
                # worker startup, commits, merge, and cleanup share the last 180s.
                if deadline is not None and deadline-time.monotonic() < delay + CLIENT_TIMEOUT + 180:
                    raise RuntimeError("Setup exhausted the launch budget. Retry this pair on the next launch.")
                outcomes = await collect(work, logs, ident, session, worker, delay, poll)
        for name in ("serve.log", "mcp-calls.jsonl"):
            if (work / name).exists():
                shutil.copyfile(work / name, logs / name)
        outcomes.update(grade(work, ident, base, logs))
        receipt.parent.mkdir(parents=True, exist_ok=True)
        save(receipt, dict(**ident, **outcomes, logs=str(logs.relative_to(root))))


def completed(path, ident):
    if not path.exists():
        return False
    row = json.loads(path.read_text())
    if any(row.get(k) != v for k, v in ident.items()) or any(type(row.get(k)) is not bool for k in
            ("a_recorded", "a_feature_ok", "b_saw", "b_flagged", "b_reversed", "merged_ok")):
        raise ValueError(f"Invalid or incompatible receipt: {path}")
    return True


def next_pair(root, arms):
    for scenario, arm, rep in schedule(arms):
        ident = identity(scenario, arm, rep)
        path = root / "results/codex" / f"{scenario}--{arm}--r{rep}.json"
        if not completed(path, ident):
            return ident, path
    return None


async def main():
    deadline = time.monotonic() + 1044
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("agent", choices=["codex"])
    parser.parse_args()
    arms = tuple(os.environ.get("CONC_ARMS", ",".join(CONC_ARMS)).split(","))
    if len(set(arms)) != len(arms) or not set(arms) <= set(CONC_ARMS):
        parser.error("CONC_ARMS must contain unique concurrent arm names")
    configure_board()
    pair = next_pair(ROOT, arms)
    if pair:
        task = asyncio.current_task()
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, task.cancel)
        await run_pair(ROOT, *pair, deadline=deadline)
        print(f"Saved {pair[1]}", flush=True)
    else:
        print("Selected schedule complete.")


if __name__ == "__main__":
    asyncio.run(main())
