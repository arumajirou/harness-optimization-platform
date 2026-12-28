# OSS adapter implementation status

Verified on 2026-12-28 (existing rows verified 2026-12-27; GEPA/AgentOpt/DSPy GEPA rows added 2026-12-28). `I0` means official contract review only; `I1` means fake-upstream contract; `I2` means fixed-version offline integration; `I3` means authorized live smoke; `I4` means independent evaluation with promotion/recovery evidence. A fake or skipped test is not a completed real integration.

| Adapter | Fixed revision / license | Current stage | Evidence and remaining blocker |
|---|---|---|---|
| Optuna | `aee308aaee8ef65e32143158d1acdddaa85ff950` (`v5.1.0`) / MIT | **I4 offline mock E2E** | `tests/contract/integrations/optuna_contract/test_optuna_offline.py` and `tests/e2e/test_optuna_executable_cli.py`: real Ask/Tell proposal, mock HTTP execution, independent gate, promotion, restart and rollback. No paid live call or model download. |
| Opik | `5129fc38d6fe8a06d34ccc420979b0e1694b82cd` / Apache-2.0 | **I2 fixed SDK loopback offline** | `tests/contract/integrations/opik_contract/test_opik_offline.py`: actual Opik 2.5.16 SDK to a loopback mock server, POST/PATCH, redaction and UUIDv7 mapping. Live server/credentials and I3/I4 are not verified. |
| Strands Evals | `8170dcdfaf4ef9cb1ce184b46e496a34e8a924be` / Apache-2.0 | I0 | Official `strands_evals.optimization` API reviewed. Optuna was selected as the first path; no Strands adapter or optimization-extra test is claimed. |
| Harness² | `6868817518876de8fd170c6a8354daca273b6191` / Apache-2.0 | I0 | Official `harness2-demo` and Propose–Probe–Compose contract reviewed. Executor/benchmark dependencies, fixed-version offline run and result mapping remain. |
| AutoHarness | `7cfd52e12fe1d72a3e321da91a56433edfcb37c5` / MIT | I0 | Official `autoharness optimize` contract reviewed. Target workspace, benchmark command, credentials and fixed-version run remain. |
| Airbnb AHO | `0d7652b42296c8df07532fa3787fc956250741e7` / Apache-2.0 | I0 | Official `Benchmark` API reviewed. Datasets, credentials and benchmark bridge remain. |
| Cisco FAPO | `2b00a751d278b4a7e770ffdd1af9a0e6597dc29c` / Apache-2.0 | I0 | Official `hephaestus.cli optimize` contract reviewed. Tenant config, credentials, chain dataset and offline run remain. |
| Agent Lightning | `3c7741de4d2e5cc67878c28ac2b1f9729bd2b739` / MIT | I0 | Official training architecture reviewed. GPU/verl/vLLM, live training authorization, checkpoint evaluation and cost accounting remain. |
| GEPA | `a1c0d0339aaac1b547448c3b7f0aa7eab63ecc47` (`0.1.4`) / MIT | **I1 fake-client contract** | `tests/contract/integrations/test_remaining_optimizers.py -k gepa`: injected-client candidate contract PASS (re-run 2026-12-28). Raw `gepa.optimize` 0.1.4 offline smoke with fake task/reflection LMs succeeded 2026-12-28 (not a project adapter contract). Real SDK mapping in the project adapter and I3/I4 are not verified. |
| AgentOpt | `35aca94633ba8949ec6ee5e4f6283198d132c8dc` (`0.2.0`, package `agentopt-py`) / Apache-2.0 | I1 | `test_remaining_optimizers.py -k agent_optimizer`: injected-client contract PASS (re-run 2026-12-28). Fixed-version install and import smoke succeeded 2026-12-28; real SDK/CLI mapping and model calls remain. |
| DSPy GEPA | `d6efe94560c759487afc4c7f746f3cd9ad74e128` (`3.5.1`) / MIT | I1 | `test_remaining_optimizers.py -k dspy`: injected-client contract PASS (re-run 2026-12-28). Fixed-version install and import smoke succeeded 2026-12-28; real `dspy.teleprompt.GEPA` mapping remains. |

## Reproduction

```bash
# Optional fixed-version environment used for the offline contracts
python3 -m venv /mnt/e/huggingface/tmp/opencode/optuna-venv
/mnt/e/huggingface/tmp/opencode/optuna-venv/bin/python -m pip install 'optuna==5.1.0' 'opik==2.5.16'

PYTHONPATH=src /mnt/e/huggingface/tmp/opencode/optuna-venv/bin/python -m pytest \
  tests/contract/integrations/optuna_contract \
  tests/contract/integrations/opik_contract \
  tests/e2e/test_optuna_executable_cli.py -o addopts='' -q

# Injected-client fake contracts for I1 adapters (no optional dependencies required)
PYTHONPATH=src python3 -m pytest tests/contract/integrations/test_remaining_optimizers.py -o addopts='' -q

# Status visible to operators
PYTHONPATH=src python3 -m optimizer_platform.interfaces.cli.main integrations status
```

The generic CLI boundary is independently tested in `tests/unit/integrations/test_cli_optimizer_adapter.py`; it does not make any of the I0 adapters production-ready.
