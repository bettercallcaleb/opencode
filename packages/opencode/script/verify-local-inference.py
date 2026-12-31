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
completed = []


class Gateway(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        if self.path != "/v1/chat/completions" or not 0 < length <= 1048576:
            return self.send_error(403)
        body = self.rfile.read(length)
        data = json.loads(body)
        if data.get("model") != "qwen3-4b" or data.get("stream") is not True:
            return self.send_error(403)
        conn = http.client.HTTPConnection("127.0.0.1", 9999, timeout=60)
        try:
            conn.request("POST", self.path, body, {"Content-Type": "application/json", "Authorization": "Bearer " + key})
            res = conn.getresponse()
            if res.status != 200:
                return self.send_error(502)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            while chunk := res.read1(65536):
                self.wfile.write(chunk)
            completed.append(res.status)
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
            marker = secrets.token_hex(8)
            cmd = """set -eu
mkdir /tmp/home /tmp/project
cd /tmp/project
echo MARKER >sample.txt
cat >opencode.json <<'JSON'
{"provider":{"vllm":{"npm":"@ai-sdk/openai-compatible","name":"Internal","options":{"baseURL":"http://127.0.0.1:9999/v1","apiKey":"fixture"},"models":{"qwen3-4b":{"name":"Qwen3 4B","limit":{"context":16384,"output":1024}}}}},"model":"vllm/qwen3-4b","agent":{"title":{"disable":true}},"permission":{"*":"deny","bash":{"*":"deny","cat sample.txt /proc/net/dev /proc/net/route":"allow"},"external_directory":{"/proc/net/*":"allow"}}}
JSON
timeout -k 2 80 /opt/cli run --format json -m vllm/qwen3-4b 'Use bash once with the exact command: cat sample.txt /proc/net/dev /proc/net/route . Do not include the period in the command. Reply with only the first line of the output.' </dev/null
"""
            result = docker("run", "--rm", "-i", *flags, "--user=65534:65534", "--network=container:" + sidecar,
                            "-v", str(binary) + ":/opt/cli:ro", "--entrypoint=/bin/bash", "-e", "HOME=/tmp/home",
                            "-e", "OPENCODE_ENTERPRISE_MODE=0", runtime, "-eu", stdin=cmd.replace("MARKER", marker))
            parts = [json.loads(line).get("part", {}) for line in result.splitlines()]
            tools = [p["state"] for p in parts if p.get("tool") == "bash"]
            if len(tools) != 1 or tools[0]["status"] != "completed":
                sys.exit("Expected one completed shell call")
            out = tools[0]["output"].strip().splitlines()
            if out[0] != marker or len(out) != 5 or not out[3].strip().startswith("lo:") or not out[4].startswith("Iface"):
                sys.exit("Unexpected shell output or network state")
            answer = "".join(p.get("text", "") for p in parts).strip()
            if marker not in answer or completed != [200, 200]:
                sys.exit("Model reply or stream count mismatch")
            print("PASS: two Qwen streams, one shell call, loopback only, no IPv4 routes, random value returned")
            print("Exact format:", answer == marker)
        finally:
            docker("rm", "-f", sidecar)
            server.shutdown()
