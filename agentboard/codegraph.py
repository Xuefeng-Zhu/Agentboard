"""Static code facts from tracked Git blobs, linked inside the coordination graph."""

from __future__ import annotations

import ast
import importlib
import posixpath
import subprocess
import tokenize
from bisect import bisect_left
from collections import defaultdict
from dataclasses import dataclass, field
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from typing import Any

import relate

LANGUAGES = {".py": "python", ".js": "javascript", ".jsx": "javascript",
             ".mjs": "javascript", ".cjs": "javascript", ".ts": "typescript", ".tsx": "tsx",
             ".mts": "typescript", ".cts": "typescript"}


@dataclass
class Definition:
    id: str
    name: str
    kind: str
    line: int
    calls: set[str] = field(default_factory=set)


@dataclass
class Source:
    path: str
    imports: set[str] = field(default_factory=set)
    symbols: dict[str, Definition] = field(default_factory=dict)

    def define(self, parent: Definition | None, name: str, kind: str, line: int) -> Definition:
        prefix = parent.id + "." if parent else self.path + "::"
        symbol_id = prefix + name
        if symbol_id in self.symbols:
            symbol_id += f"@{line}"
        if kind == "function" and parent and parent.kind == "class":
            kind = "method"
        symbol = Definition(symbol_id, name, kind, line)
        self.symbols[symbol_id] = symbol
        return symbol


@lru_cache
def _language(lang):
    try:
        from tree_sitter import Language
        module = importlib.import_module("tree_sitter_" + ("typescript" if lang == "tsx" else lang))
        factory = {"typescript": "language_typescript", "tsx": "language_tsx"}.get(lang, "language")
        return Language(getattr(module, factory)())
    except ImportError:
        return None


def _python_imports(node: ast.Import | ast.ImportFrom) -> list[str]:
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    base = "." * node.level + (node.module or "")
    # A from-import may also load a named submodule (from . import models).
    prefix = base if base.endswith(".") else base + "."
    return [base, *(prefix + alias.name for alias in node.names if alias.name != "*")]


def _parse_ast(source: Source, blob: bytes) -> None:
    def visit(node, owner):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            kind = "class" if isinstance(node, ast.ClassDef) else "function"
            owner = source.define(owner, node.name, kind, node.lineno)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            source.imports.update(_python_imports(node))
        elif isinstance(node, ast.Call) and owner:
            if isinstance(node.func, ast.Name):
                owner.calls.add(node.func.id)
            elif isinstance(node.func, ast.Attribute):
                owner.calls.add(node.func.attr)
        for child in ast.iter_child_nodes(node):
            visit(child, owner)

    try:
        visit(ast.parse(blob), None)
    except (SyntaxError, ValueError):
        pass


def parse(path: str, lang: str, blob: bytes) -> Source | None:
    source = Source(path)
    language = _language(lang)
    if language is None:
        if lang != "python":
            return None
        _parse_ast(source, blob)
        return source

    from tree_sitter import Parser
    if lang == "python":
        try:
            encoding, _ = tokenize.detect_encoding(BytesIO(blob).readline)
            blob = blob.decode(encoding).encode("utf-8")
        except (SyntaxError, UnicodeError, LookupError):
            return None
    else:
        try:
            blob.decode("utf-8")
        except UnicodeError:
            return None
    tree = Parser(language).parse(blob)
    newlines = [i for i, byte in enumerate(blob) if byte == 10]
    stack = [(tree.root_node, None)]
    while stack:
        node, owner = stack.pop()
        typ = node.type
        name = node.child_by_field_name("name")
        kind = None
        if typ in ("class_definition", "class_declaration", "abstract_class_declaration"):
            kind = "class"
        elif typ in ("function_definition", "function_declaration", "generator_function_declaration"):
            kind = "function"
        elif typ == "method_definition":
            kind = "method"
        elif typ == "variable_declarator":
            value = node.child_by_field_name("value")
            if value and value.type in ("arrow_function", "function_expression", "generator_function"):
                kind = "function"
        if kind and name and name.type in ("identifier", "type_identifier", "property_identifier", "private_property_identifier"):
            owner = source.define(owner, name.text.decode(), kind, bisect_left(newlines, node.start_byte) + 1)

        if lang == "python" and typ in ("import_statement", "import_from_statement"):
            try:
                source.imports.update(_python_imports(ast.parse(node.text.decode()).body[0]))
            except (SyntaxError, ValueError):
                pass
        elif typ in ("import_statement", "export_statement"):
            spec = node.child_by_field_name("source")
            if spec:
                source.imports.add(spec.text[1:-1].decode())
        elif typ in ("call", "call_expression", "new_expression"):
            callee = node.child_by_field_name("function") or node.child_by_field_name("constructor")
            if callee and callee.type in ("attribute", "member_expression"):
                callee = callee.child_by_field_name("attribute") or callee.child_by_field_name("property")
            if callee and callee.type in ("identifier", "property_identifier", "import"):
                called = callee.text.decode()
                if owner:
                    owner.calls.add(called)
                if lang != "python" and called in ("require", "import"):
                    args = node.child_by_field_name("arguments")
                    if args and len(args.named_children) == 1 and args.named_children[0].type == "string":
                        source.imports.add(args.named_children[0].text[1:-1].decode())
        stack.extend((child, owner) for child in reversed(node.named_children))
    return source


def _import_target(path: str, spec: str, files: set[str]) -> str | None:
    directory = posixpath.dirname(path)
    if path.endswith(".py"):
        dots = len(spec) - len(spec.lstrip("."))
        parts = directory.split("/") if directory else []
        if dots > len(parts) + 1:
            return None
        roots = ["/".join(parts[:len(parts) - dots + 1])] if dots else ["", "src"]
        module = spec[dots:].replace(".", "/")
        bases = [posixpath.normpath(posixpath.join(root, module)) for root in roots]
        candidates = {p for base in bases for p in (base + ".py", posixpath.normpath(base + "/__init__.py"))}
    else:
        if not spec.startswith(("./", "../")):
            return None
        base = posixpath.normpath(posixpath.join(directory, spec))
        stem, ext = posixpath.splitext(base)
        if ext in LANGUAGES:
            candidates = {base}
            # Node-style TS often spells the emitted JS extension in source.
            if LANGUAGES[Path(path).suffix] in ("typescript", "tsx"):
                substitutes = {".js": (".ts", ".tsx"), ".mjs": (".mts",), ".cjs": (".cts",)}
                candidates.update(stem + suffix for suffix in substitutes.get(ext, ()))
        else:
            candidates = {stem + ext for stem in (base, base + "/index") for ext in LANGUAGES if ext != ".py"}
    matches = files.intersection(candidates)
    if len(matches) == 1:
        return matches.pop()
    return None


def _tracked(repo: Path) -> dict[str, str]:
    listing = subprocess.check_output(["git", "ls-files", "--stage", "--full-name", "-z"], cwd=repo)
    tracked = {}
    for record in listing.split(b"\0"):
        if record:
            header, raw_path = record.split(b"\t", 1)
            mode, sha, stage = header.split()
            try:
                path = raw_path.decode()
            except UnicodeDecodeError:
                continue  # Relate path properties must be Unicode strings.
            if mode in (b"100644", b"100755") and stage == b"0" and Path(path).suffix in LANGUAGES:
                tracked[path] = sha.decode()
    return tracked


def _sync_edges(conn, label, key, rel, wanted):
    existing = {(r["src"], r["dst"]) for r in conn.execute(
        f"MATCH (a:{label})-[:{rel}]->(b:{label}) RETURN a.{key} AS src, b.{key} AS dst"
    )}
    for edges, action in ((existing - wanted, "delete"), (wanted - existing, "create")):
        if not edges:
            continue
        match = f"(a:{label} {{{key}: pair[0]}})"
        target = f"(b:{label} {{{key}: pair[1]}})"
        query = (f"MATCH {match}-[r:{rel}]->{target} DELETE r" if action == "delete" else
                 f"MATCH {match}, {target} CREATE (a)-[:{rel}]->(b)")
        conn.execute("UNWIND $pairs AS pair " + query, {"pairs": sorted(edges)})


def _resolve_edges(conn):
    # Keep unresolved names so adding/removing a definition repairs old callers
    # without reparsing or rewriting unchanged source files.
    files = {r["path"]: r["imports"] for r in conn.execute(
        "MATCH (f:File) WHERE f.sha IS NOT NULL RETURN f.path AS path, f.import_specs AS imports"
    )}
    paths = set(files)
    imports = set()
    for path, specs in files.items():
        for spec in specs:
            target = _import_target(path, spec, paths)
            if target and target != path:
                imports.add((path, target))
    _sync_edges(conn, "File", "path", "IMPORTS", imports)

    symbols = conn.execute("""
        MATCH (s:Symbol) RETURN s.id AS id, s.name AS name, s.path AS path, s.call_names AS calls
    """).data()
    names = defaultdict(list)
    for symbol in symbols:
        names[symbol["name"]].append(symbol)
    calls = set()
    for caller in symbols:
        for name in caller["calls"]:
            matches = names.get(name, ())
            if len(matches) == 1:
                callee = matches[0]
                if caller["path"].endswith(".py") == callee["path"].endswith(".py"):
                    calls.add((caller["id"], callee["id"]))
    _sync_edges(conn, "Symbol", "id", "CALLS", calls)


def index(conn: relate.Connection, repo: Path, paths: list[str] | None) -> dict[str, list[str]]:
    tracked = _tracked(repo)
    old = {r["path"]: r["sha"] for r in conn.execute(
        "MATCH (f:File) WHERE f.sha IS NOT NULL RETURN f.path AS path, f.sha AS sha"
    )}
    scope = set(paths) if paths is not None else tracked.keys() | old.keys()
    removed = sorted((old.keys() - tracked.keys()) & scope)
    changed = sorted(p for p in tracked.keys() & scope if tracked[p] != old.get(p))
    indexed, skipped = [], []
    for path in changed:
        lang = LANGUAGES[Path(path).suffix]
        blob = subprocess.check_output(["git", "cat-file", "blob", tracked[path]], cwd=repo)
        source = parse(path, lang, blob)
        if source is None:
            skipped.append(path)
            continue
        indexed.append(path)
        conn.execute("MERGE (f:File {path: $path}) SET f.sha=$sha, f.lang=$lang, f.import_specs=$imports",
                     {"path": path, "sha": tracked[path], "lang": lang, "imports": sorted(source.imports)})
        conn.execute("MATCH (s:Symbol {path: $path}) WHERE NOT s.id IN $ids DETACH DELETE s",
                     {"path": path, "ids": sorted(source.symbols)})
        definitions = [dict(id=s.id, name=s.name, kind=s.kind, line=s.line, calls=sorted(s.calls))
                       for s in source.symbols.values()]
        conn.execute("""
            MATCH (f:File {path: $path}) UNWIND $defs AS def
            MERGE (s:Symbol {id: def.id})
            SET s.path=$path, s.name=def.name, s.kind=def.kind, s.line=def.line, s.call_names=def.calls
            MERGE (f)-[:DEFINES]->(s)
        """, {"path": path, "defs": definitions})

    stale = removed + [p for p in skipped if p in old]
    for path in stale:
        conn.execute("MATCH (s:Symbol {path: $path}) DETACH DELETE s", {"path": path})
        conn.execute("MATCH (f:File {path: $path}) REMOVE f.sha, f.lang, f.import_specs", {"path": path})
    if indexed or stale:
        _resolve_edges(conn)
        # Keep any File still referenced by claims, tasks, decisions or commits.
        conn.execute("MATCH (f:File) WHERE f.path IN $removed AND NOT EXISTS { MATCH (f)-[]-() } DELETE f",
                     {"removed": stale})
    return {"indexed": indexed, "removed": removed, "skipped": skipped}


def resolve_symbol(conn: relate.Connection, target: str) -> list[dict[str, str]]:
    rows = conn.execute("MATCH (s:Symbol {id: $target}) RETURN s.id AS id, s.path AS path",
                        {"target": target}).data()
    if rows:
        return rows
    return conn.execute("MATCH (s:Symbol {name: $target}) RETURN s.id AS id, s.path AS path ORDER BY id",
                        {"target": target}).data()


def _neighbors(conn, frontier, *, callers=False):
    label, key, rel = ("Symbol", "id", "CALLS") if callers else ("File", "path", "IMPORTS")
    if not frontier:
        return []
    return conn.execute(
        f"MATCH (a:{label})<-[:{rel}]-(b:{label}) WHERE a.{key} IN $frontier "
        f"RETURN DISTINCT b.{key} AS id, b.path AS path",
        {"frontier": sorted(frontier)},
    ).data()


def dependents(conn: relate.Connection, target: str) -> dict[str, Any]:
    found_file = conn.execute("MATCH (f:File {path:$p}) WHERE f.sha IS NOT NULL RETURN f.path",
                              {"p": target}).fetchall()
    if found_file:
        path = target
        roots = {r["id"] for r in conn.execute("MATCH (:File {path:$p})-[:DEFINES]->(s) RETURN s.id AS id",
                                               {"p": path})}
    else:
        candidates = resolve_symbol(conn, target)
        if len(candidates) != 1:
            return {"status": "ambiguous" if candidates else "not_found", "candidates": [r["id"] for r in candidates]}
        path = candidates[0]["path"]
        roots = {candidates[0]["id"]}

    files = {path} if found_file else set()
    symbols = set(roots)
    reported_files, reported_symbols = {path}, set(roots)
    expanded_files, expanded_symbols = set(), set()
    hits = []
    for depth in range(1, 4):
        expanded_files.update(files)
        expanded_symbols.update(symbols)
        imported = {r["path"] for r in _neighbors(conn, files)} - reported_files
        callers = _neighbors(conn, symbols, callers=True)
        files = set(imported)
        symbols = set()
        for row in callers:
            if row["id"] not in reported_symbols:
                hits.append(dict(kind="symbol", depth=depth, **row))
                reported_symbols.add(row["id"])
            symbols.add(row["id"])
            if found_file:
                files.add(row["path"])
        for importer in imported:
            hits.append(dict(kind="file", depth=depth, id=importer, path=importer))
        reported_files.update(imported)

        # A module import can affect any of the importer's definitions.
        # A symbol lookup stays on CALLS edges throughout its traversal.
        if imported and depth < 3:
            symbols.update(r["id"] for r in conn.execute(
                "MATCH (f:File)-[:DEFINES]->(s:Symbol) WHERE f.path IN $paths RETURN s.id AS id",
                {"paths": sorted(imported)},
            ))
        files -= expanded_files
        symbols -= expanded_symbols
        if not (files or symbols):
            break
    return {"status": "ok", "path": path, "symbols": sorted(roots),
            "dependents": sorted(hits, key=lambda r: (r["depth"], r["kind"], r["id"]))}


def dependency_warnings(conn, agent, paths, now):
    claims = conn.execute("""
        MATCH (a:Agent)-[c:CLAIMS]->(f:File) WHERE a.name <> $agent AND c.expires_at > $now
        RETURN f.path AS path, a.name AS agent, c.task_id AS task_id
    """, {"agent": agent, "now": now}).data()
    if not claims or not paths:
        return []
    # Project cross-file calls and imports onto file paths for symmetric claim checks.
    forward, backward = defaultdict(set), defaultdict(set)
    for query in ("MATCH (a:File)-[:IMPORTS]->(b:File)", "MATCH (a:Symbol)-[:CALLS]->(b:Symbol)"):
        for r in conn.execute(query + " WHERE a.path <> b.path RETURN DISTINCT a.path AS src, b.path AS dst"):
            forward[r["src"]].add(r["dst"])
            backward[r["dst"]].add(r["src"])
    warnings = []
    for path in paths:
        for direction, edges in (("depends_on", forward), ("depended_on_by", backward)):
            frontier, seen = {path}, {path}
            for depth in range(1, 4):
                frontier = {dst for src in frontier for dst in edges[src]} - seen
                if not frontier:
                    break
                seen.update(frontier)
                for claim in claims:
                    if posixpath.normpath(claim["path"]) in frontier:
                        warnings.append(dict(requested_path=path, direction=direction, depth=depth, **claim))
    return sorted(warnings, key=lambda w: (w["requested_path"], w["depth"], w["direction"], w["path"]))
