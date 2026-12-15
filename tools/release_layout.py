"""Reviewed release inventory shared by packaging and installation."""
from __future__ import annotations

import ast
import hashlib
from pathlib import Path
import re
import tomllib

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "privacy-data-agent-local"
MIRROR = ROOT / "release" / PACKAGE
GATE = ROOT / "tools/desktop_gateway"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def constant(path, name):
    for stmt in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(stmt, ast.Assign) and getattr(stmt.targets[0], "id", None) == name:
            return ast.literal_eval(stmt.value)
    raise ValueError(f"Missing {name} in {path.name}")


def versions():
    engine = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    gateway = constant(GATE / "desktop_privacy.py", "GATEWAY_VERSION")
    if not all(re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", x) for x in (engine, gateway)):
        raise ValueError("Invalid release version")
    if (engine != constant(ROOT / "src/privacy_data_agent/__init__.py", "__version__")
            or engine != constant(GATE / "safe_files.py", "VERSION")
            or engine != constant(ROOT / "tools/deploy_gateway.py", "VERSION")
            or f"'v{engine}'" not in (GATE / "safe_files.py").read_text()):
        raise ValueError("Engine version mismatch")
    return engine, gateway


def inventory():
    names = (ROOT / "tools/release-files.txt").read_text(encoding="utf-8").splitlines()
    if not names or names != sorted(set(names)):
        raise ValueError("Invalid or duplicate file list")
    files = {}
    for name in names:
        path = Path(name)
        if (not name or path.is_absolute() or ".." in path.parts or "\\" in name or path.as_posix() != name
                or set(path.parts) & {".git", ".claude", ".codex", ".venv", "node_modules", "__pycache__", "runs"}
                or any(part.startswith(".env") for part in path.parts)
                or path.suffix in {".json", ".key", ".db", ".pyc", ".log", ".sqlite", ".pem"}
                or (path.parts[0] in {"pda_inbox", "pda_outbox"} and path.name != ".gitkeep")):
            raise ValueError("Unsafe release path")
        mirror = MIRROR / path
        # The engine mirror is gitignored. A clean checkout builds from tracked sources.
        if path.parts[0] == "src" and not (MIRROR / "src").exists():
            mirror = ROOT / path
        if not mirror.is_file() or mirror.resolve() != mirror or mirror.stat().st_nlink != 1:
            raise ValueError(f"Missing or linked release file: {name}")
        if name == "sample/hr_sample.csv" and digest(mirror) != "90a7ea7fd203e5bb3efd8befadc0d0b206d1cca00d85f90d2797db08d6a9697e":
            raise ValueError("Unreviewed sample file")
        if path.name == ".gitkeep" and mirror.stat().st_size:
            raise ValueError("Nonempty placeholder")
        if path.parts[0] in {"src", "tools"} or name in {"pyproject.toml", "AI-HANDOFF.md", "README.md", "CHANGELOG.md"}:
            src = ROOT / path
            if src.resolve() != src or digest(src) != digest(mirror):
                raise ValueError(f"Stale mirror: {name}")
        files[name] = mirror
    for folder in ("src/privacy_data_agent", "tools/desktop_gateway"):
        expected = {k for k in files if k.startswith(folder + "/") and k.endswith(".py")}
        actual = {str(p.relative_to(ROOT)) for p in (ROOT / folder).rglob("*.py")}
        if actual != expected:
            raise ValueError(f"Review new or missing Python files under {folder}")
    if digest(GATE / "local_restore_excel.py") not in (GATE / "desktop_hook.py").read_text():
        raise ValueError("Local restore integrity mismatch")
    return files


def runtime_manifest(files):
    return {"version": versions()[0],
            "files": {name[4:]: digest(path) for name, path in files.items() if name.startswith("src/")}}
