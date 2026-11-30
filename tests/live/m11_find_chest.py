from functools import lru_cache
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from live_paths import M11_RUN  # noqa: E402
from medieval_house_acceptance import sections

region = (Path(sys.argv[1]) if len(sys.argv) > 1 else M11_RUN) / 'saves' / 'bmc4-copy' / 'region'
load = lru_cache(maxsize=None)(lambda x, z: sections(region, x, z))
for x in range(250, 263):
    for z in range(20, 31):
        for y in range(78, 86):
            sec = load(x // 16, z // 16).get(y // 16)
            if not sec:
                continue
            palette = sec['palette']
            index = 0
            if len(palette) > 1:
                bits = max(4, (len(palette)-1).bit_length())
                offset = ((y & 15) * 16 + (z & 15)) * 16 + (x & 15)
                row, lane = divmod(offset, 64 // bits)
                index = (sec['data'][row] >> (bits * lane)) & ((1 << bits) - 1)
            state = palette[index]
            if state['Name'] == 'minecraft:chest':
                print((x,y,z), state, flush=True)
