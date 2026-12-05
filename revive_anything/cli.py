from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from . import __version__
from .core import image_for, plan, verdict
from .runner import run_trial
from .source import project_root, snapshot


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
        for name in files:
            os.replace(Path(staging) / name, out / name)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="revive", description="Verify whether a different runtime restores a project's tests.")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("source", help="Public GitHub URL or local committed Git repository")
    parser.add_argument("--revision", help="Full 40-character commit SHA (default: HEAD)")
    parser.add_argument("--project-dir", default=".", help="Independent project within the repository, e.g. examples/legacy-node")
    parser.add_argument("--run", action="store_true", help="Execute build/test commands inside disposable Docker containers")
    parser.add_argument("--allow-network", action="store_true", help="Allow outbound network during trials (trusted projects only)")
    parser.add_argument("--runtime", action="append", default=[], help="Additional runtime version; repeatable")
    parser.add_argument("--repeat", type=int, default=1, help="Independent attempts per runtime (default: 1)")
    parser.add_argument("--timeout", type=int, default=300, help="Seconds per container run")
    parser.add_argument("--out", type=Path, default=Path("revival-report"))
    args = parser.parse_args(argv)
    if args.repeat < 1:
        parser.error("--repeat must be positive")
    if args.timeout < 1:
        parser.error("--timeout must be positive")
    if args.allow_network and not args.run:
        parser.error("--allow-network requires --run")
    try:
        with tempfile.TemporaryDirectory(prefix="revive-") as temp:
            root = Path(temp) / "source"
            home = Path(temp) / "home"
            home.mkdir()
            commit = snapshot(args.source, root, home, args.revision)
            project = project_root(root, args.project_dir)
            p = plan(project)
            p["versions"] = list(dict.fromkeys(p["versions"] + args.runtime))
            images = [image_for(p["ecosystem"], v) for v in p["versions"]]
            if len(images) == 1:
                p["warnings"].append("Baseline only. Use --runtime to compare another version.")
            print(f"Commit: {commit}\nEcosystem: {p['ecosystem']}\nRuntime matrix: {', '.join(images)}")
            for warning in p["warnings"]:
                print(f"Warning: {warning}")
            for command in p["commands"]:
                print("Plan:", " ".join(command))
            trials = []
            if args.run:
                for attempt in range(1, args.repeat + 1):
                    for version in p["versions"]:
                        t = run_trial(project, p, version, args.timeout, args.allow_network)
                        t["attempt"] = attempt
                        print(f"{t['image']} [{attempt}/{args.repeat}]: {t['status']} ({t['reason']})")
                        trials.append(t)
            report = {"schema_version": 2, "tool_version": __version__, "source": args.source, "commit": commit,
                      "project_dir": project.relative_to(root).as_posix(), "plan": p, "images": images,
                      "network_allowed": args.allow_network, "timeout_seconds": args.timeout, "repeat": args.repeat,
                      "trials": trials, "verdict": verdict(trials)}
            write_report(args.out, report)
            print(f"{report['verdict']} — {args.out / 'report.json'}")
            return int(report["verdict"] in {"NOT_VERIFIED", "INCONSISTENT_RESULTS"})
    except (ValueError, OSError, subprocess.SubprocessError) as err:
        print(f"revive: {err}", file=sys.stderr)
        return 2
