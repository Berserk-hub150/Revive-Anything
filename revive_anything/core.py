"""Dependency-free planning and evidence collection; never execute project code on the host."""
from __future__ import annotations
import hashlib
import json
import os
import re
import subprocess
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

BASELINES = {"node": "22", "python": "3.13"}
# Explicit allowlist prevents manifest-controlled Docker references.
VERSIONS = {"node": {str(x) for x in range(12, 26)},
            "python": {f"3.{x}" for x in range(8, 15)}}


def github_url(value: str) -> str:
    p = urlsplit(value)
    if p.scheme != "https" or p.netloc.lower() != "github.com" or p.query or p.fragment:
        raise ValueError("Use a public HTTPS GitHub repository URL or a local Git repository.")
    m = re.fullmatch(r"/([A-Za-z0-9][A-Za-z0-9-]*)/([A-Za-z0-9_.-]+)/?", p.path)
    if not m or m[2] in {".", "..", ".git"}:
        raise ValueError("Expected https://github.com/owner/repository")
    return f"https://github.com/{m[1]}/{m[2].removesuffix('.git')}.git"


def git_env(home: Path) -> dict:
    env = {k: v for k, v in os.environ.items() if k in {"PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "TMP", "TEMP", "TMPDIR", "LANG", "LC_ALL"}}
    env.update(HOME=str(home), USERPROFILE=str(home), GIT_CONFIG_NOSYSTEM="1",
               GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0", GIT_LFS_SKIP_SMUDGE="1",
               GIT_ALLOW_PROTOCOL="https:file")
    return env


def snapshot(source: str, dest: Path, home: Path) -> str:
    path = Path(source).expanduser()
    if path.is_dir():
        target = str(path.resolve())  # committed files only; uncommitted changes excluded
    else:
        target = github_url(source)
    env = git_env(home)
    subprocess.run(["git", "-c", "core.hooksPath=" + os.devnull, "-c", "credential.helper=", "-c", "protocol.ext.allow=never", "-c", "http.followRedirects=false", "clone", "--depth", "1", "--no-local", "--", target, str(dest)], env=env, check=True, timeout=120, capture_output=True)
    return subprocess.check_output(["git", "-C", str(dest), "rev-parse", "HEAD"], env=env, text=True, timeout=15).strip()


def read(root: Path, name: str) -> str:
    p = root / name
    if p.is_symlink() or not p.is_file():
        return ""
    with p.open("rb") as f:
        return f.read(256 * 1024).decode("utf-8", errors="replace")


def exists(root: Path, name: str) -> bool:
    p = root / name
    return p.exists() and not p.is_symlink()


def exact_version(value: str, ecosystem: str) -> str | None:
    # Ranges such as >=18 or ^3.10 are not exact historical runtime evidence.
    pattern = r"v?(\d+)(?:\.\d+){0,2}" if ecosystem == "node" else r"(3\.\d+)(?:\.\d+)?"
    m = re.fullmatch(pattern, value.strip())
    return m[1] if m and m[1] in VERSIONS[ecosystem] else None


def plan(root: Path) -> dict:
    signals, warnings = [], []
    if exists(root, "package.json"):
        eco = "node"
        pkg = json.loads(read(root, "package.json"))
        if not isinstance(pkg, dict):
            raise ValueError("package.json must contain an object")
        scripts = pkg.get("scripts") or {}
        if not isinstance(scripts, dict):
            raise ValueError("package.json scripts must contain an object")
        engines = pkg.get("engines") or {}
        if not isinstance(engines, dict):
            raise ValueError("package.json engines must contain an object")
        for name, value in [(".nvmrc", read(root, ".nvmrc")), (".node-version", read(root, ".node-version")), ("package.json engines.node", engines.get("node", ""))]:
            if isinstance(value, str) and value.strip():
                signals.append({"source": name, "value": value.strip(), "candidate": exact_version(value, eco)})
        if exists(root, "yarn.lock") or exists(root, "pnpm-lock.yaml") or str(pkg.get("packageManager", "npm")).split("@")[0] not in {"npm", ""}:
            raise ValueError("Yarn/pnpm projects are not supported in v0.1; refusing to guess their install procedure.")
        dependencies = any(pkg.get(k) for k in ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies"))
        locked = exists(root, "package-lock.json") or exists(root, "npm-shrinkwrap.json")
        steps = []
        if dependencies or locked:
            steps.append(["npm", "ci" if locked else "install", "--ignore-scripts", "--no-audit", "--no-fund"])
        if dependencies and not locked:
            warnings.append("No npm lockfile: dependency resolution may vary between runs.")
        if scripts.get("build"):
            steps.append(["npm", "run", "build"])
        # npm init placeholder is not a real test suite.
        test_script = scripts.get("test")
        has_tests = isinstance(test_script, str) and bool(test_script.strip()) and "no test specified" not in test_script.lower()
        if has_tests:
            steps.append(["npm", "test"])
    elif any(exists(root, p) for p in ("pyproject.toml", "setup.py", "requirements.txt", "setup.cfg")):
        eco = "python"
        value = read(root, ".python-version")
        if value.strip():
            signals.append({"source": ".python-version", "value": value.strip(), "candidate": exact_version(value, eco)})
        if any(exists(root, p) for p in ("poetry.lock", "uv.lock", "Pipfile.lock", "Pipfile")):
            raise ValueError("Poetry/uv/Pipenv lockfiles are not supported in v0.1.")
        steps = []
        if exists(root, "requirements.txt"):
            steps.append(["python", "-m", "pip", "install", "-r", "requirements.txt"])
        if any(exists(root, p) for p in ("pyproject.toml", "setup.py", "setup.cfg")):
            steps.append(["python", "-m", "pip", "install", "."])
        has_tests = exists(root, "tests") or exists(root, "test") or any(p.is_file() and not p.is_symlink() for p in root.glob("test_*.py"))
        if has_tests:
            if "pytest" in (read(root, "requirements.txt") + read(root, "pyproject.toml")) or exists(root, "pytest.ini"):
                steps.append(["python", "-m", "pytest", "-q"])
            else:
                steps.append(["python", "-m", "unittest", "discover", "-v", "-s", "tests" if exists(root, "tests") else "test" if exists(root, "test") else "."])
                warnings.append("unittest discovery inferred; zero discovered tests do not count as verification.")
        warnings.append("Python dependency installation is not guaranteed reproducible without fully pinned dependencies.")
    else:
        raise ValueError("Unsupported project. v0.1 supports root-level npm and pip projects.")
    if not has_tests:
        warnings.append("No recognized test suite; a successful build is not proof of recovery.")
    versions = list(dict.fromkeys([BASELINES[eco]] + [s["candidate"] for s in signals if s["candidate"]]))
    if len(versions) == 1:
        warnings.append("No distinct historical runtime inferred; specify --runtime to compare another version.")
    return {"ecosystem": eco, "versions": versions, "signals": signals, "commands": steps, "has_tests": has_tests, "warnings": warnings}


def image_for(eco: str, version: str) -> str:
    if version not in VERSIONS[eco]:
        raise ValueError(f"Unsupported {eco} runtime: {version}")
    return f"node:{version}-bookworm" if eco == "node" and int(version) >= 18 else f"node:{version}-bullseye" if eco == "node" else f"python:{version}-slim"


def capture(args: list[str], timeout: int, limit: int = 128 * 1024) -> tuple[int, str, bool]:
    proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    tail = bytearray()
    truncated = False
    def drain():
        nonlocal truncated
        assert proc.stdout is not None
        while chunk := proc.stdout.read(8192):
            tail.extend(chunk)
            if len(tail) > limit:
                truncated = True
                del tail[:-limit]
    reader = threading.Thread(target=drain, daemon=True)
    reader.start()
    try:
        code = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        code = 124
    finally:
        reader.join(timeout=5)
    return code, tail.decode("utf-8", errors="replace"), truncated


def run_trial(root: Path, p: dict, version: str, timeout: int, network: bool) -> dict:
    import shlex
    image = image_for(p["ecosystem"], version)
    name = "revive-" + uuid.uuid4().hex[:16]
    # No project Dockerfile, host shell, credentials, Docker socket or writable host mount.
    # Copy committed files into a disposable workspace. Avoid .git contents entirely.
    setup = 'set -eu; export PATH=/work/home/.local/bin:$PATH; mkdir -p /work/repo /work/home; cp -R /source/. /work/repo/; cd /work/repo; '
    command = setup + "; ".join(shlex.join(c) for c in p["commands"])
    if not p["commands"]:
        command = setup + "true"
    args = ["docker", "run", "--rm", "--name", name, "--pull", "never", "--network", "bridge" if network else "none", "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--read-only", "--pids-limit", "128", "--memory", "2g", "--cpus", "2", "--user", "10000:10000", "--tmpfs", "/work:rw,exec,nosuid,nodev,size=2g,mode=1777", "--tmpfs", "/tmp:rw,exec,nosuid,nodev,size=256m,mode=1777", "--mount", f"type=bind,source={root.resolve()},target=/source,readonly", "-e", "HOME=/work/home", "-e", "PIP_DISABLE_PIP_VERSION_CHECK=1", "-e", "PYTHONUSERBASE=/work/home/.local", "-e", "PIP_USER=1", "--entrypoint", "/bin/sh", image, "-c", command]
    started = time.monotonic()
    inspected = subprocess.run(["docker", "image", "inspect", "--format", "{{.Id}}", image], capture_output=True, text=True, timeout=15, check=False)
    image_id = inspected.stdout.strip() if inspected.returncode == 0 else None
    try:
        code, logs, truncated = capture(args, timeout)
    finally:
        subprocess.run(["docker", "rm", "-f", name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15, check=False)
    status = "failed"
    if code in {125, 126, 127, 124}:
        status = "inconclusive"
    elif code == 0:
        status = "passed" if p["has_tests"] else "unverified"
        if p["ecosystem"] == "python" and any("unittest" in c for c in p["commands"]) and not re.search(r"Ran [1-9]\d* tests?", logs):
            status = "unverified"
    return {"runtime": version, "image": image, "image_id": image_id, "exit_code": code, "status": status, "seconds": round(time.monotonic()-started, 2), "log_truncated": truncated, "log_sha256": hashlib.sha256(logs.encode()).hexdigest(), "log": logs}


def verdict(trials: list[dict]) -> str:
    if not trials:
        return "NOT_EXECUTED"
    base, *others = trials
    if base["status"] == "passed":
        return "BASELINE_PASSES"
    if base["status"] == "failed" and any(t["status"] == "passed" for t in others):
        return "RUNTIME_RECOVERED"
    if any(t["status"] == "passed" for t in others):
        return "CANDIDATE_PASSES_BASELINE_INCONCLUSIVE"
    return "NOT_VERIFIED"
