from agentboard.store import Board
b=Board.open(".agentboard/board")
for a in ("codex","antigravity","opencode"): b.register_agent(a)
b.plan_tasks([
 {"id":"T-1","title":"JSON bookmark storage (store.py)","touches":["linkshelf/store.py"]},
 {"id":"T-2","title":"Storage unit tests","depends_on":["T-1"],"touches":["tests/test_store.py"]},
 {"id":"T-3","title":"HTTP JSON API: GET/POST/DELETE /bookmarks (api.py)","depends_on":["T-1"],"touches":["linkshelf/api.py"]},
 {"id":"T-4","title":"argparse CLI (cli.py)","depends_on":["T-1"],"touches":["linkshelf/cli.py"]},
 {"id":"T-5","title":"Web UI: static page that lists bookmarks from GET /bookmarks and adds one via POST /bookmarks","depends_on":["T-1"],"touches":["linkshelf/web/index.html","linkshelf/web/app.js"]},
 {"id":"T-6","title":"Full-text search over title+url, in API and CLI","depends_on":["T-3","T-4"],"touches":["linkshelf/store.py","linkshelf/api.py","linkshelf/cli.py"]},
 {"id":"T-7","title":"API + CLI tests","depends_on":["T-3","T-4"],"touches":["tests/test_api.py","tests/test_cli.py"]},
])
b.flush(); b.close(); print("seeded")
