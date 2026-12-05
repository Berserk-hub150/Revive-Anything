# Revive Anything

**Bring abandoned software back to life — with evidence.**


Old code often fails because its original environment no longer exists. Revive Anything reconstructs a candidate runtime from repository metadata and compares it against a modern baseline without editing the original source or tests.

> v0.1.0: experimental runtime recovery, not a universal autonomous code-repair agent. A successful test suite is evidence, not a guarantee of correctness or security.

## Quick start

Requires Python 3.10+ and Git. Docker is optional for analysis and required for execution. On Windows, use Docker Desktop with Linux containers.

```bash
python -m pip install .
revive https://github.com/owner/project --out report
```

This clones a public GitHub repository into a temporary directory, inspects manifests and writes a report. It does **not** execute project code by default. Local input must be a Git repository; only its committed HEAD is examined.

For execution, first pull the images listed in the analysis output, then run:

```bash
docker pull node:22-bookworm
docker pull node:18-bookworm
revive https://github.com/owner/project --run --out report
```

Add `--runtime 20` to try an extra Node runtime, or a supported Python version such as `--runtime 3.10` for Python projects. To install dependencies requiring the internet, explicitly add `--allow-network` **only for projects you trust**. Offline trials may fail because dependencies are not cached. Images are never pulled automatically by the CLI.

## How it works

```text
 Git repository (public HTTPS or local HEAD)
                     |
      Snapshot + record commit SHA
                     |
     Detect ecosystem + version hints
                     |
        Generate runtime matrix
           /                  \
  Modern baseline       Historical candidate(s)
           \                  /
     Same commands in disposable containers
                     |
       Compare exit status and test evidence
                     |
       JSON + Markdown report + trial logs
```

| Feature | v0.1 status |
|---|---|
| Root-level npm projects | Supported |
| Root-level pip projects | Supported with simple inference |
| Runtime metadata | `.nvmrc`, `.node-version`, exact `engines.node`, `.python-version` |
| Runtime matrix | Baseline plus inferred or explicitly requested versions |
| Install / build / test | Detected commands; npm install hooks disabled |
| Evidence | Commit SHA, image tag and local ID, commands, exit status, duration, log hash and bounded logs |
| Code repair | Not implemented |
| Yarn, pnpm, Poetry, uv, Java, Rust, Go | Not implemented |
| Monorepo / submodule / Git LFS recovery | Not implemented |

Runtime hints identify major Node or minor Python versions, not the exact historical patch release. Images and dependencies may change; image IDs and lockfiles improve traceability but do not by themselves guarantee reproducibility.

## Demo: a controlled legacy fixture

The included example is intentionally synthetic: it passes only on Node 18. It is not a rescued real-world repository. To initialize the fixture from the project root (works in PowerShell or Bash):

```bash
git -C examples/legacy-node init
git -C examples/legacy-node add .
git -C examples/legacy-node -c user.name=Demo -c user.email=demo@example.invalid commit -m fixture
python -m revive_anything examples/legacy-node --out demo-report
```

To execute the matrix after pulling both images:

```bash
python -m revive_anything examples/legacy-node --run --out demo-report
```

Expected result, **not a recorded execution**:

```text
Runtime matrix: node:22-bookworm, node:18-bookworm
node:22-bookworm: failed (exit 1)
node:18-bookworm: passed (exit 0)
RUNTIME_RECOVERED
```

## Verdicts

- `NOT_EXECUTED`: static analysis only.
- `BASELINE_PASSES`: baseline reported a passing test command.
- `RUNTIME_RECOVERED`: baseline failed, but another runtime reported a passing test command.
- `CANDIDATE_PASSES_BASELINE_INCONCLUSIVE`: candidate passed, but the baseline did not produce a conclusive result.
- `NOT_VERIFIED`: no passing recognized test command; no recovery claim.

Test scripts are controlled by upstream projects and can be incomplete or misleading. For Python unittest discovery, zero detected tests are not counted as success. The tool does not verify the semantic adequacy or integrity of every test. A baseline failure may be environmental or transient; review the actual logs before concluding that runtime drift caused it.

## Security model

Builds and tests execute potentially hostile code. Execution is opt-in. The tool uses disposable Linux containers, no network by default, non-root UID, dropped capabilities, no-new-privileges, read-only root filesystem, a read-only source snapshot, temporary workspace, bounded memory/CPU/process count and timeout. It does not mount Docker sockets, credentials or writable host directories. Repository-provided Dockerfiles are not executed. npm install lifecycle scripts are disabled (explicit build/test scripts can still run arbitrary code).

Docker is **not a hardened security boundary**. Use an isolated, disposable VM for unknown repositories and legacy images; never run untrusted code on a sensitive host. `--allow-network` permits arbitrary outbound network traffic from project code, not just package downloads. Inspect logs before sharing them. Historical runtimes may be unsupported or insecure; recovery does not make them safe for production. The cloned source can include secrets committed by the original authors. No automatic upstream pushes or PRs are performed.

## Roadmap

- [x] Static analysis, version hints, runtime matrix and evidence schema
- [x] Docker execution implementation and CLI unit tests
- [ ] Verify container execution in CI and publish recorded demo evidence
- [ ] Public benchmark of real repositories, including unsuccessful recoveries
- [ ] Dependency repair rules with before/after evidence and patch generation
- [ ] Immutable test oracle and repeated trials to distinguish flaky failures
- [ ] Additional ecosystems, historical toolchain archives and reproducible OCI artifacts
- [ ] GitHub Action and interactive report viewer

## Development

```bash
python -m unittest discover -s tests -v
```

The GitHub Actions workflow also attempts the controlled Docker integration test. The initial local unit tests were run without Docker; the container integration test has not yet been executed in that environment.

Related work includes [Revive](https://github.com/TheAgencyMGE/revive) and [Necromancer](https://github.com/dadwritestech/necromancer). This project is an independent prototype; the longer-term differentiation is a portable, auditable runtime recovery matrix and a public benchmark, not a claim that the general idea is new.

## License

MIT. Third-party projects retain their own licenses. Do not redistribute recovered source or patches without respecting upstream license terms.
