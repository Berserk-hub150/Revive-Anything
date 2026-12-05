"""Create a committed, detached worktree for inspection."""
import os
import re
import subprocess
from pathlib import Path, PureWindowsPath
from urllib.parse import urlsplit


def github_url(value: str) -> str:
    p = urlsplit(value)
    if p.scheme != "https" or p.netloc.lower() != "github.com" or p.query or p.fragment:
        raise ValueError("Use a public HTTPS GitHub repository URL or a local Git repository.")
    m = re.fullmatch(r"/([A-Za-z0-9][A-Za-z0-9-]*)/([A-Za-z0-9_.-]+)/?", p.path)
    if not m or m[2] in {".", "..", ".git"}:
        raise ValueError("Expected https://github.com/owner/repository")
    return f"https://github.com/{m[1]}/{m[2].removesuffix('.git')}.git"


def git_env(home: Path) -> dict:
    keep = {"PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "TMP", "TEMP", "TMPDIR", "LANG", "LC_ALL",
            "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "SSL_CERT_FILE",
            "SSL_CERT_DIR", "GIT_SSL_CAINFO", "GIT_SSL_CAPATH"}
    env = {k: v for k, v in os.environ.items() if k.upper() in keep}
    env.update(HOME=str(home), USERPROFILE=str(home), GIT_CONFIG_NOSYSTEM="1",
               GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0", GIT_LFS_SKIP_SMUDGE="1",
               GIT_ALLOW_PROTOCOL="https:file")
    return env


def snapshot(source: str, dest: Path, home: Path, revision: str | None = None) -> str:
    if revision is not None and not re.fullmatch(r"[a-fA-F0-9]{40}", revision):
        raise ValueError("--revision requires a full 40-character Git commit SHA")
    path = Path(source).expanduser()
    target = str(path.resolve()) if path.is_dir() else github_url(source)
    env = git_env(home)
    # Keep Git metadata outside the worktree that can be mounted in Docker.
    git = ["git", "-c", "core.hooksPath=" + os.devnull, "-c", "credential.helper=",
           "-c", "http.followRedirects=false", "-c", "core.autocrlf=false",
           "--git-dir", str(home / "metadata"), "--work-tree", str(dest)]
    dest.mkdir()

    def run(*args: str) -> str:
        result = subprocess.run([*git, *args], cwd=dest, env=env, capture_output=True,
                                encoding="utf-8", errors="replace", timeout=120)
        if result.returncode:
            raise ValueError(f"Git {args[0]} failed: {result.stderr.strip()[:1200]}")
        return result.stdout.strip()

    run("init", "--quiet")
    run("fetch", "--quiet", "--depth=1", "--no-tags", "--", target, revision or "HEAD")
    commit = run("rev-parse", "--verify", "FETCH_HEAD^{commit}")
    if revision and commit != revision.lower():
        raise ValueError("Fetched commit does not match --revision")
    run("checkout", "--quiet", "--detach", commit)
    return commit


def project_root(snapshot_root: Path, directory: str) -> Path:
    if not directory or "\\" in directory or PureWindowsPath(directory).drive or directory.startswith("/"):
        raise ValueError("--project-dir requires a relative repository path with forward slashes")
    root = snapshot_root
    for part in Path(directory).parts:
        if part == ".." or part.lower() == ".git":
            raise ValueError("--project-dir must stay inside the committed worktree")
        root = root / part
        if root.is_symlink() or not root.is_dir():
            raise ValueError(f"Project directory is missing or is a symlink: {directory}")
    return root
