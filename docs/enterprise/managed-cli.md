# Managed CLI

Build from a trusted checkout with installed dependencies. The operator supplies an approved HTTP(S) inference base URL at build time. The URL is embedded in the executable and must contain no secrets. URL validation does not determine whether a destination is internal. Use HTTPS for deployment and verify the address against the organization's deployment policy.

## Local acceptance test

Run in packages/opencode with Bun. The loopback endpoint below is for testing only.

```sh
OPENCODE_CHANNEL=enterprise OPENCODE_ENTERPRISE_VLLM_BASE_URL=http://127.0.0.1:9999/v1 bun script/build.ts --enterprise --single --skip-install
```

Use the exact executable path printed by the build smoke test.

```sh
bun script/verify-managed.ts "$BINARY_PATH"
```

The verifier checks model admission with missing and conflicting runtime settings. It runs a loopback MCP fixture with the development CLI as a positive control, then verifies that the managed binary reports disabled servers and sends no MCP requests in connect and catalog modes.

## Deployment scope

Distribute only the approved opencode-enterprise artifact. Record its digest and restrict binary replacement through the deployment platform. Changing the approved endpoint requires a rebuild. Missing or invalid build endpoints abort the managed build. Runtime environment overrides do not change the pinned endpoint or disable enterprise mode.

The regular build and source entry point remain configurable. The managed build skips the embedded web UI, model snapshot download and release upload. Shell commands and child processes still require independent network controls. This test does not establish host-wide containment.

## Linux x64 isolated shell acceptance test

From packages/opencode run `script/verify-isolated.sh "$BINARY_PATH"` with the loopback test build. Docker must have both image digests listed in the script available locally. The test never pulls images. Use a trusted binary and an isolated test host.

The mock inference server uses Docker network mode none. The CLI shares that network namespace and runs as a non-root user with a read-only root filesystem, temporary workspace, dropped capabilities and no host mounts except the read-only test executable. A synthetic streaming reply requests the real shell tool. The test project permits inspection of /proc/net and /proc/self/ns. The server checks the returned loopback-only interface list, empty IPv4 route table and matching network namespace before sending its final reply. The test requires exactly two successful inference requests.

This verifies one local-only deployment topology. The container runtime supplies isolation. Running the executable directly does not enforce this policy. Processes sharing loopback can reach each other's listeners. A remote inference gateway requires its own deployment controls and acceptance tests.
