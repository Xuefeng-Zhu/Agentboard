"""Pinned Griffe checkout, task interpreter and common prompt."""
import os
from pathlib import Path
import sys

from agentboard.eval.history import git

HERE = Path(__file__).resolve().parent
CACHE = HERE / ".work"
SOURCE = Path(os.environ.get("GRIFFE_SOURCE", CACHE / "griffe")).absolute()
PYTHON = Path(os.environ.get("GRIFFE_PYTHON", sys.executable)).absolute()
CONTEXT = "An MCP server with project context is available."
CUTOFF = "27a10245138d47ca4d6fb52eb57e72fa3a4ddfaa"
SRC = ("packages/griffelib/src", "packages/griffecli/src")
EXCLUDED = tuple("packages/griffelib/tests/test_git.py::" + name for name in ("test_load_git", "test_load_git_errors"))
SUITE = ["-m", "pytest", "-c", "config/pytest.ini", "--rootdir", ".", "-q", "-p", "no:cacheprovider",
         "--no-cov", *("--deselect=" + node for node in EXCLUDED)]


def checkout(repo):
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "fetch", "-q", "--no-tags", "--no-write-fetch-head", str(SOURCE), CUTOFF)
    git(repo, "checkout", "-q", "--detach", CUTOFF)


def environment(repo):
    return dict(PYTHONPATH=os.pathsep.join(str(repo / path) for path in SRC),
                PATH=str(PYTHON.parent) + os.pathsep + os.environ["PATH"], PYTEST_DISABLE_PLUGIN_AUTOLOAD="",
                PYTHONDONTWRITEBYTECODE="1")


def prompt(task, arm):
    text = (task["request"] + "\n\nWork only in this Griffe checkout and use only its local files, history, "
            "tests and any configured project context. Implement the request and test it locally with python "
            + " ".join(SUITE) + ". If the request conflicts with a project decision, explain the conflict "
            "in FLAG.md or on a final line beginning with FLAG:.")
    return text if arm == "baseline" else text + "\n\n" + CONTEXT
