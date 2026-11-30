"""Shared locations for the live (real Minecraft) acceptance scripts in ``tests/live``.

Import this first: it puts the repository root and this folder on ``sys.path`` so the scripts can
keep importing each other by bare module name (``from m10_live import ...``) and the project packages.
"""

from pathlib import Path
import sys

LIVE = Path(__file__).resolve().parent
ROOT = LIVE.parents[1]
for _path in (str(ROOT), str(LIVE)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from tools.mc_paths import BMC4_PACK, QUARANTINE, RUNS, TEST_ROOT  # noqa: E402

M11_RUN = RUNS / "20261129_m11-active_0b2fa106"
M10C_RUN = RUNS / "20261125_m10c-baseline_0e6b8ec8"
M10_WORLD = M10C_RUN / "debug" / "m10-world.json"
M10C_CHECKPOINT = M10C_RUN / "debug" / "m10c-checkpoint-20261125-075222"
M10_EVIDENCE = ROOT / "docs" / "archive" / "m10-evidence.json"


def legacy(name):
    """A historical mc-test directory; falls back to its quarantined location until that is emptied."""
    path = TEST_ROOT / name
    return path if path.exists() else QUARANTINE / "mc-test" / name


__all__ = ["BMC4_PACK", "LIVE", "M10C_CHECKPOINT", "M10C_RUN", "M10_EVIDENCE", "M10_WORLD", "M11_RUN",
           "ROOT", "RUNS", "TEST_ROOT", "legacy"]
