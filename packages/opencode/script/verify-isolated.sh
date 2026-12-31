#!/usr/bin/env bash
set -euo pipefail
binary=$(realpath "${1:?provide managed binary built for http://127.0.0.1:9999/v1}")
test -f "$binary"
fixture=python@sha256:758d04216452bb905dc25d2c34792b88c111eb4306b754a4cabb655293fca8a5
runtime=eclipse-temurin@sha256:daac5882d913911e9e6a8636545b89fa774963a97a2f18f57825d288246ff15a
flags=(--pull never --read-only --user 65534:65534 --cap-drop ALL --security-opt no-new-privileges --pids-limit 256 --tmpfs /tmp:rw,nosuid,nodev,size=256m)
code=$(cat "$(dirname "$0")/network_evidence.py" - <<'PY'
import http.server, json, os, socket, time
assert [name for _, name in socket.if_nameindex()] == ["lo"]
class Handler(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        assert self.path == "/v1/chat/completions"
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert data["model"] == "fixture" and data["stream"]
        tools = [item["function"]["name"] for item in data.get("tools", [])]
        outputs = [m["content"] for m in data["messages"] if m["role"] == "tool"]
        if not outputs:
            name = next(t for t in tools if t in ("bash", "shell"))
            command = "cat /proc/net/dev /proc/net/route /proc/net/if_inet6 /proc/net/ipv6_route; readlink /proc/self/ns/net"
            args = json.dumps(dict(command=command,description="Inspect local network namespace"))
            delta = dict(role="assistant",tool_calls=[dict(index=0,id="call_fixture",type="function",function=dict(name=name,arguments=args))])
            reason = "tool_calls"
            print("requested", name)
        else:
            out = outputs[-1]
            assert len(outputs) == 1 and isinstance(out, str)
            lines = out.strip().splitlines()
            assert lines and lines[-1] == os.readlink("/proc/self/ns/net")
            observation = network(lines[:-1])
            if observation is None:
                print("network evidence unavailable")
                self.send_error(503)
                return
            assert isolated(observation) and ipv6_isolated(observation)
            delta = dict(role="assistant",content="ISOLATED_OK")
            reason = "stop"
            print("verified child")
        self.send_response(200)
        self.send_header("Content-Type","text/event-stream")
        self.end_headers()
        for value,finish in ((delta,None),({},reason)):
            chunk = dict(id="chatcmpl-test",created=int(time.time()),object="chat.completion.chunk",model="fixture",choices=[dict(index=0,delta=value,finish_reason=finish)])
            self.wfile.write(("data: "+json.dumps(chunk)+"\n\n").encode())
        self.wfile.write(b"data: [DONE]\n\n")
server = http.server.HTTPServer(("127.0.0.1",9999), Handler)
print("ready")
server.serve_forever()
PY
)
server=$(docker run -d "${flags[@]}" --network none "$fixture" python -u -c "$code")
trap 'docker logs "$server" >&2 || true; docker rm -f "$server" >/dev/null' EXIT
for i in {1..50}; do
  if docker logs "$server" 2>&1 | grep -q '^ready'; then break; fi
  sleep .1
done
docker logs "$server" 2>&1 | grep -q '^ready'
result=$(docker run --rm -i "${flags[@]}" --network "container:$server" --mount "type=bind,src=$binary,dst=/opt/cli,readonly" --entrypoint /bin/bash -e HOME=/tmp/home -e OPENCODE_ENTERPRISE_MODE=0 "$runtime" -eu <<'SH'
mkdir /tmp/home /tmp/project
cd /tmp/project
cat >opencode.json <<'JSON'
{"permission":{"external_directory":{"/proc/net/*":"allow","/proc/self/ns/*":"allow"}},"provider":{"vllm":{"npm":"@ai-sdk/openai-compatible","name":"Internal","options":{"baseURL":"http://127.0.0.1:9999/v1","apiKey":"fixture"},"models":{"fixture":{"name":"Fixture"}}}},"model":"vllm/fixture","agent":{"title":{"disable":true}}}
JSON
timeout -k 2 30 /opt/cli run -m vllm/fixture 'Check network isolation' </dev/null
SH
)
printf '%s\n' "$result"
grep -q ISOLATED_OK <<<"$result" || exit 42
logs=$(docker logs "$server" 2>&1)
test "$(grep -c '^verified child' <<<"$logs")" -eq 1 || exit 42
test "$(grep -c '^requested ' <<<"$logs")" -eq 1 || exit 42
test "$(grep -c 'POST /v1/chat/completions HTTP/1.1" 200' <<<"$logs")" -eq 2 || exit 42
printf '%s\n' 'ASSURANCE isolated-v1'
