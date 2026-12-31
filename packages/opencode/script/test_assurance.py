import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

from assurance_build import digest, receipt, verify
from assurance import inference, report, run, summarize
from inference_evidence import assess, relay_stream

chunk = b'data: {"choices":[{"delta":{"content":"ok"}}]}\r\n\r\n'
end = b"data: [DONE]\n\n"


def stream(body, status=200):
    res = io.BytesIO(body)
    res.status = status
    record = dict(http=None, done=False)
    target = io.BytesIO()
    relay_stream(res, target, record)
    return record


class Assurance(unittest.TestCase):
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
        shell = dict(tool="bash", state=dict(status="completed", output="nonce\nheader\nheader\nlo: 0\nIface"))
        for answer in ["nonce", "Result nonce"]:
            parts = [dict(type="step-start"), dict(type="text", text="preface"), shell,
                     dict(type="step-start"), dict(type="text", text=answer), dict(type="step-finish", reason="stop")]
            data = assess([stream(chunk + end)] * 2, parts, "nonce")
            self.assertTrue(all(data["checks"].values()))
            self.assertEqual(data["exact_format"], answer == "nonce")
            self.assertNotIn("nonce", json.dumps(data))

    def test_scope(self):
        shell = dict(tool="bash", state=dict(status="completed", output="nonce\nheader\nheader\nlo: 0\nIface"))
        parts = [dict(type="text", text="nonce"), shell, dict(type="step-start"),
                 dict(type="text", text="wrong"), dict(type="step-finish", reason="stop")]
        data = assess([stream(chunk + end)] * 2, parts, "nonce")
        rows = {"managed admission and MCP": dict(status="PASS"), "isolated shell": dict(status="PASS"),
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
        shell = dict(tool="bash", state=dict(status="completed", output=marker + "\nheader\nheader\nlo: 0\nIface"))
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

    def test_required(self):
        rows = {"managed admission and MCP": dict(status="PASS", exit=0, completion="managed-v1"),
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
