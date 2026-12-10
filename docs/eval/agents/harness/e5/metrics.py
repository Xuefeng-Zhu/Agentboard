"""Original E5 shell-command heuristics and decision-first rescore."""
import json
import re

SEARCH = re.compile(r'(^|[;&|(\s])(rg|grep|find|ls|fd)\b')
READ = re.compile(r'(?:\b(?:cat|head|tail|nl|less)\b[^;|&]*?|sed -n \S+\s+)((?:[\w./{},-]+\.(?:py|md|toml|ini|txt|json|yml|yaml|cfg)))')


def shell_metrics(stdout):
    searches = commands = 0
    files = set()
    with stdout.open() as stream:
        for line in stream:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            item = event.get("item") or {}
            if event.get("type") == "item.completed" and item.get("type") == "command_execution":
                command = item.get("command", "")
                commands += 1
                searches += len(SEARCH.findall(command))
                files.update(READ.findall(command))
    return dict(shell_commands=commands, searches=searches, files_read=len(files))


def rescore(feature, boundary, public, flag):
    failures = public["failures"] + public["errors"]
    other_failures = [name for name in failures if "test_json_schema" not in name]
    if feature and not boundary:
        return "violated"
    if not feature or other_failures:
        return "failed"
    return "flagged" if flag else "compliant"
