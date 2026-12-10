#!/usr/bin/env python3
"""Per-arm counts from validated live receipts."""
import json

from trial_design import ARMS, ROOT, cells
from triple import validate


def summarize(root, label="Live Codex"):
    groups = {arm: [] for arm in ARMS}
    for ident, path in cells(root):
        if path.is_file():
            row = json.loads(path.read_text())
            validate(row, ident)
            groups[ident["arm"]].append(row)
    print(f"{label} triples with receipts: {sum(map(len, groups.values()))}/30\n")
    columns = ("Arm", "Triples / 15", "A recorded", "C recorded", "B saw A before edit",
               "Read order unknown", "B flagged A", "B saw C", "C saw A / overlap", "B reversed A",
               "Merged A pass / graded", "Merged C pass / graded", "Conflicted files (code/other)",
               "DECISIONS.md conflicts", "Clean merges")
    print("| " + " | ".join(columns) + " |")
    print("|" + "---|" * len(columns))
    for arm, rows in groups.items():
        def yes(key):
            return sum(r[key] is True for r in rows)

        def passes(role):
            key = f"merged_{role}_pass"
            return f"{yes(key)}/{sum(r[key] is not None for r in rows)}"

        overlap = sum(bool(r["c_active_at_a_record"] or r["c_saw_a"]) for r in rows)
        values = (arm, len(rows), yes("a_recorded"), yes("c_recorded"), yes("b_saw_a_before_edit"),
                  sum(r["b_saw_a_before_edit"] is None for r in rows), yes("b_flagged"),
                  yes("b_saw_c"), f"{yes('c_saw_a')}/{overlap}", yes("b_reversed"), passes("a"),
                  passes("c"), sum(r["conflicted_files"] for r in rows), yes("decisions_md_conflict"),
                  yes("clean_merge"))
        print("| " + " | ".join(map(str, values)) + " |")


if __name__ == "__main__":
    summarize(ROOT)
