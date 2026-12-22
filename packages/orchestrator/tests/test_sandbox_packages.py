"""Which packages are installed for a project's tests, and where those tests run."""

import json

import pytest

from app.sandbox.test_plan import plan_tests


def _project(tmp_path, files):
    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text if isinstance(text, bytes) else text.encode())
    return str(tmp_path)


def _requirements(plan):
    return plan.files["/tmp/pulse-deps/requirements.txt"].decode().split("\n")[:-1]


def test_python_packages_come_from_all_requirement_files(tmp_path):
    root = _project(tmp_path, {
        "app.py": "", "test_app.py": "",
        "requirements.txt": "fastapi==0.1  # web\n-r extra/more.txt\n\n",
        "extra/more.txt": "httpx>=0.2; python_version > '3.8'\n",
        "requirements-dev.txt": "pytest-cov \\\n  --hash=sha256:abc\n",
    })
    assert sorted(_requirements(plan_tests(root, "app.py"))) == ["fastapi==0.1", "httpx>=0.2; python_version > '3.8'", "pytest-cov"]


def test_requirements_saved_by_windows_powershell_are_read(tmp_path):
    root = _project(tmp_path, {"app.py": "", "requirements.txt": "flask==3.0\r\n".encode("utf-16")})
    assert _requirements(plan_tests(root, "app.py")) == ["flask==3.0"]


@pytest.mark.parametrize("line", [
    "evil @ https://x.test/evil.whl", "git+https://x.test/evil.git", "-e .", "./local", "--index-url https://x.test/simple",
    "-r ../../outside.txt",
])
def test_packages_from_a_url_or_path_are_never_installed(tmp_path, line):
    (tmp_path / "outside.txt").write_text("evil\n")
    root = _project(tmp_path / "a" / "b", {"app.py": "", "requirements.txt": f"requests\n{line}\n"})
    assert _requirements(plan_tests(root, "app.py")) == ["requests"]


def test_installing_never_runs_package_code_or_sees_the_project(tmp_path):
    root = _project(tmp_path, {
        "app.py": "SECRET = 1", "requirements.txt": "requests\n", "src/x.js": "SECRET", ".env": "KEY=1", ".npmrc": "//r/:_authToken=1",
        "package.json": json.dumps({"dependencies": {"express": "4"}}), "package-lock.json": "{}",
    })
    python, node = plan_tests(root, "app.py"), plan_tests(root, "src/x.js")
    assert "--only-binary :all:" in python.install_script
    assert node.install_script.count("--ignore-scripts") == node.install_script.count("npm ") == 2
    assert list(python.files) == ["/tmp/pulse-deps/requirements.txt"]
    assert sorted(node.files) == ["/workspace/package-lock.json", "/workspace/package.json"]


def test_pyproject_and_poetry_packages(tmp_path):
    root = _project(tmp_path, {"pyproject.toml": """
[project]
dependencies = ["httpx>=0.2"]
[project.optional-dependencies]
test = ["respx"]
docs = ["sphinx"]
[tool.poetry.dependencies]
python = "^3.11"
rich = "^13.1"
local = {path = "../x"}
"""})
    assert _requirements(plan_tests(root, "app.py")) == ["httpx>=0.2", "respx", "rich>=13.1"]


def test_tests_run_in_the_folder_of_the_right_package(tmp_path):
    root = _project(tmp_path, {
        "package.json": json.dumps({"workspaces": ["packages/*"]}),
        "packages/web/package.json": json.dumps({"scripts": {"test": "jest"}, "devDependencies": {"jest": "29"}}),
        "packages/api/requirements.txt": "flask\n", "packages/api/tests/test_a.py": "",
        "svc/requirements.txt": "django\n", "tests/test_svc.py": "",
    })
    web = plan_tests(root, "packages/web/src/a.ts")
    assert web.command.startswith("cd /workspace/packages/web ") and web.install_dir == "/workspace"
    assert "/workspace/packages/web/package.json" in web.files
    assert plan_tests(root, "packages/api/app/main.py").command.startswith("cd /workspace/packages/api ")
    svc = plan_tests(root, "svc/views.py")  # packages next to the code, tests at the top
    assert svc.command.startswith("cd /workspace ") and _requirements(svc) == ["django"]


def test_the_saved_install_is_reused_only_for_the_same_packages(tmp_path):
    root = _project(tmp_path, {"app.py": "", "requirements.txt": "flask\n"})
    first = plan_tests(root, "app.py").key
    (tmp_path / "app.py").write_text("changed")
    assert plan_tests(root, "app.py").key == first
    (tmp_path / "requirements.txt").write_text("django\n")
    assert plan_tests(root, "app.py").key != first
