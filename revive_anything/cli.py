from __future__ import annotations
import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from .core import plan, snapshot, run_trial, verdict, image_for


def main(argv=None):
    parser = argparse.ArgumentParser(prog="revive", description="Bring abandoned software back to life, with evidence.")
    parser.add_argument("source", help="Public GitHub URL or local committed Git repository")
    parser.add_argument("--run", action="store_true", help="Execute build/test commands inside disposable Docker containers")
    parser.add_argument("--allow-network", action="store_true", help="Allow outbound container network for dependency installation (trusted projects only)")
    parser.add_argument("--runtime", action="append", default=[], help="Additional runtime version to try; repeatable")
    parser.add_argument("--timeout", type=int, default=300, help="Seconds per runtime trial")
    parser.add_argument("--out", type=Path, default=Path("revival-report"))
    args = parser.parse_args(argv)
    if args.timeout < 1:
        parser.error("--timeout must be positive")
    if args.allow_network and not args.run:
        parser.error("--allow-network requires --run")
    try:
        with tempfile.TemporaryDirectory(prefix="revive-") as temp:
            root = Path(temp)/"source"
            home = Path(temp)/"home"
            home.mkdir()
            commit = snapshot(args.source, root, home)
            p = plan(root)
            p["versions"] = list(dict.fromkeys(p["versions"] + args.runtime))
            images = [image_for(p["ecosystem"], v) for v in p["versions"]]
            print(f"Commit: {commit}\nEcosystem: {p['ecosystem']}\nRuntime matrix: {', '.join(images)}")
            for w in p["warnings"]:
                print(f"Warning: {w}")
            for c in p["commands"]:
                print("Plan:", " ".join(c))
            trials = []
            if args.run:
                if not shutil.which("docker"):
                    raise ValueError("Docker is required for --run. Install Docker Desktop or Docker Engine.")
                shutil.rmtree(root/".git")
                for version in p["versions"]:
                    t = run_trial(root, p, version, args.timeout, args.allow_network)
                    print(f"{t['image']}: {t['status']} (exit {t['exit_code']})")
                    trials.append(t)
            report = {"schema_version": 1, "source": args.source, "commit": commit, "plan": p, "images": images, "network_allowed": args.allow_network, "trials": trials, "verdict": verdict(trials)}
            args.out.mkdir(parents=True, exist_ok=True)
            (args.out/"report.json").write_text(json.dumps(report, indent=2)+"\n", encoding="utf-8")
            for i,t in enumerate(trials):
                (args.out/f"trial-{i+1}.log").write_text(t["log"], encoding="utf-8")
            md = ["# Revival report", "", f"Commit: `{commit}`", f"Verdict: **{report['verdict']}**", "", "| Runtime | Status | Exit |", "|---|---|---|"]
            md += [f"| {t['image']} | {t['status']} | {t['exit_code']} |" for t in trials]
            md += ["", "See report.json for runtime evidence, commands and logs. A passing test run is not proof of full correctness or safety."]
            (args.out/"report.md").write_text("\n".join(md)+"\n", encoding="utf-8")
            print(f"{report['verdict']} — {args.out/'report.json'}")
            return 0 if not args.run or any(t["status"] == "passed" for t in trials) else 1
    except (ValueError, OSError, subprocess.SubprocessError) as e:
        print(f"revive: {e}", file=sys.stderr)
        return 2
