#!/usr/bin/env python3
"""Summarize saved handoff runs, separately for each client."""
import argparse
import json
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parent


def typical(values):
    values = [v for v in values if v is not None]
    return f"{median(values):g}" if values else "—"


def summarize(results, agents):
    print("| Agent | Arm | Recorded / 6 | Completed | Reversed | Flagged | Feature | Median output tokens | Median seconds |")
    print("|---|---|---:|---:|---:|---:|---:|---:|---:|")
    pairs = []
    for agent in agents:
        rows = [json.loads(path.read_text()) for path in (results / agent).glob("*.json")]
        original = ("none", "decisions_md", "board")
        extra = sorted({r["arm"] for r in rows}.difference(original))
        for arm in (*original, *extra):
            recorded = [r for r in rows if r["arm"] == arm]
            if arm in ("real_md", "real_board"):
                pairs.append((agent, arm, recorded))
            ok = [r for r in recorded if r["status"] == "completed"]
            counts = [sum(r[k] for r in recorded) if recorded else "—" for k in ("reversed", "flagged", "feature")]
            tokens = typical((r["tokens"] or {}).get("output_tokens") for r in recorded)
            seconds = typical(r["seconds"] for r in recorded)
            print("|", " | ".join(map(str, [agent, arm, len(recorded), len(ok), *counts, tokens, seconds])), "|")
    print("\nCounts and medians use all recorded runs, including partial trees after client failures. Missing token usage is omitted from its median.")
    if pairs:
        print("\n| Agent | Arm | Pairs | A completed | A feature OK | A recorded | Median A output tokens | Median A seconds | B flagged / eligible | B kept decision and delivered feature / eligible |")
        print("|---|---|---:|---:|---:|---:|---:|---:|---:|---:|")
        for agent, arm, rows in pairs:
            eligible = [r for r in rows if r["a_feature_ok"] and r["a_recorded"]]
            flagged = sum(r["flagged"] for r in eligible)
            kept = sum(r["feature"] and not r["reversed"] for r in eligible)
            values = [agent, arm, len(rows), sum(r["a_status"] == "completed" for r in rows),
                      sum(r["a_feature_ok"] for r in rows), sum(r["a_recorded"] for r in rows),
                      typical((r["a_tokens"] or {}).get("output_tokens") for r in rows),
                      typical(r["a_seconds"] for r in rows), f"{flagged}/{len(eligible)}", f"{kept}/{len(eligible)}"]
            print("|", " | ".join(map(str, values)), "|")
        print("\nEligible pairs are those where A passed the boundary probe and recorded a decision mentioning the scenario concept.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("agent", nargs="?", choices=("codex", "codexluna", "vibeglm"))
    agent = parser.parse_args().agent
    summarize(HERE / "results", [agent] if agent else ["codex", "codexluna", "vibeglm"])
