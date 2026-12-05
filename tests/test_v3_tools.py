import asyncio
import json
import subprocess

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from agentboard.server import create_server


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.delenv("AGENTBOARD_V2", raising=False)
    monkeypatch.delenv("AGENTBOARD_V3", raising=False)
    subprocess.run(["git", "init", "-q", tmp_path], check=True)
    (tmp_path / "httpServer.py").write_text(
        "class HTTPServer:\n"
        "    async def send_packet(self, packet):\n"
        "        return packet\n"
        "\n"
        "def invoke(): return HTTPServer().send_packet(1)\n"
        "\n"
        "def outer():\n"
        "    def nested(): pass\n"
        "    return nested()\n"
    )
    (tmp_path / "other.py").write_text("def send_packet(packet): return packet\n")
    (tmp_path / "view.ts").write_text("export class View {\n  render() { return 123; }\n}\n")
    subprocess.run(["git", "-C", tmp_path, "add", "."], check=True)
    return tmp_path


def call(mcp, name, **arguments):
    result = asyncio.run(mcp.call_tool(name, arguments))
    assert not result.is_error, result.content
    assert result.structured_content is None
    text = result.content[0].text
    payload = json.loads(text)
    assert text == json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    return payload


def test_locate(repo):
    mcp, worker = create_server(":memory:", repo=repo, tool_profile="read")
    with worker:
        worker.call("index_code", repo=repo)
        located = call(mcp, "locate", task="HTTPServer.send_packet", k=1)
        hit, = located["hits"]
        assert hit == {"path": "httpServer.py", "symbol": "HTTPServer.send_packet", "kind": "method",
                       "lines": "2-4", "via": "matched HTTPServer.send_packet; CALLS from invoke",
                       "neighbors": ["httpServer.py:invoke"]}
        assert located["decisions"] == []
        assert call(mcp, "locate", task="quuxquux") == {"hits": [], "decisions": [], "also_check": []}
        assert call(mcp, "locate", task="send_packet", k=0)["hits"] == []


def test_new_member_owner_and_exact_class(repo):
    (repo / "protocol.py").write_text(
        "class PacketCodec:\n"
        "    def __init__(self): pass\n"
        "    def as_dict(self): pass\n"
        "class packetcodec:\n"
        "    def as_dict(self): pass\n"
        "def packet_codec_encrypted_copy(): pass\n"
    )
    subprocess.run(["git", "-C", repo, "add", "."], check=True)
    mcp, worker = create_server(":memory:", repo=repo)
    with worker:
        worker.call("index_code", repo=repo)
        hits = call(mcp, "locate", task="Add net.PacketCodec.encrypted_copy")["hits"]
        assert hits[0]["symbol"] == "PacketCodec"
        assert {h["symbol"] for h in hits[1:]} == {"PacketCodec.__init__", "PacketCodec.as_dict"}
        assert all("PacketCodec" in h["via"] for h in hits)
        assert call(mcp, "locate", task="encrypted copy of PacketCodec")["hits"][0]["symbol"] == "PacketCodec"
        assert call(mcp, "locate", task="packetcodec.encrypted_copy")["hits"][0]["symbol"] == "packetcodec"


def test_new_module_member_ranks_public_siblings(repo):
    (repo / "codec.py").write_text("def _internal(): pass\ndef encode(): pass\n")
    subprocess.run(["git", "-C", repo, "add", "codec.py"], check=True)
    mcp, worker = create_server(":memory:", repo=repo)
    with worker:
        worker.call("index_code", repo=repo)
        hit, = call(mcp, "locate", task="Add codec.decode", k=1)["hits"]
        assert (hit["symbol"], hit["via"]) == ("encode", "matched namespace codec")


def test_decision_credit_requires_anchor_and_lexical_symbol(repo):
    path = repo / "transport.py"
    path.write_text("class First:\n    def encode(self): return 1\n"
                    "class Second:\n    def encode(self): return 2\n    def unrelated(self): return 3\n")
    git = ["git", "-C", repo, "-c", "user.name=Dev", "-c", "user.email=dev@example.org"]
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "initial"], check=True)
    path.write_text(path.read_text().replace("return 2", "return 22"))
    subprocess.run([*git, "commit", "-qam", "update encoding"], check=True)
    sha = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
    mcp, worker = create_server(":memory:", repo=repo)
    with worker:
        worker.call("index_code", repo=repo)
        worker.call("record_commit", sha, "update encoding", ["transport.py"])
        summary = "Keep transport encode stable. " * 6
        worker.call("log_decision", "dev", summary, "", about_paths=["transport.py"],
                    decision_id="codec", about_commit=sha)
        anchors = [{"symbol": "def encode", "line": 4}]
        assert call(mcp, "why", path="transport.py")["decisions"][0]["anchors"] == anchors
        assert call(mcp, "recall_decisions", query="encode")["results"][0]["anchors"] == {"transport.py": anchors}
        for task in ("encode", "Second"):
            result = call(mcp, "locate", task=task, k=10)
            credited = [h["symbol"] for h in result["hits"] if "decision codec" in h["via"]]
            assert credited == ["Second.encode"]
            assert result["decisions"] == [{"id": "codec", "summary": summary[:120]}]
        assert call(mcp, "locate", task="encode")["hits"][0]["symbol"] == "Second.encode"
        result = call(mcp, "locate", task="transport", k=10)
        assert result["hits"] and all("decision" not in h["via"] for h in result["hits"])


def test_locate_penalizes_test_and_docs_paths(repo):
    for folder in ("app/docs", "app/tests", "src"):
        path = repo / folder / "codec.py"
        path.parent.mkdir(parents=True)
        path.write_text("def encode(): pass\n")
    subprocess.run(["git", "-C", repo, "add", "."], check=True)
    mcp, worker = create_server(":memory:", repo=repo)
    with worker:
        worker.call("index_code", repo=repo)
        assert call(mcp, "locate", task="encode")["hits"][0]["path"] == "src/codec.py"
        assert [h["path"] for h in call(mcp, "locate", task="testing encode")["hits"]] == [
            "app/docs/codec.py", "app/tests/codec.py", "src/codec.py",
        ]


def test_locate_graph_hops(repo):
    sources = {
        "core.py": "import outbound\ndef beacon(): return outbound.helper()\n"
                   "def invoker(): return beacon()\ndef idle(): pass\n",
        "inbound.py": "import core\ndef upstream(): pass\n",
        "outbound.py": "def helper(): pass\ndef downstream(): pass\n",
        "paired.py": "def companion(): pass\n",
        "once.py": "def bystander(): pass\n",
    }
    for path, content in sources.items():
        (repo / path).write_text(content)
    subprocess.run(["git", "-C", repo, "add", "."], check=True)
    mcp, worker = create_server(":memory:", repo=repo)
    with worker:
        worker.call("index_code", repo=repo)
        worker.call("record_commit", "1111111", "first", ["core.py", "paired.py", "once.py", "outbound.py"])
        worker.call("record_commit", "2222222", "second", ["core.py", "paired.py", "outbound.py"])
        worker.call("log_decision", "dev", "Use beacon for transport", "",
                    about_paths=["core.py", "paired.py", "outbound.py"], decision_id="D")
        result = call(mcp, "locate", task="beacon", k=20)
        hits = {h["symbol"]: h for h in result["hits"]}
        assert set(hits) == {"beacon"}
        assert hits["beacon"]["neighbors"] == ["core.py:invoker", "outbound.py:helper", "inbound.py"]
        assert hits["beacon"]["via"] == "matched beacon"
        assert result["also_check"] == [{"path": "outbound.py", "shared": 2}, {"path": "paired.py", "shared": 2}]

        # Positive lexical matches can still receive both call and import evidence.
        result = call(mcp, "locate", task="beacon helper", k=10)
        hits = {h["symbol"]: h for h in result["hits"]}
        assert set(hits) == {"beacon", "helper"}
        assert hits["helper"]["via"] == "CALLS from beacon; core.py IMPORTS outbound.py"
        assert result["also_check"] == [{"path": "paired.py", "shared": 2}]
        assert all(0 < len(h["via"]) <= 140 and len(h["neighbors"]) <= 3 for h in hits.values())


def test_only_top_15_lexical_seeds_propagate(repo):
    (repo / "many.py").write_text(
        "".join(f"def probe_{i:02}(): return probe_sink()\n" for i in range(15))
        + "def probe_15(): return probe_unreached()\ndef probe_sink(): pass\ndef probe_unreached(): pass\n"
    )
    subprocess.run(["git", "-C", repo, "add", "many.py"], check=True)
    mcp, worker = create_server(":memory:", repo=repo)
    with worker:
        worker.call("index_code", repo=repo)
        hits = call(mcp, "locate", task="probe", k=30)["hits"]
        assert hits[0]["symbol"] == "probe_sink"
        assert hits[0]["neighbors"] == [f"many.py:probe_{i:02}" for i in range(3)]
        unreached, = [h for h in hits if h["symbol"] == "probe_unreached"]
        assert unreached["via"] == "matched probe"


def test_outline_graph(repo):
    mcp, worker = create_server(":memory:", repo=repo)
    with worker:
        worker.call("index_code", repo=repo)
        # The graph supplies names and ranges even when the current file no longer parses.
        path = repo / "httpServer.py"
        path.write_text(path.read_text().replace("class HTTPServer:", "# " + "x" * 150))
        outlined = call(mcp, "outline", path="./httpServer.py")
        assert outlined["path"] == "httpServer.py"
        assert outlined["source"] == "graph"
        assert outlined["symbols"] == [
            {"symbol": "HTTPServer", "kind": "class", "signature": "# " + "x" * 118, "lines": "1-4"},
            {"symbol": "HTTPServer.send_packet", "kind": "method",
             "signature": "async def send_packet(self, packet):", "lines": "2-4"},
            {"symbol": "invoke", "kind": "function",
             "signature": "def invoke(): return HTTPServer().send_packet(1)", "lines": "5-6"},
            {"symbol": "outer", "kind": "function", "signature": "def outer():", "lines": "7-9"},
            {"symbol": "outer.nested", "kind": "function", "signature": "def nested(): pass", "lines": "8-9"},
        ]
        assert call(mcp, "locate", task="HTTPServer.send_packet", k=1)["hits"][0]["lines"] == "2-4"
        view = call(mcp, "outline", path="view.ts")
        assert view["source"] == "graph"
        assert [(s["symbol"], s["lines"], s["signature"]) for s in view["symbols"]] == [
            ("View", "1-3", "export class View {"), ("View.render", "2-3", "render() { return 123; }")
        ]
        (repo / "link.py").symlink_to(repo.parent / "outside.py")
        for path in ("../outside.py", "link.py"):
            with pytest.raises(ToolError) as exc:
                asyncio.run(mcp.call_tool("outline", {"path": path}))
            assert isinstance(exc.value.__cause__, ValueError)


def test_outline_unindexed_python(repo):
    (repo / "new.py").write_bytes("# coding: latin-1\ndef café(): return 1\n".encode("latin-1"))
    mcp, worker = create_server(":memory:", repo=repo)
    with worker:
        assert call(mcp, "outline", path="new.py") == {
            "path": "new.py", "source": "parse",
            "symbols": [{"symbol": "café", "kind": "function", "lines": "2-2", "signature": "def café(): return 1"}],
        }


@pytest.mark.parametrize("enabled", [False, True])
def test_registration_and_why(repo, monkeypatch, enabled):
    if not enabled:
        monkeypatch.setenv("AGENTBOARD_V3", "0")
    mcp, worker = create_server(":memory:", repo=repo, tool_profile="read")
    with worker:
        tools = {tool.name: tool for tool in asyncio.run(mcp.list_tools())}
        assert {"locate", "outline"}.intersection(tools) == ({"locate", "outline"} if enabled else set())
        assert ("why() already includes" in tools["co_changes"].description) == enabled
        for sha in ("1111111", "2222222"):
            worker.call("record_commit", sha, "change together", ["a", "b", "c", "d", "e"])
        result = call(mcp, "why", path="a")
        if enabled:
            assert "sed -n start,endp" in tools["locate"].description
        assert result["co_changes"] == [
            {"partner": p, "shared": 2, "total": 2} for p in ("b", "c", "d")
        ]


@pytest.mark.parametrize("v2,v3", [(None, None), (None, "0"), ("0", None), ("0", "0")])
def test_git_decision_anchors(repo, monkeypatch, v2, v3):
    if v2 is not None:
        monkeypatch.setenv("AGENTBOARD_V2", v2)
    if v3 is not None:
        monkeypatch.setenv("AGENTBOARD_V3", v3)
    git = ["git", "-C", repo, "-c", "user.name=Dev", "-c", "user.email=dev@example.org"]
    subprocess.run([*git, "commit", "-qm", "Add server"], check=True)
    sha = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
    path = "httpServer.py"
    mcp, worker = create_server(":memory:", repo=repo)
    with worker:
        worker.call("log_decision", "dev", "Use HTTPServer", "x" * 500,
                    about_paths=[path], decision_id=sha + "-decision")
        direct, = call(mcp, "why", path=path)["decisions"]
        recalled, = call(mcp, "recall_decisions", query="HTTPServer")["results"]
        assert len(direct["rationale"]) == len(recalled["rationale"]) == 400
        if v2 == "0":
            assert "anchors" not in direct and "anchors" not in recalled
        else:
            assert direct["anchors"] == [
                {"symbol": "class HTTPServer", "line": 1},
                {"symbol": "def invoke", "line": 5},
                {"symbol": "def outer", "line": 7},
            ]
            assert recalled["anchors"] == {path: direct["anchors"][:2]}
