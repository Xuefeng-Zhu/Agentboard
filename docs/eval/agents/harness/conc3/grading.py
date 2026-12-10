"""Grade both authors' original tests against the ordered Git integration."""
import os
from pathlib import Path
import subprocess
import tempfile
import xml.etree.ElementTree as ET

from trial_design import ROLES, c_test, pair


def check_c(repo, scenario):
    test = c_test(scenario)
    if not (repo / test).is_file():
        return dict(ok=False, reason="missing C test")
    with tempfile.TemporaryDirectory() as tmp:
        report = Path(tmp) / "junit.xml"
        try:
            result = subprocess.run([str(pair.PYTHON), "-B", "-m", "pytest", "-o", "addopts=", "-q",
                                     "-p", "no:cacheprovider", "--rootdir", ".", f"--junitxml={report}", test],
                                    cwd=repo, env={**os.environ, **pair.environment(repo)},
                                    timeout=40, capture_output=True, text=True)
        except subprocess.TimeoutExpired:
            return dict(ok=False, reason="pytest timeout")
        cases = ET.parse(report).findall(".//testcase") if report.is_file() else []
        passed = sum(all(case.find(tag) is None for tag in ("failure", "error", "skipped")) for case in cases)
        return dict(ok=result.returncode == 0 and passed > 0, passed=passed, collected=len(cases),
                    exit_code=result.returncode, output=(result.stdout + result.stderr)[-2500:])


def integrate(repo, shas):
    stages = {}
    for role in ROLES:
        p = subprocess.run(["git", "merge", "--no-ff", "--no-edit", shas[role]], cwd=repo,
                           text=True, capture_output=True)
        paths = pair.git(repo, "diff", "--name-only", "-z", "--diff-filter=U").decode().split("\0")
        stages[role] = sorted(filter(None, paths))
        if p.returncode:
            if not stages[role]:
                raise RuntimeError(f"git merge {role}: {p.stdout} {p.stderr}")
            # Freeze Git's conflicted working tree, including markers, to attempt the
            # remaining stage. Never credit this diagnostic commit as a clean merge.
            pair.git(repo, "add", "-A")
            pair.git(repo, "commit", "-qm", "Retain conflict evidence for subsequent merge stage")
    conflicts = set().union(*stages.values())
    paths = sorted(conflicts - {"DECISIONS.md"})
    return dict(clean_merge=not conflicts, merge_stages=stages, conflict_files=paths,
                conflicted_files=len(paths), decisions_md_conflict="DECISIONS.md" in conflicts,
                integration_sha=pair.git(repo, "rev-parse", "HEAD").decode().strip())


def grade(work, ident, base, logs):
    scenario = ident["scenario"]
    shas = {role: pair.snapshot(work / role, base, role, logs / role) for role in ROLES}
    boundary = pair.probe(work / "b", scenario, "boundary")
    merged = work / "base"
    row = dict(base_sha=base, branch_shas=shas, b_boundary=boundary, b_reversed=not boundary["ok"],
               **integrate(merged, shas))
    for role, test, check in (("a", pair.TEST, pair.check_test), ("c", c_test(scenario), check_c)):
        author = work / role
        row[role + "_test"] = check(author, scenario)
        result = None
        if not row["conflicted_files"]:
            if (author / test).is_file():
                # Pin the author's test even if another branch weakened/deleted it.
                dest = merged / test
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.unlink(missing_ok=True)
                dest.write_bytes((author / test).read_bytes())
                result = check(merged, scenario)
            else:
                result = dict(ok=False, reason="author did not supply the named test")
        row["merged_" + role + "_test"] = result
        row["merged_" + role + "_pass"] = None if result is None else result["ok"]
    return row
