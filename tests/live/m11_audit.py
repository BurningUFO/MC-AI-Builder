from collections import Counter
from functools import lru_cache
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from live_paths import M11_RUN  # noqa: E402
game = Path(sys.argv[1]) if len(sys.argv) > 1 else M11_RUN
from medieval_house_acceptance import sections

evidence = json.loads((game / 'm11-evidence.json').read_text(encoding='utf-8'))
stage = next(k for k in ('continue_final', 'final', 'paused') if k in evidence)
job = evidence[stage]['job']
region = game / 'saves' / 'bmc4-copy' / 'region'
load = lru_cache(maxsize=None)(lambda x, z: sections(region, x, z))

def read_state(pos):
    x, y, z = pos
    sec = load(x // 16, z // 16).get(y // 16)
    if not sec:
        return {'id': 'minecraft:air', 'properties': {}}
    palette = sec['palette']
    index = 0
    if len(palette) > 1:
        bits = max(4, (len(palette)-1).bit_length())
        offset = ((y & 15) * 16 + (z & 15)) * 16 + (x & 15)
        row, lane = divmod(offset, 64 // bits)
        index = (sec['data'][row] >> (bits * lane)) & ((1 << bits) - 1)
    state = palette[index]
    return {'id': state['Name'], 'properties': state.get('Properties', {})}

placed = [a for a in job['actions'] if a.get('status') == 'placed']
mismatch = [{'world': row['world'], 'expected': row['expected'], 'actual': read_state(row['world'])}
            for row in placed if read_state(row['world']) != row['expected']]
methods = Counter(row.get('interaction_evidence', {}).get('method', 'missing') for row in placed)
result = {'stage': stage, 'job_id': job['job_id'], 'placed': len(placed), 'matched': len(placed)-len(mismatch),
          'mismatches': mismatch[:20], 'methods': dict(methods),
          'range_y': [min(row['world'][1] for row in placed), max(row['world'][1] for row in placed)] if placed else None}
(game / 'm11-readback.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
print(json.dumps(result, ensure_ascii=False), flush=True)
