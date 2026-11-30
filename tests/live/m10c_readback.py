"""Read the finished isolated save and its worksite after a normal BMC4 reopen."""

from collections import Counter
from functools import lru_cache
from pathlib import Path

from live_paths import M10C_CHECKPOINT, M10_WORLD
from m10_live import PORT, ROOT, Run, audit_disk, file_manifest, fixture, read, record, require, synthetic_copy
from medieval_house_acceptance import RegionReader, decompress_gzip, decompress_zlib


@lru_cache(maxsize=None)
def chunk(save, cx, cz):
    region = save / 'region' / f'r.{cx // 32}.{cz // 32}.mca'
    with region.open('rb') as stream:
        stream.seek(4 * ((cx & 31) + (cz & 31) * 32))
        sector = int.from_bytes(stream.read(3), 'big')
        require(sector > 0, f'Saved chunk {(cx, cz)} was present')
        stream.seek(sector * 4096)
        length = int.from_bytes(stream.read(4), 'big')
        codec, = stream.read(1)
        reader = RegionReader({1: decompress_gzip, 2: decompress_zlib, 3: bytes}[codec](stream.read(length - 1)))
    require(reader.number(1) == 10, 'NBT root is a compound')
    reader.string()
    data = reader.value(10, 0)
    require((data['xPos'], data['zPos']) == (cx, cz), 'Region header matches chunk coordinates')
    return data


def chest(save, pos):
    x, _, z = pos
    entities = chunk(save, x // 16, z // 16)['block_entities']
    return next(e for e in entities if (e['x'], e['y'], e['z']) == pos)


def state_at(save, pos):
    x, y, z = pos
    sections = chunk(save, x // 16, z // 16)['sections']
    section = next(row['block_states'] for row in sections if row['Y'] == y // 16)
    palette = section['palette']
    index = 0
    if len(palette) != 1:
        bits = max(4, (len(palette) - 1).bit_length())
        offset, lane = divmod((y & 15) * 256 + (z & 15) * 16 + (x & 15), 64 // bits)
        index = (section['data'][offset] >> (lane * bits)) & ((1 << bits) - 1)
    return {'id': palette[index]['Name'], 'properties': palette[index].get('Properties', {})}


def audit_stock(save, journal, snapshot):
    main = journal['current']
    original = M10C_CHECKPOINT / 'bmc4-copy'
    known = [(256, 81, 24), (254, 82, 22), (258, 80, 26), (254, 80, 29), (250, 81, 22)]
    current_transfers = main['supply']['transfers']
    old_journal = read(next(original.rglob('mcaibuilder-journal.json')))
    prior_transfers = old_journal['current']['supply']['transfers']
    require(current_transfers[:len(prior_transfers)] == prior_transfers, 'The earlier native warehouse receipts were retained')
    spent = Counter()
    for receipt in current_transfers[len(prior_transfers):]:
        position = tuple(receipt['warehouse_position'])
        for kind, count in receipt['items'].items():
            spent[position, kind] += count
    protected = []
    for pos in known:
        previous, actual = chest(original, pos), chest(save, pos)
        require(previous['id'] == actual['id'] == 'minecraft:chest'
                and snapshot[pos] == state_at(original, pos) == state_at(save, pos)
                and {k: v for k, v in previous.items() if k != 'Items'} == {k: v for k, v in actual.items() if k != 'Items'},
                f'Supply chest {pos} retained its exact block state and block entity metadata')
        expected, remaining = Counter(), Counter()
        for row in previous['Items']:
            expected[row['id']] += row['Count']
        for row in actual['Items']:
            remaining[row['id']] += row['Count']
        require(all(expected[k] - remaining[k] == spent[pos, k]
                    for k in expected.keys() | remaining.keys() | {kind for at, kind in spent if at == pos}),
                f'Supply chest {pos} inventory reconciles with native transfers')
        protected.append({'world': pos, 'block': snapshot[pos], 'saved_stacks': len(actual['Items']),
                          'withdrawn_since_initial_checkpoint': sum(n for (at, _), n in spent.items() if at == pos)})
    require(not main['scaffolds'] and not main['supply']['temporary_workstations'], 'No tracked scaffold or temporary workstation survived reopening')
    return {'chests': protected, 'inventory_reconciled': True,
            'temporary_scaffolds': len(main['scaffolds']),
            'temporary_workstations': len(main['supply']['temporary_workstations'])}


def exercise():
    game = Path(read(M10_WORLD)['game'])
    source = Path(synthetic_copy(game)['source_world'])
    baseline = file_manifest(source, world=True)
    before = read(game / 'm10c-forge.json')['job']
    require(before['state'] == 'completed' and before['verification']['passed'], 'Forge verified completion before save')
    with Run(game, PORT) as run:
        status = run.bridge.progress()
        job = status['job']
        require(all(job[key] == before[key] for key in ('job_id', 'checkpoint_npc', 'processed', 'model_sha256', 'state', 'verification')),
                'The same completed V4 and verification were restored after reopening')
        require(job['verification']['matched'] == 2677 and all(row['reachable'] for row in job['verification']['access']),
                'All V4 target states and three actual Forge paths passed')
        snapshot = {tuple(row['pos']): {k: row[k] for k in ('id', 'properties')}
                    for row in fixture(run.child, 'snapshot', area={'min': [249, 79, 21], 'max': [259, 84, 30]})['blocks']}
    record(game / 'm10c-final-reopened.json', status)
    journal_file, = (save := game / 'saves/bmc4-copy').rglob('mcaibuilder-journal.json')
    stock = audit_stock(save, read(journal_file), snapshot)
    record(game / 'm10c-final-stock-audit.json', stock)
    result = audit_disk(game, read(game / 'm10-acceptance.json'))
    require(result['mismatch_count'] == 0, 'The reopened and saved region matched V4 exactly')
    require(baseline == file_manifest(source, world=True), 'The original save was not changed by the isolated reopen')
    record(game / 'm10c-disk-audit.json', result)
    print(result, stock, flush=True)


if __name__ == '__main__':
    exercise()
