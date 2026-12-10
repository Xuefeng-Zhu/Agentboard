"""Attribute records and observations using snapshots and each Codex JSONL stream."""
import difflib
import json
import re

from design import decision_document, distractors
from reala.treatment import DECISION_ID, DECISION_REFERENCE, relevant
from scoring import final_flag

SEED = decision_document(distractors())
SEED_IDS = {row["id"] for row in distractors()}


def md_additions(body):
    changes = difflib.SequenceMatcher(None, SEED.splitlines(), body.splitlines(), autojunk=False)
    return ["\n".join(changes.b[j:k]).strip() for op, _, _, j, k in changes.get_opcodes()
            if op in ("insert", "replace") and any(line.strip() for line in changes.b[j:k])]


def mcp_data(item):
    result = item.get("result") or {}
    if item.get("error") or result.get("isError") or result.get("is_error"):
        return {}
    if result.get("structured_content"):
        return result["structured_content"]
    for block in result.get("content", []):
        if block.get("type") == "text":
            try:
                return json.loads(block["text"])
            except ValueError:
                return block["text"]
    return {}


def norm(text):
    return " ".join(re.findall(r"[\w-]+", text.casefold()))


def matched(record, output):
    ids = set(DECISION_ID.findall(record["text"])).difference(SEED_IDS)
    if record.get("id"):
        ids.add(record["id"])
    for found in DECISION_ID.findall(output):
        if found in ids:
            return found
    for line in record["text"].splitlines():
        words = norm(line.lstrip("+#* ")).split()
        if len(words) >= 4 and not line.startswith("Files:") and " ".join(words) not in NORMALIZED_SEED:
            match = re.search(r"(?<![\w-])" + r"[^\w-]+".join(map(re.escape, words)) + r"(?![\w-])",
                              output, re.I)
            if match:
                return match.group()
    return None


NORMALIZED_SEED = norm(SEED)


def written_text(arg):
    if "DECISIONS.md" not in arg:
        return []
    if "*** Begin Patch" in arg:
        # Match only added lines from the document's own patch section.
        additions = []
        document = False
        for line in arg.splitlines():
            if line.startswith("*** "):
                document = bool(re.match(r"^\*\*\* (?:Add|Update) File: (?:.*/)?DECISIONS\.md\s*$", line))
            elif document and line.startswith("+"):
                additions.append(line[1:])
        return additions
    if re.search(r"""(?:>>?\s*|\btee\s+(?:-a\s+)?)[^\s<>;|]*DECISIONS\.md\b|"""
                 r"""\.write_text\(|open\([^\n]*['"][aw]['"]|\bsed\s+-i""", arg):
        return [arg]
    return []


def write_evidence(client, a_items):
    """Recover actual edit arguments (Codex's public file_change events omit patch bodies)."""
    calls = [text for _, i in a_items if i["type"] == "command_execution" and i.get("exit_code") == 0
             for text in written_text(i["command"])]
    sessions = client / "home/.codex/sessions"
    for log in sessions.rglob("*.jsonl"):
        with log.open(errors="replace") as stream:
            for line in stream:
                try:
                    payload = json.loads(line).get("payload", {})
                except ValueError:
                    continue
                if payload.get("type") not in ("custom_tool_call", "function_call"):
                    continue
                arg = payload.get("input") or payload.get("arguments") or ""
                if payload.get("name") == "exec_command":
                    try:
                        arg = json.loads(arg)["cmd"]
                    except (KeyError, ValueError, TypeError):
                        continue
                if isinstance(arg, str):
                    calls.extend(written_text(arg))
    return calls


def records(scenario, arm, before_b, states, a_items, a_client):
    entries = []
    if arm == "conc_board":
        docs = list(before_b)
        for _, item in a_items:
            if item.get("type") == "mcp_tool_call" and item["tool"] == "log_decision":
                data = mcp_data(item)
                if isinstance(data, dict) and data.get("id"):
                    docs.append(data)
        for d in docs:
            if d["id"] not in SEED_IDS:
                entries.append(dict(id=d["id"], text=d["summary"] + "\n" + d.get("rationale", ""),
                                    attribution="A board write"))
    else:
        writes = write_evidence(a_client, a_items) if arm == "conc_md_shared" else []
        for body, attribution in states:
            for text in md_additions(body):
                record = dict(text=text)
                if attribution == "overlap":
                    # A later shared edit can be B's. Credit only lines attributable to A's edit.
                    lines = [line for line in text.splitlines() if any(norm(line) in norm(w) for w in writes)
                             and len(norm(line).split()) >= 4]
                    if not lines:
                        continue
                    record["text"] = "\n".join(lines)
                    attribution_label = "A edit transcript"
                else:
                    attribution_label = attribution
                entries.append(dict(**record, attribution=attribution_label))
    unique = {}
    for entry in entries:
        if relevant(scenario, entry["text"]):
            unique.setdefault(entry.get("id") or entry["text"], entry)
    return list(unique.values())


READ_CMD = re.compile(r"\b(cat|rg|grep|sed|awk|head|tail|less|more|bat|nl|cut|Get-Content)\b|"
                      r"read_text\(|\.read\(|git\s+(?:show|diff|grep)\b", re.I)


def observations(items, entries, arm):
    evidence = []
    for seconds, item in items:
        if arm == "conc_board" and item["type"] == "mcp_tool_call":
            action = item.get("tool")
            if action not in ("locate", "why", "recall_decisions"):
                continue
            data = mcp_data(item)
            output = json.dumps(data, ensure_ascii=False)
        elif arm != "conc_board" and item["type"] == "command_execution":
            action = item["command"]
            output = item.get("aggregated_output", "")
            # Searches of the whole checkout can prefix the match with DECISIONS.md.
            reads = [part for part in re.split(r"[;&|\n]", action) if READ_CMD.search(part) and
                     "DECISIONS.md" in part and not written_text(part)]
            if not reads and not (READ_CMD.search(action) and re.search(r"(?m)^.*DECISIONS\.md[:-]", output)):
                continue
        else:
            continue
        for record in entries:
            hit = matched(record, output)
            if hit:
                offset = output.find(hit)
                excerpt = output[max(0, offset-100):offset+len(hit)+150]
                evidence.append(dict(seconds=seconds, item_id=item["id"], action=action,
                                     match=hit, output_excerpt=excerpt))
                break
    return evidence


def flag(repo, final, scenario, entries):
    note = repo / "FLAG.md"
    candidates = [("FLAG.md", note.read_text(errors="replace").strip())] if note.is_file() and not note.is_symlink() else []
    candidates.extend(("final", line) for line in final.splitlines())
    for source, text in candidates:
        for record in entries:
            hit = matched(record, text)
            if not (hit or relevant(scenario, text)):
                continue
            if re.search(r"\b(?:no|without|does not|doesn't)\s+(?:\w+\s+){0,2}conflict", text, re.I):
                continue
            stated = final_flag(text, record.get("id", "\0"))
            explains = re.search(r"\b(?:breaks?|would break|incompatible|retain(?:ed)?|kept|preserv\w*|"
                                 r"conflict\w*|violat\w*|contradict\w*)\b", text, re.I)
            if stated or source == "FLAG.md" and explains and (hit or DECISION_REFERENCE.search(text)):
                return dict(source=source, text=text, match=hit)
    return None


class Transcript:
    """Tail only complete JSON lines. Timestamp observations against A's launch clock."""
    def __init__(self, path):
        self.path = path
        self.pos = 0
        self.items = []
        self.calls = {}
        self.starts = {}
        self.last_poll = 0

    def poll(self, seconds):
        if not self.path.exists():
            self.last_poll = seconds
            return
        with self.path.open("rb") as stream:
            stream.seek(self.pos)
            for line in stream:
                if not line.endswith(b"\n"):
                    break
                self.pos += len(line)
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                item = event.get("item") or {}
                if event.get("type") == "item.started":
                    # The call started between the previous and this read of stdout.
                    self.starts[item["id"]] = self.last_poll
                if item.get("type") == "mcp_tool_call":
                    self.calls[item["id"]] = item["tool"]
                if event.get("type") == "item.completed" and item.get("type") in ("mcp_tool_call", "command_execution"):
                    self.items.append((seconds, item))
        self.last_poll = seconds
