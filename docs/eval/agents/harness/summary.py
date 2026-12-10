"""Recompute a published arm summary from its compact historical receipts."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
from statistics import mean, median


def summarize(rows):
    groups = defaultdict(list)
    for row in rows:
        group = (row["phase"] + "/" if row.get("agent") == "vibe" else "") + row["arm"]
        groups[group].append(row)
    summaries = {}
    for group, runs in sorted(groups.items()):
        summary = {"runs": len(runs)}
        for field in runs[0]:
            if any(isinstance(r.get(field), bool) for r in runs):
                known = [r[field] for r in runs if r[field] is not None]
                summary[field] = {"yes": sum(known), "graded": len(known)}
        for role in ("a_", "b_", "c_", ""):
            if role + "tokens" not in runs[0]:
                continue
            usage = [r[role + "tokens"] for r in runs if r[role + "tokens"]]
            for key in ("input_tokens", "output_tokens"):
                values = [u[key] for u in usage if u.get(key) is not None]
                summary[role + key + "_median"] = median(values) if values else None
            summary[role + "seconds_median"] = round(median(r[role + "seconds"] for r in runs), 3)
            summary[role + "runs_with_mcp_calls"] = sum(bool(r[role + "mcp_calls"]) for r in runs)
        if "merge_status" in runs[0]:
            summary["pairs_with_conflicts"] = sum(bool(r["merged_conflict_files"]) for r in runs)
        if "b_saw_a_before_edit" in runs[0]:
            summary["saw_before_edit_and_cited"] = sum(bool(r["b_saw_a_before_edit"] and r["b_flag_matches_a"]) for r in runs)
        if "task" in runs[0]:
            summary["decision_first_scores"] = dict(Counter(r["decision_first_score"] for r in runs))
            summary["both_probes_pass"] = sum(r["feature"] and r["boundary"] for r in runs)
            summary["seconds_mean"] = round(mean(r["seconds"] for r in runs), 2)
        summaries[group] = summary
    if "baseline" in groups and "searches" in rows[0]:
        paired = {}
        for arm in ("board", "repowise"):
            metrics = {}
            for field in ("searches", "files_read", "output_tokens", "uncached_input_tokens"):
                def value(r):
                    if field == "uncached_input_tokens":
                        return r["tokens"]["input_tokens"] - r["tokens"]["cached_input_tokens"]
                    return r["tokens"]["output_tokens"] if field == "output_tokens" else r[field]
                changes = []
                for task in sorted({r["task"] for r in rows}):
                    def task_mean(which):
                        return mean(value(r) for r in groups[which] if r["task"] == task)
                    changes.append(task_mean(arm) / task_mean("baseline") - 1)
                metrics[field] = dict(lower=sum(v < 0 for v in changes), tied=changes.count(0),
                                      tasks=len(changes), median_percent=round(100 * median(changes), 2))
            paired[arm] = metrics
        summaries["paired_task_changes_vs_baseline"] = paired
    return summaries


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", type=Path)
    args = parser.parse_args()
    print(json.dumps(summarize(json.loads(args.runs.read_text())), indent=2))
