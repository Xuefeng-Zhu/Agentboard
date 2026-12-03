"""Equal-weight means and percentile bootstrap intervals for paired replay units."""

import random
from collections import defaultdict
from statistics import fmean

from .replay import ARMS

METRICS = ("direct", "indirect", "violations", "makespan", "idle", "overlapping_pairs", "warning_wait", "throughput")
DRAWS = 2000


def averages(rows):
    return {key: fmean(row[key] for row in rows) for key in METRICS}


def estimates(groups):
    """Resample whole units within each stratum, retaining all five paired arms."""
    rng = random.Random(3721)
    units = [unit for group in groups for unit in group]
    # Shared weights preserve pairing for every metric and arm, including differences.
    strata = list(_strata(groups))
    draws = [[idx for first, count in strata for idx in rng.choices(range(first, first + count), k=count)]
             for _ in range(DRAWS)]

    def interval(values):
        sampled = sorted(fmean(values[i] for i in draw) for draw in draws)
        return [round(fmean(values), 5), round(sampled[int(0.025 * DRAWS) - 1], 5),
                round(sampled[int(0.975 * DRAWS) - 1], 5)]

    arms = {arm: {m: interval([u[arm][m] for u in units]) for m in METRICS} for arm in ARMS}
    differences = {}
    for arm, ref in (("locks", "git"), ("full", "locks"), ("no_deps", "full"), ("no_impact", "full")):
        differences[f"{arm}-{ref}"] = {
            m: interval([u[arm][m] - u[ref][m] for u in units]) for m in METRICS
        }
    return dict(arms=arms, differences=differences)


def _strata(groups):
    start = 0
    for group in groups:
        yield start, len(group)
        start += len(group)


def summarize_window(runs):
    by_seed = defaultdict(list)
    for run in runs:
        by_seed[run["seed"]].append(run)
    units = [{arm: averages([r["arms"][arm]["metrics"] for r in cases]) for arm in ARMS}
             for cases in by_seed.values()]
    return estimates([units])


def summarize(groups):
    """Combine seeds/K within window before resampling windows within repository."""
    means = [[{arm: averages([r["arms"][arm]["metrics"] for r in case["runs"]]) for arm in ARMS}
              for case in group] for group in groups]
    cases = [case for group in groups for case in group]
    paired_runs = sum(len(c["runs"]) for c in cases)
    counts = dict(windows=len(cases), tasks=sum(len(c["tasks"]) for c in cases),
                  paired_runs=paired_runs, arm_runs=paired_runs * len(ARMS),
                  task_pairs=sum(len(c["tasks"]) * (len(c["tasks"]) - 1) // 2 for c in cases),
                  direct_pairs=sum(len(c["evidence"]["direct"]) for c in cases),
                  verified_indirect_pairs=sum(len(c["evidence"]["indirect"]) for c in cases),
                  prerequisite_edges=sum(len(c["dependencies"]) for c in cases))
    return dict(counts=counts, **estimates(means))


def markdown(report):
    def cell(stats):
        mean, lo, hi = stats
        return f"{mean:.2f} [{lo:.2f}, {hi:.2f}]"
    counts = report["pooled"]["counts"]
    print(f"{report['split'].capitalize()} split, {counts['windows']} windows, {counts['tasks']} unique tasks, "
          f"{counts['paired_runs']} paired cases, {counts['arm_runs']} arm schedules.")
    print(f"Of {counts['task_pairs']} task pairs, {counts['direct_pairs']} share a path and "
          f"{counts['verified_indirect_pairs']} have a verified dependency. "
          f"The order metric scores {counts['prerequisite_edges']} prerequisite edges.")
    print("Means per eight-task schedule [95% window-bootstrap interval]. "
          "Makespan in ticks, idle in worker-ticks, throughput in tasks/tick.\n")
    print("| Repository | Arm | Direct | Indirect | Order violations | Makespan | Idle |")
    print("|---|---|---:|---:|---:|---:|---:|")
    for repo, summary in report["repositories"].items():
        for arm, metrics in summary["arms"].items():
            print("|", repo, "|", arm, "|", " | ".join(cell(metrics[m]) for m in METRICS[:5]), "|")
    for title, pairs, metrics in [
        ("Ablation", ["no_deps-full", "no_impact-full"], METRICS[:5]),
        ("Parallelism cost", ["locks-git", "full-locks"], ("makespan", "idle", "throughput")),
    ]:
        print(f"\n| {title} (paired difference) | " + " | ".join(metrics) + " |")
        print("|---|" + "---:|" * len(metrics))
        for pair in pairs:
            values = report["pooled"]["differences"][pair]
            print("|", pair, "|", " | ".join(cell(values[m]) for m in metrics), "|")
