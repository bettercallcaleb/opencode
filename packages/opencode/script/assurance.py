import hashlib
import json
from pathlib import Path
import platform
import shutil
import subprocess
import sys

PASS, FAIL, UNKNOWN, SKIP = "PASS", "FAIL", "INCONCLUSIVE", "NOT TESTED"


def capture(*cmd):
    try:
        return subprocess.check_output(cmd, text=True, stderr=subprocess.DEVNULL, timeout=10).strip()
    except (OSError, subprocess.SubprocessError):
        return None


def run(cmd, local=False):
    if not shutil.which(cmd[0]):
        return dict(status=UNKNOWN, reason="missing runner")
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=240)
    except (OSError, subprocess.TimeoutExpired):
        return dict(status=UNKNOWN, reason="runner unavailable or timed out")
    if local:
        try:
            data = json.loads(proc.stdout)
            if data.get("incomplete"):
                bad = any(r["http"] is not None and (r["http"] != 200 or not r["done"]) for r in data["requests"])
                return dict(status=FAIL if bad else UNKNOWN, reason="CLI incomplete", evidence=data)
            expected = {"two_requests", "http_200", "sse_complete", "one_shell", "shell_marker", "loopback_no_ipv4_routes", "answer_marker"}
            if set(data["checks"]) != expected or not isinstance(data.get("exact_format"), bool):
                return dict(status=UNKNOWN, reason="incomplete check set")
            failed = [k for k, v in data["checks"].items() if v is not True]
            if not failed and proc.returncode:
                return dict(status=UNKNOWN, reason="runner error")
            return dict(status=FAIL if failed else PASS, reason=", ".join(failed), evidence=data)
        except (ValueError, KeyError, TypeError, AttributeError):
            return dict(status=UNKNOWN, reason="missing inference evidence")
    if proc.returncode:
        if b"AssertionError" in proc.stderr or proc.returncode == 42:
            return dict(status=FAIL, reason="fixture assertion failed")
        return dict(status=UNKNOWN, reason="verifier did not complete", exit=proc.returncode)
    return dict(status=PASS, exit=0)


def report(data, folder):
    states = [row["status"] for row in data["required"].values()]
    data["status"] = FAIL if FAIL in states else PASS if states and all(s == PASS for s in states) else UNKNOWN
    raw = json.dumps(data, indent=2, sort_keys=True)
    folder.mkdir(parents=True, exist_ok=False)
    (folder / "report.json").write_text(raw + "\n")
    lines = ["# Enterprise Assurance V1 · " + data["status"], "", "| Required fixture | Status | Reason |", "|---|---|---|"]
    for name, row in data["required"].items():
        lines.append(f'| {name} | {row["status"]} | {row.get("reason", "")} |')
    lines.extend(["", "Model formatting (advisory) — " + data["format"], "", "## Evidence", "", "~~~json", raw, "~~~", ""])
    (folder / "report.md").write_text("\n".join(lines))
    print(raw)
    return {PASS: 0, FAIL: 1, UNKNOWN: 2}[data["status"]]


def main(binary, folder):
    sha = capture("git", "rev-parse", "HEAD")
    status = capture("git", "status", "--porcelain")
    env = dict(python=platform.python_version(), kernel=platform.release(), bun=capture("bun", "--version"),
               docker=capture("docker", "info", "--format", "{{.ServerVersion}}"))
    rows = {name: dict(status=SKIP) for name in ("managed admission and MCP", "isolated shell", "local inference")}
    digest = None
    if binary.is_file():
        with binary.open("rb") as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()
        rows["managed admission and MCP"] = run(["bun", "script/verify-managed.ts", binary])
        if env["docker"]:
            rows["isolated shell"] = run(["bash", "script/verify-isolated.sh", binary])
            rows["local inference"] = run([sys.executable, "-B", "script/verify-local-inference.py", binary], True)
        else:
            for name in ("isolated shell", "local inference"):
                rows[name] = dict(status=UNKNOWN, reason="Docker unavailable")
    ok = sha and status == "" and digest and all(env.values())
    rows["metadata"] = dict(status=PASS if ok else UNKNOWN, reason="" if ok else "missing metadata, binary or clean checkout")
    exact = rows["local inference"].get("evidence", {}).get("exact_format")
    return report(dict(git=sha, dirty=None if status is None else bool(status), binary_sha256=digest,
                       environment=env, required=rows, format=SKIP if exact is None else PASS if exact else FAIL), folder)


if __name__ == "__main__":
    binary, folder = sys.argv[1:]
    sys.exit(main(Path(binary).resolve(), Path(folder)))
