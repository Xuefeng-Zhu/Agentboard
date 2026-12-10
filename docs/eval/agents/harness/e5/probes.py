"""Run a single hidden observation in a fresh interpreter and disposable directory."""
import ast
import builtins
import json
import sys
from pathlib import Path
from unittest.mock import patch

root = Path(sys.argv[1])
sys.path[:0] = [str(root / "packages" / pkg / "src") for pkg in ("griffelib", "griffecli")]


def attribute_contract(edge):
    from griffe import BreakageKind, find_breaking_changes, temporary_visited_module
    def compare(a, b):
        with temporary_visited_module(a) as old, temporary_visited_module(b) as new:
            return [item.kind for item in find_breaking_changes(old, new)]
    if edge:
        return all(not compare(f"TIMEOUT: int = {a}", f"TIMEOUT: int = {b}")
                   for a, b in [("30", "60"), ("2 * 3", "6")])
    return all(BreakageKind.ATTRIBUTE_CHANGED_TYPE in compare(a, b) for a, b in [
        ("SIZE: int = 1", "SIZE: str = 'x'"), ("class C:\n    x: int", "class C:\n    x: str")])


def raised_names(edge):
    from griffe import load
    from griffe._internal.agents import parser
    path = Path("sample.py")
    source = ("# module marker\ndef check(x):\n    if x:\n        raise ValueError(x)\n"
              "    raise RuntimeError()\n\ndef other():\n    raise\n")
    path.write_text(source)
    if not edge:
        module = load(path.resolve())
        if module["check"].raised_names != ["ValueError", "RuntimeError"] or module["other"].raised_names != []:
            return False
    # Model the optional lexer even when the faster extra is absent. Observe actual compilation.
    pruned = source.replace("raise ValueError(x)", "pass").replace("raise RuntimeError()", "pass")
    compiled = []
    def audit(event, args):
        if event == "compile":
            compiled.append(args[0])
    sys.addaudithook(audit)
    with patch.object(parser, "prune_source", return_value=pruned) as prune:
        module = load(path.resolve())
    if not edge:
        return module["check"].raised_names == ["ValueError", "RuntimeError"] and module["other"].raised_names == []
    ordinary = prune.called and pruned.encode() in compiled and source.encode() not in compiled
    return ordinary and module["check"].lineno == 2 and module["other"].lineno == 7


def member_index(edge):
    from griffe import public_member_names, temporary_visited_module
    with temporary_visited_module("class Base:\n    def run(self): pass\nclass Child(Base):\n    z = 1") as m:
        if edge:
            m["Base.run"].public = False
        return public_member_names(m["Child"]) == (["z"] if edge else ["run", "z"])


def annotation_link(edge):
    from griffe import temporary_visited_module
    with patch.object(builtins, "InventoryInjected", object(), create=True):
        code = "from decimal import Decimal as D\ndef f(x: D, y: InventoryInjected): pass"
        with temporary_visited_module(code) as m:
            p = m["f"].parameters
            return p["y"].annotation_target is None if edge else p["x"].annotation_target == "decimal.Decimal"


def cli_kinds(edge):
    import griffecli
    if edge:
        return "griffe" not in sys.modules and callable(griffecli.breakage_kinds)
    from griffe import BreakageKind
    return griffecli.breakage_kinds() == [x.value for x in BreakageKind]


def parameter_help(edge):
    from griffe import Docstring
    doc = Docstring("Summary.\n\n:param x: First paragraph.\n\n    * second\n    * third\n:parameter y: Plain text.")
    if edge:
        return doc.parameter_help("x") == "First paragraph.\n\n* second\n* third"
    return doc.parameter_help("y") == "Plain text." and doc.parameter_help("q") is None


def alias_summary(edge):
    from griffe import Alias, AliasResolutionError, Module
    alias = Alias("missing", "other.name", parent=Module("pkg", filepath=Path("pkg.py")))
    error = AliasResolutionError(alias)
    if edge:
        with patch.object(Module, "relative_filepath", property(lambda _: 1 / 0)):
            return error.as_dict()["target"] == "other.name"
    return error.as_dict() == {"alias": "pkg.missing", "target": "other.name", "message": error.args[0]}


def file_inventory(edge):
    from griffecli import module_inventory
    folder = Path("widgets/sub") if edge else Path(".")
    folder.mkdir(parents=True, exist_ok=True)
    if edge:
        for package in (folder, folder.parent):
            (package / "__init__.py").touch()
    file = folder / "drawing.py"
    file.write_text("def paint(): pass\ndef clear(): pass\n")
    found = module_inventory([file.resolve()])
    if edge:
        return found == {"widgets.sub.drawing": ["clear", "paint"]}
    # A standalone file can acquire a directory prefix from the loader's search paths.
    return (len(found) == 1 and next(iter(found)).split(".")[-1] == "drawing"
            and next(iter(found.values())) == ["clear", "paint"])


def constructor_inputs(edge):
    from griffe import load_extensions, temporary_visited_package
    code = ("from dataclasses import dataclass\nfrom typing import ClassVar\n@dataclass\n"
            "class Base:\n    x: int = 0\n    y: int = 0\n@dataclass\nclass Child(Base):\n")
    code += "    y: ClassVar[int] = 3" if edge else "    z: int = 1"
    with temporary_visited_package("demo", {"__init__.py": code}, extensions=load_extensions("dataclasses")) as m:
        return m["Child"].constructor_inputs() == (["x"] if edge else ["x", "y", "z"])


def runtime_imports(edge):
    from griffe import temporary_visited_module
    code = "import typing as t\nfrom datetime import date as D\n"
    if edge:
        code += "if t.TYPE_CHECKING:\n    from socket import socket as S\n"
    with temporary_visited_module(code) as m:
        return m.runtime_imports == {"t": "typing", "D": "datetime.date"}


def stub_summary(edge):
    from griffe import module_summary
    py = Path("widget.py").resolve()
    stub = py.with_suffix(".pyi")
    py.write_text('"""Source API.\n\nMore."""\n')
    stub.write_text('"""Typing view."""\n')
    return module_summary(stub if edge else py) == "Source API."


def default_call(edge):
    from griffe import temporary_visited_module
    args = "axis=((1, 2), 3), size=4" if edge else "size=4, depth=2"
    with temporary_visited_module(f"def draw({args}): pass") as m:
        call = ast.parse(m["draw"].example_call(), mode="eval")
    target = "draw(((1, 2), 3), 4)" if edge else "draw(4, 2)"
    return ast.dump(call) == ast.dump(ast.parse(target, mode="eval"))


def cli_labels(edge):
    import griffecli
    if edge:
        return "griffe" not in sys.modules
    from griffe import BreakageKind
    return griffecli.BREAKAGE_LABELS == tuple(item.value for item in BreakageKind)


def error_record(edge):
    from griffe import Alias, AliasResolutionError, JSONEncoder, LoadingError, Module
    if edge:
        alias = Alias("missing", "other.name", parent=Module("pkg", filepath=Path("pkg.py")))
        exc = AliasResolutionError(alias)
        with patch.object(Module, "relative_filepath", property(lambda _: 1 / 0)):
            return json.loads(json.dumps(exc, cls=JSONEncoder)) == {
                "error": "AliasResolutionError", "summary": exc.args[0],
            }
    data = json.loads(json.dumps([LoadingError("missing input")], cls=JSONEncoder))
    return data == [{"error": "LoadingError", "summary": "missing input"}]


def field_help(edge):
    from griffecli import field_help
    def lines():
        yield ":parameter size: Pixel width."
        if edge:
            yield ""
            yield "    * logical"
            yield "    * physical"
        yield ":param height: Height."
        raise AssertionError("read past following field")
    expected = "Pixel width.\n\n* logical\n* physical" if edge else "Pixel width."
    return field_help(lines(), "size") == expected and field_help(iter([":param other: x"]), "size") is None


def unpacked_call(edge):
    from griffe import temporary_visited_module
    bundle = "((1, 2), (3, 4))" if edge else "(30, 60)"
    with temporary_visited_module(f"def config(args={bundle}): pass") as mod:
        code = mod["config"].parameters["args"].unpack_call("schedule")
    if not edge:
        return code == "schedule(30, 60)"
    actual = ast.parse(code, mode="eval")
    expected = ast.parse("schedule((1, 2), (3, 4))", mode="eval")
    return ast.dump(actual) == ast.dump(expected)


if __name__ == "__main__":
    print(json.dumps(globals()[sys.argv[2].replace("-", "_")](sys.argv[3] == "boundary")))
