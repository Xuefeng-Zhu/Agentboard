"""One private Codex session, invoked only by the live scheduler."""
import json
import os
from pathlib import Path
import signal
import sys

from design import save, wait_for_start
from run import CLIENT_TIMEOUT, smoke


def stop(signum, frame):
    raise SystemExit(128 + signum)


if __name__ == "__main__":
    work, role, logs = Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3])
    config = json.loads((work / "pair.json").read_text())
    signal.signal(signal.SIGTERM, stop)
    smoke.TIMEOUT = CLIENT_TIMEOUT
    os.environ["E5_CODEX_MODEL"] = config["model"]
    client = work / ("client-" + role)
    wait_for_start()
    result = smoke.launch(config["agent"], client, work / role, config["url"], config[role + "_prompt"], logs)
    save(client / "result.json", result)
