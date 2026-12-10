"""Attribute shared-board writes by the writer's own successful MCP response."""
import subprocess

from trial_design import ARMS, is_record, pair_evidence as ev


def board_writes(items):
    writes = {}
    for _, item in items:
        if item.get("type") == "mcp_tool_call" and item.get("tool") == "log_decision":
            data = ev.mcp_data(item)
            if isinstance(data, dict) and data.get("id") and data["id"] not in ev.SEED_IDS:
                writes[data["id"]] = data
    return writes


def entries(role, scenario, arm, states, items):
    if arm == "conc3_board":
        candidates = [dict(id=d["id"], text=d["summary"] + "\n" + (d.get("rationale") or ""),
                           attribution=role.upper() + " board write") for d in board_writes(items).values()]
    else:
        additions = dict.fromkeys(text for state in states for text in ev.md_additions(state["body"]))
        candidates = [dict(text=t, attribution=role.upper() + " worktree") for t in additions]
    return [d for d in candidates if is_record(role, scenario, d["text"])]


def text_only(records, arm):
    """Worktree agents pick decision IDs independently, so IDs collide (all chose D-x-30
    in breakage-labels r1). In md arms match on decision text only."""
    if arm == "conc3_board":
        return records
    return [{**{k: v for k, v in r.items() if k != "id"}, "text": ev.DECISION_ID.sub("", r["text"])} for r in records]


def hits(stream, records, arm):
    found = ev.observations(stream.items, text_only(records, arm), ARMS[arm])
    for item in found:
        item["start_lower_bound_seconds"] = stream.starts.get(item["item_id"])
    return found


def flagged_a(repo, final, scenario, records, arm="conc3_board"):
    records = {k: text_only(v, arm) for k, v in records.items()}
    citation = ev.flag(repo, final, scenario, records["a"])
    if citation and not citation["match"]:
        # A broad topic such as BreakageKind can also appear in a flag about C.
        if any(ev.matched(record, citation["text"]) for record in records["c"]):
            return None
    return citation


def checkout_edit(repo, base):
    # Optional locks disabled so the observer cannot contend for the writer's index.lock.
    data = subprocess.check_output(["git", "--no-optional-locks", "status", "--porcelain=v2",
                                    "--branch", "-z", "--untracked-files=all"], cwd=repo)
    for line in data.split(b"\0"):
        if line and (not line.startswith(b"#") or
                     line.startswith(b"# branch.oid ") and line.split()[-1].decode() != base):
            return line.decode(errors="replace")
    return None


def before_edit(reads, interval):
    if not reads:
        return False
    if interval is None or any(hit["seconds"] < interval[0] for hit in reads):
        return True
    if all(hit["start_lower_bound_seconds"] is not None and
           hit["start_lower_bound_seconds"] > interval[1] for hit in reads):
        return False
    return None
