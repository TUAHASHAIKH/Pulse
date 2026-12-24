"""
Pulse Orchestrator — How to test one file of a project

Finds the folder to run the tests in, the command, and the packages the
project needs. Reading only: nothing here runs or installs anything.

The packages are installed with network access, so what is installed is kept
narrow. A pull request can put anything in these files:
  - only the package lists are handed over, never the project's code
  - Python packages must be ready-made wheels and npm scripts are off, so
    installing a package does not run its code
  - packages from a URL, a git repository or a local path are left out
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

PYTHON_EXTS = {"py", "pyi"}
NODE_EXTS = {"js", "ts", "jsx", "tsx", "mjs", "cjs", "mts", "cts"}
SKIP_DIRS = {"node_modules", ".git", ".venv", "venv", "__pycache__", ".next", "dist", "build", ".pulse"}
MAX_LIST_BYTES = 20 * 1024 * 1024  # a big package-lock.json is a few MB
MAX_WORKSPACES = 200

PYTEST = "python -m pytest -q --tb=short -rfE --continue-on-collection-errors -p no:cacheprovider 2>&1"
NPM_TEST = "CI=1 npm test 2>&1"

PIP_INSTALL = """
cd /tmp/pulse-deps
pip="python -m pip install --no-input --disable-pip-version-check --no-cache-dir --only-binary :all:"
$pip -r requirements.txt && exit 0
# one unusable package (e.g. a Windows-only one) must not cost all the others
while IFS= read -r line; do
  [ -z "$line" ] || $pip "$line" >/dev/null 2>&1 || echo "PULSE_NOT_INSTALLED $line"
done < requirements.txt
"""
NPM_FLAGS = "--ignore-scripts --no-audit --no-fund --loglevel=error"
NPM_INSTALL = f"""
{{ [ -f package-lock.json ] && npm ci {NPM_FLAGS}; }} || npm install --legacy-peer-deps {NPM_FLAGS}
"""


@dataclass
class TestPlan:
    __test__ = False  # not a pytest class

    language: str                       # python | node
    command: str                        # run from /workspace
    install_dir: str = ""               # where the install script runs, "" = nothing to install
    install_script: str = ""
    files: dict[str, bytes] = field(default_factory=dict)  # absolute path in the container -> content
    left_out: list[str] = field(default_factory=list)      # packages Pulse will not install
    test_dir: str = "/workspace"        # where the command runs
    has_test_script: bool = True        # node: package.json says how to run the tests

    @property
    def needs_install(self) -> bool:
        return bool(self.install_script)

    def command_for(self, path: str) -> str:
        """Run one test file. `path` is relative to test_dir."""
        path = shlex.quote(path)
        if self.language == "python":
            return self.command.replace(PYTEST, PYTEST.replace(" 2>&1", f" {path} 2>&1"))
        if not self.has_test_script:
            return f"cd {shlex.quote(self.test_dir)} && node --test {path} 2>&1"
        return self.command.replace(NPM_TEST, NPM_TEST.replace(" 2>&1", f" -- {path} 2>&1"))

    @property
    def key(self) -> str:
        """Same package lists, same key: the installed result can be reused."""
        h = hashlib.sha256(f"{self.install_dir}\0{self.install_script}".encode())
        for path in sorted(self.files):
            h.update(path.encode() + b"\0" + hashlib.sha256(self.files[path]).digest())
        return h.hexdigest()[:20]


def _read(path: Path) -> Optional[bytes]:
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_LIST_BYTES:
            return None
        return path.read_bytes()
    except OSError:
        return None


def _text(path: Path) -> str:
    data = _read(path) or b""
    # `pip freeze > requirements.txt` in Windows PowerShell writes UTF-16
    encoding = "utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"
    return data.decode(encoding, errors="replace")


def _folders_up(root: Path, file: str) -> list[Path]:
    """The file's folder and its parents, up to and including the project root."""
    folder = (root / file.replace("\\", "/").lstrip("/")).resolve().parent
    if not folder.is_relative_to(root):
        return [root]
    return [p for p in (folder, *folder.parents) if p.is_relative_to(root)]


def _in_container(root: Path, folder: Path) -> str:
    rel = folder.relative_to(root).as_posix()
    return "/workspace" if rel == "." else f"/workspace/{rel}"


# ─── Python ───

def _requirement_files(folder: Path) -> list[Path]:
    found = sorted(folder.glob("requirements*.txt")) + sorted((folder / "requirements").glob("*.txt"))
    return [p for p in found if p.is_file()]


def _read_requirements(path: Path, root: Path, wanted: list[str], left_out: list[str], seen: set[Path]) -> None:
    path = path.resolve()
    if path in seen or not path.is_relative_to(root):
        return
    seen.add(path)
    for raw in re.sub(r"\\\r?\n", " ", _text(path)).splitlines():
        line = re.sub(r"(^|\s)#.*$", "", raw).strip()
        line = re.sub(r"\s--hash=\S+", "", line).strip()
        if not line:
            continue
        include = re.match(r"(?:-r|--requirement)[\s=]*(\S+)$", line)
        if include:
            _read_requirements(path.parent / include.group(1), root, wanted, left_out, seen)
        elif re.match(r"(?:-c|--constraint)\b", line):
            continue
        elif line.startswith("-") or "://" in line or line[0] in "./\\" or re.search(r"\s@\s", line):
            left_out.append(line)
        else:
            wanted.append(line)


def _poetry(deps: dict) -> list[str]:
    out = []
    for name, spec in deps.items():
        version = spec.get("version") if isinstance(spec, dict) else spec
        if name.lower() == "python" or not isinstance(version, str):
            continue
        exact = re.fullmatch(r"[\^~]?(\d[\w.]*)", version)
        if version == "*":
            out.append(name)
        elif exact:
            out.append(f"{name}{'>=' if version[0] in '^~' else '=='}{exact.group(1)}")
        elif version[0] in "<>=!":
            out.append(f"{name}{version}")
        else:
            out.append(name)
    return out


def _pyproject(path: Path) -> list[str]:
    try:
        data = tomllib.loads(_text(path))
        project = data.get("project") or {}
        deps = list(project.get("dependencies") or [])
        for group in (project.get("optional-dependencies") or {}, data.get("dependency-groups") or {}):
            for name, items in group.items():
                if re.search(r"test|dev", name, re.I):
                    deps += items
        poetry = (data.get("tool") or {}).get("poetry") or {}
        deps += _poetry(poetry.get("dependencies") or {}) + _poetry(poetry.get("dev-dependencies") or {})
        for group in (poetry.get("group") or {}).values():
            deps += _poetry(group.get("dependencies") or {})
        return [d.strip() for d in deps if isinstance(d, str) and d.strip()]
    except (tomllib.TOMLDecodeError, AttributeError, TypeError):
        return []


def _has_pytest_files(folder: Path) -> bool:
    for _, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        if any(re.fullmatch(r"test_.*\.py|.*_test\.py", f) for f in files):
            return True
    return False


def _python_plan(root: Path, file: str) -> TestPlan:
    folders = _folders_up(root, file)
    projects = [f for f in folders if _requirement_files(f) or (f / "pyproject.toml").is_file()]
    # nearest project folder that has tests; e.g. app/requirements.txt with tests/ at the root
    test_dir = next((f for f in projects if _has_pytest_files(f)), root)

    wanted: list[str] = []
    left_out: list[str] = []
    seen: set[Path] = set()
    for folder in dict.fromkeys([*projects[:1], test_dir]):
        for path in _requirement_files(folder):
            _read_requirements(path, root, wanted, left_out, seen)
        for line in _pyproject(folder / "pyproject.toml"):
            (left_out if "://" in line or line.startswith("-") else wanted).append(line)

    where = shlex.quote(_in_container(root, test_dir))
    plan = TestPlan("python", f"cd {where} && PYTHONPATH=.:src {PYTEST}", left_out=left_out, test_dir=_in_container(root, test_dir))
    if wanted:
        plan.install_dir = "/tmp/pulse-deps"
        plan.install_script = PIP_INSTALL
        plan.files["/tmp/pulse-deps/requirements.txt"] = ("\n".join(dict.fromkeys(wanted)) + "\n").encode()
    return plan


# ─── Node ───

def _package_json(folder: Path) -> Optional[dict]:
    data = _read(folder / "package.json")
    try:
        parsed = json.loads(data.decode("utf-8-sig")) if data else None
    except (ValueError, UnicodeDecodeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _node_plan(root: Path, file: str) -> TestPlan:
    packages = [(f, p) for f in _folders_up(root, file) if (p := _package_json(f)) is not None]
    if not packages:
        return TestPlan("node", f"cd /workspace && {NPM_TEST}", has_test_script=False)
    has_test = [f for f, p in packages if isinstance(p.get("scripts"), dict) and p["scripts"].get("test")]
    test_dir = has_test[0] if has_test else packages[0][0]
    where = _in_container(root, test_dir)
    plan = TestPlan("node", f"cd {shlex.quote(where)} && {NPM_TEST}", test_dir=where, has_test_script=bool(has_test))

    # a workspace installs everything from its top folder
    install = next((f for f, p in packages if p.get("workspaces")), None) or packages[0][0]
    lists = [install / "package.json", install / "package-lock.json"]
    if (_package_json(install) or {}).get("workspaces"):
        for folder, dirs, files in os.walk(install):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            if "package.json" in files and Path(folder) != install and len(lists) < MAX_WORKSPACES:
                lists.append(Path(folder) / "package.json")
    needed = [_package_json(p.parent) or {} for p in lists if p.name == "package.json"]
    if not any(p.get("dependencies") or p.get("devDependencies") for p in needed):
        return plan
    for path in lists:
        data = _read(path)
        if data is not None:
            plan.files[f"{_in_container(root, path.parent)}/{path.name}"] = data
    plan.install_dir = _in_container(root, install)
    plan.install_script = NPM_INSTALL
    return plan


def plan_tests(project_path: Optional[str], file: str) -> Optional[TestPlan]:
    """How to test `file`, or None when Pulse has no test command for its language."""
    ext = file.rsplit(".", 1)[-1].lower() if "." in file else ""
    language = "python" if ext in PYTHON_EXTS else "node" if ext in NODE_EXTS else None
    if language is None:
        return None
    if not project_path or not Path(project_path).is_dir():
        return TestPlan(language, f"cd /workspace && {PYTEST if language == 'python' else NPM_TEST}")
    root = Path(project_path).resolve()
    return _python_plan(root, file) if language == "python" else _node_plan(root, file)
