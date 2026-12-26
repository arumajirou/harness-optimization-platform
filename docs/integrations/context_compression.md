# Context compression audit

## Scope

This is an isolated measurement harness, not a production adapter or an automatic promotion policy. The current registry contains eight pinned source snapshots. All other real candidates are `NOT_RUN` or `INCONCLUSIVE`; the executable end-to-end paths are the explicitly fake adapter and `rtk-log`, which runs only when a local `rtk` binary is on PATH.

The common fixture contains a Task ID, an error line, a stack-trace marker, and repetitive output. The harness measures bytes, exact must-keep markers, exit status, timeout/output-cap failures, and optional exact original retrieval. It does not report token counts unless a tokenizer is explicitly injected.

## Reproduce the fake E2E

```bash
PYTHONPATH=src python3 -m optimizer_platform.interfaces.cli.context_compression_audit \
  --run-id fake-example \
  --output var/runs/fake-example/report.json \
  --mode fake
```

The command writes JSON and Markdown beside the requested JSON path. Raw command output is kept in the run's local `work/` directory and is not embedded in either report. The fake result is test-double evidence, not a third-party compression result.

To inspect the catalog without executing any real candidate:

```bash
PYTHONPATH=src python3 -m optimizer_platform.interfaces.cli.context_compression_audit \
  --run-id catalog-example \
  --output var/runs/catalog-example/report.json \
  --mode catalog
```

The catalog command intentionally returns a nonzero status when there is no measured `PASS`; this is not a successful performance result. `--execute` runs only candidates explicitly marked executable and local-only. The only such candidate is `rtk-log` (`rtk log` on stdin). It is reported `INCONCLUSIVE` with `command not found on PATH` when `rtk` is absent. `rtk test` is not registered because it wraps a command instead of filtering stdin, so it needs a separate command-wrapper adapter.

## Candidate status

| Candidate | Commit | License | Status | Reason / next operation |
|---|---|---|---|---|
| RTK | `bfdbcec4153fbd69da7845c66802ebdac757c631` | Apache-2.0 + BUSL-1.1 engine | NOT_RUN | Offline build failed: cached `codepage` 0.1.2 does not satisfy locked 0.1.3. Review the wrapper/license and provide the locked dependency in an authorized isolated cache. |
| Headroom | `43cfe556b3717d78876c742ef6a031c52b29ff55` | Apache-2.0 | NOT_RUN | Offline `uv sync` failed: the `litellm==1.114.2` wheel is not cached. Provide it in an authorized isolated cache and adapt the message-based API contract. |
| Context Mode | `106312f99e1075497b35e962c95f485ec3b1ade1` | Elastic-2.0 | INCONCLUSIVE | Requires host hooks/MCP and Node >=24.15; use a separate isolated agent fixture. |
| Claude-Mem | `f84429dbf537040e98ea6d906b67a925ec8e444c` | Apache-2.0 | INCONCLUSIVE | Persistent session memory needs a separate fixture and quality contract. |
| billion-context | `c0bd4372fac22a8b932b310a60d7ba04bb1e13b3` | MIT | INCONCLUSIVE | Real-model/proxy integration is immature; mock tests are not real-model evidence. |
| tare | `b4c82db001407c582f41e54c27ba8cf0ecc036ae` | MIT | NOT_RUN | Offline Cargo build failed: `fastembed` is absent from the cached crates.io index. Provide it in an authorized isolated cache before building and running the CLI contract test. |
| context-compress | `59fae35a7b383876a34f84090f6da978e230795a` | MIT | NOT_RUN | Offline `npm ci` failed: `hono-4.12.32.tgz` is not cached. Provide it in an authorized isolated cache before building and verifying filter/wrap behavior. |
| LCLM | `45de65087d910c7d6e5e478e0930a716c34d4d10` | NOASSERTION | INCONCLUSIVE | No root license, checkpoints, GPU and external datasets are unresolved. |

Stars, Trending position, and published reduction percentages are not used as evidence. A real performance comparison requires at least five alternating runs, run-to-run spread, and an explicit statement of the limiter; the current fake single run makes no such claim.

## Safety boundaries

- No global OpenCode configuration, provider, MCP, permission, or existing plugin is changed.
- Declared network/secret command requirements are rejected; this is not an OS network-namespace sandbox. Only `rtk-log` is executable, and only when a local binary is supplied on PATH.
- Extra environment overrides are limited to `PATH`, `LANG`, `LC_ALL`, `PYTHONPATH`, and `NODE_PATH`; sensitive keys and reserved HOME/XDG overrides are rejected.
- subprocess commands use argument vectors with `shell=False`; timeout and bounded returned/raw output are recorded.
- Third-party source trees, runtime output, secrets, datasets, and model weights are not added to Git.
- `claude-mem` is not forced into the common tool-output fixture. LCLM and billion-context remain unexecuted until their model and authorization requirements are resolved.

See `catalog/dependencies.yaml` and `catalog/integrations.yaml` for the machine-readable snapshot and constraints.
