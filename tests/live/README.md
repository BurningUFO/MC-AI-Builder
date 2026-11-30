# Live acceptance scripts

These scripts drive a real Minecraft client and the Codex provider. They were rescued from the
Git-ignored `mc-test/` and `.cache/` folders. They are **not** run by `unittest discover` (no `test_*.py` names).
Run them from the repository root with the project interpreter, for example:

```powershell
.\.venv\Scripts\python.exe -B tests\live\m11_resume.py mc-test\runs\20261129_m11-active_0b2fa106
```

Every script locates the repository through `live_paths.py` or `tools/mc_paths.py` instead of assuming it sits in `mc-test/`.

| Script | Purpose | Main dependencies |
| --- | --- | --- |
| `m11_live.py` | Start M11 (mountain manor) in a synthetic BMC4 copy; argument: copy directory | `m10_live`, `tests.m6_c_smoke` |
| `m11_resume.py`, `m11_continue_job.py` | Resume or continue the M11 job | `m11_live`, `m10_live`, `m10c_live` |
| `m11_audit.py`, `m11_find_chest.py` | Read back placed blocks and chests from region files; default target is the active M11 run | `medieval_house_acceptance.sections` |
| `m11_diagnose.py`, `m11_model_check.py`, `m11_cancel_check.py` | M11 troubleshooting probes (Forge staging check, model preflight, cancellation) | `src.architect` |
| `m10_live.py`, `m10_amend.py`, `m10_continue.py`, `m10_evidence.py` | M10 acceptance on the M10c baseline world (`debug/m10-world.json`) | `night_builder_live`, `medieval_house_acceptance` |
| `m10c_live.py`, `m10c_readback.py`, `m10c_evidence.py` | M10c run, readback and evidence (`docs/archive/m10-evidence.json`) | `m10_live` |
| `m9a_live.py`, `m9a_evidence.py` | Historical M9-A medieval house run | `night_builder_live`; source worlds are now quarantined (`live_paths.legacy`) |
| `night_builder_live.py`, `night_builder_finish.py`, `night_builder_historical.py` | Overnight LLM cottage / medieval builder | `medieval_house_acceptance`; pack is `mc-test/base/bmc4-pack` |
| `medieval_house_acceptance.py`, `preserve_medieval_checkpoint.py` | Full 387-JAR BMC4 medieval house acceptance and checkpoint helper | `tests.*_smoke` |

Import chain: `m11_* → m10c_live → m10_live → night_builder_live / medieval_house_acceptance`.

New runs go to `mc-test/runs/`. Historical directories referenced through `live_paths.legacy()` resolve to
`mc-test/_quarantine_to_delete/mc-test/` until that folder is emptied; after that those historical scripts can no longer replay.
