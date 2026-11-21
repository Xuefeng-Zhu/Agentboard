"""Minimal PEP 517 / PEP 660 in-tree build backend (zero external build deps)."""

from __future__ import annotations

import base64
import hashlib
import tomllib
import zipfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent


def _load_pyproject() -> dict[str, Any]:
    with (ROOT / "pyproject.toml").open("rb") as fh:
        return tomllib.load(fh)


def _metadata_text(project: dict[str, Any]) -> str:
    lines = [
        "Metadata-Version: 2.1",
        f"Name: {project['name']}",
        f"Version: {project['version']}",
    ]
    if desc := project.get("description"):
        lines.append(f"Summary: {desc}")
    if req_py := project.get("requires-python"):
        lines.append(f"Requires-Python: {req_py}")
    for dep in project.get("dependencies", []):
        lines.append(f"Requires-Dist: {dep}")
    return "\n".join(lines) + "\n"


def _entry_points_text(project: dict[str, Any]) -> str:
    scripts = project.get("scripts") or {}
    if not scripts:
        return ""
    lines = ["[console_scripts]"]
    for name, target in scripts.items():
        lines.append(f"{name} = {target}")
    return "\n".join(lines) + "\n"


def _wheel_text() -> str:
    return (
        "Wheel-Version: 1.0\n"
        "Generator: agentboard-in-tree-backend\n"
        "Root-Is-Purelib: true\n"
        "Tag: py3-none-any\n"
    )


def _record_line(path: str, data: bytes) -> str:
    digest = hashlib.sha256(data).digest()
    b64 = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return f"{path},sha256={b64},{len(data)}"


def _write_wheel(wheel_directory: str, *, editable: bool) -> str:
    cfg = _load_pyproject()
    project = cfg["project"]
    name = project["name"].replace("-", "_")
    version = project["version"]
    wheel_name = f"{name}-{version}-py3-none-any.whl"
    dist_info = f"{name}-{version}.dist-info"
    wheel_path = Path(wheel_directory) / wheel_name

    records: list[str] = []
    with zipfile.ZipFile(wheel_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        def _add(arcname: str, data: bytes) -> None:
            zf.writestr(arcname, data)
            records.append(_record_line(arcname, data))

        if editable:
            _add(f"{name}.pth", (str(ROOT) + "\n").encode("utf-8"))
        else:
            pkg_dir = ROOT / name
            for file_path in sorted(pkg_dir.rglob("*")):
                if file_path.is_file() and "__pycache__" not in file_path.parts:
                    rel = file_path.relative_to(ROOT).as_posix()
                    _add(rel, file_path.read_bytes())

        _add(f"{dist_info}/METADATA", _metadata_text(project).encode("utf-8"))
        _add(f"{dist_info}/WHEEL", _wheel_text().encode("utf-8"))
        ep = _entry_points_text(project)
        if ep:
            _add(f"{dist_info}/entry_points.txt", ep.encode("utf-8"))

        record_path = f"{dist_info}/RECORD"
        records.append(f"{record_path},,")
        zf.writestr(record_path, ("\n".join(records) + "\n").encode("utf-8"))

    return wheel_name


def get_requires_for_build_wheel(config_settings: dict[str, Any] | None = None) -> list[str]:
    return []


def get_requires_for_build_editable(config_settings: dict[str, Any] | None = None) -> list[str]:
    return []


def build_wheel(
    wheel_directory: str,
    config_settings: dict[str, Any] | None = None,
    metadata_directory: str | None = None,
) -> str:
    return _write_wheel(wheel_directory, editable=False)


def build_editable(
    wheel_directory: str,
    config_settings: dict[str, Any] | None = None,
    metadata_directory: str | None = None,
) -> str:
    return _write_wheel(wheel_directory, editable=True)
