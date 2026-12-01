"""Discretize a roof surface sampled at half-block heights."""

from itertools import product
from math import hypot, sqrt


NEIGHBORS = {"east": (1, 0), "west": (-1, 0), "south": (0, 1), "north": (0, -1)}
COURSE_STYLES = ("gable", "hip", "shed", "arch", "cone")


def roof_courses(heights, *, connect_steps=False):
    """Yield (position, form, state) for a roof skin and its seam backing.

    A height gives the top of a column in half blocks above world Y=0.
    The caller chooses materials for block, slab, stairs and backing cells.
    Connect steps with overlapping courses on thin freestanding surfaces.
    """
    for (x, z), top in heights.items():
        pos = x, (top - 1) // 2, z
        neighbors = {facing: heights.get((x + dx, z + dz), top) for facing, (dx, dz) in NEIGHBORS.items()}
        lowest = min(top, *neighbors.values())
        backing_y = (lowest - int(connect_steps)) // 2
        for y in range(backing_y, pos[1]):
            yield (x, y, z), "backing", {}
        if top % 2:
            yield pos, "slab", {"type": "bottom", "waterlogged": "false"}
            continue
        facing = max(neighbors, key=neighbors.get)
        if neighbors[facing] > top > lowest:
            yield pos, "stairs", {"facing": facing, "shape": "straight", "half": "bottom", "waterlogged": "false"}
        else:
            yield pos, "block", {}


def sample_roof_heights(
    style,
    bounds,
    *,
    overhang=0,
    ridge_axis=None,
    pitch=None,
    facing="north",
    height_fn=None,
):
    """Sample a half-block roof heightfield over horizontal bounds for roof_courses."""
    (x0, y0, z0), (x1, y1, z1) = bounds
    if type(overhang) is not int or not 0 <= overhang <= 2:
        raise ValueError("屋顶出檐需在 0–2 格。")
    if x1 - x0 < 1 or z1 - z0 < 1 or y1 < y0:
        raise ValueError("渐进屋顶范围需要至少 2×2 的水平跨度且顶高不低于檐口。")
    rx0, rx1, rz0, rz1 = x0 - overhang, x1 + overhang, z0 - overhang, z1 + overhang
    base_hb = 2 * y0 + 1

    if height_fn is not None:
        heights = {}
        for x, z in product(range(rx0, rx1 + 1), range(rz0, rz1 + 1)):
            h = height_fn((x, y0, z))
            if not 2 * (y0 - 4) + 1 <= h <= 2 * (y1 + 16) + 2:
                raise ValueError("屋面半格高度超出允许范围。")
            heights[(x, z)] = h
        return heights

    if style not in COURSE_STYLES:
        raise ValueError("半格屋面支持 gable、hip、shed、arch 或 cone 样式。")
    ridge_axis = ridge_axis or ("x" if rx1 - rx0 >= rz1 - rz0 else "z")
    if ridge_axis not in ("x", "z"):
        raise ValueError("屋脊方向只能为 x 或 z。")
    if pitch is not None and (type(pitch) is not int or not 1 <= pitch <= 4):
        raise ValueError("半格坡度 pitch 需为 1–4 的整数半格。")

    span_x = rx1 - rx0
    span_z = rz1 - rz0
    cx = (rx0 + rx1) / 2.0
    cz = (rz0 + rz1) / 2.0
    max_rise_hb = 2 * (y1 - y0) + 1 if y1 > y0 else None
    step_pitch = pitch if pitch is not None else 1

    heights = {}
    if style in ("gable", "hip"):
        half_span = max(1, (span_z if ridge_axis == "x" else span_x) // 2 if style == "gable" else min(span_x, span_z) // 2)
        eff_pitch = step_pitch if pitch is not None or max_rise_hb is None else max(1, round(max_rise_hb / half_span))
        for x, z in product(range(rx0, rx1 + 1), range(rz0, rz1 + 1)):
            edges = {"east": x - rx0, "west": rx1 - x, "south": z - rz0, "north": rz1 - z}
            cross = ("south", "north") if ridge_axis == "x" else ("east", "west")
            dist = min(edges[d] for d in (tuple(edges) if style == "hip" else cross))
            rise = dist * eff_pitch
            if max_rise_hb is not None:
                rise = min(rise, max_rise_hb)
            heights[(x, z)] = base_hb + rise
    elif style == "shed":
        if facing not in NEIGHBORS:
            raise ValueError("单坡屋顶需要指定朝向高侧的 facing（north/south/east/west）。")
        run = span_x if facing in ("east", "west") else span_z
        eff_pitch = step_pitch if pitch is not None or max_rise_hb is None else max(1, round(max_rise_hb / max(1, run)))
        for x, z in product(range(rx0, rx1 + 1), range(rz0, rz1 + 1)):
            if facing == "east":
                dist = x - rx0
            elif facing == "west":
                dist = rx1 - x
            elif facing == "south":
                dist = z - rz0
            else:
                dist = rz1 - z
            rise = dist * eff_pitch
            if max_rise_hb is not None:
                rise = min(rise, max_rise_hb)
            heights[(x, z)] = base_hb + rise
    elif style == "arch":
        radius = (span_z if ridge_axis == "x" else span_x) / 2.0
        peak_hb = max_rise_hb if max_rise_hb is not None else max(2, round(radius * step_pitch))
        for x, z in product(range(rx0, rx1 + 1), range(rz0, rz1 + 1)):
            offset = abs((z - cz) if ridge_axis == "x" else (x - cx))
            ratio = min(1.0, offset / max(0.5, radius))
            rise = round(peak_hb * sqrt(max(0.0, 1.0 - ratio * ratio)))
            heights[(x, z)] = base_hb + rise
    else:  # cone
        rx = max(1.0, span_x / 2.0)
        rz = max(1.0, span_z / 2.0)
        peak_hb = max_rise_hb if max_rise_hb is not None else max(2, round(min(rx, rz) * step_pitch))
        for x, z in product(range(rx0, rx1 + 1), range(rz0, rz1 + 1)):
            norm_r = hypot((x - cx) / rx, (z - cz) / rz)
            if norm_r <= 1.08:
                rise = max(0, round(peak_hb * max(0.0, 1.0 - norm_r)))
                heights[(x, z)] = base_hb + rise
    return heights
