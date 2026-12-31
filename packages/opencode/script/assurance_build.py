import hashlib
import json
import os
from pathlib import Path
import subprocess


def digest(path):
    try:
        with path.open("rb") as file:
            return hashlib.file_digest(file, "sha256").hexdigest()
    except OSError:
        return None


def receipt(binary):
    return binary.with_name(binary.name + ".build.json")


def verify(binary, sha, status, bun, checksum):
    if not sha or status != "" or not bun or not checksum:
        return dict(status="INCONCLUSIVE", reason="missing clean checkout, Bun or binary")
    try:
        raw = receipt(binary).read_bytes()
        info = json.loads(raw)
    except (OSError, ValueError):
        return dict(status="INCONCLUSIVE", reason="missing or unreadable build record")
    expected = dict(profile="managed-loopback-v1", git=sha, bun=bun, binary_sha256=checksum)
    if not isinstance(info, dict) or info.keys() != expected.keys() or not all(isinstance(v, str) and v for v in info.values()):
        return dict(status="INCONCLUSIVE", reason="invalid build record")
    mismatch = [k for k in expected if expected[k] != info[k]]
    return dict(status="FAIL" if mismatch else "PASS", reason=", ".join(mismatch),
                record_sha256=hashlib.sha256(raw).hexdigest())


def snapshot():
    def read(*cmd):
        return subprocess.check_output(cmd, text=True, timeout=30).strip()

    if read("git", "status", "--porcelain", "--untracked-files=all"):
        raise SystemExit("A clean checkout is required")
    return dict(profile="managed-loopback-v1", git=read("git", "rev-parse", "HEAD"), bun=read("bun", "--version"))


def build():
    start = snapshot()
    root = Path.cwd()
    before = set(root.glob("dist-enterprise-*"))
    env = dict(os.environ, OPENCODE_CHANNEL="enterprise", OPENCODE_ENTERPRISE_VLLM_BASE_URL="http://127.0.0.1:9999/v1")
    proc = subprocess.run(["bun", "script/build.ts", "--enterprise", "--single", "--skip-install"],
                          env=env, stdout=subprocess.PIPE, text=True, check=True, timeout=600)
    outputs = set(root.glob("dist-enterprise-*")) - before
    if len(outputs) != 1:
        raise SystemExit("Expected a single new build directory")
    binary = outputs.pop() / "opencode-linux-x64/bin/opencode-enterprise"
    smoke = f"Running smoke test: {binary.relative_to(root)} --version\nSmoke test passed:"
    checksum = digest(binary)
    if smoke not in proc.stdout or not checksum or not os.access(binary, os.X_OK) or start != snapshot():
        raise SystemExit("Build evidence incomplete or checkout changed")
    with receipt(binary).open("x") as file:
        json.dump(dict(start, binary_sha256=checksum), file, sort_keys=True)
    print(binary)


if __name__ == "__main__":
    build()
