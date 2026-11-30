from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from live_paths import M11_RUN  # noqa: E402
import json
from src.architect.codex_provider import CodexProvider

game = Path(sys.argv[1]) if len(sys.argv) > 1 else M11_RUN
provider = CodexProvider(timeout=110, budget_log=game / 'm11-codex.sqlite3')
context = {'message': '设计一个空心圆形石塔试件。请用 field 模块并请求 preview 正面图。',
           'original_goal': '设计一个空心圆形石塔试件。',
           'terrain': {'min': [0, 0, 0], 'surface_y': [[0] * 9 for _ in range(9)],
                       'features': [], 'low_plants': []},
           'material_palette': ['minecraft:stone_bricks'], 'can_observe': False}
decision, metrics = provider.terrain_with_metrics('design', context)
path = game / 'm11-model-preflight.json'
path.write_text(json.dumps({'decision': decision, 'metrics': metrics}, ensure_ascii=False, indent=2), encoding='utf-8')
print('action', decision.get('action'), 'modes', [m.get('mode') for s in (decision.get('sections') or []) for m in s['modules']], flush=True)
