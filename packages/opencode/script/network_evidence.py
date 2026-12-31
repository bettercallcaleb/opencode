COMMAND = "cat sample.txt /proc/net/dev /proc/net/route"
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
    routes = rows[split + 1:]
    if not names or any(len(row.split()) != 11 for row in routes):
        return None
    return dict(interfaces=len(names), loopback="lo" in names, ipv4_routes=len(routes))


def isolated(observation):
    return observation == dict(interfaces=1, loopback=True, ipv4_routes=0)


def shell_evidence(parts):
    tools = [p for p in parts if p.get("type") == "tool" or "tool" in p]
    state = tools[0].get("state", {}) if len(tools) == 1 and tools[0].get("tool") == "bash" else {}
    metadata = state.get("metadata", {})
    exit_code = metadata.get("exit")
    truncated = metadata.get("truncated")
    return dict(tools=len(tools), completed=state.get("status") == "completed",
                command=state.get("input", {}).get("command") == COMMAND,
                exit=exit_code if type(exit_code) is int else None,
                truncated=truncated if type(truncated) is bool else None)


def successful(shell):
    return shell == dict(tools=1, completed=True, command=True, exit=0, truncated=False)
