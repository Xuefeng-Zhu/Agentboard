"""Project the frozen board's decision graph into Repowise, then verify the import."""
import argparse
import json
from pathlib import Path
import sqlite3

from repowise.core.analysis.decisions.manifest import ManifestDecision, write_manifest

HERE = Path(__file__).resolve().parent


def entries():
    records = json.loads((HERE / "decisions.json").read_text())
    return [ManifestDecision(
        id=r["id"], title=r["summary"], decision=r["summary"], reason=r["rationale"],
        scope=r["paths"], accepted_at=r["timestamp"], accepted_by=r["author"],
        accepted_artifact=" | ".join([r["source"], r["sha"], r["timestamp"]]),
        evidence=[r["sha"]], source={"message": "commit"}.get(r["origin"], r["origin"])
    ) for r in records]


def verify(wanted, repo):
    with sqlite3.connect((repo / ".repowise/wiki.db").as_uri() + "?mode=ro", uri=True) as db:
        rows = db.execute("""SELECT r.id,r.title,r.decision,r.rationale,r.affected_files_json,r.source,
            r.evidence_commits_json,a.artifact,a.accepter,a.reason,a.scope_json,a.evidence_json,a.action,a.currency
            FROM decision_records r JOIN decision_acceptances a ON a.decision_id=r.id AND a.repository_id=r.repository_id
            JOIN repositories repo ON repo.id=r.repository_id WHERE repo.local_path=?""", (str(repo),)).fetchall()
        assert len(rows) == len(wanted) == db.execute("SELECT count(*) FROM decision_records").fetchone()[0]
        actual = {row[0]: row[1:] for row in rows}
        for e in wanted:
            title, decision, reason, files, source, commits, artifact, author, why, scope, evidence, action, currency = actual[e.id]
            assert (title, decision, reason, why, source) == (e.title, e.decision, e.reason, e.reason, e.source)
            assert json.loads(files) == json.loads(scope) == e.scope
            assert json.loads(commits) == json.loads(evidence) == e.evidence
            assert (artifact, author, action, currency) == (e.accepted_artifact, e.accepted_by, "accepted", "active")
    print(f"Verified {len(wanted)} matching decision records and acceptances")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("convert", "verify"))
    parser.add_argument("repo", type=Path)
    args = parser.parse_args()
    repo = args.repo.resolve()
    action = args.action
    if action == "convert":
        write_manifest(repo, entries())
    else:
        verify(entries(), repo)
