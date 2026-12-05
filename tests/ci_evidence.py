"""Integration entry point. Run from the repository root on a Linux Docker host."""
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

SAX_COMMIT = "2dcb936a90262c952838d43edda739ec831aea88"


DMP_COMMIT = "62f2e689f498f9c92dbc588c58750addec9b1654"


def main(case):
    source = [".", "--project-dir", f"examples/{case}"]
    if case == "sax-js":
        source = ["https://github.com/isaacs/sax-js", "--revision", SAX_COMMIT]
    elif case == "diff-match-patch":
        source = ["https://github.com/google/diff-match-patch", "--revision", DMP_COMMIT,
                  "--project-dir", "python3", "--runtime", "3.11"]
    cli = [sys.executable, "-m", "revive_anything", *source, "--repeat", "2"]
    report = Path("revival-report/report.json")
    subprocess.run(cli, check=True)
    for image in json.loads(report.read_bytes())["images"]:
        subprocess.run(["docker", "pull", image], check=True)
    process = subprocess.run([*cli, "--run"])
    result = json.loads(report.read_bytes())
    trials = result["trials"]
    assert len(trials) == 2 * len(result["images"]), trials
    for i, t in enumerate(trials, 1):
        assert t["phase"] == "test" and t["image_id"], t
        data = (report.parent / f"trial-{i}.log").read_bytes()
        assert hashlib.sha256(data).hexdigest() == t["log_sha256"]
    if case == "sax-js":
        assert result["commit"] == SAX_COMMIT
        for t in trials:
            if t["status"] == "passed":
                assert "#all pass" in t["log"] and "\nnot ok " not in t["log"], t
            else:
                assert t["status"] == "failed" and t["exit_code"] != 0, t
        assert result["verdict"] in {"BASELINE_PASSES", "NOT_VERIFIED"}
    else:
        assert result["verdict"] == "RUNTIME_RECOVERED", result["verdict"]
        assert [t["status"] for t in trials] == ["failed", "passed"] * 2, trials
    if case == "diff-match-patch":
        assert result["commit"] == DMP_COMMIT
        for t in trials:
            expected = "No module named 'imp'" if t["runtime"] == "3.13" else "Ran 28 tests"
            assert expected in t["log"], t
    assert process.returncode == int(result["verdict"] == "NOT_VERIFIED")
    print(report.with_suffix(".md").read_text(encoding="utf-8"))
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a", encoding="utf-8") as f:
            f.write(report.with_suffix(".md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    main(sys.argv[1])
