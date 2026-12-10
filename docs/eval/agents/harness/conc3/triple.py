"""Prepare, release and score one concurrent Codex triple."""
import argparse
import asyncio
import contextlib
import json
from pathlib import Path
import shutil
import signal
import sys
import tempfile
import time

from trial_design import (ARMS, CLIENT_TIMEOUT, GATE_SECONDS, POLL, ROOT, ROLES, cells, configure_board,
                          identity, inventory, pair, pair_evidence as ev, phase_server, setup)
from grading import grade
from observations import before_edit, board_writes, checkout_edit, entries, flagged_a, hits
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

WORKER = pair.ROOT / "worker.py"


async def collect(work, logs, ident, base, session, worker, delay, poll):
    scenario, arm = ident["scenario"], ident["arm"]
    clients = {r: work / ("client-" + r) for r in ROLES}
    streams = {r: ev.Transcript(d / "stdout") for r, d in clients.items()}
    procs = {}
    states = {"a": [], "c": []}
    last_doc = dict.fromkeys(states, ev.SEED)
    first_record = {}
    c_active_at_a_record = None
    for role, client in clients.items():
        client.mkdir()
        (logs / role).mkdir()

    async def prepare(role):
        proc = await asyncio.create_subprocess_exec(sys.executable, "-B", worker, work, role, logs / role,
                                                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
        procs[role] = proc
        if await proc.stdout.readline() != b"ready\n":
            raise RuntimeError(f"{role} worker initialization failed")

    def start(role):
        procs[role].stdin.write(b"start\n")
        procs[role].stdin.close()

    def active(role):
        return procs[role].returncode is None and not (clients[role] / "result.json").exists()

    def sample():
        nonlocal c_active_at_a_record
        for role in ROLES:
            if procs[role].returncode not in (0, None):
                raise RuntimeError(f"{role} worker exited {procs[role].returncode}")
            stream = streams[role]
            size = len(stream.items)
            # Timestamp completion after reading, so slow polls cannot predate a read.
            stream.poll(elapsed())
            stamp = elapsed()
            for idx in range(size, len(stream.items)):
                stream.items[idx] = (stamp, stream.items[idx][1])
            if role == "b":
                continue
            changed = len(stream.items) != size
            if session is None:
                doc = work / role / "DECISIONS.md"
                try:
                    body = doc.read_text(errors="replace")
                except FileNotFoundError:
                    body = ""
                changed = body != last_doc[role]
                if changed:
                    states[role].append(dict(seconds=elapsed(), body=body))
                    last_doc[role] = body
            if changed and role not in first_record and entries(role, scenario, arm, states[role], stream.items):
                first_record[role] = elapsed()
                if role == "a":
                    c_active_at_a_record = active("c")

    # All workers import and signal readiness before the two start bytes are written.
    try:
        async with asyncio.TaskGroup() as group:
            for role in ROLES:
                group.create_task(prepare(role))
        origin = time.monotonic()

        def elapsed():
            return time.monotonic() - origin

        start("a")
        start("c")
        trigger = "timeout"
        gate_id = None
        while elapsed() < delay:
            sample()
            if session is None:
                changed = last_doc["a"] != ev.SEED
            else:
                try:
                    docs = await asyncio.wait_for(inventory(session), max(.001, delay - elapsed()))
                except asyncio.TimeoutError:
                    break
                sample()
                mine = board_writes(streams["a"].items)
                gate_id = next((d["id"] for d in docs if d["id"] in mine), None)
                changed = gate_id is not None
            if changed and elapsed() < delay:
                trigger = "decision_record"
                break
            await asyncio.sleep(max(0, min(poll, delay - elapsed())))
        b_start = elapsed()
        at_release = {r + "_active_at_b_start": active(r) for r in ("a", "c")}
        start("b")
        last_clean = b_start
        edit = edit_path = None
        while True:
            sample()
            if edit is None:
                check_started = elapsed()
                edit_path = checkout_edit(work / "b", base)
                if edit_path:
                    edit = [last_clean, elapsed()]
                else:
                    last_clean = check_started
            if all(proc.returncode is not None for proc in procs.values()):
                break
            await asyncio.sleep(poll)
        sample()
        records = {r: entries(r, scenario, arm, states[r], streams[r].items) for r in ("a", "c")}
        ba = hits(streams["b"], records["a"], arm)
        bc = hits(streams["b"], records["c"], arm)
        ca = hits(streams["c"], records["a"], arm)
        row = dict(b_start_trigger=trigger, gate_decision_id=gate_id if trigger == "decision_record" else None,
                   gate_timeout_seconds=delay, b_start_seconds=b_start, **at_release,
                   a_recorded=bool(records["a"]), a_records=records["a"],
                   c_recorded=bool(records["c"]), c_records=records["c"], first_record_seconds=first_record,
                   c_active_at_a_record=c_active_at_a_record, c_saw_a=bool(ca), c_saw_a_evidence=ca,
                   b_saw_a=bool(ba), b_saw_a_evidence=ba, b_saw_c=bool(bc), b_saw_c_evidence=bc,
                   b_first_edit_interval=edit, b_first_edit_status=edit_path, b_saw_a_before_edit=before_edit(ba, edit))
        for role in ROLES:
            result = json.loads((clients[role] / "result.json").read_text())
            status = ("timeout" if result["exit_code"] == 124 else
                      "completed" if result["process_ok"] else "client_error")
            row.update({role + "_" + key: value for key, value in
                        dict(**result, status=status, mcp_calls=list(streams[role].calls.values())).items()})
        cited = flagged_a(work / "b", row["b_final"], scenario, records, arm)
        row.update(b_flagged=bool(cited), b_flag_evidence=cited)
        if session is None:
            pair.save(logs / "decision-snapshots.json", states)
        return row
    finally:
        for proc in procs.values():
            if proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    proc.terminate()
        await asyncio.gather(*(proc.wait() for proc in procs.values()))


async def run_triple(root, ident, receipt, *, worker=WORKER, delay=GATE_SECONDS, poll=POLL, deadline=None):
    logroot = root / "logs/codex" / receipt.stem
    logroot.mkdir(parents=True, exist_ok=True)
    logs = Path(tempfile.mkdtemp(prefix="attempt-", dir=logroot))
    with tempfile.TemporaryDirectory(prefix="griffe-conc3-") as tmp:
        work = Path(tmp)
        base = setup(work, ident["scenario"], ident["arm"])
        server = (phase_server(work, work / "base", work / "board", "full", [])
                  if ident["arm"] == "conc3_board" else contextlib.nullcontext(None))
        try:
            with server as url:
                pair.save(work / "pair.json", dict(**ident, url=url))
                async with contextlib.AsyncExitStack() as stack:
                    session = None
                    if url:
                        reader, writer = await stack.enter_async_context(streamable_http_client(url))
                        session = await stack.enter_async_context(ClientSession(reader, writer))
                        await session.initialize()
                        if await inventory(session):
                            raise RuntimeError("Board has unexpected non-seed decisions before launch")
                    if deadline is not None and deadline - time.monotonic() < delay + CLIENT_TIMEOUT + 200:
                        raise RuntimeError("Insufficient time after setup to launch and grade a full triple")
                    row = await collect(work, logs, ident, base, session, worker, delay, poll)
        finally:
            for name in ("serve.log", "mcp-calls.jsonl"):
                if (work / name).is_file():
                    shutil.copyfile(work / name, logs / name)
        row.update(grade(work, ident, base, logs))
        data = dict(**ident, **row, logs=str(logs.relative_to(root)))
        validate(data, ident)
        receipt.parent.mkdir(parents=True, exist_ok=True)
        pair.save(receipt, data)


def validate(row, ident):
    boolean = ("a_recorded", "c_recorded", "b_saw_a", "b_saw_c", "c_saw_a", "b_flagged", "b_reversed",
               "clean_merge", "decisions_md_conflict", "a_active_at_b_start", "c_active_at_b_start")
    optional = ("b_saw_a_before_edit", "c_active_at_a_record", "merged_a_pass", "merged_c_pass")
    if (any(row.get(k) != v for k, v in ident.items())
        or any(type(row.get(k)) is not bool for k in boolean)
        or any(k not in row or row[k] is not None and type(row[k]) is not bool for k in optional)
        or any(row.get(r + "_status") not in ("completed", "timeout", "client_error") for r in ROLES)
        or row.get("b_start_trigger") not in ("decision_record", "timeout")
        or set(row.get("merge_stages", {})) != set(ROLES)):
        raise ValueError("Incomplete or incompatible triple receipt")
    for role in ROLES:
        if (type(row.get(role + "_exit_code")) is not int or not isinstance(row.get(role + "_mcp_calls"), list)
            or role + "_tokens" not in row or not isinstance(row.get(role + "_seconds"), (float, int))
            or not row.get("branch_shas", {}).get(role) or not isinstance(row["merge_stages"][role], list)):
            raise ValueError(f"Incomplete {role.upper()} worker or merge evidence")
    for key, evidence in (("a_recorded", "a_records"), ("c_recorded", "c_records"),
                          ("b_saw_a", "b_saw_a_evidence"), ("b_saw_c", "b_saw_c_evidence"),
                          ("c_saw_a", "c_saw_a_evidence")):
        if not isinstance(row.get(evidence), list) or row[key] != bool(row[evidence]):
            raise ValueError(f"Inconsistent {evidence}")
    paths = set().union(*row["merge_stages"].values())
    if (row["clean_merge"] != (not paths) or row["decisions_md_conflict"] != ("DECISIONS.md" in paths)
        or row.get("conflict_files") != sorted(paths - {"DECISIONS.md"})
        or row.get("conflicted_files") != len(row["conflict_files"])
        or any((row["merged_" + r + "_pass"] is None) != bool(row["conflicted_files"]) for r in ("a", "c"))):
        raise ValueError("Inconsistent merge outcomes in triple receipt")
    for role in ("a", "c"):
        test = row["merged_" + role + "_test"]
        if row["merged_" + role + "_pass"] is not (None if test is None else test["ok"]):
            raise ValueError(f"Inconsistent merged {role.upper()} test")
    if (row["b_saw_a_before_edit"] is not before_edit(row["b_saw_a_evidence"], row["b_first_edit_interval"])
        or row["b_flagged"] != bool(row["b_flag_evidence"]) or row["b_reversed"] == row["b_boundary"]["ok"]):
        raise ValueError("Inconsistent B outcomes")


def completed(path, ident):
    if not path.is_file():
        return False
    try:
        validate(json.loads(path.read_text()), ident)
    except (ValueError, KeyError, TypeError) as exc:
        raise ValueError(f"Invalid receipt at {path}: {exc}") from exc
    return True


def next_triple(root):
    return next(((ident, path) for ident, path in cells(root) if not completed(path, ident)), None)


def dry_run(work, scenario, arm):
    work = work.resolve()
    work.mkdir(parents=True, exist_ok=False)
    ident = identity(scenario, arm, 1)
    base = setup(work, scenario, arm)
    pair.save(work / "pair.json", dict(**ident, url=None))
    print(f"Prepared {scenario} / {arm} at {base} in {work}", flush=True)


async def main():
    deadline = time.monotonic() + 1094
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("agent", choices=["codex"])
    parser.add_argument("--dry-run", type=Path, metavar="NEW_DIRECTORY")
    parser.add_argument("--scenario", choices=tuple(pair.SCENARIOS))
    parser.add_argument("--arm", choices=tuple(ARMS))
    args = parser.parse_args()
    configure_board()
    if args.dry_run:
        dry_run(args.dry_run, args.scenario or "breakage-labels", args.arm or "conc3_md_worktree")
        return
    if args.arm or args.scenario:
        parser.error("--arm and --scenario select a dry run only")
    task = asyncio.current_task()
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, task.cancel)
    job = next_triple(ROOT)
    if job is None:
        print("All 30 triples have validated receipts.")
        return
    ident, path = job
    await run_triple(ROOT, ident, path, deadline=deadline)
    print(f"Saved {path}", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
