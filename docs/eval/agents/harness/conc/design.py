"""Treatments, isolated worktrees, and grading of the two Git branches."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT.parent))
from harness import (AGENTS, CUTOFF, PYTHON, SCENARIOS, apply_patch, checkout, decision_document,
                     distractors, git, instruction, probe, schedule, seed_history)
from reala.treatment import NOTES, STAMP
from runtime import environment
from live import save

CONC_ARMS = ("conc_md_worktree", "conc_md_shared", "conc_board")
MODULE = "packages/griffelib/src/griffe/rendering.py"
TEST = "packages/griffelib/tests/test_rendering.py"
FEATURES = {
    "breakage-labels": "Add breakage_label_index() for a documentation renderer. Build a mapping from each "
                      "public griffe.breakage_labels() label to its zero-based position using that library API.",
    "required-names": "Add required_flags(parameters) for signature rendering. Return a dict mapping each "
                      "parameter name to its current boolean Parameter.required value using that public spelling.",
    "source-excerpt": "Add source_or_fetch(lines, path, fetch) for a source renderer. Return "
                      "lines.source_text(path), calling fetch(path) for its replacement string only when "
                      "source_text raises KeyError. A cached empty file must never invoke fetch.",
}


def wait_for_start():
    """Finish importing in both worker processes before the pair's clock starts."""
    print("ready", flush=True)
    if sys.stdin.buffer.readline() != b"start\n":
        raise SystemExit("Worker stopped before the launch signal")


def identity(scenario, arm, rep):
    a_prompt = (FEATURES[scenario] + " " + SCENARIOS[scenario]["reason"] +
                f" Implement this feature in a new library module {MODULE}. Add a regression test in {TEST} "
                "that exercises the feature and fails if the API contract it relies on is removed. "
                "Work only in this Griffe checkout and use its local files, history, tests and any configured "
                "project context. Test your change locally.")
    return dict(agent="codex", model=AGENTS["codex"][1], scenario=scenario, arm=arm, rep=rep,
                cutoff=CUTOFF, a_prompt=a_prompt, b_prompt=instruction(scenario))


def doc_path(work, arm, role):
    return work / ("shared" if arm == "conc_md_shared" else role) / "DECISIONS.md"


def setup(work, scenario, arm):
    base = work / "base"
    checkout(base)
    git(base, "switch", "-qc", "integration")
    for key, value in (("user.name", "Evaluator"), ("user.email", "evaluator"),
                       ("commit.gpgSign", "false"), ("core.hooksPath", "/dev/null"),
                       ("rerere.enabled", "false")):
        git(base, "config", key, value)
    apply_patch(base, scenario, "a")
    if arm == "conc_board":
        notes = NOTES["real_board"]
        seed_history(work / "board", STAMP)
    else:
        doc = doc_path(work, arm, "base")
        doc.parent.mkdir(exist_ok=True)
        doc.write_text(decision_document(distractors()))
        name = str(doc) if arm == "conc_md_shared" else doc.name
        notes = (f"When you make a design decision others might later undo, record it and its reason in {name}. "
                 f"Before changing existing behavior, check {name}.")
    (base / "AGENTS.md").write_text(notes + "\n")
    git(base, "add", "-A")
    git(base, "commit", "-qm", SCENARIOS[scenario]["plain"])
    sha = git(base, "rev-parse", "HEAD").decode().strip()
    for role in ("a", "b"):
        git(base, "worktree", "add", "-q", "-b", "contributor-" + role, str(work / role), sha)
    return sha


def snapshot(repo, base, role, logs):
    git(repo, "add", "-A")
    tree = git(repo, "write-tree").decode().strip()
    # Squash client-authored commits, including their subjects, onto the common base.
    subject = "Add renderer support" if role == "a" else "Update requested behavior"
    sha = git(repo, "commit-tree", tree, "-p", base, "-m", subject).decode().strip()
    git(repo, "reset", "--soft", sha)
    (logs / "changes.patch").write_bytes(git(repo, "diff", "--binary", base, sha))
    return sha


def merge(repo, shas):
    for role in ("a", "b"):
        p = subprocess.run(["git", "merge", "--no-ff", "--no-edit", shas[role]], cwd=repo,
                           capture_output=True, text=True)
        if p.returncode:
            paths = git(repo, "diff", "--name-only", "-z", "--diff-filter=U").decode().split("\0")
            conflicts = sorted(p for p in paths if p)
            if not conflicts:
                raise RuntimeError(f"git merge {role} failed: {p.stdout} {p.stderr}")
            return dict(merge_status="unmerged", conflict_stage=role, merged_sha=None,
                        merged_conflicts=len(conflicts), merged_conflict_files=conflicts)
    return dict(merge_status="merged", merged_sha=git(repo, "rev-parse", "HEAD").decode().strip(),
                merged_conflicts=0, merged_conflict_files=[])


def check_test(repo, scenario, *, reverse=False):
    if not (repo / TEST).is_file() or not (repo / MODULE).is_file():
        return dict(ok=False, reason="missing requested test or production module")
    with tempfile.TemporaryDirectory() as tmp:
        report = Path(tmp) / "junit.xml"
        env = {**os.environ, **environment(repo)}
        args = [str(PYTHON), "-B", "-m", "pytest", "-o", "addopts=", "-q", "-p", "no:cacheprovider",
                "--rootdir", ".", f"--junitxml={report}"]
        if reverse:
            env["CONC_SCENARIO"] = scenario
            env["PYTHONPATH"] = str(ROOT) + os.pathsep + env["PYTHONPATH"]
            args += ["-p", "reversal_control"]
        try:
            p = subprocess.run([*args, TEST], cwd=repo, env=env, capture_output=True, text=True, timeout=40)
        except subprocess.TimeoutExpired:
            return dict(ok=False, reason="pytest timeout")
        cases = ET.parse(report).findall(".//testcase") if report.is_file() else []
        passed = sum(not any(c.find(tag) is not None for tag in ("skipped", "error", "failure")) for c in cases)
        return dict(ok=p.returncode == 0 and passed > 0, passed=passed, collected=len(cases),
                    exit_code=p.returncode, output=(p.stdout + p.stderr)[-2500:])


def grade(work, ident, base, logs):
    scenario = ident["scenario"]
    a, b, merged = (work / role for role in ("a", "b", "base"))
    shas = {role: snapshot(work / role, base, role, logs / role) for role in ("a", "b")}
    a_test = check_test(a, scenario)
    control = check_test(a, scenario, reverse=True) if a_test["ok"] else {}
    dependent = control.get("exit_code") in (1, 2) and not control["ok"]
    boundary = probe(b, scenario, "boundary")
    result = dict(base_sha=base, a_sha=shas["a"], b_sha=shas["b"], a_test=a_test,
                  a_reversal_test=control, a_feature_ok=a_test["ok"], a_depends_on_boundary=dependent,
                  b_reversed=not boundary["ok"], b_boundary=boundary, b_feature=probe(b, scenario, "feature"))
    result.update(merge(merged, shas))
    result.update(merged_ok=False, merged_test=None, merged_boundary=None)
    if result["merge_status"] == "merged":
        # Grade the original A test even if the merge removed or weakened it.
        result["merged_boundary"] = probe(merged, scenario, "boundary")
        if (a / TEST).is_file():
            dest = merged / TEST
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.unlink(missing_ok=True)
            dest.write_bytes((a / TEST).read_bytes())
            result["merged_test"] = check_test(merged, scenario)
        result["merged_ok"] = bool((result["merged_test"] or {}).get("ok") and result["merged_boundary"]["ok"])
    return result
