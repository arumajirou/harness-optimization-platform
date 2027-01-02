# Task Packet: Muse Glimmer 1.5 30B STQ 3.50bpw feasibility

- Status: **PARTIALLY_VERIFIED** (load and short generation only)
- Date: 2026-12-30
- Related: #33, #34, [CAMPAIGN_RESUME_PLAN.md](CAMPAIGN_RESUME_PLAN.md)
- The repository had no Task Packet format; this file follows the style of the
  other documents in this directory.

## Goal

Decide whether the 3.50bpw pack can replace the 3.00bpw pack on the 16 GB card
at up to 512K context, without giving up correctness or stability.

## Inputs

| | Reference | Candidate |
|---|---|---|
| Pack | STQ 3.00bpw / Attn3.50 | STQ 3.50bpw / Attn4.00 |
| File size | 14,878,690,804 bytes | 16,449,457,670 bytes (+1,498 MiB) |
| Engine | Basalt v0.12.0 | Basalt v0.12.0 |
| Settings | context 524288, KV int8, residency auto, spec 0 | same |
| GPU memory | 12,382 MiB (process) | see below |

Candidate source: `florian862-art/Muse-Glimmer-1.5-30B-STQ-Basalt`, revision
`096ff30a3aaa20442b585d613026d3c4b778af8f`, SHA-256
`fe98f7c78d2a61eb1adf5f296472741af2b61e3b7bf3ca89992d68fcf751536a`, recomputed from
the file on 2026-12-30.

## Hypothesis

Process memory grows by the file-size difference: 12,382 + 1,498 = 13,880 MiB.
**Not confirmed.** The existing 512K run sampled 12,870 MiB for the whole GPU,
about 1,010 MiB below it. The likely reason is that residency `auto` moves KV
out of VRAM, so file size alone does not predict VRAM. That run took one sample
after a short answer; it is not a peak measurement.

## Evidence that already exists

A separate process on this machine downloaded the pack at 08:27 and measured it
between 08:37 and 08:50. The files are under
`~/.local/state/muse-350-validation/`. They were read, not reproduced.
A further run (`advanced-optimize-20261230-085255-1257585`) was still in
progress when this packet was written; its results are not included.

Without speculation (one 237-token answer each):

| Context | Output tokens/s, end to end | GPU memory used |
|---|---|---|
| 128K | 60.03 | 13,256 MiB |
| 192K | 60.38 | 12,536 MiB |
| 256K | 60.30 | 12,536 MiB |
| 512K | 59.97 | 12,870 MiB |

With the bundled DFlash 2 drafter at 512K (three trials each, median):

| Settings | Output tokens/s | Draft acceptance | Free VRAM, lowest sample |
|---|---|---|---|
| KV int8, spec 8, reserve 768 | 141.5 | 0.40 | 981 MiB |
| KV int8, spec 12, reserve 768 | 147.1 | 0.31 | 981 MiB |
| KV fp8, spec 12, reserve 768, suffix-draft 5 | 152.3 | 0.30 | 1,013 MiB |
| KV int8, spec 8, default reserve 1024 | did not load | | needs 2,436 MiB, 2,238 available |
| KV nvfp4, spec 8, default reserve 1024 | did not load | | needs 2,514 MiB, 2,238 available |

The Basalt model document lists this pack for one 16 GB card only with
`--spec 0`. The runs above show that speculation loads when the reserve is 768.
The suffix-draft, prefill and residency variants differ by less than the spread
between trials, so they do not establish a best setting.

## Still unmeasured

- a context that is actually filled; 512K is only the configured limit
- peak VRAM and host RAM during a long prefill
- TTFT for a long prompt
- output quality against 3.00bpw (the runs record `quality_verified: false`)
- stability over a long session

## Gates before any further GPU run

1. **Download**: the pack is already on disk. Nothing else may be downloaded
   without the owner's explicit approval. Check the SHA-256 again before the run.
2. **Ownership**: no foreign GPU process, both lease files free, no other
   optimizer running. An unknown probe result counts as busy.
3. **Service**: if a model is being served, stop it only through the recovery
   path of `scripts/campaign_worker.py`, with the watchdog armed.
4. **Review**: independent review of the recovery change is complete.
5. **Limits**: GPU concurrency 1, writer concurrency 1, CPU at most 8.

## Procedure

Run in this order and stop at the first failure.

1. spec 0, KV int8, residency auto: 128K, 192K, 256K, 512K. Reuse the load
   results above; add prompts that fill 25%, 50% and 90% of each context.
2. The six screening tasks of the campaign, on 3.00bpw and 3.50bpw with the
   same seeds.
3. DFlash 2 at 512K: KV int8, spec 8, reserve 768, then spec 12. Repeat the
   filled-context prompts.
4. SoloSpec: **BLOCKED**. Basalt v0.12.0 has no SoloSpec support, and the
   published Muse adapter targets Meta's INT4 GGUF on a patched llama.cpp, not a
   `.basalt` pack. See the resume plan.

Record for every run: model, engine and config hashes, actual load, peak VRAM
(sampled at least once per second), host RAM, TTFT, prefill and decode rate,
draft acceptance, seed, errors, and the finish reason.

## Acceptance criteria

- [x] loads at 128K, 192K, 256K and 512K without speculation
- [ ] peak VRAM leaves at least 512 MiB free in every accepted configuration
- [ ] a 90% filled context answers correctly at each size
- [ ] no engine error in a 60-minute session at the chosen context
- [ ] screening score is not below 3.00bpw
- [ ] the previously served model is restored and verified afterwards

The 512 MiB, 90% and 60-minute thresholds are proposals for the owner to confirm.

## Rollback

Nothing is registered in the router. Stop the candidate process and keep serving
3.00bpw.
