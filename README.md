# AgentBoard

**Shared coordination graph for parallel coding agents, powered by Relate (embedded Cypher DB) over MCP.**

## Use case

When multiple coding agents (Claude Code, Codex, Gemini CLI) work in parallel on the same repository, they share no working state—leading to overlapping file edits, duplicate work, invisible blockers, and lost architectural rationale. AgentBoard exposes a shared coordination graph over MCP so agents can claim files atomically, pick tasks, log and supersede decisions, ask `why(path)` before refactoring, trace `whats_blocking_me(agent)`, and hand off open work cleanly.

## How it uses Relate

- **Mode:** Directory store with the `json` snapshot codec (`RELATE_SNAPSHOT_FORMAT=json`) at `.agentboard/board`.
- **Why:**
  - **Diffable git checkpoints:** Relate writes the full graph to `.agentboard/board/graph.json`, so agent coordination history can be reviewed in `git diff` (with `.gitattributes` + `git config diff.relate-json.textconv "jq ."`) and committed alongside code.
  - **Single writer server:** Relate allows one writer process per store, and connections are thread-affine. `agentboard serve` runs one MCP streamable-HTTP server backed by a dedicated DB worker thread (`agentboard/db_thread.py`) that owns the single Relate connection.
  - **Read-only dashboard beside the writer:** Because a Relate directory store supports concurrent read-only opens beside its writer, `agentboard status` (or any dashboard) can inspect `.agentboard/board` with `read_only=True` while `agentboard serve` is actively serving agents.
  - **Transactional constraints:** Every operation runs in a single explicit Cypher transaction (`autocommit = False`) with uniqueness constraints (`agentboard/schema.cypher`), including a unique constraint on `(:CLAIMS).file_path` so two agents can never hold overlapping claims on the same file.
- **Graph model:**
  - **Nodes:** `Agent{name}`, `Task{id, title, status, created_at}`, `File{path}`, `Decision{id, summary, rationale, created_at}`, `Commit{sha, message, created_at}`
  - **Relationships:** `(Agent)-[:CLAIMS {file_path, since, expires_at, task_id}]->(File)`, `(Task)-[:ASSIGNED_TO]->(Agent)`, `(Task)-[:DEPENDS_ON]->(Task)`, `(Task)-[:TOUCHES]->(File)`, `(Agent)-[:DECIDED]->(Decision)-[:ABOUT]->(File|Task)`, `(Decision)-[:SUPERSEDES]->(Decision)`, `(Task)-[:PRODUCED]->(Commit)-[:TOUCHES]->(File)`, `(Agent)-[:HANDED_OFF {at, note}]->(Agent)`

## Setup and run

```bash
pip install -e .
agentboard init
agentboard seed-demo
agentboard status
agentboard serve
```

By default `agentboard serve` listens on `http://127.0.0.1:8765/mcp` (MCP streamable HTTP).

### MCP client configuration

**Claude Code** (`.mcp.json`):

```json
{
  "mcpServers": {
    "agentboard": {
      "type": "http",
      "url": "http://127.0.0.1:8765/mcp"
    }
  }
}
```

**Codex** (`~/.codex/config.toml`):

```toml
[mcp_servers.agentboard]
url = "http://127.0.0.1:8765/mcp"
```

**Gemini CLI** (`.gemini/settings.json`):

```json
{
  "mcpServers": {
    "agentboard": {
      "httpUrl": "http://127.0.0.1:8765/mcp"
    }
  }
}
```

## Where the data lives

All coordination state lives in `.agentboard/board` (a Relate JSON directory store containing `graph.json`, `manifest.json`, `.relate/schema/schema.cypher`, `wal/`, and lock markers). It is intentionally tracked in git rather than ignored.
