from network_evidence import WORKDIRS, SIGNALS, outcome, ipv6_isolated, isolated, successful
from assurance_build import digest, verify
import json
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys

PASS, FAIL, UNKNOWN, SKIP = "PASS", "FAIL", "INCONCLUSIVE", "NOT TESTED"


ISOLATION = ("one_shell", "shell_marker", "loopback_no_ipv4_routes", "ipv6_loopback_only")
TRANSPORT = ("http_200", "sse_complete")
EXPECTED = {*ISOLATION, *TRANSPORT, "two_requests", "final_step", "answer_marker"}


VERSION = "1.0.0-rc.1"
FIXTURES = {"directory policy": "policy-v1", "managed admission and MCP": "managed-v1", "isolated shell": "isolated-v1"}
REQUIRED = (*FIXTURES, "local inference", "build record", "metadata")


def unique(items):
    result = dict(items)
    if len(items) != len(result):
        raise ValueError("duplicate evidence")
    return result


def inference(data, code):
    invalid = dict(status=UNKNOWN, reason="invalid inference evidence")
    if not isinstance(data, dict) or not isinstance(data.get("requests"), list):
        return invalid
    records = data["requests"]
    for r in records:
        if not isinstance(r, dict) or set(r) != {"http", "done"} or type(r["done"]) is not bool:
            return invalid
        if r["http"] is not None and (type(r["http"]) is not int or not 100 <= r["http"] <= 599):
            return invalid
        if r["done"] and r["http"] != 200:
            return invalid
    if set(data) == {"requests", "incomplete"} and data["incomplete"] is True:
        bad = any(r["http"] is not None and (r["http"] != 200 or not r["done"]) for r in records)
        return dict(status=FAIL if bad else UNKNOWN, reason="CLI incomplete", evidence=data)
    if set(data) != {"shell", "network", "requests", "checks", "exact_format", "text_parts", "answer_chars", "answer_sha256"}:
        return invalid
    checks = data["checks"]
    if not isinstance(checks, dict) or set(checks) != EXPECTED or any(type(v) is not bool for v in checks.values()):
        return invalid
    if type(data["exact_format"]) is not bool or any(type(data[k]) is not int or data[k] < 0 for k in ("text_parts", "answer_chars")):
        return invalid
    if not sha256(data["answer_sha256"]):
        return invalid
    observed = dict(two_requests=len(records) == 2,
                    http_200=bool(records) and all(r["http"] == 200 for r in records),
                    sse_complete=bool(records) and all(r["done"] for r in records))
    if any(checks[k] != v for k, v in observed.items()):
        return dict(status=FAIL, reason="request evidence contradicts checks")
    shell, net = data["shell"], data["network"]
    if not isinstance(shell, dict) or set(shell) != {"tools", "completed", "command", "exit", "truncated", "workdir", "signal", "outcome"}:
        return invalid
    if type(shell["tools"]) is not int or shell["tools"] < 0 or any(type(shell[k]) is not bool for k in ("completed", "command")):
        return invalid
    if type(shell["exit"]) not in (int, type(None)) or type(shell["truncated"]) not in (bool, type(None)):
        return invalid
    if shell["signal"] not in SIGNALS or shell["workdir"] not in WORKDIRS or shell["outcome"] != outcome(shell):
        return invalid
    if net is not None:
        counts = {"interfaces", "ipv4_routes", "ipv6_addresses", "ipv6_local", "ipv6_reject", "ipv6_unexpected"}
        if not isinstance(net, dict) or set(net) != counts | {"loopback"}:
            return invalid
        if type(net["loopback"]) is not bool or any(type(net[k]) is not int or net[k] < 0 for k in counts):
            return invalid
    if checks["ipv6_loopback_only"] != ipv6_isolated(net):
        return invalid
    if checks["one_shell"] != successful(shell) or checks["loopback_no_ipv4_routes"] != isolated(net):
        return invalid
    if successful(shell) and net is None:
        return dict(status=UNKNOWN, reason="unreadable network output")
    size = data["answer_chars"]
    if (size and not data["text_parts"]) or (checks["answer_marker"] and size < 16):
        return invalid
    if data["exact_format"] != (checks["answer_marker"] and size == 16):
        return invalid
    if not checks["one_shell"] and any(checks[k] for k in ("shell_marker", "loopback_no_ipv4_routes", "final_step")):
        return invalid
    if all(checks[k] for k in TRANSPORT) and shell["tools"] == 1 and (shell["outcome"] == UNKNOWN or
                                (shell["outcome"] == "SUCCESS" and shell["truncated"] is None)):
        return dict(status=UNKNOWN, reason="incomplete shell evidence", evidence=data, exit=code)
    failed = [k for k, v in checks.items() if not v]
    if not failed and code != 0:
        return dict(status=UNKNOWN, reason="runner error")
    reason = ", ".join(failed)
    if not checks["one_shell"]:
        independent = [k for k in failed if k in TRANSPORT or k == "two_requests"]
        reason = ", ".join(independent + ["shell fixture unmet (" + shell["outcome"] + ")"])
    return dict(status=FAIL if failed else PASS, reason=reason, evidence=data, exit=code)


def sha256(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value) is not None


def validate(data):
    rows = data["required"]
    for name in REQUIRED:
        row = rows.setdefault(name, dict(status=UNKNOWN, reason="missing mandatory evidence"))
        if row.get("status") != PASS:
            continue
        if name in FIXTURES:
            valid = row.get("exit") == 0 and row.get("completion") == FIXTURES[name]
        elif name == "local inference":
            rows[name] = inference(row.get("evidence"), row.get("exit"))
            continue
        elif name == "build record":
            valid = sha256(row.get("record_sha256"))
        else:
            env = data.get("environment", {})
            valid = (data.get("dirty") is False and sha256(data.get("binary_sha256"))
                     and re.fullmatch("[0-9a-f]{40}", data.get("git") or "")
                     and all(env.get(k) for k in ("python", "kernel", "bun", "docker")))
        if not valid:
            rows[name] = dict(status=UNKNOWN, reason="missing mandatory evidence")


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

    controls = [rows.get(name, {}).get("status", SKIP) for name in FIXTURES]
    shell = [check(name) for name in ISOLATION] if checks.get("one_shell") else [SKIP]
    transport = aggregate([check(name) for name in TRANSPORT])
    ready = transport == PASS and checks.get("shell_marker") and checks.get("final_step")
    return {
        "Shell execution": data.get("shell", {}).get("outcome", SKIP),
        "Local security fixtures": aggregate(controls + shell),
        "IPv6 loopback only": check("ipv6_loopback_only") if checks.get("one_shell") else SKIP,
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


def run(cmd, local=False, fixture=None):
    if not shutil.which(cmd[0]):
        return dict(status=UNKNOWN, reason="missing runner")
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=240)
    except (OSError, subprocess.TimeoutExpired):
        return dict(status=UNKNOWN, reason="runner unavailable or timed out")
    if local:
        try:
            return inference(json.loads(proc.stdout, object_pairs_hook=unique), proc.returncode)
        except (ValueError, KeyError, TypeError, AttributeError):
            return dict(status=UNKNOWN, reason="missing inference evidence")
    if proc.returncode:
        if fixture == "isolated-v1" and b"network evidence unavailable" in proc.stderr.splitlines():
            return dict(status=UNKNOWN, reason="unreadable network output")
        if b"AssertionError" in proc.stderr or proc.returncode == 42:
            return dict(status=FAIL, reason="fixture assertion failed")
        return dict(status=UNKNOWN, reason="verifier did not complete", exit=proc.returncode)
    lines = proc.stdout.splitlines()
    expected = f"ASSURANCE {fixture}".encode()
    if fixture not in FIXTURES.values() or not lines or lines[-1] != expected or lines.count(expected) != 1:
        return dict(status=UNKNOWN, reason="missing or ambiguous fixture completion")
    return dict(status=PASS, exit=0, completion=fixture)


def report(data, folder):
    data["suite_version"] = VERSION
    validate(data)
    states = [row["status"] for row in data["required"].values()]
    data["status"] = aggregate(states)
    data["summary"] = summarize(data["required"])
    exact = data["required"]["local inference"].get("evidence", {}).get("exact_format")
    data["format"] = SKIP if data["summary"]["Model returned value"] == SKIP else PASS if exact else FAIL
    raw = json.dumps(data, indent=2, sort_keys=True)
    folder.mkdir(parents=True, exist_ok=False)
    (folder / "report.json").write_text(raw + "\n")
    lines = ["# Enterprise Assurance " + VERSION + " · " + data["status"], "", "| Required fixture | Status | Reason |", "|---|---|---|"]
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
    rows = {name: dict(status=SKIP) for name in (*FIXTURES, "local inference")}
    checksum = digest(binary)
    rows["build record"] = verify(binary, sha, status, env["bun"], checksum)
    if rows["build record"]["status"] == PASS:
        rows["managed admission and MCP"] = run(["bun", "script/verify-managed.ts", binary], fixture="managed-v1")
        if env["docker"]:
            rows["directory policy"] = run(["bash", "script/verify-policy.sh", binary], fixture="policy-v1")
            rows["isolated shell"] = run(["bash", "script/verify-isolated.sh", binary], fixture="isolated-v1")
            rows["local inference"] = run([sys.executable, "-B", "script/verify-local-inference.py", binary], True)
        else:
            for name in ("directory policy", "isolated shell", "local inference"):
                rows[name] = dict(status=UNKNOWN, reason="Docker unavailable")
        after = verify(binary, capture("git", "rev-parse", "HEAD"),
                       capture("git", "status", "--porcelain", "--untracked-files=all"),
                       capture("bun", "--version"), digest(binary))
        if after != rows["build record"]:
            rows["build record"] = dict(status=FAIL, reason="build evidence changed during verification")
    ok = sha and status == "" and checksum and all(env.values())
    rows["metadata"] = dict(status=PASS if ok else UNKNOWN, reason="" if ok else "missing metadata, binary or clean checkout")
    return report(dict(git=sha, dirty=None if status is None else bool(status), binary_sha256=checksum,
                       environment=env, required=rows), folder)


if __name__ == "__main__":
    binary, folder = sys.argv[1:]
    sys.exit(main(Path(binary).resolve(), Path(folder)))
