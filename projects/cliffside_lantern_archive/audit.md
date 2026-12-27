# Buildability Audit: 栖霞山馆 · Cliffside Lantern Archive

- **Overall Verdict**: **PASS**
- **Blocks**: 1581 | **Bounds**: `[-9, 0, -9]` .. `[12, 17, 6]` | **Synthetic Ground Y**: `-1`

## Module A — Spatial & Structural Linting

- **Status**: **PASS** (0 errors, 0 warnings, 4.13 ms)

## Module B — Pedestrian & Doorway Circulation

- **Reachability**: **96.6%** (173/179 non-roof building stances reachable)
- **Exterior Ground Seeds**: 80 | **Doorway Thresholds**: 2 | **Fence Gate Thresholds**: 0 | **Connected Components**: 4

| Floor Block Y | Feet Y | Stances | Reachable | Shortest Path (steps) |
| ---: | ---: | ---: | ---: | ---: |
| `0` | `1` | 47 | 47 | 1 |
| `1` | `2` | 4 | 4 | 3 |
| `2` | `3` | 76 | 76 | 4 |
| `7` | `8` | 38 | 38 | 14 |
| `10` | `11` | 5 | 0 | unreachable |

**Unreachable Walkable Islands:**

- Island #1: 3 stances (`y=10..10`), sample `[[4, 10, -1], [4, 10, 0], [4, 10, 1]]`
- Island #2: 2 stances (`y=10..10`), sample `[[5, 10, 3], [6, 10, 3]]`
- Island #3: 1 stances (`y=4..4`), sample `[[6, 4, 3]]`

## Module C — Survival Logistics & Embodiment Profile

- **Bill of Materials**: 1579 items across 38 distinct types
- **Supply Staging**: 50 stacks (stack size 64) -> **4** supply chest(s) (16 slots/chest)
- **Backpack Windowing Required (`distinct_items > 24`)**: `True`

| Mod Namespace | Distinct Items | Item Units |
| --- | ---: | ---: |
| `minecraft` | 20 | 697 |
| `quark` | 11 | 641 |
| `twigs` | 2 | 191 |
| `supplementaries` | 2 | 41 |
| `handcrafted` | 3 | 9 |

### Embodiment Complexity

- **High-Altitude Placements (`> 4` above nearest floor/ground)**: 684 (estimated temporary scaffold: 272 blocks)
- **Directional Blocks (`facing`/`axis`)**: 403
- **Sneak-Placement Candidates**: 14
- **Max Build Height Above Ground**: 18 blocks
