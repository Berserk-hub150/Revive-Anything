"""Run a fixed plan in disposable containers and classify the observed test evidence."""
import csv
import hashlib
import io
import re
import shlex
import subprocess
import threading
import time
import uuid
from pathlib import Path

from .core import image_for


def capture(args, timeout, limit=128 * 1024):
    """Keep the tail while draining the entire pipe so a verbose trial cannot block."""
    with subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, bufsize=0) as proc:
        tail = bytearray()
        truncated = False

        def drain():
            nonlocal truncated
            while chunk := proc.stdout.read(8192):
                tail.extend(chunk)
                if len(tail) > limit:
                    truncated = True
                    del tail[:-limit]

        reader = threading.Thread(target=drain, daemon=True)
        reader.start()
        timed_out = False
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            proc.kill()
            proc.wait()
        finally:
            reader.join(timeout=3)
            truncated = truncated or reader.is_alive()
    return proc.returncode, tail.decode("utf-8", errors="replace"), truncated, timed_out


def trial_script(plan, marker):
    lines = [
        "set -eu",
        "export PATH=/work/home/.local/bin:$PATH",
        "mkdir -p /work/repo /work/home",
        "cp -R /source/. /work/repo/",
        "cd /work/repo",
        'step() { phase=$1; shift; rc=0; '
        f'printf "\\n{marker} BEGIN %s\\n" "$phase"; "$@" || rc=$?; '
        f'printf "\\n{marker} END %s %s\\n" "$phase" "$rc"; return "$rc"; }}',
    ]
    for command in plan["commands"]:
        if command == ["npm", "test"] or command[:3] in (["python", "-m", "unittest"], ["python", "-m", "pytest"]):
            phase = "test"
        elif command == ["npm", "run", "build"]:
            phase = "build"
        else:
            phase = "install"
        lines.append(shlex.join(["step", phase, *command]))
    if not plan["commands"]:
        lines.append("step setup true")
    return "\n".join(lines)


def classify(plan, phase, code, output):
    if phase != "test":
        if code:
            return "inconclusive", f"{phase} exited before verification"
        return "unverified", "No recognized test command"

    test = plan["commands"][-1]
    if code in {126, 127} or code >= 128:
        return "inconclusive", "Test runner unavailable or interrupted"
    if test[:3] == ["python", "-m", "pytest"]:
        if re.search(r"(?m)^[^\n]+: No module named pytest\s*$", output):
            return "inconclusive", "pytest is unavailable"
        if code == 5:
            return "unverified", "pytest collected no tests"
        if code in {2, 3, 4}:
            return "inconclusive", "pytest interrupted, could not collect, or reported a runner error"
        if code == 0 and not re.search(r"\b[1-9]\d* passed\b", output):
            return "unverified", "No passing pytest cases reported"
    if code:
        return "failed", "Test command failed"
    if test[:3] == ["python", "-m", "unittest"]:
        summary = re.search(r"(?m)^Ran (\d+) tests? in ", output)
        skipped = re.search(r"(?m)^OK \([^\n]*\bskipped=(\d+)", output)
        if not summary or int(summary[1]) <= (int(skipped[1]) if skipped else 0):
            return "unverified", "No executed unittest cases reported"
    if test == ["npm", "test"] and re.search(r"(?m)^(?:#|ℹ) pass 0\s*$", output):
        return "unverified", "Node test runner reported zero passing tests"
    return "passed", "Test command passed"


def bind_mount(root):
    # Docker parses --mount as CSV even when the argument is passed without a shell.
    buf = io.StringIO()
    csv.writer(buf).writerow(["type=bind", f"source={root.resolve()}", "target=/source", "readonly"])
    return buf.getvalue().rstrip("\r\n")


def run_trial(root: Path, p: dict, version: str, timeout: int, network: bool) -> dict:
    image = image_for(p["ecosystem"], version)
    name = "revive-" + uuid.uuid4().hex
    started = time.monotonic()
    image_id = None
    status, phase, reason = "inconclusive", "docker", "Docker could not complete the trial"
    code, logs, truncated = None, "", False
    attempted_run = False
    try:
        inspection = subprocess.run(["docker", "image", "inspect", "--format", "{{.Id}}", image],
                                    capture_output=True, encoding="utf-8", errors="replace", timeout=15)
        if inspection.returncode:
            logs = inspection.stderr.strip()
            reason = f"Check the Docker daemon and local image (docker pull {image})"
        else:
            image_id = inspection.stdout.strip()
            if not re.fullmatch(r"sha256:[0-9a-f]{64}", image_id):
                raise ValueError(f"Docker returned an invalid image ID for {image}")
            args = [
                "docker", "run", "--rm", "--name", name, "--pull", "never",
                "--network", "bridge" if network else "none", "--cap-drop", "ALL",
                "--security-opt", "no-new-privileges", "--read-only", "--pids-limit", "128",
                "--memory", "2g", "--cpus", "2", "--user", "10000:10000",
                "--tmpfs", "/work:rw,exec,nosuid,nodev,size=2g,mode=1777",
                "--tmpfs", "/tmp:rw,exec,nosuid,nodev,size=256m,mode=1777",
                "--mount", bind_mount(root), "-e", "HOME=/work/home",
                "-e", "PIP_DISABLE_PIP_VERSION_CHECK=1", "-e", "PYTHONUSERBASE=/work/home/.local",
                "-e", "PIP_USER=1", "--entrypoint", "/bin/sh", image_id, "-c", trial_script(p, name),
            ]
            attempted_run = True
            code, logs, truncated, timed_out = capture(args, timeout)
            if timed_out:
                code, reason = 124, f"Trial exceeded {timeout}s"
            else:
                end = re.search(rf"\n{name} END (setup|install|build|test) (\d+)\r?\n\Z", logs)
                if end and int(end[2]) == code:
                    phase = end[1]
                    output = logs[:end.start()].rsplit(f"{name} BEGIN {phase}\n", 1)[-1]
                    status, reason = classify(p, phase, code, output)
                else:
                    reason = "Container stopped before reporting a completed command"
            logs = re.sub(rf"(?m)^{name} (BEGIN|END) ", r"[revive] \1 ", logs)
    except (OSError, subprocess.SubprocessError, ValueError) as err:
        reason, logs = "Docker invocation failed", str(err)
    finally:
        if attempted_run:
            try:
                cleanup = subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=15)
                if cleanup.returncode and b"no such container" not in cleanup.stderr.lower():
                    logs += "\nContainer cleanup: " + cleanup.stderr.decode("utf-8", "replace")
            except (OSError, subprocess.SubprocessError) as err:
                logs += f"\nContainer cleanup: {err}"
    return {"runtime": version, "image": image, "image_id": image_id, "exit_code": code,
            "status": status, "phase": phase, "reason": reason, "seconds": round(time.monotonic() - started, 2),
            "log_truncated": truncated, "log_sha256": hashlib.sha256(logs.encode()).hexdigest(), "log": logs}
