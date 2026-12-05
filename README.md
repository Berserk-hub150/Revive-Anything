# Revive Anything

[![CI](https://github.com/Berserk-hub150/Revive-Anything/actions/workflows/ci.yml/badge.svg)](https://github.com/Berserk-hub150/Revive-Anything/actions/workflows/ci.yml)

Can a different runtime make an old project's tests pass again? Revive Anything checks out a specific Git commit, infers a runtime matrix from its manifests and compares the same commands in disposable Docker containers. Each trial produces a log, an image ID and a verdict you can inspect.

## Try it on an included project

Install from this checkout with Python 3.10+ and Git. The first command after installation only reads a committed snapshot and writes a report.

```bash
git clone https://github.com/Berserk-hub150/Revive-Anything.git
cd Revive-Anything
python -m pip install .
revive . --project-dir examples/legacy-python --out report
```

The example contains one test that calls `imghdr.what` to recognize a PNG header. Python 3.13 removed `imghdr`; Python 3.12 still provides it. To compare both interpreters twice, start a local Linux Docker engine (Docker Desktop with Linux containers on Windows) and run:

```bash
docker pull python:3.13-slim
docker pull python:3.12-slim
revive . --project-dir examples/legacy-python --run --repeat 2 --out report
```

The expected verdict is `RUNTIME_RECOVERED` when both 3.13 trials fail during testing and both 3.12 trials pass. Open `report/report.md` for the comparison or `report/report.json` for machine-readable evidence. CI runs this example and publishes the actual reports.

## Analyze another repository

```bash
revive https://github.com/isaacs/sax-js --revision 2dcb936a90262c952838d43edda739ec831aea88 --out sax-report
```

This example selects the upstream sax-js 0.5.8 suite. Analysis lists the required image tags and planned commands. Pull those images, then add `--run` to execute. The CLI never pulls images itself. A bare repository URL or local path selects its committed HEAD. Local edits and untracked files are excluded.

| Option | Purpose |
|---|---|
| `--revision SHA` | Select an exact, fetchable 40-character commit. The report records the resolved commit. |
| `--project-dir PATH` | Select an independent project below the repository root. Only this subtree is copied into the container. |
| `--runtime 18` or `--runtime 3.10` | Add a Node major or Python minor to the inferred matrix. Repeat the flag for additional versions. |
| `--repeat N` | Run the full matrix N times, using a fresh container per trial. Default 1. |
| `--timeout SECONDS` | Limit each container run. Default 300. |
| `--allow-network` | Enable outbound container traffic for trusted projects that need dependency downloads. Requires `--run`. |
| `--out PATH` | Write the report and trial logs. Default `revival-report`. |

### Reproduce a real Python compatibility failure

The archived Google Diff Match Patch repository ships a Python test harness that imports `imp`. To run its original tests without editing the source or installing dependencies:

```bash
docker pull python:3.13-slim
docker pull python:3.11-slim
revive https://github.com/google/diff-match-patch --revision 62f2e689f498f9c92dbc588c58750addec9b1654 --project-dir python3 --runtime 3.11 --repeat 2 --run --out dmp-report
```

In a [recorded Docker run](https://github.com/Berserk-hub150/Revive-Anything/actions/runs/47575146374/job/145846646852), both Python 3.13 attempts failed while importing `imp`. Both Python 3.11 attempts passed all 28 upstream tests. The observed incompatibility is in the test harness.

### Supported projects

| | Node.js | Python |
|---|---|---|
| Manifests | npm `package.json`, with optional lockfile | `requirements.txt`, `pyproject.toml`, `setup.py`, `setup.cfg`, or conventional tests in a plain source tree |
| Version hints | `.nvmrc`, `.node-version`, exact `engines.node` | `.python-version` |
| Reference runtime | Node 22 | Python 3.13 |
| Additional runtimes | Node 12–25 | Python 3.8–3.14 |
| Verification | npm install/ci where needed, optional build, explicit npm test script | pip requirements/package install where detected, inferred pytest or unittest discovery |

Major/minor hints select an image family. Version ranges do not identify an exact candidate. The runner records and uses the inspected local image ID. Registry availability and architecture support vary. Offline installations that require uncached dependencies can be inconclusive. For source trees without packaging metadata, unittest discovery recognizes `test*.py` and `*_test.py` files in conventional test locations. The planner does not install arbitrary development extras.

Independent subprojects work with `--project-dir`. Shared workspace dependencies, submodule and LFS hydration, Yarn, pnpm, Poetry, uv, other languages and automatic source repairs are outside the current support matrix.

## Reading the evidence

| Verdict | Observation |
|---|---|
| `NOT_EXECUTED` | Static analysis completed. |
| `BASELINE_PASSES` | The reference runtime's test command passed. |
| `RUNTIME_RECOVERED` | The reference runtime failed during testing and a candidate passed. |
| `CANDIDATE_PASSES_BASELINE_INCONCLUSIVE` | A candidate passed. The reference runtime supplied insufficient test evidence. |
| `INCONSISTENT_RESULTS` | Repetitions on the same runtime produced different statuses or image IDs. |
| `NOT_VERIFIED` | No runtime supplied passing test evidence. |

The JSON report (schema 2) includes the commit, subproject, plan, network setting, timeout, attempt numbers, image IDs, phase, exit codes, elapsed time and retained log text. The SHA-256 digest covers exactly the UTF-8 bytes saved in each linked log. A null exit code means the container command could not be observed. Long command output retains the last 128 KiB and carries a truncation flag.

Install/build failures, missing images and timeouts are inconclusive. Empty or entirely skipped unittest/pytest suites do not establish recovery. An upstream test script controls its own assertions and may report success incorrectly. A runtime change can coincide with a dependency or environment change. Review the logs before attributing a failure to the interpreter.

CLI exit codes are `0` for completed analysis or a consistent passing runtime, `1` for unverified or inconsistent trials, and `2` for invalid input or a reporting error.

## Continuous verification

The [CI workflow](https://github.com/Berserk-hub150/Revive-Anything/actions/workflows/ci.yml) tests the installed wheel and CLI on Linux, Windows and macOS. Docker trials run on Linux with networking disabled. Each evidence job uploads its report and logs as a GitHub Actions artifact.

| Case | What CI checks |
|---|---|
| Included Node fixture | A controlled Node 18 version assertion fails on Node 22 and passes on Node 18. |
| Included Python fixture | One real standard-library call fails on Python 3.13 and passes on Python 3.12. |
| [sax-js 0.5.8](https://github.com/isaacs/sax-js/tree/2dcb936a90262c952838d43edda739ec831aea88) | The unmodified upstream tests run twice on Node 22. CI accepts an observed test failure as benchmark data and checks the upstream success marker when reporting a pass. |
| [Google Diff Match Patch](https://github.com/google/diff-match-patch/tree/62f2e689f498f9c92dbc588c58750addec9b1654/python3) | Run the archived Python harness twice on each runtime and check its error on 3.13 and its full test count on 3.11. |

To run the checks from the checkout:

```bash
python -m unittest discover -s tests -v
python tests/ci_evidence.py legacy-node
python tests/ci_evidence.py legacy-python
python tests/ci_evidence.py sax-js
python tests/ci_evidence.py diff-match-patch
```

The last four commands require Docker, pull the required images and replace the current report. The two upstream cases also fetch their pinned commits.

## Execution model

Execution is opt-in. The container runs as a non-root UID with a read-only root filesystem, a read-only source mount, temporary writable filesystems, dropped capabilities, no-new-privileges and CPU, memory, process and time limits. It receives no Git metadata, host credentials or Docker socket. npm installation lifecycle scripts are disabled. Upstream build and test commands still execute project code.

Use an isolated, disposable VM for unknown repositories and legacy images. Enabling `--allow-network` permits outbound traffic from all project commands. Inspect reports before sharing them because committed data or log output may contain sensitive values.

## Project direction

Current work focuses on reproducible runtime comparisons and public benchmark evidence. Future areas include dependency repair with reviewable patches, immutable test oracles, additional ecosystems and reproducible OCI artifacts. Related independent projects include [Revive](https://github.com/TheAgencyMGE/revive) and [Necromancer](https://github.com/dadwritestech/necromancer).

## License

MIT. Third-party projects retain their own licenses.
