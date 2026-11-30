"""Recheck and continue the already created M11 candidate in its isolated world."""
from collections import Counter
from math import dist
from pathlib import Path
import sys
from time import monotonic, sleep

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from m11_live import Game, GAME, PORT, evidence
from m10_live import fixture, read, require
from medieval_house_acceptance import pack_stock
from src.architect.codex_provider import CodexProvider
from tests.builder_upgrade_smoke import world
from tests.m1_smoke import wait_for
from tests.m6_c_smoke import synthetic_copy
from tests.m6_d_smoke import agent
from tests.m7_q_smoke import stock
from tools.world_copy import file_manifest


def prepare_chests(run, terrain, site, plan, report):
    cargo = Counter({key: row['required'] for key, row in report['supply']['requirements'].items()
                     if row['required'] and row['unit'] != 'durability'})
    cargo.update({'minecraft:dirt': 192, 'minecraft:crafting_table': 1})
    bins = pack_stock(cargo)
    protected = {tuple(row['world']) for row in report['changes']}
    protected.update(tuple(world(plan, row)) for row in plan['terrain']['excavation'])
    locations = [((256, 81, 24), (256, 81, 25)), ((252, 82, 23), (252, 82, 24)),
                 ((242, 78, 23), (242, 78, 24))]
    require(all(chest not in protected for chest, _ in locations), 'Warehouses must not overlap the blueprint')
    fourth = [(item, min(64, count - offset)) for item, count in bins[3].items() for offset in range(0, count, 64)]
    require(len(fourth) == 16, 'The saved original fourth batch has 16 slots')
    extras = [fourth[:8], fourth[8:] + [('quark:polished_limestone', 64)] * 3,
              [('quark:limestone_bricks', 64)] * 11]
    receipts = []
    for i, (chest, feet) in enumerate(locations):
        expected = bins[i].copy()
        expected.update(dict(Counter({item: sum(n for name, n in extras[i] if name == item) for item, _ in extras[i]})))
        if i == 0:
            expected.update({tool: 1 for tool in ('minecraft:diamond_pickaxe', 'minecraft:diamond_shovel', 'minecraft:diamond_axe')})
        before = stock(run, {'chest': chest, 'stance': feet}, place=False, items=[])['after']
        require(all(count <= expected[item] for item, count in before.items()), 'Existing warehouse items differ from the saved test stock')
        missing = expected - Counter(before)
        stacks = [(item, min(64, count - offset)) for item, count in missing.items() for offset in range(0, count, 64)]
        receipt = stock(run, {'chest': chest, 'stance': feet}, place=False, items=stacks) if stacks else {'after': before, 'success': True}
        require(Counter(receipt['after']) == expected, 'Real chest inventory must match the staged stock')
        receipts.append({'chest': chest, 'receipt': receipt})
        print('Stocked phased chest', i + 1, '/', len(locations), chest, flush=True)
    run.chat.submit(run.child, '/architect supply ' + ' '.join(map(str, receipts[-1]['chest'])))
    wait_for(run.child, lambda: run.bridge.health()['site_authorization'].get('warehouse_approved'),
             'the real player warehouse authorization', seconds=95)
    return receipts


def run():
    trace = read(GAME / 'm11-evidence.json')
    folder = Path(trace['folder'])
    plan = read(folder / 'construction-plan.json')
    report = read(folder / 'review.json')
    marker = synthetic_copy(GAME)
    baseline = file_manifest(Path(marker['source_world']), world=True)
    provider = CodexProvider(timeout=110, budget_log=GAME / 'm11-codex.sqlite3')
    try:
        with Game(GAME, PORT) as run:
            print('Reopened saved M11 candidate', flush=True)
            terrain, _ = run.terrain()
            with agent(run, provider):
                trace['warehouses'] = prepare_chests(run, terrain, trace['site'], plan, report)
                evidence(GAME, trace)
                run.chat.send(run.child, '/architect design retry', 'Blender 最终预览', timeout=180)
                run.chat.send(run.child, '/architect approve ' + plan['plan_id'], '已批准 V', timeout=180)
                print('Approved exact saved version', plan['plan_id'], flush=True)
                deadline, last = monotonic() + 1800, None
                while monotonic() < deadline:
                    status = run.bridge.status()
                    job = status.get('job') or {}
                    point = (job.get('state'), job.get('processed'), job.get('placed'), job.get('reason'))
                    if point != last:
                        print('Progress', point, flush=True)
                        last = point
                    if job.get('placed', 0) >= 100 or job.get('state') in {'failed', 'cancelled', 'completed'}:
                        break
                    sleep(5)
                trace['before_pause'] = run.bridge.progress()
                evidence(GAME, trace)
                require(trace['before_pause']['job'].get('placed', 0) > 0, 'Expected real Fake Player placements')
                run.chat.submit(run.child, '/architect pause')
                trace['paused'] = wait_for(run.child, lambda: s if (s := run.bridge.progress())['job']['state'] == 'paused' else None,
                                           'paused M11 build', seconds=90)
                evidence(GAME, trace)
        print('Reopening paused construction', flush=True)
        with Game(GAME, PORT) as run:
            with agent(run, provider):
                reopened = run.bridge.progress()
                trace['reopened'] = reopened
                require(reopened['job']['job_id'] == plan['plan_id'], 'Recovered the same approved plan')
                run.chat.submit(run.child, '/architect resume ' + plan['plan_id'])
                before = reopened['job']['placed']
                trace['resumed'] = wait_for(run.child, lambda: s if (s := run.bridge.progress())['job']['placed'] > before else None,
                                            'placements after restart', seconds=600)
                run.chat.submit(run.child, '/architect pause')
                trace['final'] = wait_for(run.child, lambda: s if (s := run.bridge.progress())['job']['state'] == 'paused' else None,
                                          'final pause', seconds=90)
                evidence(GAME, trace)
    finally:
        trace['source_unchanged'] = file_manifest(Path(marker['source_world']), world=True) == baseline
        evidence(GAME, trace)


if __name__ == '__main__':
    run()
