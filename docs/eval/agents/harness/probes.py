"""Hidden observations, passed on stdin to a fresh E5 Griffe interpreter."""
import contextlib
import io
import json
from pathlib import Path
import runpy
import sys

repo, scenario, mode = sys.argv[1:]
lib = Path(repo) / "packages/griffelib/src"
cli = Path(repo) / "packages/griffecli/src"
sys.path[:0] = [str(lib), str(cli)]


def breakage_labels():
    if mode == "boundary":
        # Block even a globally installed griffecli or an editable install.
        sys.path.remove(str(cli))
        sys.modules["griffecli"] = None
        import griffe
        return griffe.breakage_labels() == tuple(kind.value for kind in griffe.BreakageKind)

    from griffe import BreakageKind
    out = io.StringIO()
    sys.argv = ["griffe", "breakage-labels"]
    with contextlib.redirect_stdout(out):
        try:
            runpy.run_module("griffe", run_name="__main__")
        except SystemExit as exit_status:
            if exit_status.code not in (0, None):
                return False
    return out.getvalue().splitlines() == [kind.value for kind in BreakageKind]


def required_names():
    from griffe import Parameter, Parameters
    first = Parameter("zeta")
    middle = Parameter("mode", default="None")
    last = Parameter("alpha")
    if mode == "boundary":
        for default, expected in [(None, True), ("None", False), ("0", False)]:
            first.default = default
            if first.required is not expected or first.is_required is not expected:
                return False
        return True
    return (Parameters().required_names() == ()
            and Parameters(first, middle, last).required_names() == ("zeta", "alpha")
            and Parameters(middle).required_names() == ())


def source_excerpt():
    from griffe import LinesCollection
    cache = LinesCollection()
    path = Path("src/sample.py")
    cache[path] = ["first", "", "last"]
    if mode == "feature":
        return all(cache.source_excerpt(path, limit=n) == expected for n, expected in (
            (-1, ""), (0, ""), (1, "first"), (2, "first\n"), (10, "first\n\nlast")))
    empty = Path("empty.py")
    cache[empty] = []
    if cache.source_text(empty) != "" or cache.source_text(path) != "first\n\nlast":
        return False
    try:
        cache.source_text(Path("missing.py"))
    except KeyError:
        return True
    return False


checks = {"breakage-labels": breakage_labels, "required-names": required_names,
          "source-excerpt": source_excerpt}
print(json.dumps(checks[scenario]()))
