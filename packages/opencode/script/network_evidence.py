import re

LOCAL_ROUTE = 0x80000000 | 0x00200000 | 0x0001
REJECT_ROUTE = 0x00200000 | 0x0200
COMMAND = "cat sample.txt /proc/net/dev /proc/net/route /proc/net/if_inet6 /proc/net/ipv6_route"
HEADERS = (
    "Inter-| Receive | Transmit",
    "face |bytes packets errs drop fifo frame compressed multicast|bytes packets errs drop fifo colls carrier compressed",
    "Iface Destination Gateway Flags RefCnt Use Metric Mask MTU Window IRTT",
)


def network(lines):
    rows = [" ".join(line.split()) for line in lines]
    if tuple(rows[:2]) != HEADERS[:2] or rows.count(HEADERS[2]) != 1:
        return None
    split = rows.index(HEADERS[2])
    names = set()
    for row in rows[2:split]:
        name, sep, values = row.partition(":")
        fields = values.split()
        if not sep or not name or name in names or len(fields) != 16:
            return None
        if not all(v.isascii() and v.isdecimal() and len(v) <= 20 and int(v) < 2**64 for v in fields):
            return None
        names.add(name)
    tail = [row.split() for row in rows[split + 1:]]
    ipv4 = 0
    while ipv4 < len(tail) and len(tail[ipv4]) == 11:
        ipv4 += 1
    addresses = local = rejected = unexpected = route_count = 0
    for fields in tail[ipv4:]:
        if len(fields) == 6 and not route_count:
            addr, index, prefix, scope, flags, device = fields
            if not re.fullmatch("[0-9a-f]{32}", addr) or not re.fullmatch("[0-9a-f]{2,8}", index):
                return None
            if not all(re.fullmatch("[0-9a-f]{2}", field) for field in (prefix, scope, flags)):
                return None
            addresses += 1
            if int(addr, 16) != 1 or prefix != "80" or scope != "10" or device != "lo":
                unexpected += 1
            continue
        if len(fields) != 10:
            return None
        route_count += 1
        widths = (32, 2, 32, 2, 32, 8, 8, 8, 8)
        if any(len(v) != w or not re.fullmatch("[0-9a-f]+", v) for v, w in zip(fields, widths)):
            return None
        dst, prefix, src, bits, gateway, metric, refs, uses, flags = [int(v, 16) for v in fields[:-1]]
        if src or bits or gateway or fields[-1] != "lo":
            unexpected += 1
        elif (dst, prefix, flags) == (1, 128, LOCAL_ROUTE):
            local += 1
        elif (dst, prefix, flags) == (0, 0, REJECT_ROUTE) and metric == 0xffffffff:
            rejected += 1
        else:
            unexpected += 1
    if not addresses or not route_count:
        return None
    return dict(interfaces=len(names), loopback="lo" in names, ipv4_routes=ipv4,
                ipv6_addresses=addresses, ipv6_local=local, ipv6_reject=rejected, ipv6_unexpected=unexpected)


def isolated(observation):
    return bool(observation and observation["interfaces"] == 1 and observation["loopback"]
                and observation["ipv4_routes"] == 0)


def ipv6_isolated(observation):
    return bool(observation and observation["ipv6_addresses"] == 1 and observation["ipv6_local"] == 1
                and observation["ipv6_unexpected"] == 0)


DENIAL = "The user has specified a rule which prevents you from using this specific tool call."
INVALID = "The bash tool was called with invalid arguments:"
WORKDIRS = ("default", "project", "other", "invalid")
SIGNALS = ("none", "unknown", "policy", "invalid", "timeout")


def outcome(shell):
    if shell["tools"] != 1:
        return "INCONCLUSIVE"
    code = shell["exit"]
    if not shell["completed"]:
        if code is None:
            return {"policy": "POLICY_DENIED", "invalid": "INPUT_INVALID"}.get(shell["signal"], "INCONCLUSIVE")
        return "INCONCLUSIVE"
    if shell["signal"] == "timeout" and code is None:
        return "TIMEOUT"
    if shell["signal"] != "none" or type(code) is not int:
        return "INCONCLUSIVE"
    return "SUCCESS" if code == 0 else "PROCESS_FAILED"


def shell_evidence(parts):
    tools = [p for p in parts if p.get("type") == "tool" or "tool" in p]
    state = tools[0].get("state", {}) if len(tools) == 1 and tools[0].get("tool") == "bash" else {}
    metadata = state.get("metadata") or {}
    args = state.get("input")
    args = args if isinstance(args, dict) else {}
    cwd = args.get("workdir")
    category = "default" if cwd is None else "project" if cwd in (".", "/tmp/project") else "other" if isinstance(cwd, str) else "invalid"
    exit_code = metadata.get("exit")
    truncated = metadata.get("truncated")
    signal = "none"
    if state.get("status") == "error":
        error = str(state.get("error", ""))
        signal = "unknown"
        if error.startswith(DENIAL):
            signal = "policy"
        elif error.startswith((INVALID, "Invalid timeout value:")):
            signal = "invalid"
    elif "exit" in metadata and exit_code is None and re.search(
        r"<shell_metadata>\nshell tool terminated command after exceeding timeout [0-9]+ ms\.[^\n]*\n</shell_metadata>\Z",
        state.get("output") or "",
    ):
        signal = "timeout"
    data = dict(tools=len(tools), completed=state.get("status") == "completed",
                command=args.get("command") == COMMAND, workdir=category, signal=signal,
                exit=exit_code if type(exit_code) is int else None,
                truncated=truncated if type(truncated) is bool else None)
    return dict(data, outcome=outcome(data))


def successful(shell):
    return (outcome(shell) == "SUCCESS" and shell["command"] and shell["truncated"] is False
            and shell["workdir"] in ("default", "project"))
