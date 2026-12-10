"""Fresh client configurations. Only the board arm receives the local HTTP MCP."""
import contextlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time

from live import TIMEOUT
from runtime import PYTHON, environment

DEFAULT_MODELS = {"codex": "gpt-6.2-sol", "vibe": "zai-glm-5-3-flash"}


def configured(agent, tmp, url, prompt):
    # Keep transport and certificate configuration, excluding other project credentials.
    keys = ("PATH", "LANG", "LC_ALL", "HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY",
            "https_proxy", "http_proxy", "all_proxy", "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE",
            "NODE_EXTRA_CA_CERTS", "LD_LIBRARY_PATH", "VIRTUAL_ENV", "TERM")
    env = {k: os.environ[k] for k in keys if k in os.environ}
    no_proxy = "127.0.0.1,localhost," + os.environ.get("NO_PROXY", "")
    home = tmp / "home"
    home.mkdir(mode=0o700)
    env.update(HOME=str(home), NO_PROXY=no_proxy, no_proxy=no_proxy, GIT_TERMINAL_PROMPT="0",
               GIT_AUTHOR_NAME="Developer", GIT_COMMITTER_NAME="Developer",
               GIT_AUTHOR_EMAIL="developer", GIT_COMMITTER_EMAIL="developer")
    model = os.environ.get("E5_" + agent.upper() + "_MODEL", DEFAULT_MODELS[agent])
    if agent == "codex":
        dest = home / ".codex"
        dest.mkdir()
        origin = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
        # Use the same credential cache/rotation locks for concurrent account sessions.
        for name in ("auth.json", "auth.json.lock", "auth.lock"):
            if (origin / name).exists():
                (dest / name).symlink_to(origin / name)
        if "OPENAI_API_KEY" in os.environ:
            env["OPENAI_API_KEY"] = os.environ["OPENAI_API_KEY"]
        env["CODEX_HOME"] = str(dest)
        if url:
            (dest / "config.toml").write_text(f'[mcp_servers.project_context]\nurl = "{url}"\n')
        return (["codex", "exec", "--skip-git-repo-check", "--dangerously-bypass-approvals-and-sandbox",
                 "-m", model, "--json", "-o", str(tmp/"final"), prompt], env)
    env["VIBE_HOME"] = str(home / ".vibe")
    dest = Path(env["VIBE_HOME"])
    dest.mkdir()
    origin = Path(os.environ.get("VIBE_HOME", Path.home() / ".vibe"))
    for name in ("model_catalog_cache.json",):
        if (origin / name).is_file():
            shutil.copyfile(origin / name, dest / name)
    config = (f'[[models]]\nname = "{model}"\nalias = "{model}"\n'
              'provider = "mistral"\n')
    if url:
        config += f'\n[[mcp_servers]]\nname = "agentboard"\ntransport = "streamable-http"\nurl = "{url}"\n'
    (dest / "config.toml").write_text(config)
    if "MISTRAL_API_KEY" in os.environ:
        env["MISTRAL_API_KEY"] = os.environ["MISTRAL_API_KEY"]
    return ["vibe", "--model", model, "--trust", "--yolo", "--output-dir",
            str(tmp/"export"), "-p", prompt], env


def result(agent, tmp):
    output = (tmp / "stdout").read_text(errors="replace")
    final = ""
    usage = None
    errors = []
    if agent == "vibe":
        final = output.strip()
        export = tmp / "export/export.json"
        if export.is_file():
            meta = json.loads(export.read_text())
            usage = meta.get("token_usage") or meta.get("usage")
    else:
        for line in output.splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get("type") in ("error", "turn.failed"):
                errors.append(str(event.get("error") or event.get("message") or "agent error"))
            if agent == "codex" and event.get("type") == "turn.completed":
                usage = event.get("usage")
        if agent == "codex" and (tmp / "final").is_file():
            final = (tmp / "final").read_text(errors="replace")
    return final.strip(), usage, errors


def launch(agent, tmp, repo, url, text, logdir):
    argv, env = configured(agent, tmp, url, text)
    env["TMPDIR"] = str(tmp)
    env.update(environment(repo))
    env["VIRTUAL_ENV"] = str(PYTHON.parent.parent)
    # Codex runs commands in `bash -lc`, whose /etc/profile resets PATH; restore the task venv first.
    (Path(env["HOME"]) / ".bash_profile").write_text(
        f'export PATH="{PYTHON.parent}:$PATH"\nexport VIRTUAL_ENV="{PYTHON.parent.parent}"\n'
        f'export PYTHONPATH="{env["PYTHONPATH"]}"\n')
    start = time.monotonic()
    code = None
    with (tmp / "stdout").open("w") as out, (tmp / "stderr").open("w") as err:
        proc = subprocess.Popen(argv, cwd=repo, env=env, stdout=out, stderr=err,
                                stdin=subprocess.DEVNULL, start_new_session=True)
        try:
            code = proc.wait(TIMEOUT)
        except subprocess.TimeoutExpired:
            code = 124
        finally:
            for pid in Path("/proc").iterdir():
                if pid.name.isdecimal():
                    with contextlib.suppress(ProcessLookupError, PermissionError):
                        if os.getsid(int(pid.name)) == proc.pid:
                            os.kill(int(pid.name), 9)
            proc.wait()
    for name in ("stdout", "stderr"):
        shutil.copyfile(tmp / name, logdir / name)
    final, tokens, errors = result(agent, tmp)
    return dict(exit_code=code, process_ok=code == 0 and not errors, final=final, tokens=tokens,
                errors=errors, seconds=round(time.monotonic() - start, 2))


HTTP_5XX = re.compile(
    r"(?:\b(?:HTTP(?:/[\d.]+)?|status(?:[ _]code)?|API error|provider error)[: =\"']+"
    r"(5\d\d)\b|\b(5\d\d)\s+(?:server error|internal server error|bad gateway|"
    r"service unavailable|gateway timeout))", re.I)


def vibe_provider_error(tmp):
    logs = tmp / "home/.vibe/logs"
    for path in (tmp / "stderr", logs / "vibe-rs.log", logs / "vibe.log", tmp / "stdout"):
        if path.is_file():
            for line in reversed(path.read_text(errors="replace").splitlines()):
                if match := HTTP_5XX.search(line):
                    return dict(status=int(match[1] or match[2]), log=str(path.relative_to(tmp)),
                                evidence=match[0])
    return None
