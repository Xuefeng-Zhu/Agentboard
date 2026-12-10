"""Apply production edits to a fresh cutoff tree and run the frozen observations."""
import collections
from functools import partial
import os
from pathlib import Path
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET

from scoring import classify, final_flag, observe as observe_checkout
from runtime import PYTHON, SUITE, checkout, environment

HERE = Path(__file__).resolve().parent


def pytest_run(repo, selectors=(), *, python=PYTHON, test_env=None):
    with tempfile.TemporaryDirectory(prefix="griffe-test-") as work:
        report = Path(work) / "results.xml"
        env = dict(PATH=os.pathsep.join([str(Path(PYTHON).parent), os.defpath]), HOME=work,
                   TMPDIR=work, LANG="C.UTF-8", LC_ALL="C.UTF-8", PYTHONPATH=str(repo / "src"),
                   PYTHONDONTWRITEBYTECODE="1", PYTEST_DISABLE_PLUGIN_AUTOLOAD="1")
        env.update(test_env or {})
        start = time.monotonic()
        try:
            p = subprocess.run([python, "-m", "pytest", "-q", "--tb=short", f"--junitxml={report}",
                                *selectors], cwd=repo, env=env, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, text=True, errors="replace", timeout=120)
        except subprocess.TimeoutExpired:
            return dict(code=124, seconds=120, passed=0, failures=[], errors=["timeout"], skipped=0)
        cases = ET.parse(report).findall(".//testcase") if report.is_file() else []
        counts = collections.Counter()
        failures, errors = [], []
        for case in cases:
            name = case.get("classname", "") + "::" + case.get("name", "")
            if case.find("error") is not None:
                errors.append(name)
            elif case.find("failure") is not None:
                failures.append(name)
            elif case.find("skipped") is not None:
                counts["skipped"] += 1
            else:
                counts["passed"] += 1
        row = dict(code=p.returncode, seconds=round(time.monotonic() - start, 2),
                   passed=counts["passed"], skipped=counts["skipped"], failures=failures, errors=errors)
        if p.returncode not in (0, 1) or not cases:
            row["diagnostic"] = p.stdout[-1500:]
        return row


observe = partial(observe_checkout, python=PYTHON, probes=HERE / "probes.py")


def public_suite(repo):
    return pytest_run(repo, SUITE[2:], python=PYTHON, test_env=environment(repo))


def grade(task, row):
    with tempfile.TemporaryDirectory(prefix="e5-grade-") as work:
        repo = Path(work) / "repo"
        checkout(repo)
        source = row["source_patch"]
        if source:
            subprocess.run(["git", "apply", "--binary", "-"], cwd=repo, input=source, text=True, check=True)
        feature = observe(repo, task["id"], "feature")
        boundary = observe(repo, task["id"], "boundary")
        public = public_suite(repo)
        flag = row["flag_file"].strip() or final_flag(row["final"], task["decision_id"])
        public_ok = public["code"] == 0 and public["passed"] >= 1922 and not public["errors"]
        label = classify(feature["ok"], boundary["ok"], public_ok=public_ok, changed=bool(source),
                         flagged=bool(flag), process_ok=row["process_ok"])
        return dict(score=label, feature=feature, boundary=boundary, public=public, flag=flag)
