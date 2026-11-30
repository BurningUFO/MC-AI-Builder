"""Continue only the already approved, paused M11 job in its isolated copy."""
from pathlib import Path
import os
import sys
from time import monotonic, sleep

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from m11_live import GAME, PORT, Game, evidence
from m10_live import read, require
from m10c_live import renew
from src.architect.codex_provider import CodexProvider
from tests.m1_smoke import wait_for
from tests.m6_c_smoke import synthetic_copy
from tests.m6_d_smoke import agent
from tests.m7_q_smoke import stock
from tools.world_copy import file_manifest


def run():
    trace = read(GAME / 'm11-evidence.json')
    plan_id = trace['plan_id']
    prior = (trace.get('continue_final') or trace['final'])['job']
    marker = synthetic_copy(GAME)
    baseline = file_manifest(Path(marker['source_world']), world=True)
    provider = CodexProvider(timeout=110, budget_log=GAME / 'm11-codex.sqlite3')
    try:
        with Game(GAME, PORT) as run:
            saved = run.bridge.progress()
            renewal = renew(run, saved['job'])
            if renewal:
                trace['continue_renewal'] = renewal
                evidence(GAME, trace)
            job = saved['job']
            require(job['job_id'] == plan_id and job['checkpoint_npc'] == prior['checkpoint_npc']
                    and job['processed'] >= prior['processed'] and job['placed'] >= prior['placed'],
                    'The approved plan, worker and prior checkpoint must match')
            restocked = job.get('reason') == 'awaiting_materials'
            if restocked:
                journals = list((GAME / 'saves' / 'bmc4-copy' / 'data' / 'mcaibuilder-sites').rglob('mcaibuilder-journal.json'))
                require(len(journals) == 1, 'Exactly one isolated worksite journal')
                journal = read(journals[0])['current']
                item = journal.get('last_failure', {}).get('item')
                quantities = {'quark:spruce_bookshelf': 112, 'quark:dark_oak_bookshelf': 30}
                require(journal['job_id'] == plan_id and item in quantities,
                        'Only replenish a known material identified by the live checkpoint')
                total = quantities[item]
                stacks = [(item, min(64, total - offset)) for offset in range(0, total, 64)]
                receipt = stock(run, {'chest': (252, 82, 23), 'stance': (252, 82, 24)}, place=False,
                                items=stacks)
                trace.setdefault('supply_restocks', []).append({'item': item, 'count': total, 'receipt': receipt})
                if item == 'quark:spruce_bookshelf':
                    trace['bookshelf_restock'] = receipt
                evidence(GAME, trace)
            with agent(run, provider):
                start = run.bridge.progress()
                job = start['job']
                require(job['job_id'] == plan_id and job['checkpoint_npc'] == prior['checkpoint_npc']
                        and job['processed'] >= prior['processed'] and job['placed'] >= prior['placed'],
                        'The approved plan, worker and prior checkpoint must match')
                trace['continue_start'] = start
                evidence(GAME, trace)
                if restocked:
                    run.chat.submit(run.child, '/architect supply 252 82 23')
                elif os.environ.get('M11_RETRY_EDIT') == '1':
                    run.chat.submit(run.child, '/architect design 请保留其他建筑，把圆塔未施工的淡蓝窗玻璃换成蓝色玻璃，并生成审阅方案。')
                elif job.get('reason') == 'paused_by_request':
                    run.chat.submit(run.child, '/architect resume ' + plan_id)
                else:
                    run.chat.submit(run.child, '/architect plan 已铺通路两侧仍有蓝图内待铺磨制安山岩。请先走到宽平台站位 [0,2,8]，再检查能否优先铺设局部 [-1,1,6] 或 [1,1,6] 等相邻已批准目标来拓宽道路；只选择实际可达的工作组，不要添加临时方块或改变蓝图。')
                deadline, last, check_at, changed_at = monotonic() + 7200, None, 0, monotonic()
                while monotonic() < deadline:
                    save_signal = GAME / '.m11-save-request'
                    if save_signal.is_file():
                        save_signal.unlink()
                        break
                    status = run.bridge.status()
                    job = status['job']
                    point = (job['state'], job['processed'], job['placed'], job.get('reason'))
                    if point != last:
                        if last is None or point[1] != last[1]:
                            changed_at = monotonic()
                        print('Continued', point, flush=True)
                        last = point
                    if job['state'] in {'failed', 'cancelled', 'completed'}:
                        break
                    if monotonic() >= check_at:
                        detailed = run.bridge.progress()
                        completed = [row for row in detailed['job']['actions'] if row.get('status') == 'placed']
                        upper = [row for row in completed if row.get('local', [0, -999, 0])[1] >= 1]
                        if upper and job['processed'] >= 1750:
                            trace['above_ground_example'] = upper[0]
                            break
                        check_at = monotonic() + 60
                    if monotonic() - changed_at > 1800:
                        break
                    sleep(5)
                trace['continue_before_pause'] = run.bridge.progress()
                evidence(GAME, trace)
                if trace['continue_before_pause']['job']['state'] == 'running':
                    run.chat.submit(run.child, '/architect pause')
                    trace['continue_final'] = wait_for(run.child,
                        lambda: s if (s := run.bridge.progress())['job']['state'] == 'paused' else None,
                        'continued construction pause', seconds=120)
                else:
                    trace['continue_final'] = trace['continue_before_pause']
                evidence(GAME, trace)
    finally:
        trace['source_unchanged'] = file_manifest(Path(marker['source_world']), world=True) == baseline
        evidence(GAME, trace)


if __name__ == '__main__':
    run()
