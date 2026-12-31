from assurance_build import digest, verify
import json
from pathlib import Path
import platform
import shutil
import subprocess
import sys

PASS, FAIL, UNKNOWN, SKIP = "PASS", "FAIL", "INCONCLUSIVE", "NOT TESTED"


ISOLATION = ("one_shell", "shell_marker", "loopback_no_ipv4_routes")
TRANSPORT = ("http_200", "sse_complete")
EXPECTED = {*ISOLATION, *TRANSPORT, "two_requests", "final_step", "answer_marker"}


def aggregate(states):
    if FAIL in states:
        return FAIL
    return PASS if states and all(state == PASS for state in states) else UNKNOWN


def summarize(rows):
    data = rows.get("local inference", {}).get("evidence", {})
    checks = data.get("checks", {})

    def check(name):
        value = checks.get(name)
        return PASS if value is True else FAIL if value is False else SKIP

    controls = [rows.get(name, {}).get("status", SKIP) for name in ("managed admission and MCP", "isolated shell")]
    shell = [check(name) for name in ISOLATION] if checks.get("one_shell") else [SKIP]
    transport = aggregate([check(name) for name in TRANSPORT])
    ready = transport == PASS and checks.get("shell_marker") and checks.get("final_step")
    return {
        "Local security fixtures": aggregate(controls + shell),
        "Inference transport": transport,
        "Two requests": check("two_requests"),
        "Final step": check("final_step"),
        "Model returned value": check("answer_marker") if ready else SKIP,
    }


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
            if set(data["checks"]) != EXPECTED or not all(isinstance(v, bool) for v in data["checks"].values()):
                return dict(status=UNKNOWN, reason="incomplete check set")
            if not isinstance(data.get("exact_format"), bool):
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
    data["status"] = aggregate(states)
    data["summary"] = summarize(data["required"])
    raw = json.dumps(data, indent=2, sort_keys=True)
    folder.mkdir(parents=True, exist_ok=False)
    (folder / "report.json").write_text(raw + "\n")
    lines = ["# Enterprise Assurance V1 · " + data["status"], "", "| Required fixture | Status | Reason |", "|---|---|---|"]
    for name, row in data["required"].items():
        lines.append(f'| {name} | {row["status"]} | {row.get("reason", "")} |')
    lines.extend(["", "| Scope | Status |", "|---|---|"])
    lines.extend(f"| {name} | {state} |" for name, state in data["summary"].items())
    lines.extend(["", "Model formatting (advisory) — " + data["format"], "", "## Evidence", "", "~~~json", raw, "~~~", ""])
    (folder / "report.md").write_text("\n".join(lines))
    print(raw)
    return {PASS: 0, FAIL: 1, UNKNOWN: 2}[data["status"]]


def main(binary, folder):
    sha = capture("git", "rev-parse", "HEAD")
    status = capture("git", "status", "--porcelain", "--untracked-files=all")
    env = dict(python=platform.python_version(), kernel=platform.release(), bun=capture("bun", "--version"),
               docker=capture("docker", "info", "--format", "{{.ServerVersion}}"))
    rows = {name: dict(status=SKIP) for name in ("managed admission and MCP", "isolated shell", "local inference")}
    checksum = digest(binary)
    rows["build record"] = verify(binary, sha, status, env["bun"], checksum)
    if rows["build record"]["status"] == PASS:
        rows["managed admission and MCP"] = run(["bun", "script/verify-managed.ts", binary])
        if env["docker"]:
            rows["isolated shell"] = run(["bash", "script/verify-isolated.sh", binary])
            rows["local inference"] = run([sys.executable, "-B", "script/verify-local-inference.py", binary], True)
        else:
            for name in ("isolated shell", "local inference"):
                rows[name] = dict(status=UNKNOWN, reason="Docker unavailable")
        after = verify(binary, capture("git", "rev-parse", "HEAD"),
                       capture("git", "status", "--porcelain", "--untracked-files=all"),
                       capture("bun", "--version"), digest(binary))
        if after != rows["build record"]:
            rows["build record"] = dict(status=FAIL, reason="build evidence changed during verification")
    ok = sha and status == "" and checksum and all(env.values())
    rows["metadata"] = dict(status=PASS if ok else UNKNOWN, reason="" if ok else "missing metadata, binary or clean checkout")
    exact = rows["local inference"].get("evidence", {}).get("exact_format")
    if summarize(rows)["Model returned value"] == SKIP:
        exact = None
    return report(dict(git=sha, dirty=None if status is None else bool(status), binary_sha256=checksum,
                       environment=env, required=rows, format=SKIP if exact is None else PASS if exact else FAIL), folder)


if __name__ == "__main__":
    binary, folder = sys.argv[1:]
    sys.exit(main(Path(binary).resolve(), Path(folder)))
