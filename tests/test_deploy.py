"""Deploy check: the app must run from git-tracked files only, with LOCOMOTIV_DATA unset.

Streamlit Cloud has no data/processed, no $LOCOMOTIV_DATA and only app/requirements.txt packages.

    uv run pytest tests/test_deploy.py
"""
from __future__ import annotations
import ast
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
PAGES = ["Overview", "Funding", "Sector", "Activities", "Map", "Key Actions"]


def _tracked_copy(dst: Path) -> None:
    files = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split()
    for rel in files:
        src = ROOT / rel
        if src.is_file():
            (dst / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst / rel)


@pytest.fixture(scope="module")
def tracked_repo(tmp_path_factory):
    dst = tmp_path_factory.mktemp("deploy")
    _tracked_copy(dst)
    return dst


def test_every_page_runs_from_tracked_files(tracked_repo, monkeypatch):
    monkeypatch.delenv("LOCOMOTIV_DATA", raising=False)
    monkeypatch.chdir(tracked_repo)
    script = str(tracked_repo / "app" / "streamlit_app.py")
    failures = {}
    for page in PAGES:
        at = AppTest.from_file(script, default_timeout=300).run()
        if page != "Overview":
            [r for r in at.sidebar.radio if r.label == "Page"][0].set_value(page).run()
        if at.exception:
            failures[page] = [e.value[:300] for e in at.exception]
    assert not failures, failures


def _requirement_names() -> set[str]:
    names = set()
    for line in (ROOT / "app" / "requirements.txt").read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        m = re.match(r"([A-Za-z0-9_.\-]+)", line)
        if m:
            names.add(m.group(1).lower().replace("_", "-"))
    return names


# Top-level names that map to a different distribution name on PyPI.
IMPORT_TO_DIST = {"dotenv": "python-dotenv", "yaml": "pyyaml", "skimage": "scikit-image", "pyogrio": "pyogrio"}


def _runtime_modules() -> set[str]:
    """Third-party top-level modules imported by app/ and src/locomotiv/ at module level or in functions the app reaches."""
    mods = set()
    for path in list((ROOT / "app").rglob("*.py")) + list((ROOT / "src" / "locomotiv").rglob("*.py")):
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                mods.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                mods.add(node.module.split(".")[0])
    stdlib = set(getattr(__import__("sys"), "stdlib_module_names", set()))
    return {m for m in mods if m not in stdlib and m not in {"locomotiv", "app", "config", "tests"}}


# Modules that only build-time scripts use (see src/locomotiv/layer_build.py, geo.py, travel_time.py,
# extract.py). The app never imports them, so they need not be in app/requirements.txt.
BUILD_ONLY = {"geopandas", "pyogrio", "shapely", "pyproj", "rasterio", "rasterstats", "scipy", "skimage", "dotenv", "duckdb", "requests"}


def test_app_runtime_imports_are_in_requirements():
    reqs = _requirement_names()
    missing = []
    for mod in sorted(_runtime_modules() - BUILD_ONLY):
        dist = IMPORT_TO_DIST.get(mod, mod).lower().replace("_", "-")
        if dist not in reqs:
            missing.append(mod)
    assert not missing, f"runtime imports missing from app/requirements.txt: {missing}"
