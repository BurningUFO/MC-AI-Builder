import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from live_paths import M11_RUN  # noqa: E402
from uuid import UUID
from src.architect.runtime import ArchitectClient, Runtime
from src.architect.terrain_design import build_candidate, conflicts
from src.construction.client import BridgeError

game = Path(sys.argv[1]) if len(sys.argv) > 1 else M11_RUN
client = ArchitectClient(game / 'config/mcaibuilder-architect.json', timeout=60)
request, = client.inbox()
plan_id = Runtime.proposal_id(request['request_id'])
rows = json.loads((game / 'architect-previews' / plan_id / 'design-decisions.json').read_text(encoding='utf-8'))
decision = rows[-1]['decision']
placement = decision['placement']
data = {'name': decision['name'], 'sections': decision['sections'], 'footprint': placement['footprint'],
        'excavation': decision['excavation'], 'landings': decision['landings']}
origin = [a + b for a, b in zip(request['suggested_origin'], placement['origin'], strict=True)]
model, plan = build_candidate(data, request.get('available_mod_blocks', {}), plan_id=plan_id,
                              building_id='voxel_' + UUID(plan_id).hex, version=1,
                              origin=origin, rotation=placement['rotation'])
print('model blocks', len(model.blocks), flush=True)
try:
    report = client.stage(request['request_id'], 'check', plan)
    print('counts', report.get('counts'), 'conflicts', conflicts(report), flush=True)
except BridgeError as error:
    print('Forge response', error.status, error.body, flush=True)
