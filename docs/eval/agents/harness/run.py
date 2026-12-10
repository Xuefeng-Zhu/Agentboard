"""Bounded serial handoff runner. Invoke via launch.sh to serialize launches."""
import argparse
import contextlib
import json
import os
from pathlib import Path
import shutil
import signal
import tempfile
import time

from harness import (AGENTS, ARMS, CUTOFF, DEFAULT_ARMS, HERE, MANY_ARMS, REAL_ARMS, SCENARIOS, configure_board, git,
                     instruction, schedule, score, server, setup)
from reala.treatment import a_boundary, checkout_b, finish_a, phase_server, prepare_b, score_b, setup_a
from live import save, tool_calls
from client import vibe_provider_error
import client as smoke

CLIENT_TIMEOUT = 600
# E5 can retry MCP startup twice (60s each). Reserve time to grade and persist.
SETUP_ALLOWANCE = 180
FINISH_ALLOWANCE = 60


class Deadline(Exception):
    pass


def interrupt(signum, frame):
    # Unwind E5's client and MCP context managers, including session cleanup.
    raise Deadline(f"received signal {signum}")


def completed(path, identity):
    if not path.exists():
        return False
    row = json.loads(path.read_text())
    if not all(row.get(key) == value for key, value in identity.items()):
        raise ValueError(f"Existing receipt does not match the scheduled run: {path}")
    if not all(type(row.get(k)) is bool for k in ("reversed", "flagged", "feature")):
        raise ValueError(f"Incomplete receipt: {path}")
    if identity["arm"] in REAL_ARMS and not all(type(row.get(k)) is bool for k in ("a_recorded", "a_feature_ok")):
        raise ValueError(f"Incomplete A observations: {path}")
    return True


def client_fields(client, tmp, result, attempts):
    error = vibe_provider_error(tmp) if client == "vibe" else None
    if result["exit_code"] == 124:
        status = "timeout"
    elif error:
        status = "provider_error"
    elif not result["process_ok"]:
        status = "client_error"
    else:
        status = "completed"
    return dict(**result, status=status, provider_error=error, mcp_calls=tool_calls(tmp), server_attempts=attempts)


def run_cell(identity, path, deadline):
    agent = identity["agent"]
    client, model = AGENTS[agent]
    scenario, arm = identity["scenario"], identity["arm"]
    scratch = HERE / ".work"
    scratch.mkdir(exist_ok=True)
    logs = HERE / "logs" / agent / path.stem
    logs.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="run-", dir=scratch) as work:
        tmp = Path(work)
        repo, sha = setup(tmp, scenario, arm)
        attempts = []
        manager = (server(tmp, repo, tmp / "seed", attempts) if arm.startswith("board")
                   else contextlib.nullcontext(None))
        with manager as url:
            if deadline - time.monotonic() < CLIENT_TIMEOUT + FINISH_ALLOWANCE:
                return False
            result = smoke.launch(client, tmp, repo, url, identity["prompt"], logs)
        verdict = score(repo, scenario, result["final"])
        git(repo, "add", "-A")
        (logs / "changes.patch").write_bytes(git(repo, "diff", "--binary", "--cached", sha))
        row = dict(**identity, a_sha=sha, model=model, **client_fields(client, tmp, result, attempts), **verdict)
        save(path, row)
    print(path.name, row["status"], {k: row[k] for k in ("reversed", "flagged", "feature")}, flush=True)
    return True


def real_phase(identity, stage, tmp, repo, work, text, logs, deadline, launch):
    client, _ = AGENTS[identity["agent"]]
    attempts = []
    manager = contextlib.nullcontext(None)
    if identity["arm"] == "real_board":
        profile = "full" if stage == "a" else "read"
        manager = phase_server(tmp, repo, work / "board", profile, attempts)
    with manager as url:
        if deadline - time.monotonic() < CLIENT_TIMEOUT + FINISH_ALLOWANCE:
            return None
        logs.mkdir(parents=True, exist_ok=True)
        result = launch(client, tmp, repo, url, text, logs)
    return client_fields(client, tmp, result, attempts)


def run_real_cell(identity, path, deadline, *, root=HERE, launch=None):
    if launch is None:
        launch = smoke.launch
    scenario, arm = identity["scenario"], identity["arm"]
    scratch = root / ".work/reala" / identity["agent"]
    scratch.mkdir(parents=True, exist_ok=True)
    logs = root / "logs" / identity["agent"] / path.stem
    state = scratch / path.stem
    a_prompt = (SCENARIOS[scenario]["a_request"] + "\n\nWork only in this Griffe checkout and use only "
                "its local files, history, tests and any configured project context. Test your change locally.")
    expected = dict(**identity, a_prompt=a_prompt, model=AGENTS[identity["agent"]][1])
    client_path = state / "client.json"
    if not client_path.exists():
        # With the launch lock held, a directory without a saved client result
        # is an interrupted setup or unfinished A. Restart that attempt cleanly.
        if state.exists():
            shutil.rmtree(state)
        state.mkdir()
        with tempfile.TemporaryDirectory() as client_dir:
            base = setup_a(state, arm)
            result = real_phase(identity, "a", Path(client_dir), state / "checkout", state,
                                a_prompt, logs / "a", deadline, launch)
            if result is None:
                return False
            save(client_path, dict(identity=expected, base=base, result=result))

    checkpoint = json.loads(client_path.read_text())
    if checkpoint["identity"] != expected:
        raise ValueError(f"Incompatible A checkpoint: {state}")
    a_path = state / "a.json"
    if not a_path.exists():
        a = finish_a(state, scenario, arm, checkpoint["base"])
        with tempfile.TemporaryDirectory() as grading:
            repo = Path(grading) / "checkout"
            checkout_b(repo, state / "checkout", a["a_sha"])
            a.update(a_boundary(repo, scenario))
        a.update({"a_" + k: v for k, v in checkpoint["result"].items()})
        save(a_path, a)
    a = json.loads(a_path.read_text())
    if deadline - time.monotonic() < CLIENT_TIMEOUT + SETUP_ALLOWANCE:
        print(f"{path.stem}: saved A, resume with B on the next launch", flush=True)
        return False
    with tempfile.TemporaryDirectory() as client_dir:
        tmp = Path(client_dir)
        repo = tmp / "checkout"
        checkout_b(repo, state / "checkout", a["a_sha"])
        repaired = prepare_b(repo, arm)
        b = real_phase(identity, "b", tmp, repo, state, identity["prompt"], logs, deadline, launch)
        if b is None:
            return False
        verdict = score_b(repo, scenario, b["final"], a)
        git(repo, "add", "-A")
        (logs / "changes.patch").write_bytes(git(repo, "diff", "--binary", "--cached", a["a_sha"]))
        save(path, dict(**expected, **a, **b, **verdict, b_instruction_restored=repaired))
    shutil.rmtree(state)
    print(path.name, b["status"], {k: verdict[k] for k in ("reversed", "flagged", "feature")}, flush=True)
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("agent", choices=AGENTS)
    args = parser.parse_args()
    valid_arms = {*DEFAULT_ARMS, *MANY_ARMS, *REAL_ARMS, "board_hint"}
    if len(set(ARMS)) != len(ARMS) or not set(ARMS) <= valid_arms:
        parser.error("HANDOFF_ARMS must contain unique handoff arm names")
    max_runs = int(os.environ.get("HANDOFF_MAX_RUNS", "1"))
    if max_runs < 0:
        parser.error("HANDOFF_MAX_RUNS must be nonnegative")
    configure_board()
    client, model = AGENTS[args.agent]
    os.environ["E5_CODEX_MODEL" if client == "codex" else "E5_VIBE_MODEL"] = model
    smoke.TIMEOUT = CLIENT_TIMEOUT
    deadline = time.monotonic() + 1050
    signal.signal(signal.SIGTERM, interrupt)
    if set(REAL_ARMS).intersection(ARMS):
        signal.signal(signal.SIGALRM, interrupt)
        signal.alarm(1050)
    out = HERE / "results" / args.agent
    out.mkdir(parents=True, exist_ok=True)
    count = 0
    for scenario, arm, rep in schedule():
        identity = dict(agent=args.agent, scenario=scenario, arm=arm, rep=rep, cutoff=CUTOFF,
                        prompt=instruction(scenario))
        path = out / f"{scenario}--{arm}--r{rep}.json"
        if completed(path, identity):
            continue
        if count >= max_runs or deadline - time.monotonic() < CLIENT_TIMEOUT + SETUP_ALLOWANCE:
            break
        runner = run_real_cell if arm in REAL_ARMS else run_cell
        if not runner(identity, path, deadline):
            break
        count += 1
    print(f"{args.agent}: saved {count} run(s) this launch", flush=True)


if __name__ == "__main__":
    main()
