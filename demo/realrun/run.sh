#!/usr/bin/env bash
# Reproduce the real 3-agent run shown in agentboard-realrun.mp4.
# Usage: demo/realrun/run.sh /path/to/empty-linkshelf-repo
# Needs: agentboard installed, codex, agy (Antigravity CLI) and opencode on PATH,
# with opencode configured to use the agentboard MCP server at http://127.0.0.1:8777/mcp.
# The recorded run used: codex (default model), agy --model gemini-4-neon-high,
# opencode -m nebius/zai-org/GLM-5.3.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
APP="${1:?path to an empty git repo (README + skeleton) to build linkshelf in}"
export NO_PROXY=127.0.0.1,localhost
cd "$APP"
agentboard init >/dev/null 2>&1 || true
agentboard hook install                    # links every commit to its task
python "$HERE/seed.py"                     # registers 3 agents, plans 7 tasks with deps
agentboard serve --port 8777 > serve.log 2>&1 &
SERVE=$!
for i in $(seq 30); do curl -s --noproxy '*' -o /dev/null -w '%{http_code}' http://127.0.0.1:8777/api/snapshot | grep -q 200 && break; sleep 1; done
echo "Dashboard: http://127.0.0.1:8777/"
P="$HERE/agent-prompt.md"
timeout 1080 codex exec --skip-git-repo-check --dangerously-bypass-approvals-and-sandbox "$(sed 's/{NAME}/codex/g' "$P")" > codex.log 2>&1 &
A=$!
timeout 1080 agy -p "$(sed 's/{NAME}/antigravity/g' "$P")" --model gemini-4-neon-high --dangerously-skip-permissions --output-format text > antigravity.log 2>&1 &
B=$!
timeout 1080 opencode run -m nebius/zai-org/GLM-5.3 "$(sed 's/{NAME}/opencode/g' "$P")" > opencode.log 2>&1 &
D=$!
wait $A $B $D
kill $SERVE
git log --format='%h %an %s'
