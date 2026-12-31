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

## Real local model acceptance test

Use the loopback test build and the two locally cached Linux images from the isolated shell test. Start a trusted llama.cpp server on host loopback port 9999 with model alias qwen3-4b, a 16384 token context, tool calling enabled and a single key in ~/.config/opencode-assurance/api.key (mode 0600). Run from packages/opencode:

```sh
python3 script/verify-local-inference.py "$BINARY_PATH"
```

A temporary host gateway accepts only streaming chat requests for the fixture model. It supplies the key on the host. Only the relay container mounts the temporary Unix socket directory. The managed CLI shares the relay's network namespace with no external interface. The CLI receives a dummy key and a disposable project allowing one shell command to read a random value and local network state.

The test requires two successful streams, a completed shell call, the random value in the final answer, only loopback and no IPv4 routes. Exact text formatting is reported separately. This test uses synthetic data. Other processes in that namespace could also address the relay. The test does not verify remote vLLM, per-process authorization or production deployment.

## Enterprise Assurance Suite V1

From packages/opencode on Linux x64, use a clean trusted checkout, Python 3.11+ and a new report directory outside the checkout. The suite requires its own recorded loopback build.

    python3 -B script/test_assurance.py
    BINARY_PATH=$(python3 -B script/assurance_build.py) || exit 2
    python3 -B script/assurance.py "$BINARY_PATH" /tmp/opencode-report-001

The JSON and Markdown reports cover managed model admission and MCP, the isolated shell fixture and real local inference. Each stream needs an OpenAI-compatible delta and a complete terminal [DONE] event. The final answer must contain the nonce. Exact formatting after trimming is advisory. Only answer length and digest are retained.

Exit 0 means all required fixtures passed, 1 indicates an observed failure and 2 indicates insufficient evidence. NOT TESTED blocks a pass. Invocation and report I/O errors can also exit nonzero. Check the report before interpreting the exit code. The builder checks the checkout before and after the smoke-tested build. Keep the adjacent .build.json file with the executable. Before running any fixture the suite compares its profile, Git HEAD, Bun version and executable SHA-256. Missing records are inconclusive. Mismatches fail. It repeats the check at the end and records the build record digest.

This unsigned local record helps detect accidental reuse. It assumes trusted scripts, build host and dependencies. It cannot authenticate the builder, detect every transient substitution, certify ignored inputs or establish production isolation.

The scope table separates local security fixtures, HTTP and SSE completion, request count, final step and model correctness. Only text from the last CLI step after the shell is scored. The step must end with stop and the CLI must emit no error event. Earlier text cannot supply the answer. Missing shell evidence makes the local security summary inconclusive. A missing valid model trial leaves answer scoring and formatting NOT TESTED. The overall required result still includes the model returning the random value.

The suite requires all six evidence rows. Managed and isolated fixtures must exit successfully and emit their own unique final completion line. The inference validator rejects duplicate JSON keys, unexpected fields and malformed answer summaries. It recomputes request count, HTTP success and SSE completion from individual records. Contradictory request results fail. Missing evidence blocks a pass. These checks establish internal consistency only. They cannot reconstruct discarded answer text or authenticate the runner.

Both Linux fixtures parse the full /proc/net/dev and /proc/net/route headers, require 16 numeric counters per device and accept only lo with an empty IPv4 route table. The synthetic fixture also checks the namespace identifier. The real-model fixture requires a single completed Bash tool event with the expected command, exit code zero and untruncated output. Its report retains tool count, command match, execution flags and network counts without recording raw command output. Missing execution metadata or unreadable network output prevents a pass. These observations describe the sampled namespace at command time. They do not test DNS policy or continuous isolation.

The Linux fixtures also read /proc/net/if_inet6 and /proc/net/ipv6_route. This local profile expects one ::1/128 address on lo, one local ::1/128 route without a gateway and zero or more kernel reject defaults on lo. The parser checks the exact local and reject flag combinations observed on the test kernel. Other route profiles fail the fixture and need review. An empty or malformed IPv6 snapshot cannot establish isolation, including on systems with IPv6 disabled. The report retains counts only. No active connectivity probe is performed.

## Paired model diagnostic

    python3 -B script/compare_inference.py "$BINARY_PATH" /tmp/opencode-pairs-001 8

Use an even pair count and a fresh output directory. Each pair uses the same fresh random marker in two disposable runs, alternating which mode runs first. Both execute the same command. On the second inference request only, compact mode forwards just the first line of a valid dual-stack tool response. Full mode retains the entire response. The original CLI events still supply all shell and network evidence. This measures the effect of removing network text, including its content and length. Sampling and runtime state can vary.

The runner writes individual pair files and diagnostic.json. The summary counts only pairs where both runs produced valid observations and passed the non-answer checks. The full and compact counters mean only that mode succeeded. Review excluded runs separately. Exit 2 indicates incomplete pairs. Exit 0 indicates complete measurements regardless of model accuracy. Diagnostic output cannot substitute for a normal assurance report.

### Equal-character diagnostic

    python3 -B script/compare_inference.py "$BINARY_PATH" /tmp/opencode-blocks-001 6 --triple

Use a multiple of six blocks to run every ordering of full, compact and neutral once per cycle. Each block shares one random value. Neutral keeps the first line and whitespace positions, replacing other characters with cycling letters from a fixed string. It controls for character count, not tokenizer length. Only complete blocks with equal full and neutral visible lengths enter the totals. Inspect excluded blocks in diagnostic.json. No arm changes the underlying shell or network checks.

Diagnostics request streaming usage. Each prompt_tokens entry counts the server-reported input for a completed HTTP 200 stream, including the surrounding conversation. Missing or ambiguous usage is null. Compare second requests only in eligible trials. The trace records tool type, completion, error and command comparison flags without storing command or error text. A mismatch alone does not establish why a tool failed.

### Equal-token diagnostic

    python3 -B script/compare_inference.py "$BINARY_PATH" /tmp/opencode-matched-001 10 --matched

Each pair alternates the order of full output and neutral text padded with repeated river words before trailing whitespace. The local tokenizer calibrates the tool content. Both server-reported prompt counts must match across the pair. Missing usage, incomplete observations and mismatches are excluded. This controls prompt length in tokens, while padding, character count and content differ. The diagnostic never changes the formal acceptance path.

### Bash outcome attribution

The report distinguishes the observed execution outcome from fixture eligibility. SUCCESS requires a completed tool event with exit zero. PROCESS_FAILED requires a nonzero exit. TIMEOUT uses the CLI timeout trailer with an explicit null exit. POLICY_DENIED and INPUT_INVALID require recognized tool error prefixes. Unknown errors or ambiguous process evidence yield INCONCLUSIVE. These are CLI observations, not independent OS process attestations.

A denied call does not satisfy the positive shell fixture. The network observation remains untested. A successful command still needs the exact expected command, default or fixture project directory, untruncated output, marker and network evidence. Diagnostic traces retain per-event outcomes and directory categories, never raw paths or error messages. Repeated calls are classified separately and cannot satisfy the single-call requirement.

## Enterprise Assurance 1.0.0-rc.1

This candidate versions the assurance scripts and report format only. Use the recorded build and suite commands above. Earlier reports lack the mandatory directory policy row and cannot certify this candidate. A failed model answer still fails the suite. Use a fresh output directory and retain both report files with the build record.

Run the independent control with the cached images and trusted loopback test binary from packages/opencode.

    bash script/verify-policy.sh "$BINARY_PATH"

Three fresh CLI runs share a disposable offline container. A synthetic model requests mkdir proof in the project, a writable external directory, then the project again. The check requires success, explicit external directory policy refusal and recovery in order. It verifies both project creations and absence of the external directory change. Generic errors, missing recovery or a successful external creation cannot pass. This covers the fixture configuration only. It does not establish an OS-wide sandbox or production readiness.
