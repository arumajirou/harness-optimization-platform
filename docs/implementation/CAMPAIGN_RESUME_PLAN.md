# Campaign resume plan: 72 configurations

- Status: **PREPARED**, no GPU run made
- Date: 2026-12-30
- Related: #33, #34

## Result of the reconciliation

| | Swift | Muse | Total |
|---|---|---|---|
| Matrix | 32 | 40 | 72 |
| Reusable measurements | 0 | 0 | **0** |
| Ready to run (offline check passed) | 31 | 40 | **71** |
| Blocked | 1 | 0 | **1** |

The blocked entry is `swift-qwen4-35b-a3b-nvfp4-basalt-128k`: the router has no
such registration, and the worker does not invent one.

"Ready" means the entry is registered, its files exist and, where the worker
turns speculation on, `basalt config check` accepts the result. It does not mean
the configuration fits in VRAM.

## Why nothing can be reused

A record is reusable only if it has all six screening tasks and matches today's
command, context, config, engine, model, adapters and graders.

| Source | Content | Reason |
|---|---|---|
| `campaign-20261230-021715` | 87 records, 72 from the matrix | none has a score; 24 blocked, 48 not executed |
| `campaign-20261230-080439` | 0 of 72 | nothing was executed |
| `muse-gpu-validation-20261230-004937` | 24 Muse All runs | arithmetic probes only, spec 0 or 16; the matrix uses spec 8 |
| `run/runs/stage1`, `stage5` | Swift adapter answers | other tasks and server setup, no fingerprint |
| `muse-overnight-benchmark` | 4 trials, Muse 3.00bpw 512K | fixed-length speed test, speculation not verified |
| `muse-350-validation` | 3.50bpw runs | a different model file; not in the matrix |

These results stay useful as background, for example for expected speed or load
failures. They must not be counted as completed matrix entries.

## Known risk: Muse All and VRAM

All 16 Muse All runs with DFlash 2 at spec 16 failed to load, with residency
`auto` and `host` alike: 2,146 to 2,560 MiB needed, including the default 1,024 MiB reserve, and
1,618 MiB available. The matrix uses spec 8, which has not been tried. Expect
the four `muse-all-adapters-*` entries to fail unless the reserve is lowered.
Changing the reserve changes the matrix, so the owner decides.

## Resuming

The worker writes each attempt as a separate read-only file. `--resume` adopts
matching attempts, records where they came from, and lists every rejected one in
`resume.json`. Failed, aborted and unexecuted entries run again; a verified one
never does. The current sources hold no such attempts, so the first run starts
at 0 of 72, and later runs continue from it.

Order: normal, then selected, then all; shorter contexts first; Swift and Muse
interleaved. One Swift and one Muse entry run first as an acceptance check.

Preconditions:

1. independent review of the recovery change
2. no other GPU client for the whole run, including agents that request a model
   through the router
3. either the router serves the model to be restored, or the GPU is idle and
   the owner accepts `--skip-stop`, which neither stops nor restores anything
4. an approved start time

Command, for a router that is serving:

```bash
systemd-run --user --same-dir --unit=adapter-campaign --property=CPUQuota=800% python3 scripts/campaign_worker.py --acceptance-first --resume
```

The budget is 10 hours with 30 minutes reserved. If it runs out, the same
command continues with what is left.

## SoloSpec

| Item | State |
|---|---|
| Muse adapter (GGUF F16, 235 MB) | downloaded, hash matches the publisher's list |
| Muse adapter (MLX) | metadata only; for Apple hardware, not needed here |
| Swift Qwen4 adapter (520 MB) and LiteTree head | downloaded; the publisher gives no hash list |
| Qwen3.8-27B adapter | downloaded, weights match; not part of the matrix |
| Muse engine | not built; needs a patched llama.cpp b13171 |
| Muse base model for that engine | Meta INT4 GGUF, not on disk |
| Swift engine | none found; Basalt v0.12.0 has no SoloSpec support |

The publisher reports a 15,622 MiB peak for Muse on a 24 GB card. That leaves
very little on a 16 GB card, so fitting is an open question.

Possible without a model download or the GPU:

- fetch the publisher's patch and build scripts and review them
- build patched llama.cpp b13171; the commit is already in a local clone and
  CMake, GCC and CUDA are installed
- finish and test the inventory module started on `feat/solospec-integrations`

Needs the owner's approval: the Meta INT4 GGUF download and every GPU run.
