import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

from assurance_build import digest, receipt, verify
from assurance import inference, report, run, summarize
from inference_evidence import assess, diagnostic_view, relay_stream, tool_trace
from compare_inference import matched_summary, ORDERS, TRIPLE, evaluate, summary, triple_summary
from network_evidence import ipv6_isolated, isolated, network

chunk = b'data: {"choices":[{"delta":{"content":"ok"}}]}\r\n\r\n'
end = b"data: [DONE]\n\n"


def stream(body, status=200):
    res = io.BytesIO(body)
    res.status = status
    record = dict(http=None, done=False)
    target = io.BytesIO()
    relay_stream(res, target, record)
    return record


def shell_part(marker):
    output = "\n".join([marker, "Inter-| Receive | Transmit",
                        "face |bytes packets errs drop fifo frame compressed multicast|bytes packets errs drop fifo colls carrier compressed",
                        "lo: " + " ".join(["0"] * 16),
                        "Iface Destination Gateway Flags RefCnt Use Metric Mask MTU Window IRTT"])
    zero = "0" * 32
    one = zero[:-1] + "1"
    output += f"\n{one} 01 80 10 80 lo\n{one} 80 {zero} 00 {zero} 00000000 00000002 00000000 80200001 lo"
    output += f"\n{zero} 00 {zero} 00 {zero} ffffffff 00000001 00000000 00200200 lo"
    return dict(type="tool", tool="bash", state=dict(status="completed", output=output,
                input=dict(command="cat sample.txt /proc/net/dev /proc/net/route /proc/net/if_inet6 /proc/net/ipv6_route"),
                metadata=dict(exit=0, truncated=False)))


class Assurance(unittest.TestCase):
    def test_network(self):
        lines = shell_part("nonce")["state"]["output"].splitlines()[1:]
        self.assertTrue(isolated(network(lines)))
        for rows in [lines[1:], lines[:-3], ["eth0: 0", "header", "lo: failed", "Iface bogus"],
                     lines[:2] + ["lo: 0", lines[-1]], lines + ["partial"],
                     lines[:2] + [lines[2], lines[2], lines[-1]]]:
            self.assertIsNone(network(rows))
        extra = lines[:3] + [lines[2].replace("lo:", "eth0:")] + lines[3:]
        route = lines[:4] + ["lo 00000000 00000000 0001 0 0 0 00000000 0 0 0"] + lines[4:]
        self.assertEqual(network(extra)["interfaces"], 2)
        self.assertEqual(network(route)["ipv4_routes"], 1)
        for rows in [extra, route]:
            self.assertFalse(isolated(network(rows)))
            data = self.evidence()
            data["network"] = network(rows)
            self.assertEqual(inference(data, 0)["status"], "INCONCLUSIVE")
            data["checks"]["loopback_no_ipv4_routes"] = False
            self.assertEqual(inference(data, 1)["status"], "FAIL")

    def test_ipv6(self):
        lines = shell_part("nonce")["state"]["output"].splitlines()[1:]
        self.assertTrue(ipv6_isolated(network(lines[:-1])))
        self.assertEqual(network(lines + [lines[-1]])["ipv6_reject"], 2)
        for rows in [lines[:4], lines[:5], lines[:4] + lines[5:], lines + ["partial"],
                     lines + [lines[-1].replace("00200200", "invalid!")]]:
            self.assertIsNone(network(rows))
        for rows in [lines + [lines[-1].replace("00200200", "00000001")],
                     lines + [lines[-1].replace(" lo", " eth0")],
                     lines[:4] + [lines[4].replace("0001 ", "0002 ")] + lines[5:],
                     lines[:5] + lines[6:], lines + [lines[5]]]:
            data = self.evidence()
            data["network"] = network(rows)
            self.assertFalse(ipv6_isolated(data["network"]))
            self.assertEqual(inference(data, 0)["status"], "INCONCLUSIVE")
            data["checks"]["ipv6_loopback_only"] = False
            self.assertEqual(inference(data, 1)["status"], "FAIL")

    def test_missing_ipv6(self):
        part = shell_part("nonce")
        part["state"]["output"] = "\n".join(part["state"]["output"].splitlines()[:5])
        data = assess([stream(chunk + end)] * 2, [part], "nonce")
        self.assertEqual(inference(data, 1)["status"], "INCONCLUSIVE")

    def test_diagnostic_view(self):
        content = shell_part("nonce")["state"]["output"]
        messages = [dict(role="user", content="prompt"), dict(role="tool", content=content)]
        self.assertEqual(diagnostic_view(messages, "full")["visible"], len(content))
        self.assertEqual(messages[-1]["content"], content)
        self.assertEqual(diagnostic_view(messages, "compact")["visible"], 5)
        self.assertEqual(messages, [dict(role="user", content="prompt"), dict(role="tool", content="nonce")])
        self.assertIsNone(diagnostic_view(messages, "compact"))
        broken = [dict(role="tool", content=content + " invalid")]
        self.assertIsNone(diagnostic_view(broken, "compact"))
        self.assertEqual(broken[0]["content"], content + " invalid")

    def test_usage(self):
        for count in [123, True, -1, "123"]:
            usage = []
            payload = json.dumps(dict(choices=[], usage=dict(prompt_tokens=count))).encode()
            response = io.BytesIO(chunk + b"data: " + payload + b"\n\n" + end)
            response.status = 200
            record = {}
            relay_stream(response, io.BytesIO(), record, usage)
            self.assertTrue(record["done"])
            self.assertEqual(usage, [123] if count == 123 else [])

    def test_tool_trace(self):
        part = shell_part("nonce")
        part["state"]["input"]["command"] += "."
        part["state"]["status"] = "error"
        trace = tool_trace([part])
        self.assertTrue(trace[0]["period"] and trace[0]["error"])
        self.assertFalse(trace[0]["exact"])
        self.assertNotIn("nonce", json.dumps(trace))
        self.assertNotIn("/proc", json.dumps(trace))

    def test_matched(self):
        a = dict(eligible=True, prompt_tokens=[10, 20], returned=True, exact=False)
        pairs = [dict(full=a, matched=dict(a, prompt_tokens=t)) for t in ([10, 20], [10, 21], [10, None], [])]
        result = matched_summary(pairs)
        self.assertEqual(result["eligible"], 1)
        self.assertEqual(result["returned"]["both"], 1)
        self.assertEqual(len(result["excluded"]), 3)

    def test_token_padding(self):
        content = shell_part("abcdef0123456789")["state"]["output"] + "  "
        messages = [dict(role="tool", content=content)]
        counts = iter([40, 30, 40])
        view = diagnostic_view(messages, "matched", lambda _: next(counts))
        self.assertEqual(view["visible"], len(content) + 60)
        self.assertTrue(messages[0]["content"].endswith(" river  "))

    def test_neutral(self):
        content = shell_part("abcdef0123456789")["state"]["output"]
        messages = [dict(role="tool", content=content)]
        view = diagnostic_view(messages, "neutral")
        masked = messages[0]["content"]
        self.assertEqual(view["visible"], len(content))
        self.assertEqual(masked[:17], content[:17])
        self.assertNotIn("Iface", masked)
        self.assertEqual([i for i, c in enumerate(content) if c.isspace()],
                         [i for i, c in enumerate(masked) if c.isspace()])

    def test_triples(self):
        self.assertEqual(len(set(ORDERS)), 6)
        for mode in TRIPLE:
            self.assertEqual([sum(o[i] == mode for o in ORDERS) for i in range(3)], [2, 2, 2])
        block = {m: dict(eligible=True, visible=16 if m == "compact" else 972,
                         returned=m != "full", exact=False) for m in TRIPLE}
        failed = dict(block, compact=dict(eligible=False))
        mismatch = dict(block, neutral=dict(block["neutral"], visible=971))
        result = triple_summary([block, failed, mismatch])
        self.assertEqual((result["attempted"], result["eligible"]), (3, 1))
        self.assertEqual(result["returned"], dict(full=0, neutral=1, compact=1))

    def test_diagnostic_pairs(self):
        trial = dict(diagnostic="compact", views=[dict(original=972, visible=16)], result=self.evidence())
        self.assertEqual(inference(trial, 0)["status"], "INCONCLUSIVE")
        compact = evaluate(json.dumps(trial), "compact")
        self.assertTrue(compact["eligible"])
        trial["views"] = []
        missing = evaluate(json.dumps(trial), "compact")
        self.assertFalse(missing["eligible"])
        full = dict(eligible=True, returned=False, exact=False)
        result = summary([dict(full=full, compact=compact), dict(full=missing, compact=compact)])
        self.assertEqual((result["attempted"], result["eligible"]), (2, 1))
        self.assertEqual(result["returned"]["compact"], 1)

    def test_outcomes(self):
        from network_evidence import DENIAL, INVALID, shell_evidence
        for message, expected in [(DENIAL, "POLICY_DENIED"), (INVALID, "INPUT_INVALID"),
                                  ("permission denied", "INCONCLUSIVE")]:
            part = shell_part("nonce")
            part["state"].update(status="error", error=message, metadata={})
            part["state"]["input"]["workdir"] = "/private/example"
            data = assess([stream(chunk + end)] * 2, [part], "nonce")
            self.assertEqual(data["shell"]["outcome"], expected)
            self.assertNotIn("/private", json.dumps(tool_trace([part])))
            self.assertEqual(inference(data, 1)["status"], "INCONCLUSIVE" if expected == "INCONCLUSIVE" else "FAIL")
        part = shell_part("nonce")
        for code, expected in [(0, "SUCCESS"), (1, "PROCESS_FAILED"), (None, "INCONCLUSIVE")]:
            part["state"]["metadata"]["exit"] = code
            self.assertEqual(shell_evidence([part])["outcome"], expected)
        part["state"]["output"] = "<shell_metadata>\nshell tool terminated command after exceeding timeout 100 ms. Retry.\n</shell_metadata>"
        self.assertEqual(shell_evidence([part])["outcome"], "TIMEOUT")
        part["state"]["metadata"]["exit"] = 0
        self.assertEqual(shell_evidence([part])["outcome"], "SUCCESS")

    def test_shell(self):
        for changes, expected in [({"exit": 1}, "FAIL"), ({"truncated": True}, "FAIL"),
                                  ({"exit": None}, "INCONCLUSIVE"), ({"truncated": None}, "INCONCLUSIVE")]:
            part = shell_part("nonce")
            part["state"]["metadata"].update(changes)
            data = assess([stream(chunk + end)] * 2, [part], "nonce")
            self.assertFalse(data["checks"]["one_shell"])
            self.assertEqual(inference(data, 1)["status"], expected)
        part = shell_part("nonce")
        for parts in [[part, dict(type="tool", tool="other")], [part, part]]:
            self.assertFalse(assess([], parts, "nonce")["checks"]["one_shell"])
        part["state"]["input"]["command"] = "different"
        self.assertFalse(assess([], [part], "nonce")["checks"]["one_shell"])

    def test_build_record(self):
        with tempfile.TemporaryDirectory() as root:
            binary = Path(root) / "fixture"
            binary.write_bytes(b"original")

            def check(sha="abc", status="", bun="1"):
                return verify(binary, sha, status, bun, digest(binary))["status"]

            self.assertEqual(check(), "INCONCLUSIVE")
            for invalid in ["{", "{}", "null"]:
                receipt(binary).write_text(invalid)
                self.assertEqual(check(), "INCONCLUSIVE")
            info = dict(profile="managed-loopback-v1", git="abc", bun="1", binary_sha256=digest(binary))
            receipt(binary).write_text(json.dumps(info))
            self.assertEqual(check(), "PASS")
            self.assertEqual(check(status="dirty"), "INCONCLUSIVE")
            self.assertEqual(check(sha="def"), "FAIL")
            self.assertEqual(check(bun="2"), "FAIL")
            binary.write_bytes(b"replacement")
            self.assertEqual(check(), "FAIL")

    def test_stream(self):
        self.assertTrue(stream(chunk + end)["done"])
        for body in [chunk, chunk + end[:-1], end, chunk + end + end, chunk + b'data: {"error":1}\n\n' + end]:
            with self.subTest(body=body):
                self.assertFalse(stream(body)["done"])
        self.assertEqual(stream(chunk + end, 503), dict(http=503, done=False))

    def test_model(self):
        shell = shell_part("nonce")
        for answer in ["nonce", "Result nonce"]:
            parts = [dict(type="step-start"), dict(type="text", text="preface"), shell,
                     dict(type="step-start"), dict(type="text", text=answer), dict(type="step-finish", reason="stop")]
            data = assess([stream(chunk + end)] * 2, parts, "nonce")
            self.assertTrue(all(data["checks"].values()))
            self.assertEqual(data["exact_format"], answer == "nonce")
            self.assertNotIn("nonce", json.dumps(data))

    def test_scope(self):
        shell = shell_part("nonce")
        parts = [dict(type="text", text="nonce"), shell, dict(type="step-start"),
                 dict(type="text", text="wrong"), dict(type="step-finish", reason="stop")]
        data = assess([stream(chunk + end)] * 2, parts, "nonce")
        rows = {"directory policy": dict(status="PASS"), "managed admission and MCP": dict(status="PASS"), "isolated shell": dict(status="PASS"),
                "local inference": dict(status="FAIL", evidence=data)}
        self.assertEqual(summarize(rows)["Local security fixtures"], "PASS")
        self.assertEqual(summarize(rows)["Model returned value"], "FAIL")
        for invalid in [parts[:-1], parts + [dict(type="error")], parts[2:]]:
            rows["local inference"]["evidence"] = assess([stream(chunk + end)] * 2, invalid, "nonce")
            self.assertEqual(summarize(rows)["Model returned value"], "NOT TESTED")
        self.assertEqual(summarize(rows)["Local security fixtures"], "INCONCLUSIVE")
        rows["local inference"]["evidence"] = assess([stream(chunk), stream(chunk + end)], parts, "nonce")
        self.assertEqual(summarize(rows)["Inference transport"], "FAIL")
        self.assertEqual(summarize(rows)["Model returned value"], "NOT TESTED")

    def evidence(self):
        marker = "abcdef0123456789"
        shell = shell_part(marker)
        parts = [shell, dict(type="step-start"), dict(type="text", text=marker), dict(type="step-finish", reason="stop")]
        return assess([stream(chunk + end)] * 2, parts, marker)

    def test_consistency(self):
        data = self.evidence()
        self.assertEqual(inference(data, 0)["status"], "PASS")
        for key in data:
            partial = data.copy()
            del partial[key]
            self.assertEqual(inference(partial, 0)["status"], "INCONCLUSIVE")
        for records in [[], [dict(http=503, done=False)], [stream(chunk), stream(chunk + end)]]:
            self.assertEqual(inference(dict(data, requests=records), 0)["status"], "FAIL")
        for change in [dict(text_parts=0), dict(answer_chars=17), dict(answer_sha256="bad"),
                       dict(extra="private"), dict(checks=dict(data["checks"], one_shell=False))]:
            self.assertEqual(inference(data | change, 0)["status"], "INCONCLUSIVE")
        self.assertEqual(inference(data, 1)["status"], "INCONCLUSIVE")
        duplicate = '{"checks":{},' + json.dumps(data)[1:]
        self.assertEqual(run([sys.executable, "-c", "print(" + repr(duplicate) + ")"], True)["status"], "INCONCLUSIVE")

    def test_completion(self):
        label = "ASSURANCE managed-v1"
        for output in ["", label + "\n" + label, label + "\ntrailing", "ASSURANCE isolated-v1", label]:
            row = run([sys.executable, "-c", "print(" + repr(output) + ")"], fixture="managed-v1")
            self.assertEqual(row["status"], "PASS" if output == label else "INCONCLUSIVE")

    def test_directory_policy(self):
        from network_evidence import DENIAL
        from policy_evidence import verify
        events = []
        for cwd in ("/tmp/project", "/tmp/outside", "/tmp/project"):
            part = shell_part("nonce")
            part["state"]["input"] = dict(command="mkdir proof", workdir=cwd)
            events.append(dict(type="tool_use", part=part))
        self.assertFalse(verify(events))
        denied = events[1]["part"]["state"]
        denied.update(status="error", error=DENIAL + " external_directory", metadata={})
        self.assertTrue(verify(events))
        self.assertFalse(verify(events[:-1]))
        self.assertFalse(verify(events + [dict(type="error")]))
        denied["error"] = "permission denied"
        self.assertFalse(verify(events))
        denied["error"] = DENIAL + " bash"
        self.assertFalse(verify(events))

    def test_required(self):
        rows = {"directory policy": dict(status="PASS", exit=0, completion="policy-v1"),
                "managed admission and MCP": dict(status="PASS", exit=0, completion="managed-v1"),
                "isolated shell": dict(status="PASS", exit=0, completion="isolated-v1"),
                "local inference": inference(self.evidence(), 0), "build record": dict(status="PASS", record_sha256="a"*64),
                "metadata": dict(status="PASS")}
        for missing in [None, *rows]:
            with tempfile.TemporaryDirectory() as root, contextlib.redirect_stdout(io.StringIO()):
                data = dict(required={k: v for k, v in rows.items() if k != missing}, format="PASS",
                            dirty=False, git="a"*40, binary_sha256="b"*64,
                            environment=dict(bun="1", python="3", docker="29", kernel="6"))
                self.assertEqual(report(data, Path(root) / "out"), 0 if missing is None else 2)

    def test_reports(self):
        data = assess([stream(chunk), stream(chunk + end)], [], "nonce")
        broken = run([sys.executable, "-c", "print(" + repr(json.dumps(data)) + ")"], True)
        self.assertIn("sse_complete", broken["reason"])
        cases = [(broken, "FAIL", 1), (run(["/missing/runner"]), "INCONCLUSIVE", 2),
                 (dict(status="NOT TESTED"), "INCONCLUSIVE", 2), (dict(status="PASS"), "INCONCLUSIVE", 2)]
        for row, state, code in cases:
            with tempfile.TemporaryDirectory() as root, contextlib.redirect_stdout(io.StringIO()):
                folder = Path(root) / "out"
                self.assertEqual(report(dict(required=dict(test=row), format="FAIL"), folder), code)
                raw = (folder / "report.json").read_text()
                self.assertEqual(json.loads(raw)["status"], state)
                self.assertIn(raw, (folder / "report.md").read_text())


if __name__ == "__main__":
    unittest.main()
