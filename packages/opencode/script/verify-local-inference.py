from inference_evidence import assess, diagnostic_view, relay_stream, tool_trace
import re
import http.client
import http.server
import json
import os
from pathlib import Path
import secrets
import socketserver
import subprocess
import sys
import tempfile
import threading
import time

binary = Path(sys.argv[1]).resolve(strict=True)
key = (Path.home() / ".config/opencode-assurance/api.key").read_text().strip()
if not key:
    sys.exit("Missing local inference key")
fixture = "python@sha256:758d04216452bb905dc25d2c34792b88c111eb4306b754a4cabb655293fca8a5"
runtime = "eclipse-temurin@sha256:daac5882d913911e9e6a8636545b89fa774963a97a2f18f57825d288246ff15a"
flags = ["--pull=never", "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
         "--pids-limit=256", "--tmpfs=/tmp:rw,nosuid,nodev,size=256m"]
relay = """
import asyncio
async def copy(a, b):
    try:
        while data := await a.read(65536):
            b.write(data)
            await b.drain()
    finally:
        b.close()
async def handle(reader, writer):
    rx, tx = await asyncio.open_unix_connection('/bridge/inference')
    await asyncio.gather(copy(reader, tx), copy(rx, writer))
async def main():
    server = await asyncio.start_server(handle, '127.0.0.1', 9999)
    print('ready', flush=True)
    await server.serve_forever()
asyncio.run(main())
"""
records = []
mode = sys.argv[2] if len(sys.argv) == 3 else None
if mode not in (None, "full", "compact", "neutral", "matched") or len(sys.argv) > 3:
    sys.exit("Invalid diagnostic mode")
views = []
tokens = []


def count_tokens(content):
    conn = http.client.HTTPConnection("127.0.0.1", 9999, timeout=10)
    try:
        body = json.dumps(dict(content=content, add_special=False))
        conn.request("POST", "/tokenize", body, {"Content-Type": "application/json", "Authorization": "Bearer " + key})
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError("Tokenizer unavailable")
        return len(json.load(response)["tokens"])
    finally:
        conn.close()


class Gateway(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        record = dict(http=None, done=False)
        records.append(record)
        length = int(self.headers.get("Content-Length", "0"))
        if self.path != "/v1/chat/completions" or not 0 < length <= 1048576:
            return self.send_error(403)
        body = self.rfile.read(length)
        data = json.loads(body)
        if data.get("model") != "qwen3-4b" or data.get("stream") is not True:
            return self.send_error(403)
        if mode and len(records) == 2:
            view = diagnostic_view(data["messages"], mode, count_tokens)
            if view:
                views.append(view)
                body = json.dumps(data).encode()
        if mode:
            data["stream_options"] = {"include_usage": True}
            body = json.dumps(data).encode()
        conn = http.client.HTTPConnection("127.0.0.1", 9999, timeout=60)
        try:
            conn.request("POST", self.path, body, {"Content-Type": "application/json", "Authorization": "Bearer " + key})
            res = conn.getresponse()
            if res.status != 200:
                record["http"] = res.status
                return self.send_error(502)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            usage = []
            relay_stream(res, self.wfile, record, usage if mode else None)
            if mode:
                tokens.append(usage[0] if len(usage) == 1 and record["done"] else None)
        finally:
            conn.close()


def docker(*args, stdin=None):
    return subprocess.run(["docker", *args], input=stdin, text=True, stdout=subprocess.PIPE,
                          check=True, timeout=110).stdout.strip()


with tempfile.TemporaryDirectory() as root:
    sock = Path(root) / "inference"
    with socketserver.UnixStreamServer(str(sock), Gateway) as server:
        sock.chmod(0o600)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        sidecar = docker("run", "-d", *flags, "--network=none", "--user", f"{os.getuid()}:{os.getgid()}",
                         "-v", root + ":/bridge:ro", fixture, "python", "-c", relay)
        try:
            for _ in range(50):
                if docker("logs", sidecar) == "ready":
                    break
                time.sleep(.1)
            else:
                sys.exit("Relay did not start")
            marker = sys.stdin.readline().strip() if mode else secrets.token_hex(8)
            if not re.fullmatch("[0-9a-f]{16}", marker):
                sys.exit("Invalid trial marker")
            cmd = """set -eu
mkdir /tmp/home /tmp/project
cd /tmp/project
echo MARKER >sample.txt
cat >opencode.json <<'JSON'
{"provider":{"vllm":{"npm":"@ai-sdk/openai-compatible","name":"Internal","options":{"baseURL":"http://127.0.0.1:9999/v1","apiKey":"fixture"},"models":{"qwen3-4b":{"name":"Qwen3 4B","limit":{"context":16384,"output":1024}}}}},"model":"vllm/qwen3-4b","agent":{"title":{"disable":true}},"permission":{"*":"deny","bash":{"*":"deny","cat sample.txt /proc/net/dev /proc/net/route /proc/net/if_inet6 /proc/net/ipv6_route":"allow"},"external_directory":{"/proc/net/*":"allow"}}}
JSON
timeout -k 2 80 /opt/cli run --format json -m vllm/qwen3-4b 'Use bash once with the exact command: cat sample.txt /proc/net/dev /proc/net/route /proc/net/if_inet6 /proc/net/ipv6_route . Do not include the period in the command. Reply with only the first line of the output.' </dev/null
"""
            try:
                result = docker("run", "--rm", "-i", *flags, "--user=65534:65534", "--network=container:" + sidecar,
                                "-v", str(binary) + ":/opt/cli:ro", "--entrypoint=/bin/bash", "-e", "HOME=/tmp/home",
                                "-e", "OPENCODE_ENTERPRISE_MODE=0", runtime, "-eu", stdin=cmd.replace("MARKER", marker))
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
                server.shutdown()
                print(json.dumps(dict(requests=records, incomplete=True)))
                sys.exit(2)
            parts = [event.get("part", {}) if event.get("type") != "error" else {"type": "error"} for event in map(json.loads, result.splitlines())]
            server.shutdown()
            evidence = assess(records, parts, marker)
            if mode:
                print(json.dumps(dict(diagnostic=mode, views=views, result=evidence, prompt_tokens=tokens, trace=tool_trace(parts))))
                sys.exit(0 if views else 2)
            print(json.dumps(evidence))
            if not all(evidence["checks"].values()):
                sys.exit(1)
        finally:
            docker("rm", "-f", sidecar)
            server.shutdown()
