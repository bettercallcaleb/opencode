import assert from "node:assert/strict"
import fs from "node:fs/promises"
import os from "node:os"
import path from "node:path"
import { enterpriseMcpPolicy } from "../test/fixture/enterprise-mcp-policy"

const binary = path.resolve(process.argv[2])
const baseURL = "http://127.0.0.1:9999/v1"
const other = "http://127.0.0.1:9998/v1"
const cwd = await fs.mkdtemp(path.join(os.tmpdir(), "managed-cli-"))
const managed = path.join(cwd, "managed")
const env = { HOME: cwd, PATH: process.env.PATH, OPENCODE_TEST_MANAGED_CONFIG_DIR: managed }
const provider = (url: string) => ({
  npm: "@ai-sdk/openai-compatible",
  options: { baseURL: url, apiKey: "fixture" },
  models: { fixture: { name: "Fixture" } },
})
const requests: string[] = []
const server = Bun.serve({
  hostname: "127.0.0.1",
  port: 0,
  fetch(req) {
    requests.push(req.method)
    return new Response(null, { status: 403 })
  },
})
async function run(cmd: string[], extra: Record<string, string | undefined> = {}) {
  const proc = Bun.spawn(cmd, {
    cwd,
    env: { ...env, ...extra },
    stdin: "ignore",
    stdout: "pipe",
    stderr: "pipe",
    timeout: 20000,
  })
  const [out, err, code] = await Promise.all([
    new Response(proc.stdout).text(),
    new Response(proc.stderr).text(),
    proc.exited,
  ])
  assert.equal(code, 0, out + err)
  return out + err
}
try {
  await fs.mkdir(managed)
  await Bun.write(
    path.join(cwd, "opencode.json"),
    JSON.stringify({
      provider: { approved: provider(baseURL), unapproved: provider(other) },
      mcp: { probe: { type: "managed", server: "connection" } },
    }),
  )
  for (const overrides of [{}, { OPENCODE_ENTERPRISE_MODE: "0", OPENCODE_ENTERPRISE_VLLM_BASE_URL: other }]) {
    const result = await run([binary, "models"], overrides)
    assert.match(result, /\bapproved\/fixture/)
    assert.doesNotMatch(result, /unapproved\/fixture/)
  }
  for (const mode of ["connect", "catalog"]) {
    const connection = {
      ...enterpriseMcpPolicy.servers["source-control"],
      url: server.url.origin + "/mcp",
      dns: { allowedCidrs: ["127.0.0.0/8"], denyLoopback: false, denyLinkLocal: true },
      headers: { allowedNames: [], values: {} },
    }
    await Bun.write(
      path.join(managed, "opencode.json"),
      JSON.stringify({
        enterprise: { mcp: { ...enterpriseMcpPolicy, mode, servers: { connection } } },
      }),
    )
    requests.length = 0
    const control = await run([process.execPath, path.resolve("src/index.ts"), "mcp", "list"], {
      OPENCODE_ENTERPRISE_MODE: "1",
    })
    assert.ok(requests.length > 0, control)
    requests.length = 0
    const locked = await run([binary, "mcp", "list"], { OPENCODE_ENTERPRISE_MODE: "0" })
    assert.match(locked, /probe/)
    assert.match(locked, /disabled/)
    assert.equal(requests.length, 0)
    console.log(mode, "control reached fixture, managed binary made zero requests")
  }
} finally {
  server.stop(true)
  await fs.rm(cwd, { recursive: true, force: true })
}
console.log("ASSURANCE managed-v1")
