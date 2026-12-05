"""Publish reports and clean up obsolete, unmodified trial logs from earlier runs."""
import hashlib
import json
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def output_lock(out):
    # The OS releases this lock if the writer dies. Keep the inode for other writers.
    with (out / ".revive.lock").open("a+b") as lock:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        yield


def obsolete_logs(out, count):
    previous_path = out / "report.json"
    if previous_path.is_symlink() or not previous_path.is_file():
        return []
    try:
        previous = json.loads(previous_path.read_bytes())
    except (ValueError, RecursionError):
        return []
    if not isinstance(previous, dict) or not isinstance(previous.get("trials"), list):
        return []
    obsolete = []
    for index, trial in enumerate(previous["trials"][count:], count + 1):
        path = out / f"trial-{index}.log"
        if isinstance(trial, dict) and path.is_file() and not path.is_symlink():
            with path.open("rb") as f:
                digest = hashlib.sha256()
                for chunk in iter(lambda: f.read(65536), b""):
                    digest.update(chunk)
            if digest.hexdigest() == trial.get("log_sha256"):
                obsolete.append(path)
    return obsolete


def write_report(out, report):
    out.mkdir(parents=True, exist_ok=True)
    trials = report["trials"]
    rows = ["# Revival report", "", f"Commit: `{report['commit']}`",
            f"Verdict: **{report['verdict']}**", "", "| Runtime | Attempt | Status | Phase | Exit | Evidence |",
            "|---|---|---|---|---|---|"]
    files = {}
    for i, t in enumerate(trials, 1):
        name = f"trial-{i}.log"
        files[name] = t["log"]
        rows.append(f"| {t['image']} | {t['attempt']} | {t['status']} | {t['phase']} | "
                    f"{t['exit_code'] if t['exit_code'] is not None else '—'} | [{t['reason']}]({name}) |")
    if not trials:
        rows.extend(f"| {image} | — | planned | — | — | |" for image in report["images"])
    if report["plan"]["warnings"]:
        rows += ["", "## Warnings", "", *["- " + w for w in report["plan"]["warnings"]]]
    files["report.md"] = "\n".join(rows) + "\n"
    files["report.json"] = json.dumps(report, indent=2) + "\n"
    # The JSON includes its logs and is replaced last. Readers always get a complete JSON document.
    with tempfile.TemporaryDirectory(dir=out, prefix=".revive-") as staging:
        for name, content in files.items():
            (Path(staging) / name).write_bytes(content.encode("utf-8"))
        with output_lock(out):
            stale = obsolete_logs(out, len(trials))
            for name in files:
                os.replace(Path(staging) / name, out / name)
            for path in stale:
                path.unlink(missing_ok=True)
