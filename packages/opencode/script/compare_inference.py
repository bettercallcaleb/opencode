from itertools import permutations
import json
from pathlib import Path
import secrets
import subprocess
import sys

from assurance import inference, unique
from network_evidence import WORKDIRS
from assurance_build import digest, snapshot, verify

MODES = ("full", "compact")
TRIPLE = MODES + ("neutral",)
ORDERS = tuple(permutations(TRIPLE))


def evaluate(raw, mode):
    invalid = dict(eligible=False, reason="incomplete diagnostic evidence")
    try:
        trial = json.loads(raw, object_pairs_hook=unique)
        if trial["diagnostic"] != mode:
            return invalid
        result = trial["result"]
        row = inference(result, 0)
        tokens = trial.get("prompt_tokens", [])
        trace = trial.get("trace", [])
        if not isinstance(tokens, list) or any(t is not None and (type(t) is not int or t <= 0) for t in tokens):
            return invalid
        keys = {"missing", "extra", "reordered", "bash", "completed", "error", "exact", "whitespace", "period"}
        outcomes = ("SUCCESS", "INPUT_INVALID", "POLICY_DENIED", "PROCESS_FAILED", "TIMEOUT", "INCONCLUSIVE")
        if not isinstance(trace, list) or any(
            not isinstance(t, dict) or set(t) != keys | {"outcome", "workdir"}
            or t["outcome"] not in outcomes or t["workdir"] not in WORKDIRS
            or any(type(t[k]) is not bool for k in keys) for t in trace
        ):
            return invalid
        if len(trial["views"]) != 1:
            if "exit" in row:
                return dict(eligible=False, reason="no unique tool view", trace=trace, prompt_tokens=tokens, tools=result["shell"]["tools"],
                            requests=len(result["requests"]), failed=[k for k, v in result["checks"].items() if not v])
            return invalid
        view = trial["views"][0]
        original, visible = view["original"], view["visible"]
        if type(original) is not int or type(visible) is not int or original <= 16:
            return invalid
        if mode != "matched" and visible != (16 if mode == "compact" else original):
            return invalid
        if "exit" not in row:
            return invalid
        failed = [k for k, v in result["checks"].items() if not v and k != "answer_marker"]
        return dict(eligible=not failed, failed=failed, trace=trace, prompt_tokens=tokens, original=original, visible=visible,
                    returned=result["checks"]["answer_marker"], exact=result["exact_format"],
                    chars=result["answer_chars"], answer_sha256=result["answer_sha256"],
                    network=result["network"])
    except (ValueError, TypeError, KeyError, IndexError, AttributeError):
        return invalid


def summary(pairs):
    valid = [pair for pair in pairs if all(pair[m]["eligible"] for m in MODES)]
    counts = {}
    for field in ("returned", "exact"):
        outcomes = dict(both=0, full=0, compact=0, neither=0)
        for pair in valid:
            hits = [m for m in MODES if pair[m][field]]
            outcomes[hits[0] if len(hits) == 1 else "both" if hits else "neither"] += 1
        counts[field] = outcomes
    return dict(attempted=len(pairs), eligible=len(valid), **counts)


def triple_summary(blocks):
    valid = []
    excluded = []
    for i, block in enumerate(blocks, 1):
        missing = [m for m in TRIPLE if not block[m]["eligible"]]
        if missing:
            excluded.append(dict(block=i, incomplete=missing))
        elif block["full"]["visible"] != block["neutral"]["visible"]:
            excluded.append(dict(block=i, reason="length mismatch"))
        else:
            valid.append(block)
    totals = {field: {m: sum(b[m][field] for b in valid) for m in TRIPLE} for field in ("returned", "exact")}
    return dict(attempted=len(blocks), eligible=len(valid), excluded=excluded, **totals)


def matched_summary(pairs):
    valid = []
    excluded = []
    for i, pair in enumerate(pairs, 1):
        a, b = pair["full"], pair["matched"]
        if not a["eligible"] or not b["eligible"]:
            excluded.append(dict(pair=i, reason="incomplete trial"))
            continue
        tokens = a["prompt_tokens"]
        if len(tokens) != 2 or None in tokens or tokens != b["prompt_tokens"]:
            excluded.append(dict(pair=i, reason="missing or unequal usage"))
            continue
        valid.append(dict(full=a, compact=b))
    result = summary(valid)
    for field in ("returned", "exact"):
        result[field]["matched"] = result[field].pop("compact")
    return dict(result, attempted=len(pairs), excluded=excluded)


def main(binary, folder, count, triple=False, matched=False):
    if triple and count % len(ORDERS):
        sys.exit("Use a multiple of six blocks")
    if count < 2 or count % 2:
        sys.exit("Use an even number of pairs")
    start = snapshot()
    checksum = digest(binary)
    record = verify(binary, start["git"], "", start["bun"], checksum)
    if record["status"] != "PASS":
        sys.exit("Current recorded build required")
    folder.mkdir(parents=True, exist_ok=False)
    pairs = []
    for index in range(count):
        token = secrets.token_hex(8)
        order = MODES if index % 2 == 0 else MODES[::-1]
        if matched:
            order = tuple("matched" if m == "compact" else m for m in order)
        if triple:
            order = ORDERS[index % len(ORDERS)]
        pair = dict(order=order)
        for mode in order:
            try:
                proc = subprocess.run([sys.executable, "-B", "script/verify-local-inference.py", binary, mode],
                                      input=token + "\n", text=True, capture_output=True, timeout=240)
                pair[mode] = evaluate(proc.stdout, mode) if proc.returncode in (0, 2) else dict(eligible=False, exit=proc.returncode)
            except (OSError, subprocess.TimeoutExpired):
                pair[mode] = dict(eligible=False, reason="runner unavailable or timed out")
        pairs.append(pair)
        label = "block" if triple else "pair"
        (folder / f"{label}-{index+1}.json").write_text(json.dumps(pair, indent=2) + "\n")
    if snapshot() != start or verify(binary, start["git"], "", start["bun"], digest(binary)) != record:
        sys.exit("Build evidence changed")
    report = dict(diagnostic=True, build=start, binary_sha256=checksum, record_sha256=record["record_sha256"],
                  summary=matched_summary(pairs) if matched else triple_summary(pairs) if triple else summary(pairs))
    report["blocks" if triple else "pairs"] = pairs
    (folder / "diagnostic.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report["summary"]))
    return 0 if report["summary"]["eligible"] == count else 2


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("binary", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("count", type=int)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--triple", action="store_true")
    group.add_argument("--matched", action="store_true")
    args = parser.parse_args()
    sys.exit(main(args.binary.resolve(), args.output, args.count, args.triple, args.matched))
