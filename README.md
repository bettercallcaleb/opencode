![OpenCode Enterprise — managed CLI for controlled inference](docs/enterprise/cover.svg)

[Build guide](docs/enterprise/managed-cli.md) · [Acceptance tests](#what-the-tests-observed) · [Engineering history](https://github.com/bettercallcaleb/opencode/commits/enterprise/bootstrap/) · [简体中文](README.zh.md)

# OpenCode Enterprise

**Give a coding agent a shell. Can you still account for where its traffic goes?**

This independent fork builds a managed OpenCode CLI for teams that run their own inference infrastructure. The build pins one inference base URL. The deployment controls network access for the CLI and every process it starts. Three executable tests check how those controls interact.

**Status** · Linux x64 engineering preview · Bun 1.3.14 · [MIT](LICENSE)

## One agent, two enforcement points

The managed binary decides which model provider it will use. A shell command runs outside that provider code, so the Linux test also puts the agent and its children in a network namespace with only loopback.

```mermaid
flowchart TB
    subgraph isolated["Docker · loopback only"]
        A["Managed CLI"] -->|"executes"| B["Shell child"]
        B -->|"tool output"| A
        A -->|"streaming HTTP"| C["Local relay"]
    end
    C -->|"Unix socket"| D["Host gateway"]
    D -->|"adds API key"| E["llama.cpp · Qwen3-4B"]
```

The API key stays on the host. The relay container alone mounts the socket directory. **Any process sharing the loopback namespace can reach the relay.** A deployment that needs per-process authorization must enforce it separately.

## What changes in the managed binary

| Decision                    | Behavior                                                                                                                                           | Implementation                                                                                                 |
| --------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------- |
| Where inference goes        | A missing or invalid endpoint stops the build. Changing the approved URL requires a rebuild.                                                       | [Build](packages/opencode/script/build.ts) · [URL policy](packages/core/src/provider/enterprise.ts)            |
| Who selects enterprise mode | The compiled endpoint activates enterprise mode even when the runtime flag is set to `0`.                                                          | [Flags](packages/core/src/flag/flag.ts)                                                                        |
| Whether MCP can connect     | Configured servers are marked disabled before connection or catalog discovery begins.                                                              | [MCP initialization](packages/opencode/src/mcp/index.ts)                                                       |
| How long to keep retrying   | Each enterprise session retry cycle allows two retries. A requested delay above 10 seconds ends the cycle. This does not bound total request time. | [Retry policy](packages/opencode/src/session/retry.ts) · [Tests](packages/opencode/test/session/retry.test.ts) |

## What the tests observed

[Source snapshot](https://github.com/bettercallcaleb/opencode/tree/4444c1cc97e9b3465c7b8d50e40858ab371bc4e5) · Linux x64 · RTX 3060 · Qwen3-4B Q4_K_M · 16,384-token context

| Check                                                                    | Observation                                                                                                                                                                                   |
| ------------------------------------------------------------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| [Provider admission and MCP](packages/opencode/script/verify-managed.ts) | Only the approved fixture model appeared under conflicting settings. The development CLI reached the test server in both MCP modes. The managed binary sent **zero requests** to that server. |
| [Shell isolation](packages/opencode/script/verify-isolated.sh)           | A scripted streaming response invoked the real shell. The child reported **one interface** (`lo`), **zero IPv4 routes** and the same network namespace as the fixture.                        |
| [Live inference](packages/opencode/script/verify-local-inference.py)     | **3 of 4 runs passed** with a real model. Each pass required two successful streams, one completed shell call, the expected network state and the random file value in the answer.            |

The live test writes a fresh random value before each run. The model must retrieve it through the shell. The first run failed a combined reply and stream-count check, so the cause remains unresolved. All three repeats passed. Only one returned the value without extra text. This small sample demonstrates the integration and its variability.

## Build and verify

From a trusted checkout with Bun 1.3.14 and workspace dependencies installed, build the local test artifact. The example address is for the acceptance fixtures.

```bash
cd packages/opencode
OPENCODE_CHANNEL=enterprise \
OPENCODE_ENTERPRISE_VLLM_BASE_URL=http://127.0.0.1:9999/v1 \
bun script/build.ts --enterprise --single --skip-install
```

Use the executable path printed by the build smoke test. The first check needs no GPU.

```bash
read -r -p "Managed CLI path: " BINARY_PATH
bun script/verify-managed.ts "$BINARY_PATH"
```

For the two Docker tests, follow the [image and local inference prerequisites](docs/enterprise/managed-cli.md). Both tests use disposable workspaces.

```bash
bash script/verify-isolated.sh "$BINARY_PATH"
python3 script/verify-local-inference.py "$BINARY_PATH"
```

## Deployment boundary

The operator approves the URL and distributes the binary. URL validation cannot establish who owns a destination. Keep secrets out of the compiled URL. Running the executable directly leaves shell networking under host policy.

The tests above cover a local inference topology. Remote vLLM routing, enterprise DNS policy and production authorization still require deployment-specific verification. The [runtime egress audit](docs/enterprise/runtime-egress-audit.md) records the original design and its limitations.

---

Maintained by [Caleb Gong](https://github.com/bettercallcaleb). This independent fork is built on [OpenCode](https://github.com/anomalyco/opencode) and has no affiliation with the upstream team. The upstream team does not build or endorse this edition.
