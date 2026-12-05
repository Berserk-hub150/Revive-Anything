"""Dependency-free planning and evidence collection; never execute project code on the host."""
from __future__ import annotations
import glob
import json
import re
from pathlib import Path
from .source import git_env, github_url, snapshot  # retained public imports

BASELINES = {"node": "22", "python": "3.13"}
# Explicit allowlist prevents manifest-controlled Docker references.
VERSIONS = {"node": {str(x) for x in range(12, 26)},
            "python": {f"3.{x}" for x in range(8, 15)}}


def read(root: Path, name: str) -> str:
    p = root / name
    if p.is_symlink() or not p.is_file():
        return ""
    with p.open("rb") as f:
        return f.read(256 * 1024).decode("utf-8", errors="replace")


def exists(root: Path, name: str) -> bool:
    p = root / name
    return p.is_file() and not p.is_symlink()


def exact_version(value: str, ecosystem: str) -> str | None:
    # Ranges such as >=18 or ^3.10 are not exact historical runtime evidence.
    pattern = r"v?(\d+)(?:\.\d+){0,2}" if ecosystem == "node" else r"(3\.\d+)(?:\.\d+)?"
    m = re.fullmatch(pattern, value.strip())
    return m[1] if m and m[1] in VERSIONS[ecosystem] else None


def python_tests(root: Path) -> tuple[str, list[str]]:
    directory = next((name for name in ("tests", "test")
                      if (root / name).is_dir() and not (root / name).is_symlink()), ".")
    test_root = root / directory
    candidates = test_root.glob("*.py") if directory == "." else test_root.rglob("*.py")
    names = {path.name for path in candidates if path.is_file() and not path.is_symlink()}
    prefix = {name for name in names if name.startswith("test") and name.endswith(".py")}
    suffix = {name for name in names if name.endswith("_test.py")}
    patterns = ["test*.py"] if prefix else []
    if suffix - prefix:
        # In a mixed suite, avoid discovering a file matching both conventions twice.
        if prefix & suffix:
            patterns.extend(glob.escape(name) for name in sorted(suffix - prefix))
        else:
            patterns.append("*_test.py")
    return directory, patterns


def uses_pytest(root: Path) -> bool:
    requirements = read(root, "requirements.txt")
    if re.search(r"(?im)^\s*pytest(?:\s|$|[<>=!~@;\[])", requirements):
        return True
    metadata = "\n".join(line.partition("#")[0] for line in read(root, "pyproject.toml").splitlines())
    return (exists(root, "pytest.ini") or "[tool.pytest" in metadata
            or bool(re.search(r"""["']pytest(?:["' <>=!~@;\[])""", metadata, re.I))
            or "[tool:pytest]" in read(root, "setup.cfg").splitlines())


def plan(root: Path) -> dict:
    signals, warnings = [], []
    if exists(root, "package.json"):
        eco = "node"
        pkg = json.loads(read(root, "package.json"))
        if not isinstance(pkg, dict):
            raise ValueError("package.json must contain an object")
        scripts = pkg.get("scripts", {})
        if not isinstance(scripts, dict):
            raise ValueError("package.json scripts must contain an object")
        engines = pkg.get("engines", {})
        if not isinstance(engines, dict):
            raise ValueError("package.json engines must contain an object")
        for name, value in [(".nvmrc", read(root, ".nvmrc")), (".node-version", read(root, ".node-version")), ("package.json engines.node", engines.get("node", ""))]:
            if isinstance(value, str) and value.strip():
                signals.append({"source": name, "value": value.strip(), "candidate": exact_version(value, eco)})
        if exists(root, "yarn.lock") or exists(root, "pnpm-lock.yaml") or str(pkg.get("packageManager", "npm")).split("@")[0] not in {"npm", ""}:
            raise ValueError("Yarn/pnpm projects are not supported yet; refusing to guess their install procedure.")
        dependencies = any(pkg.get(k) for k in ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies"))
        locked = exists(root, "package-lock.json") or exists(root, "npm-shrinkwrap.json")
        steps = []
        if dependencies or locked:
            steps.append(["npm", "ci" if locked else "install", "--ignore-scripts", "--no-audit", "--no-fund"])
        if dependencies and not locked:
            warnings.append("No npm lockfile: dependency resolution may vary between runs.")
        if any(not isinstance(scripts[k], str) for k in ("build", "test") if k in scripts):
            raise ValueError("package.json build and test scripts must be strings")
        if scripts.get("build", "").strip():
            steps.append(["npm", "run", "build"])
        # npm init placeholder is not a real test suite.
        test_script = scripts.get("test")
        has_tests = isinstance(test_script, str) and bool(test_script.strip()) and "no test specified" not in test_script.lower()
        if has_tests:
            steps.append(["npm", "test"])
    else:
        test_dir, patterns = python_tests(root)
        packaged = any(exists(root, name) for name in ("pyproject.toml", "setup.py", "setup.cfg"))
        requirements = exists(root, "requirements.txt")
        if not (packaged or requirements or patterns):
            raise ValueError("Unsupported project. Expected an npm/pip manifest or conventional Python tests.")
        eco = "python"
        value = read(root, ".python-version")
        if value.strip():
            signals.append({"source": ".python-version", "value": value.strip(), "candidate": exact_version(value, eco)})
        if any(exists(root, p) for p in ("poetry.lock", "uv.lock", "Pipfile.lock", "Pipfile")):
            raise ValueError("Poetry/uv/Pipenv lockfiles are not supported yet.")
        steps = []
        if requirements:
            steps.append(["python", "-m", "pip", "install", "-r", "requirements.txt"])
        if packaged:
            steps.append(["python", "-m", "pip", "install", "."])
        has_tests = bool(patterns) or test_dir != "."
        if has_tests:
            if uses_pytest(root):
                steps.append(["python", "-m", "pytest", "-q"])
            else:
                for pattern in patterns or ["test*.py"]:
                    command = ["python", "-m", "unittest", "discover", "-v", "-s", test_dir]
                    if pattern != "test*.py":
                        command += ["-p", pattern]
                    steps.append(command)
                warnings.append("unittest discovery inferred; zero discovered tests do not count as verification.")
        if packaged or requirements:
            warnings.append("Python dependency installation may require a network connection or pinned dependencies.")
        else:
            warnings.append("No packaging manifest. Running test discovery directly from the source directory.")
    if not has_tests:
        warnings.append("No recognized test suite; a successful build is not proof of recovery.")
    versions = list(dict.fromkeys([BASELINES[eco]] + [s["candidate"] for s in signals if s["candidate"]]))
    return {"ecosystem": eco, "versions": versions, "signals": signals, "commands": steps, "has_tests": has_tests, "warnings": warnings}


def image_for(eco: str, version: str) -> str:
    if version not in VERSIONS[eco]:
        raise ValueError(f"Unsupported {eco} runtime: {version}")
    if eco == "python":
        return f"python:{version}-slim"
    if version in {"13", "15"}:
        return f"node:{version}-buster"
    suite = "bookworm" if int(version) >= 18 and version != "19" else "bullseye"
    return f"node:{version}-{suite}"


def verdict(trials: list[dict]) -> str:
    if not trials:
        return "NOT_EXECUTED"
    observations = {}
    for i, trial in enumerate(trials):
        runtime = trial.get("runtime", i)
        observation = (trial["status"], trial.get("image_id"))
        if runtime in observations and observations[runtime] != observation:
            return "INCONSISTENT_RESULTS"
        observations[runtime] = observation
    base, *others = (status for status, _ in observations.values())
    if base == "passed":
        return "BASELINE_PASSES"
    if base == "failed" and "passed" in others:
        return "RUNTIME_RECOVERED"
    if "passed" in others:
        return "CANDIDATE_PASSES_BASELINE_INCONCLUSIVE"
    return "NOT_VERIFIED"


# Compatibility for callers that imported execution helpers from core in 0.1.
def run_trial(root: Path, p: dict, version: str, timeout: int, network: bool) -> dict:
    from .runner import run_trial as execute
    return execute(root, p, version, timeout, network)


def capture(args: list[str], timeout: int, limit: int = 128 * 1024) -> tuple[int, str, bool]:
    from .runner import capture as collect
    code, output, truncated, timed_out = collect(args, timeout, limit)
    return 124 if timed_out else code, output, truncated
