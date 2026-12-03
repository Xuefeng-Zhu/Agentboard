from agentboard.store import Board
b=Board.open(".agentboard/board")
for a in ("codex","antigravity","opencode"): b.register_agent(a)
b.plan_tasks([
 {"id":"T-8","title":"Tag filtering in storage: BookmarkStore.list(tag=None) returns only bookmarks with that tag","touches":["linkshelf/store.py"]},
 {"id":"T-9","title":"API: GET /bookmarks?tag=TAG filters by tag (combine with existing ?q= search)","depends_on":["T-8"],"touches":["linkshelf/api.py"]},
 {"id":"T-10","title":"CLI: list --tag TAG","depends_on":["T-8"],"touches":["linkshelf/cli.py"]},
 {"id":"T-11","title":"Web UI: show tags as chips; clicking a chip filters the list via GET /bookmarks?tag=","depends_on":["T-9"],"touches":["linkshelf/web/index.html","linkshelf/web/app.js"]},
 {"id":"T-12","title":"Tests for tag filtering in store, API and CLI","depends_on":["T-9","T-10"],"touches":["tests/test_tags.py"]},
])
b.flush(); b.close(); print("seeded day 2")
