"""Static code facts from tracked Git blobs, linked inside the coordination graph."""

from __future__ import annotations

import ast
import importlib
import json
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

INDEX_VERSION = 2
CONFIDENCE = ("INFERRED", "RESOLVED", "EXTRACTED")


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
    parser: str = "tree-sitter"
    imports: set[str] = field(default_factory=set)
    # (scope, local name, module specifier, qualified name within module)
    bindings: set[tuple[str, str, str, str]] = field(default_factory=set)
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


def _python_imports(source, node, owner):
    scope = owner.id if owner else ""
    if isinstance(node, ast.Import):
        for alias in node.names:
            source.imports.add(alias.name)
            source.bindings.add((scope, alias.asname or alias.name, alias.name, ""))
        return
    base = "." * node.level + (node.module or "")
    # A from-import may also load a named submodule (from . import models).
    prefix = base if base.endswith(".") else base + "."
    source.imports.add(base)
    for alias in node.names:
        if alias.name != "*":
            local = alias.asname or alias.name
            source.imports.add(prefix + alias.name)
            source.bindings.add((scope, local, base, alias.name))
            source.bindings.add((scope, local, prefix + alias.name, ""))


def _ast_reference(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Call):
        return f"{_ast_reference(node.func)}()"
    if isinstance(node, ast.Attribute):
        return f"{_ast_reference(node.value)}.{node.attr}"
    return "?"


def _ts_reference(node):
    if node.type in ("identifier", "property_identifier", "import"):
        return node.text.decode()
    if node.type in ("call", "call_expression", "new_expression"):
        callee = node.child_by_field_name("function") or node.child_by_field_name("constructor")
        if callee:
            return f"{_ts_reference(callee)}()"
    if node.type in ("attribute", "member_expression"):
        prop = node.child_by_field_name("attribute") or node.child_by_field_name("property")
        obj = node.child_by_field_name("object")
        if prop and obj:
            return f"{_ts_reference(obj)}.{prop.text.decode()}"
    return "?"


def _parse_ast(source: Source, blob: bytes) -> None:
    def visit(node, owner):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            kind = "class" if isinstance(node, ast.ClassDef) else "function"
            owner = source.define(owner, node.name, kind, node.lineno)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            _python_imports(source, node, owner)
        elif isinstance(node, ast.Call) and owner:
            owner.calls.add(_ast_reference(node.func))
        for child in ast.iter_child_nodes(node):
            visit(child, owner)

    try:
        visit(ast.parse(blob), None)
    except (SyntaxError, ValueError):
        pass


def parse(path: str, lang: str, blob: bytes) -> Source | None:
    if b"\x00" in blob:
        return None
    source = Source(path)
    language = _language(lang)
    if language is None:
        if lang != "python":
            return None
        source.parser = "ast"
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
                _python_imports(source, ast.parse(node.text.decode()).body[0], owner)
            except (SyntaxError, ValueError):
                pass
        elif typ in ("import_statement", "export_statement"):
            spec = node.child_by_field_name("source")
            if spec:
                source.imports.add(spec.text[1:-1].decode())
        elif typ in ("import_specifier", "namespace_import"):
            statement = node.parent
            while statement and statement.type != "import_statement":
                statement = statement.parent
            spec = statement.child_by_field_name("source") if statement else None
            if spec and node.named_children:
                local = node.child_by_field_name("alias") or name or node.named_children[-1]
                source.bindings.add(("", local.text.decode(), spec.text[1:-1].decode(),
                                     name.text.decode() if name else ""))
        elif typ in ("call", "call_expression", "new_expression"):
            callee = node.child_by_field_name("function") or node.child_by_field_name("constructor")
            if callee:
                called = _ts_reference(callee)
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
    existing = {(r["src"], r["dst"]): (r["confidence"], r["via"]) for r in conn.execute(
        f"MATCH (a:{label})-[r:{rel}]->(b:{label}) "
        f"RETURN a.{key} AS src, b.{key} AS dst, r.confidence AS confidence, r.via AS via"
    )}
    source = f"(a:{label} {{{key}: pair[0]}})"
    target = f"(b:{label} {{{key}: pair[1]}})"
    removed = existing.keys() - wanted.keys()
    if removed:
        conn.execute(f"UNWIND $pairs AS pair MATCH {source}-[r:{rel}]->{target} DELETE r",
                     {"pairs": sorted(removed)})
    updates = [(src, dst, *tag) for (src, dst), tag in sorted(wanted.items())
               if existing.get((src, dst)) != tag]
    if updates:
        conn.execute(f"UNWIND $pairs AS pair MATCH {source}, {target} MERGE (a)-[r:{rel}]->(b) "
                     "SET r.confidence=pair[2], r.via=pair[3]", {"pairs": updates})


def _call_target(caller, ref, bindings, qualified, names):
    path = caller["path"]
    # Prefer the nearest enclosing import binding and longest module prefix.
    parts = ref.split(".")
    scope = caller["id"]
    while True:
        for size in range(len(parts), 0, -1):
            prefix = ".".join(parts[:size]).removesuffix("()")
            key = (scope, prefix)
            if key in bindings:
                matches = set()
                for module, member in bindings[key]:
                    name = (member + ref[len(prefix):]).lstrip(".")
                    matches.update(qualified.get((module, name), ()))
                if len(matches) == 1:
                    return matches.pop(), ("RESOLVED", "import-path")
                return None
        if not scope:
            break
        parent, dot, _ = scope[len(path) + 2:].rpartition(".")
        scope = path + "::" + parent if dot else ""

    matches = qualified.get((path, ref), ())
    if len(matches) == 1:
        return matches[0], ("RESOLVED", "import-path")
    matches = names.get((path.endswith(".py"), parts[-1]), ())
    if len(matches) == 1:
        return matches[0], ("INFERRED", "unique-name")
    return None


def _resolve_edges(conn):
    # Retain source facts so a partial index can repair unchanged callers.
    files = conn.execute("""
        MATCH (f:File) WHERE f.sha IS NOT NULL
        RETURN f.path AS path, f.import_specs AS imports, f.parser AS parser, f.bindings AS bindings
    """).data()
    paths = {f["path"] for f in files}
    imports = {}
    bindings = defaultdict(lambda: defaultdict(list))
    for f in files:
        path = f["path"]
        targets = {spec: _import_target(path, spec, paths) for spec in f["imports"]}
        for spec, target in targets.items():
            if target and target != path:
                if spec.startswith("."):
                    imports[path, target] = ("EXTRACTED", f["parser"])
                else:
                    imports.setdefault((path, target), ("RESOLVED", "import-path"))
        for scope, local, spec, member in json.loads(f["bindings"]):
            bindings[path][scope, local].append((targets.get(spec), member))
    _sync_edges(conn, "File", "path", "IMPORTS", imports)

    symbols = conn.execute("""
        MATCH (s:Symbol) RETURN s.id AS id, s.name AS name, s.path AS path, s.kind AS kind, s.call_names AS calls
    """).data()
    names, qualified = defaultdict(list), defaultdict(list)
    for symbol in symbols:
        path, sid = symbol["path"], symbol["id"]
        names[path.endswith(".py"), symbol["name"]].append(sid)
        qualname = sid[len(path) + 2:]
        qualname = ".".join(part.split("@")[0] for part in qualname.split("."))
        qualified[path, qualname].append(sid)
        if symbol["kind"] == "method":
            owner, _, method = qualname.rpartition(".")
            qualified[path, f"{owner}().{method}"].append(sid)
    calls = {}
    for caller in symbols:
        for ref in caller["calls"]:
            match = _call_target(caller, ref, bindings[caller["path"]], qualified, names)
            if match:
                callee, tag = match
                key = (caller["id"], callee)
                if key not in calls or tag[0] == "RESOLVED":
                    calls[key] = tag
    _sync_edges(conn, "Symbol", "id", "CALLS", calls)


def index(conn: relate.Connection, repo: Path, paths: list[str] | None) -> dict[str, list[str]]:
    tracked = _tracked(repo)
    old = {r["path"]: r["sha"] if r["parser"] and r["version"] == INDEX_VERSION else None for r in conn.execute(
        "MATCH (f:File) WHERE f.sha IS NOT NULL RETURN f.path AS path, f.sha AS sha, f.parser AS parser, f.index_version AS version"
    )}
    legacy = {path for path, sha in old.items() if sha is None}
    scope = set(paths) | legacy if paths is not None else tracked.keys() | old.keys()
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
        conn.execute("MERGE (f:File {path: $path}) SET f.sha=$sha, f.lang=$lang, f.import_specs=$imports, "
                     "f.parser=$parser, f.bindings=$bindings, f.index_version=$version",
                     {"path": path, "sha": tracked[path], "lang": lang, "imports": sorted(source.imports),
                      "version": INDEX_VERSION, "parser": source.parser, "bindings": json.dumps(sorted(source.bindings))})
        conn.execute("MATCH (s:Symbol {path: $path}) WHERE NOT s.id IN $ids DETACH DELETE s",
                     {"path": path, "ids": sorted(source.symbols)})
        definitions = [dict(id=s.id, name=s.name, kind=s.kind, line=s.line, calls=sorted(s.calls))
                       for s in source.symbols.values()]
        conn.execute("""
            MATCH (f:File {path: $path}) UNWIND $defs AS def
            MERGE (s:Symbol {id: def.id})
            SET s.path=$path, s.name=def.name, s.kind=def.kind, s.line=def.line, s.call_names=def.calls
            MERGE (f)-[r:DEFINES]->(s) SET r.confidence='EXTRACTED', r.via=$parser
        """, {"path": path, "defs": definitions, "parser": source.parser})

    stale = removed + [p for p in skipped if p in old]
    for path in stale:
        conn.execute("MATCH (s:Symbol {path: $path}) DETACH DELETE s", {"path": path})
        conn.execute("MATCH (f:File {path: $path}) REMOVE f.sha, f.lang, f.import_specs, f.parser, f.bindings, f.index_version", {"path": path})
    if indexed or stale:
        _resolve_edges(conn)
        # Keep any File still referenced by claims, tasks, decisions or commits.
        conn.execute("MATCH (f:File) WHERE f.path IN $removed AND NOT EXISTS { MATCH (f)-[]-() } DELETE f",
                     {"removed": stale})
    return {"indexed": indexed, "removed": removed, "skipped": skipped}


def resolve_symbol(conn: relate.Connection, target: str) -> list[dict[str, str]]:
    for key in ("id", "name"):
        rows = conn.execute(
            f"MATCH (s:Symbol {{{key}: $target}})<-[:DEFINES]-(f:File) "
            "RETURN s.id AS id, f.path AS path, f.parser AS parser ORDER BY id",
            {"target": target},
        ).data()
        if rows:
            return rows
    return []


def _endpoint(conn, target):
    candidates = conn.execute("""
        MATCH (f:File {path:$target}) WHERE f.sha IS NOT NULL
        RETURN f.path AS id, f.path AS path, f.parser AS parser
    """, {"target": target}).data()
    kind = "file" if candidates else "symbol"
    if not candidates:
        candidates = resolve_symbol(conn, target)
    if len(candidates) != 1:
        return None, {"status": "ambiguous" if candidates else "not_found",
                      "candidates": [r["id"] for r in candidates]}
    node = candidates[0]
    if not node["parser"]:
        raise ValueError("Code index predates edge confidence. Run agentboard index to refresh it.")
    return {"kind": kind, "id": node["id"], "path": node["path"]}, None


def _neighbors(conn, frontier, rel, minimum):
    if not frontier:
        return []
    label, key = ("File", "path") if rel == "IMPORTS" else ("Symbol", "id")
    return conn.execute(
        f"MATCH (a:{label})<-[r:{rel}]-(b:{label}) WHERE a.{key} IN $frontier "
        f"AND r.confidence IN $allowed RETURN a.{key} AS src, b.{key} AS id, b.path AS path, "
        "r.confidence AS confidence",
        {"frontier": sorted(frontier), "allowed": list(CONFIDENCE[minimum:])},
    ).data()


def dependents(conn: relate.Connection, target: str, min_confidence: str) -> dict[str, Any]:
    if min_confidence not in CONFIDENCE:
        raise ValueError(f"min_confidence must be one of {', '.join(CONFIDENCE)}")
    minimum = CONFIDENCE.index(min_confidence)
    node, error = _endpoint(conn, target)
    if error:
        return error
    path = node["path"]
    is_file = node["kind"] == "file"
    if is_file:
        roots = {r["id"] for r in conn.execute(
            "MATCH (:File {path:$p})-[:DEFINES]->(s) RETURN s.id AS id", {"p": path}
        )}
    else:
        roots = {node["id"]}

    # At each depth keep the strongest route to each node, scored by its weakest edge.
    strongest = CONFIDENCE.index("EXTRACTED")
    files = {path: strongest} if is_file else {}
    symbols = dict.fromkeys(roots, strongest)
    hits = {}
    for depth in range(1, 4):
        next_files, next_symbols, imported = {}, {}, {}
        for frontier, rel, kind in ((files, "IMPORTS", "file"), (symbols, "CALLS", "symbol")):
            for row in _neighbors(conn, frontier, rel, minimum):
                sid, owner = row["id"], row["path"]
                score = min(frontier[row["src"]], CONFIDENCE.index(row["confidence"]))
                if is_file:
                    next_files[owner] = max(score, next_files.get(owner, -1))
                dest = imported if kind == "file" else next_symbols
                dest[sid] = max(score, dest.get(sid, -1))
                if (kind == "file" and sid == path) or (kind == "symbol" and sid in roots):
                    continue
                key = (kind, sid)
                prev = hits.get(key)
                if not prev or (prev["depth"] == depth and CONFIDENCE.index(prev["confidence"]) < score):
                    hits[key] = dict(kind=kind, id=sid, path=owner, depth=depth, confidence=CONFIDENCE[score])

        if imported and depth < 3:
            for row in conn.execute(
                "MATCH (f:File)-[:DEFINES]->(s:Symbol) WHERE f.path IN $paths RETURN f.path AS path, s.id AS id",
                {"paths": sorted(imported)},
            ):
                sid = row["id"]
                next_symbols[sid] = max(imported[row["path"]], next_symbols.get(sid, -1))
        files, symbols = next_files, next_symbols
        if not (files or symbols):
            break
    return {"status": "ok", "path": path, "symbols": sorted(roots),
            "dependents": sorted(hits.values(), key=lambda r: (r["depth"], r["kind"], r["id"]))}


def shortest_paths(conn, source, target, max_hops):
    if type(max_hops) is not int or not 0 <= max_hops <= 500:
        raise ValueError("max_hops must be an integer between 0 and 500 (Relate's traversal limit)")
    params, patterns, endpoints = {}, [], []
    for role, value in (("source", source), ("target", target)):
        node, error = _endpoint(conn, value)
        if error:
            return {**error, "endpoint": role, "paths": []}
        endpoints.append(node)
        label, key = ("File", "path") if node["kind"] == "file" else ("Symbol", "id")
        patterns.append(f"({role}:{label} {{{key}: ${role}}})")
        params[role] = node["id"]
    paths = []
    if endpoints[0] == endpoints[1]:
        paths.append({"nodes": endpoints[:1], "hops": []})
    elif max_hops:
        paths = conn.execute(f"""
            MATCH {', '.join(patterns)}
            MATCH p = allShortestPaths((source)-[:CALLS|IMPORTS|DEFINES*1..{max_hops}]->(target))
            RETURN [n IN nodes(p) | {{id: coalesce(n.id, n.path), path: n.path,
                    kind: CASE WHEN n:File THEN 'file' ELSE 'symbol' END}}] AS nodes,
                   [r IN relationships(p) | {{type: type(r), confidence: r.confidence, via: r.via}}] AS hops
        """, params).data()
        for route in paths:
            for hop, start, end in zip(route["hops"], route["nodes"], route["nodes"][1:]):
                hop.update(source=start["id"], target=end["id"])
        paths.sort(key=lambda route: [n["id"] for n in route["nodes"]])
    return {"status": "ok" if paths else "no_path", "paths": paths}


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
