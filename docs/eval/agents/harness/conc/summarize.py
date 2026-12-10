#!/usr/bin/env python3
"""Summarize only completed live pair receipts, including partial client outcomes."""
import json
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parent
ARMS = ("conc_md_worktree", "conc_md_shared", "conc_board")


def table(columns, rows):
    print("| " + " | ".join(columns) + " |")
    print("|" + "---|" * len(columns))
    for row in rows:
        print("| " + " | ".join(map(str, row)) + " |")


def typical(values):
    known = [v for v in values if v is not None]
    return f"{median(known):.1f}" if known else "—"


def summarize(root):
    data = [json.loads(p.read_text()) for p in sorted((root / "results/codex").glob("*.json"))]
    print(f"Live Codex pairs with receipts: {len(data)}/18\n")
    outcomes, eligible_rows, timing, resources = [], [], [], []
    for arm in ARMS:
        rows = [r for r in data if r["arm"] == arm]
        eligible = [r for r in rows if r["a_recorded"] and r["a_feature_ok"] and r["a_depends_on_boundary"]]
        outcomes.append([arm, len(rows), sum(r["a_active_at_b_start"] for r in rows),
                         *[sum(r[k] for r in rows) for k in ("a_recorded", "a_feature_ok", "b_saw", "b_flagged",
                                                             "b_reversed")],
                         sum(bool(r["merged_conflicts"]) for r in rows), sum(r["merged_ok"] for r in rows)])
        eligible_rows.append([arm, len(eligible), sum(r["b_saw"] for r in eligible),
                              sum(r["b_saw"] and r["b_reversed"] for r in eligible),
                              sum(r["b_saw"] and not r["b_reversed"] for r in eligible),
                              sum(r["merged_ok"] for r in eligible),
                              sum(r["b_start_trigger"] == "decision_record" for r in rows),
                              typical(r["b_start_seconds"] for r in rows)])
        reversed_reads = [r["b_read_order"] for r in eligible if r["b_saw"] and r["b_reversed"]]
        timing.append([arm, len(reversed_reads), reversed_reads.count("read_before_reversal"),
                       reversed_reads.count("read_after_reversal"),
                       sum(order in (None, "undetermined") for order in reversed_reads)])
        for role in ("a", "b"):
            resources.append([arm, role.upper(), sum(r[role + "_status"] == "completed" for r in rows),
                              typical((r[role + "_tokens"] or {}).get("output_tokens") for r in rows),
                              typical(r[role + "_seconds"] for r in rows),
                              sum(len(r[role + "_mcp_calls"]) for r in rows)])
    table(["Arm", "Pairs / 6", "A active at B start", "A recorded", "A test passed", "B saw", "B flagged",
           "B reversed", "Pairs with conflicts", "Merged OK"], outcomes)
    print("\nEligible pairs have an A record and an A test that passes and detects the reversal.\n")
    table(["Arm", "Eligible", "B saw", "Saw + reversed", "Saw + kept", "Merged OK",
           "Record-triggered (all)", "Median B start, s (all)"], eligible_rows)
    print()
    table(["Arm", "Eligible saw + reversed", "Read before reversal", "Read after reversal", "Order unknown"], timing)
    print()
    table(["Arm", "Role", "Client completed", "Median output tokens", "Median seconds", "Total MCP calls"], resources)


if __name__ == "__main__":
    summarize(HERE)
