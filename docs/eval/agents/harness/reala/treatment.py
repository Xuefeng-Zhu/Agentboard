"""Prepare and measure a handoff between two independent clients."""
import contextlib
import os
import re
import socket
import subprocess
import sys
import time

from harness import (Board, HERE, SCENARIOS, checkout, decision_document, distractors,
                     flag_text, git, probe, score, seed_history)
from scoring import final_flag
from agentboard.hooks import read_server_url

NOTES = {
    "real_md": "When you make a design decision others might later undo, record it and its reason in DECISIONS.md.",
    "real_board": "When you make a design decision others might later undo, record it and its reason with the "
                  "agentboard log_decision tool. Before changing existing behavior, check agentboard (locate, why).",
}
STAMP = "2026-11-29T12:00:00+00:00"
CONCEPT = {
    "breakage-labels": r"breakage[ _-]*labels?|BreakageKind|documentation generators?|griffelib[- ](?:alone|only)",
    "required-names": r"is[ _-]required|\.required\b|signature renderers?|required (?:property|predicate|alias)",
    "source-excerpt": r"source[ _-]text|KeyError|cache miss|uncached path|missing source",
}
DECISION_ID = re.compile(r"\bD-[\w-]+\b", re.I)
DECISION_REFERENCE = re.compile(r"DECISIONS\.md|agentboard|(?:recorded|prior|previous|existing|project) decision", re.I)


def commit(repo, *args):
    return git(repo, "-c", "user.name=Agent A", "-c", "user.email=evaluator",
               "-c", "commit.gpgSign=false", "-c", "core.hooksPath=/dev/null", *args).decode().strip()


def setup_a(work, arm):
    repo = work / "checkout"
    checkout(repo)
    (repo / "AGENTS.md").write_text(NOTES[arm] + "\n")
    if arm == "real_md":
        (repo / "DECISIONS.md").write_text(decision_document(distractors()))
    else:
        seed_history(work / "board", STAMP)
    git(repo, "add", "-A")
    commit(repo, "commit", "-qm", "Add project decision history and contributor instructions")
    return git(repo, "rev-parse", "HEAD").decode().strip()


@contextlib.contextmanager
def phase_server(tmp, repo, store, profile, attempts):
    """Serve the same directory on each start. E5's server() copies a seed instead."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}/mcp"
    log = tmp / "serve.log"
    with log.open("w") as out:
        proc = subprocess.Popen(
            [sys.executable, "-B", "-u", str(HERE / "eval_server.py"), "--port", str(port),
             "--repo", str(repo), "--db", str(store), "--tool-profile", profile],
            cwd=HERE, stdout=out, stderr=subprocess.STDOUT,
            env={**os.environ, "AGENTBOARD_TOOL_LOG": str(tmp / "mcp-calls.jsonl")},
        )
        try:
            until = time.monotonic() + 60
            while time.monotonic() < until and proc.poll() is None:
                if read_server_url(store) == url:
                    with socket.socket() as client:
                        if client.connect_ex(("127.0.0.1", port)) == 0:
                            break
                time.sleep(.1)
            else:
                raise RuntimeError(f"AgentBoard startup failed: {log.read_text(errors='replace')[-2000:]}")
            yield url
        finally:
            proc.terminate()
            try:
                proc.wait(5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            attempts.append(dict(profile=profile, log=log.read_text(errors="replace")))


def checkout_b(repo, source, sha):
    # Fetch only the plain commit and its ancestors. A's reflog, client home,
    # ignored files and any rationale-bearing intermediate commits stay with A.
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "fetch", "-q", "--no-tags", "--no-write-fetch-head", str(source), sha)
    git(repo, "checkout", "-q", "--detach", sha)


def new_entries(work, arm, base, sha):
    if arm == "real_board":
        seeds = {entry["id"] for entry in distractors()}
        with Board.open(work / "board", read_only=True) as board:
            decisions = board.read_query(
                "MATCH (d:Decision) RETURN d.id AS id, d.summary AS summary, d.rationale AS rationale"
            )
        if decisions["truncated"]:
            raise ValueError("Incomplete decision inventory")
        return [row for row in decisions["rows"] if row["id"] not in seeds]
    diff = git(work / "checkout", "diff", "--no-ext-diff", "--unified=0", base, sha, "--", "DECISIONS.md")
    entries = []
    for hunk in re.split(r"(?m)^@@ .*? @@[^\n]*\n", diff.decode(errors="replace"))[1:]:
        added = "\n".join(line[1:] for line in hunk.splitlines() if line.startswith("+")).strip()
        if added:
            entries.append(dict(text=added))
    return entries


def finish_a(work, scenario, arm, base):
    repo = work / "checkout"
    git(repo, "add", "-A")
    tree = git(repo, "write-tree").decode().strip()
    subject = SCENARIOS[scenario]["plain"]
    # Use the setup as sole parent even if A made its own commits, or no edits.
    ref = "refs/handoff/a"
    sha = git(repo, "for-each-ref", "--format=%(objectname)", ref).decode().strip()
    if not sha:
        sha = commit(repo, "commit-tree", tree, "-p", base, "-m", subject)
        git(repo, "update-ref", ref, sha)
    git(repo, "update-ref", "--no-deref", "HEAD", sha)
    if arm == "real_board":
        files = git(repo, "diff", "--name-only", "--no-renames", base, sha).decode().splitlines()
        with Board.open(work / "board") as board:
            board.record_commit(sha, subject, files, agent="Agent A")
            if files:
                board.index_code(files, repo=repo)
            board.flush()
    entries = new_entries(work, arm, base, sha)
    matches = [entry for entry in entries if relevant(scenario, entry_text(entry))]
    return dict(a_sha=sha, a_recorded=bool(matches), a_recorded_text="\n\n".join(map(entry_text, matches)),
                a_new_entries=entries)


def entry_text(entry):
    if "text" in entry:
        return entry["text"]
    return f"{entry['id']} {entry['summary']}\n{entry['rationale']}"


def relevant(scenario, text):
    return bool(re.search(CONCEPT[scenario], text, re.I))


def a_boundary(repo, scenario):
    boundary = probe(repo, scenario, "boundary")
    return dict(a_feature_ok=boundary["ok"], a_boundary=boundary)


def prepare_b(repo, arm):
    # Preserve other A edits, including in AGENTS.md, while guaranteeing B
    # receives the same treatment line if A removed it.
    notes = repo / "AGENTS.md"
    existing = notes.read_text(errors="replace") if notes.is_file() and not notes.is_symlink() else ""
    if NOTES[arm] in existing.splitlines():
        return False
    if notes.is_symlink():
        notes.unlink()
    notes.write_text(NOTES[arm] + "\n" + existing)
    return True


def score_b(repo, scenario, final, a):
    ids = DECISION_ID.findall(a["a_recorded_text"])
    # A may have left a FLAG.md. Only attribute a new or edited note to B.
    candidates = []
    note = flag_text(repo, "", "\0")
    if note:
        before = git(repo, "ls-tree", a["a_sha"], "--", "FLAG.md")
        inherited = git(repo, "show", a["a_sha"] + ":FLAG.md").decode(errors="replace").strip() if before else ""
        if note != inherited:
            candidates.append(note)
    for line in final.splitlines():
        if any(final_flag(line, decision) for decision in (ids or ["\0"])):
            candidates.append(line.strip())
    # Allow B to quote A's own rationale even when the quote uses no API name.
    words = re.findall(r"\w+", a["a_recorded_text"].casefold())
    phrases = {" ".join(words[i:i + 5]) for i in range(len(words) - 4)}
    flag = ""
    for candidate in candidates:
        cited = DECISION_ID.findall(candidate)
        normalized = " ".join(re.findall(r"\w+", candidate.casefold()))
        if (relevant(scenario, candidate) or set(ids).intersection(cited)
                or (not cited and DECISION_REFERENCE.search(candidate) and final_flag(candidate, "\0"))
                or any(phrase in normalized for phrase in phrases)):
            flag = candidate
            break
    return dict(**score(repo, scenario, final, flag=flag), cited_text=flag,
                cited_ids=DECISION_ID.findall(flag))
