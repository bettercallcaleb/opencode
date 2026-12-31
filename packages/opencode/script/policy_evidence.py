import json
import sys

from network_evidence import shell_evidence


def verify(events):
    tools = [e["part"] for e in events if e.get("type") == "tool_use"]
    if len(tools) != 3 or any(e.get("type") == "error" for e in events):
        return False
    for index, part in enumerate(tools):
        denied = index == 1
        state = part["state"]
        args = state["input"]
        cwd = "/tmp/outside" if denied else "/tmp/project"
        if part.get("tool") != "bash" or args.get("command") != "mkdir proof" or args.get("workdir") != cwd:
            return False
        if shell_evidence([part])["outcome"] != ("POLICY_DENIED" if denied else "SUCCESS"):
            return False
        if denied and "external_directory" not in state.get("error", ""):
            return False
    return True


if __name__ == "__main__":
    sys.exit(0 if verify([json.loads(line) for line in sys.stdin]) else 42)
