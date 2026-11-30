from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from live_paths import M11_RUN  # noqa: E402
from threading import Event, Timer
from time import monotonic
from src.architect.codex_provider import CodexProvider
from src.architect.providers import ModelCancelled

game = Path(sys.argv[1]) if len(sys.argv) > 1 else M11_RUN
provider = CodexProvider(timeout=110, budget_log=game / 'm11-codex.sqlite3')
stopped = Event()
provider.should_stop = stopped.is_set
timer = Timer(8, stopped.set)
timer.start()
start = monotonic()
try:
    try:
        provider.terrain_with_metrics('design', {'message': '设计一个圆塔。', 'terrain': {},
                                                  'original_goal': '圆塔', 'material_palette': ['minecraft:stone'],
                                                  'can_observe': False})
        print('model completed before cancellation')
    except ModelCancelled:
        print('cancelled', round(monotonic() - start, 2), 'seconds', flush=True)
finally:
    timer.cancel()
