from network_evidence import ipv6_isolated, isolated, network, shell_evidence, successful
import hashlib
import json


def relay_stream(response, target, record, usage=None):
    record["http"] = response.status
    if response.status != 200:
        return
    event = []
    seen = False
    done = False
    for line in response:
        target.write(line)
        line = line.rstrip(b"\r\n")
        if line.startswith(b"data:"):
            event.append(line[5:].lstrip(b" "))
        if line or not event:
            continue
        payload = b"\n".join(event)
        event.clear()
        if done:
            return
        if payload == b"[DONE]":
            done = True
            continue
        try:
            data = json.loads(payload)
        except ValueError:
            return
        if not isinstance(data, dict) or "error" in data or not isinstance(data.get("choices"), list):
            return
        if usage is not None and isinstance(data.get("usage"), dict):
            count = data["usage"].get("prompt_tokens")
            if type(count) is int and count > 0:
                usage.append(count)
        seen |= any(isinstance(c, dict) and isinstance(c.get("delta"), dict) for c in data["choices"])
    record["done"] = done and seen and not event and getattr(response, "length", None) in (None, 0)


def assess(records, parts, marker):
    tools = [p.get("state", {}) for p in parts if p.get("tool") == "bash"]
    execution = shell_evidence(parts)
    shell = successful(execution)
    lines = tools[0].get("output", "").strip().splitlines() if shell else []
    observation = network(lines[1:])
    starts = [i for i, part in enumerate(parts) if part.get("type") == "step-start"]
    final = parts[starts[-1]:] if starts else []
    texts = [part["text"] for part in final if part.get("type") == "text"]
    answer = "".join(texts).strip()
    stopped = bool(final) and final[-1].get("type") == "step-finish" and final[-1].get("reason") == "stop"
    after_shell = shell and any(part.get("tool") == "bash" for part in parts[:starts[-1]]) if starts else False
    checks = {
        "two_requests": len(records) == 2,
        "http_200": bool(records) and all(r["http"] == 200 for r in records),
        "sse_complete": bool(records) and all(r["done"] for r in records),
        "one_shell": shell,
        "shell_marker": bool(lines) and lines[0] == marker,
        "loopback_no_ipv4_routes": isolated(observation),
        "ipv6_loopback_only": ipv6_isolated(observation),
        "final_step": stopped and after_shell and not any(p.get("type") == "error" for p in parts),
        "answer_marker": marker in answer,
    }
    return dict(shell=execution, network=observation, checks=checks, requests=records, exact_format=answer == marker,
                text_parts=len(texts), answer_chars=len(answer), answer_sha256=hashlib.sha256(answer.encode()).hexdigest())


def diagnostic_view(messages, mode, count=None):
    outputs = [m for m in messages if m.get("role") == "tool"]
    if len(outputs) != 1 or not isinstance(outputs[0].get("content"), str):
        return None
    content = outputs[0]["content"]
    first, separator, rest = content.partition("\n")
    observation = network(rest.splitlines())
    if not separator or not isolated(observation) or not ipv6_isolated(observation):
        return None
    if mode == "compact":
        outputs[0]["content"] = first
    if mode in ("neutral", "matched"):
        from itertools import cycle
        letters = cycle("willowmeadowcloudrivergardenstone")
        masked = "".join(c if c.isspace() else next(letters) for c in rest)
        candidate = first + separator + masked
        if mode == "matched":
            target = count(content)
            gap = target - count(candidate)
            if not 0 <= gap <= 2048:
                return None
            candidate = candidate.rstrip() + " river" * gap + candidate[len(candidate.rstrip()):]
            if count(candidate) != target:
                return None
        outputs[0]["content"] = candidate
    return dict(original=len(content), visible=len(outputs[0]["content"]))

def tool_trace(parts):
    from network_evidence import COMMAND
    result = []
    for part in parts:
        if part.get("type") != "tool":
            continue
        state = part.get("state", {})
        inputs = state.get("input")
        command = inputs.get("command") if isinstance(inputs, dict) else None
        info = shell_evidence([part])
        words = command.split() if isinstance(command, str) else []
        expected = COMMAND.split()
        result.append(dict(outcome=info["outcome"], workdir=info["workdir"], missing=any(w not in words for w in expected),
                           extra=any(w not in expected for w in words),
                           reordered=sorted(words) == sorted(expected) and words != expected,
                           bash=part.get("tool") == "bash", completed=state.get("status") == "completed",
                           error=state.get("status") == "error", exact=command == COMMAND,
                           whitespace=isinstance(command, str) and command.split() == COMMAND.split(),
                           period=command == COMMAND + "."))
    return result
