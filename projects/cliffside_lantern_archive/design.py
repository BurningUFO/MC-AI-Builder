"""Cliffside Lantern Archive (栖霞山馆) — asymmetric cliffside scholar's archive & cantilevered lantern belvedere."""

from src.core.building import Building
from src.core.curves import cubic_cells
from src.core.roof import roof_courses


# Proven survival-placeable BMC4 1.20.1 + vanilla architectural palette (zero render fallbacks)
TUFF_BRICK = "twigs:polished_tuff_bricks"
LIMESTONE_BRICK = "quark:limestone_bricks"
LIMESTONE = "quark:polished_limestone"
ANDESITE = "minecraft:polished_andesite"
ANDESITE_STAIRS = "minecraft:polished_andesite_stairs"
ANDESITE_SLAB = "minecraft:polished_andesite_slab"
STONE_BRICK = "minecraft:stone_bricks"
CHISELED_STONE = "minecraft:chiseled_stone_bricks"

DARK_LOG = "minecraft:stripped_dark_oak_log"
SPRUCE_LOG = "minecraft:stripped_spruce_log"
SPRUCE_PLANKS = "minecraft:spruce_planks"
VERTICAL_SPRUCE = "quark:vertical_spruce_planks"
DARK_PLANKS = "minecraft:dark_oak_planks"
SPRUCE_STAIRS = "minecraft:spruce_stairs"
DARK_STAIRS = "minecraft:dark_oak_stairs"
SPRUCE_SLAB = "minecraft:spruce_slab"
DARK_SLAB = "minecraft:dark_oak_slab"
DARK_FENCE = "minecraft:dark_oak_fence"
SPRUCE_TRAPDOOR = "minecraft:spruce_trapdoor"
DARK_TRAPDOOR = "minecraft:dark_oak_trapdoor"
BAMBOO_TRAPDOOR = "minecraft:bamboo_trapdoor"

DAUB_FRAME = "supplementaries:daub_frame"
DAUB_BRACE = "supplementaries:daub_cross_brace"
SANDSTONE = "minecraft:smooth_sandstone"

BLUE_SHINGLES = "quark:blue_shingles"
CYAN_SHINGLES = "quark:cyan_shingles"
BLACK_SHINGLES = "quark:black_shingles"
DEEPSLATE = "minecraft:polished_deepslate"
CELADON = "minecraft:dark_prismarine"

GLASS_PANE = "minecraft:light_blue_stained_glass_pane"
SPRUCE_DOOR = "minecraft:spruce_door"
SPRUCE_SHELF = "quark:spruce_bookshelf"
DARK_SHELF = "quark:dark_oak_bookshelf"
TABLE = "handcrafted:spruce_table"
CHAIR = "handcrafted:spruce_chair"
BENCH = "handcrafted:spruce_bench"
TEA_TABLE = "twigs:spruce_table"
LANTERN = "minecraft:lantern"
SHROOMLIGHT = "minecraft:shroomlight"
BAMBOO_POT = "minecraft:potted_bamboo"

DIRS = {"east": (1, 0), "west": (-1, 0), "south": (0, 1), "north": (0, -1)}

# Archive Hall structural coordinates (Primary Mass, X=0..11, Z=-5..5)
HALL_COLS_X = (0, 3, 8, 11)
HALL_COLS_Z = (-5, -2, 2, 5)
HALL_OUTER_POSTS = (
    {(x, z) for x in HALL_COLS_X for z in (-5, 5)}
    | {(x, z) for x in (0, 11) for z in (-2, 2)}
)

# Upper mezzanine & recessed viewing veranda (Y=7..11, X=1..10, Z=-4..4)
UPPER_POSTS = {
    (1, -4), (4, -4), (7, -4), (10, -4),
    (1, 0), (4, -2), (4, 2), (10, 0),
    (1, 4), (4, 4), (7, 4), (10, 4),
}

# Interior 2-wide staircase footprint (ascending south along East bay X=8..9)
STAIR_OPENING = {(x, z) for x in (8, 9) for z in (-1, 0, 1)}

# West Cantilevered Lantern Belvedere chamfered deck (X=-8..-3, Z=-3..3)
BELVEDERE_DECK = {
    (x, z)
    for x in range(-8, -2)
    for z in range(-3, 4)
    if not (x in (-8, -3) and z in (-3, 3))
}
BELVEDERE_POSTS = {(-7, -2), (-7, 2), (-3, -2), (-3, 2)}


class ArchiveBuilder:
    """Helper wrapping Building and hierarchical component part labels."""

    def __init__(self):
        self.building = Building("栖霞山馆 · Cliffside Lantern Archive")
        self.parts = {}

    def set(self, label, x, y, z, block, **state):
        self.building.place((x, y, z), block, **state)
        self.parts[x, y, z] = label

    def set_if_empty(self, label, x, y, z, block, **state):
        if (x, y, z) not in self.building.blocks:
            self.set(label, x, y, z, block, **state)

    def log(self, label, x, y, z, block=DARK_LOG, axis="y"):
        self.set(label, x, y, z, block, axis=axis)

    def stair(self, label, x, y, z, block, facing, half="bottom", shape="straight"):
        self.set(label, x, y, z, block, facing=facing, half=half, shape=shape, waterlogged="false")

    def slab(self, label, x, y, z, block, half="bottom"):
        self.set(label, x, y, z, block, type=half, waterlogged="false")

    def fence(self, label, points, y, anchors=()):
        connected = set(points) | set(anchors)
        for x, z in points:
            conn = {
                name: "true" if (x + dx, z + dz) in connected else "false"
                for name, (dx, dz) in DIRS.items()
            }
            self.set(label, x, y, z, DARK_FENCE, **conn, waterlogged="false")

    def pane(self, label, x, y, z, *, east=False, west=False, north=False, south=False):
        self.set(
            label, x, y, z, GLASS_PANE,
            east=str(east).lower(),
            west=str(west).lower(),
            north=str(north).lower(),
            south=str(south).lower(),
            waterlogged="false",
        )

    def trapdoor(self, label, x, y, z, facing, *, block=SPRUCE_TRAPDOOR, open_state=True, half="bottom"):
        self.set(
            label, x, y, z, block,
            facing=facing,
            half=half,
            open=str(open_state).lower(),
            powered="false",
            waterlogged="false",
        )

    def door(self, label, x, y, z, facing, hinge):
        for half, dy in (("lower", 0), ("upper", 1)):
            self.set(
                label, x, y + dy, z, SPRUCE_DOOR,
                facing=facing,
                half=half,
                hinge=hinge,
                open="false",
                powered="false",
            )

    def lantern(self, label, x, y, z, *, hanging):
        self.set(label, x, y, z, LANTERN, hanging=str(hanging).lower(), waterlogged="false")


def perimeter(points):
    return {
        (x, z)
        for x, z in points
        if any((x + dx, z + dz) not in points for dx, dz in DIRS.values())
    }


def build_cliff_plinth(b: ArchiveBuilder):
    """01 Cliff Plinth — battered tuff-and-andesite retaining podium, entrance stairs & west cliff pier."""
    # Hollow retaining masonry walls at Y=0..1 around the primary hall footprint (X=0..11, Z=-5..5)
    # Fill Y=0 sub-floor across interior (X=1..10, Z=-4..4) so enclosed under-floor void is 1-block high (prevents NPC self-trapping & mob spawns)
    for x in range(0, 12):
        for z in range(-5, 6):
            on_edge = x in (0, 11) or z in (-5, 5)
            corner = x in (0, 11) and z in (-5, 5)
            pier_col = (x, z) in HALL_OUTER_POSTS
            if on_edge:
                for y in (0, 1):
                    if corner:
                        mat = LIMESTONE_BRICK if y == 0 else CHISELED_STONE
                    elif pier_col and y == 1:
                        mat = LIMESTONE_BRICK
                    else:
                        mat = TUFF_BRICK
                    b.set("01 Cliff Plinth/Retaining walls", x, y, z, mat)
            else:
                b.set("01 Cliff Plinth/Subfloor footing", x, 0, z, TUFF_BRICK)
                if x in (4, 7) and z in (-2, 2):
                    b.set("01 Cliff Plinth/Foundation piers", x, 1, z, STONE_BRICK)

    # Battered stone plinth toe at Y=0 (walkable 0.5-block step from Y=-1 ground; adds crisp shadow base)
    for x in range(0, 12):
        if x not in range(4, 8):
            b.stair("01 Cliff Plinth/Battered toe", x, 0, -6, ANDESITE_STAIRS, "south", "bottom")
        b.stair("01 Cliff Plinth/Battered toe", x, 0, 6, ANDESITE_STAIRS, "north", "bottom")
    for z in range(-5, 6):
        b.stair("01 Cliff Plinth/Battered toe", 12, 0, z, ANDESITE_STAIRS, "west", "bottom")
        if z not in range(-2, 3):
            b.stair("01 Cliff Plinth/Battered toe", -1, 0, z, ANDESITE_STAIRS, "east", "bottom")
    for cx, cz in ((-1, -6), (12, -6), (-1, 6), (12, 6)):
        b.slab("01 Cliff Plinth/Battered toe", cx, 0, cz, ANDESITE_SLAB, "bottom")

    # Main floor deck at Y=2 (polished andesite rim, dark oak border, spruce interior, limestone threshold axis)
    for x in range(0, 12):
        for z in range(-5, 6):
            on_rim = x in (0, 11) or z in (-5, 5)
            in_porch = z == -5 and 4 <= x <= 7
            if in_porch:
                mat = LIMESTONE if x in (5, 6) else ANDESITE
            elif on_rim:
                mat = ANDESITE
            elif (x in (5, 6) and z <= 0) or (z in (-1, 0, 1) and x <= 5):
                mat = LIMESTONE if (x in (5, 6) and z in (-4, -3)) else SPRUCE_PLANKS
            elif x in (1, 10) or z in (-4, 4):
                mat = DARK_PLANKS
            else:
                mat = VERTICAL_SPRUCE
            b.set("01 Cliff Plinth/Floor deck", x, 2, z, mat)

    # North axial entrance staircase (X=4..7, Z=-9..-6) rising smoothly from ground Y=-1 to deck Y=2
    for x in range(4, 8):
        # Threshold apron at Y=0 bottom slab (top=0.5 above ground Y=-1 -> entry_step_gap == 0!)
        b.slab("01 Cliff Plinth/North entrance steps", x, 0, -9, ANDESITE_SLAB, "bottom")
        # Step 1 (Y=0): N edge 0.5 -> S edge 1.0
        b.stair("01 Cliff Plinth/North entrance steps", x, 0, -8, ANDESITE_STAIRS, "south", "bottom")
        # Step 2 (Y=1): N edge 1.5 -> S edge 2.0
        b.set("01 Cliff Plinth/North entrance steps", x, 0, -7, TUFF_BRICK)
        b.stair("01 Cliff Plinth/North entrance steps", x, 1, -7, ANDESITE_STAIRS, "south", "bottom")
        # Step 3 (Y=2): N edge 2.5 -> S edge 3.0 (flush with Y=2 porch deck top=3.0!)
        b.set("01 Cliff Plinth/North entrance steps", x, 0, -6, TUFF_BRICK)
        b.set("01 Cliff Plinth/North entrance steps", x, 1, -6, TUFF_BRICK)
        b.stair("01 Cliff Plinth/North entrance steps", x, 2, -6, ANDESITE_STAIRS, "south", "bottom")

    # Stepped cheek walls flanking the entrance steps (topped with fences/lanterns so zero unreachable ledges)
    for x in (3, 8):
        b.set("01 Cliff Plinth/Step cheeks", x, 0, -8, CHISELED_STONE)
        b.set("01 Cliff Plinth/Step cheeks", x, 0, -7, TUFF_BRICK)
        b.set("01 Cliff Plinth/Step cheeks", x, 1, -7, LIMESTONE_BRICK)
        b.set("01 Cliff Plinth/Step cheeks", x, 0, -6, TUFF_BRICK)
        b.set("01 Cliff Plinth/Step cheeks", x, 1, -6, TUFF_BRICK)
        b.set("01 Cliff Plinth/Step cheeks", x, 2, -6, LIMESTONE_BRICK)
        # Fence bollards + lanterns (non-walkable tops; warm arrival beacons)
        b.fence("01 Cliff Plinth/Step cheeks", {(x, -8)}, 1, set())
        b.lantern("01 Cliff Plinth/Step cheeks", x, 2, -8, hanging=False)
        b.fence("01 Cliff Plinth/Step cheeks", {(x, -7)}, 2, {(x, -6)})
        b.fence("01 Cliff Plinth/Step cheeks", {(x, -6)}, 3, {(x, -5)})

    # West stepped cliffside masonry pier grounding the Cantilevered Lantern Belvedere (Y=0..2)
    for x in (-5, -4):
        for z in range(-2, 3):
            for y in (0, 1):
                mat = CHISELED_STONE if (x == -5 and z == 0 and y == 1) else (
                    LIMESTONE_BRICK if abs(z) == 2 else TUFF_BRICK
                )
                b.set("01 Cliff Plinth/Belvedere cliff pier", x, y, z, mat)
    # West stone footing buttress spur at X=-6, Z=-1..1, Y=0 (keeps cantilever span <= 3 blocks!)
    for z in (-1, 0, 1):
        b.set("01 Cliff Plinth/Belvedere cliff pier", -6, 0, z, TUFF_BRICK)
        b.stair("01 Cliff Plinth/Belvedere cliff pier", -6, 1, z, ANDESITE_STAIRS, "east", "top")

    # Aligned under-deck corbels directly beneath outer columns (-7, 3, ±2), tying back into X=-5 pier
    # Leave X=-8 underside open cliff void so the west deck edge reads as a clean 3-block cantilever
    for z in (-2, 2):
        b.stair("01 Cliff Plinth/Cantilever corbel arch", -6, 1, z, ANDESITE_STAIRS, "east", "top")
        b.stair("01 Cliff Plinth/Cantilever corbel arch", -7, 1, z, DARK_STAIRS, "east", "top")
    # Centerline stone corbel bracket at Z=0
    b.stair("01 Cliff Plinth/Cantilever corbel arch", -7, 1, 0, ANDESITE_STAIRS, "east", "top")

    # Under-bridge stone-and-timber arch connecting Belvedere pier (X=-4) to Main Plinth (X=0)
    bridge_arch = list(cubic_cells((-4, 0), (-3, 1), (-1, 1), (0, 0)))
    for z in (-2, 2):
        for cx, cy in bridge_arch:
            if cx in (-3, -2, -1) and cy == 1:
                if cx == -3:
                    b.stair("01 Cliff Plinth/Bridge arch", cx, 1, z, ANDESITE_STAIRS, "west", "top")
                elif cx == -1:
                    b.stair("01 Cliff Plinth/Bridge arch", cx, 1, z, ANDESITE_STAIRS, "east", "top")
                else:
                    b.slab("01 Cliff Plinth/Bridge arch", cx, 1, z, ANDESITE_SLAB, "top")


def build_archive_hall(b: ArchiveBuilder):
    """02 Archive Hall — proud dark oak colonnade, 1-block recessed daub/stone walls, doors & upper mezzanine."""
    # Ground-floor proud outer colonnade (Y=3..6)
    for x, z in HALL_OUTER_POSTS:
        for y in range(3, 6):
            b.log("02 Archive Hall/Outer columns", x, y, z, DARK_LOG, "y")
        b.set("02 Archive Hall/Bracket capitals", x, 6, z, DARK_PLANKS)

    # Outer tie beams at Y=6 connecting the colonnade
    for z in (-5, 5):
        for x in range(0, 12):
            if (x, z) not in HALL_OUTER_POSTS:
                b.log("02 Archive Hall/Tie beams", x, 6, z, DARK_LOG, "x")
    for x in (0, 11):
        for z in range(-4, 5):
            if (x, z) not in HALL_OUTER_POSTS:
                b.log("02 Archive Hall/Tie beams", x, 6, z, DARK_LOG, "z")

    # Under-eave timber corbel brackets projecting 1 block outward from key columns (Y=5..6)
    for x, z in HALL_OUTER_POSTS:
        arms = []
        if z == -5:
            arms.append(("south", 0, -1))
        elif z == 5:
            arms.append(("north", 0, 1))
        if x == 11:
            arms.append(("west", 1, 0))
        elif x == 0 and z in (-5, 5):
            arms.append(("east", -1, 0))
        for facing, dx, dz in arms:
            b.stair("02 Archive Hall/Eave brackets", x + dx, 5, z + dz, DARK_STAIRS, facing, "top")

    # Perimeter colonnade balustrades at Y=3 (keep porch X=4..7 Z=-5 and west bridge Z=-1..1 X=0 wide open!)
    north_rail = {(x, -5) for x in (1, 2, 9, 10)}
    south_rail = {(x, 5) for x in range(1, 11) if (x, 5) not in HALL_OUTER_POSTS}
    east_rail = {(11, z) for z in range(-4, 5) if (11, z) not in HALL_OUTER_POSTS}
    west_rail = {(0, z) for z in (-4, -3, 3, 4)}
    b.fence("02 Archive Hall/Colonnade rails", north_rail | south_rail | east_rail | west_rail, 3, HALL_OUTER_POSTS)

    # Hanging lanterns beneath the North Entrance Porch eave
    for x in (4, 7):
        b.lantern("02 Archive Hall/Porch lanterns", x, 5, -5, hanging=True)

    # 1-block recessed ground-floor enclosure walls (X=1..10, Z=-4..4, Y=3..6)
    # Corner and bay timber studs inside the recessed wall plane
    wall_studs = {
        (1, -4), (4, -4), (7, -4), (10, -4),
        (1, 4), (4, 4), (7, 4), (10, 4),
        (1, -2), (1, 2), (10, -2), (10, 2),
    }
    for x, z in wall_studs:
        for y in range(3, 7):
            b.log("02 Archive Hall/Wall framing", x, y, z, SPRUCE_LOG if x in (4, 7) else DARK_LOG, "y")

    # North wall (Z=-4): paired double doors at X=5..6 (for facing=south, west leaf X=5 is right hinge, east leaf X=6 is left hinge -> handles meet at center & pass DoorBlock.getHinge!)
    b.door("02 Archive Hall/North double doors", 5, 3, -4, "south", "right")
    b.door("02 Archive Hall/North double doors", 6, 3, -4, "south", "left")
    for x in (5, 6):
        b.set("02 Archive Hall/North facade", x, 5, -4, DAUB_BRACE)
        b.log("02 Archive Hall/North facade", x, 6, -4, DARK_LOG, "x")
    for x in (2, 3, 8, 9):
        b.set("02 Archive Hall/North facade", x, 3, -4, LIMESTONE)
        b.pane("02 Archive Hall/Windows", x, 4, -4, east=True, west=True)
        b.pane("02 Archive Hall/Windows", x, 5, -4, east=True, west=True)
        b.log("02 Archive Hall/North facade", x, 6, -4, DARK_LOG, "x")

    # South wall (Z=4): warm daub-and-sandstone archive backing with central reading window (X=5..6)
    for x in range(2, 10):
        if (x, 4) in wall_studs:
            continue
        if x in (5, 6):
            b.set("02 Archive Hall/South facade", x, 3, 4, LIMESTONE)
            b.pane("02 Archive Hall/Windows", x, 4, 4, east=True, west=True)
            b.pane("02 Archive Hall/Windows", x, 5, 4, east=True, west=True)
        else:
            b.set("02 Archive Hall/South facade", x, 3, 4, SANDSTONE)
            b.set("02 Archive Hall/South facade", x, 4, 4, DAUB_FRAME)
            b.set("02 Archive Hall/South facade", x, 5, 4, DAUB_BRACE if x in (2, 9) else DAUB_FRAME)
        b.log("02 Archive Hall/South facade", x, 6, 4, DARK_LOG, "x")

    # East wall (X=10): protects the interior stair with high clerestory windows
    for z in range(-3, 4):
        if (10, z) in wall_studs:
            continue
        if z in (-1, 0, 1):
            b.set("02 Archive Hall/East facade", 10, 3, z, SANDSTONE)
            b.set("02 Archive Hall/East facade", 10, 4, z, DAUB_FRAME)
            b.pane("02 Archive Hall/Windows", 10, 5, z, north=True, south=True)
        else:
            b.set("02 Archive Hall/East facade", 10, 3, z, SANDSTONE)
            b.set("02 Archive Hall/East facade", 10, 4, z, DAUB_FRAME)
            b.set("02 Archive Hall/East facade", 10, 5, z, DAUB_BRACE)
        b.log("02 Archive Hall/East facade", 10, 6, z, DARK_LOG, "z")

    # West wall (X=1): wide framed portal (Z=-1..1, Y=3..5) opening to the Covered Gallery Bridge!
    for z in range(-3, 4):
        if (1, z) in wall_studs:
            continue
        if z in (-1, 0, 1):
            # Open framed gallery portal; transom lintel at Y=6
            b.log("02 Archive Hall/West portal", 1, 6, z, DARK_LOG, "z")
        else:
            b.set("02 Archive Hall/West facade", 1, 3, z, LIMESTONE)
            b.pane("02 Archive Hall/Windows", 1, 4, z, north=True, south=True)
            b.set("02 Archive Hall/West facade", 1, 5, z, DAUB_FRAME)
            b.log("02 Archive Hall/West facade", 1, 6, z, DARK_LOG, "z")

    # --- Upper Floor Deck (Y=7), Rare-Scroll Mezzanine (X=4..10) & Recessed Viewing Veranda (X=1..3) ---
    for x in range(1, 11):
        for z in range(-4, 5):
            if (x, z) in STAIR_OPENING:
                continue
            on_edge = x in (1, 10) or z in (-4, 4)
            is_veranda = x <= 3
            if on_edge:
                mat = DARK_PLANKS
            elif is_veranda:
                mat = SPRUCE_PLANKS
            else:
                mat = VERTICAL_SPRUCE
            b.set("02 Archive Hall/Upper floor deck", x, 7, z, mat)

    # Upper structural timber columns (Y=8..11)
    for x, z in UPPER_POSTS:
        for y in range(8, 11):
            b.log("02 Archive Hall/Upper columns", x, y, z, DARK_LOG, "y")
        b.set("02 Archive Hall/Upper tie beams", x, 11, z, DARK_PLANKS)

    # Upper tie beams at Y=11 along perimeter wall plates (keeping central mezzanine vaulted up to collar beams)
    for z in (-4, 4):
        for x in range(1, 11):
            if (x, z) not in UPPER_POSTS:
                b.log("02 Archive Hall/Upper tie beams", x, 11, z, DARK_LOG, "x")
    for x in (1, 10):
        for z in range(-3, 4):
            if (x, z) not in UPPER_POSTS:
                b.log("02 Archive Hall/Upper tie beams", x, 11, z, DARK_LOG, "z")
    for z in (-3, 3):
        b.log("02 Archive Hall/Upper tie beams", 4, 11, z, DARK_LOG, "z")
    # High collar beams at Y=13..14 directly beneath the vaulted roof slopes (no inaccessible attic ledges)
    for x in (4, 7):
        for z in range(-2, 3):
            b.log("02 Archive Hall/Vaulted collar beams", x, 13, z, DARK_LOG, "z")
    for x in range(2, 10):
        b.log("02 Archive Hall/Vaulted collar beams", x, 14, 0, DARK_LOG, "x")

    # Upper under-eave brackets at Y=10..11
    for x, z in UPPER_POSTS:
        if z == -4:
            b.stair("02 Archive Hall/Upper eave brackets", x, 10, z - 1, DARK_STAIRS, "south", "top")
        elif z == 4:
            b.stair("02 Archive Hall/Upper eave brackets", x, 10, z + 1, DARK_STAIRS, "north", "top")
        if x == 1 and z in (-4, 0, 4):
            b.stair("02 Archive Hall/Upper eave brackets", x - 1, 10, z, DARK_STAIRS, "east", "top")
        elif x == 10 and z in (-4, 0, 4):
            b.stair("02 Archive Hall/Upper eave brackets", x + 1, 10, z, DARK_STAIRS, "west", "top")

    # Upper Rare-Scroll Mezzanine walls (X=4..10, Z=-4..4, Y=8..10)
    # North upper wall (Z=-4, X=5..9): reading window overlooking the north arrival court
    for x in range(5, 10):
        if (x, -4) in UPPER_POSTS:
            continue
        if x in (5, 6):
            b.set("02 Archive Hall/Upper walls", x, 8, -4, SANDSTONE)
            b.pane("02 Archive Hall/Upper windows", x, 9, -4, east=True, west=True)
            b.set("02 Archive Hall/Upper walls", x, 10, -4, DAUB_FRAME)
        else:
            b.set("02 Archive Hall/Upper walls", x, 8, -4, SANDSTONE)
            b.set("02 Archive Hall/Upper walls", x, 9, -4, DAUB_FRAME)
            b.set("02 Archive Hall/Upper walls", x, 10, -4, DAUB_BRACE)

    # South upper wall (Z=4, X=5..9): solid archive wall with high ventilation lattice
    for x in range(5, 10):
        if (x, 4) in UPPER_POSTS:
            continue
        b.set("02 Archive Hall/Upper walls", x, 8, 4, SANDSTONE)
        b.set("02 Archive Hall/Upper walls", x, 9, 4, DAUB_FRAME)
        if x in (5, 6):
            b.pane("02 Archive Hall/Upper windows", x, 10, 4, east=True, west=True)
        else:
            b.set("02 Archive Hall/Upper walls", x, 10, 4, DAUB_BRACE)

    # East upper wall (X=10, Z=-3..3): illuminates the staircase and upper hall
    for z in range(-3, 4):
        if (10, z) in UPPER_POSTS:
            continue
        b.set("02 Archive Hall/Upper walls", 10, 8, z, SANDSTONE)
        if z in (-2, -1, 1, 2):
            b.pane("02 Archive Hall/Upper windows", 10, 9, z, north=True, south=True)
        else:
            b.set("02 Archive Hall/Upper walls", 10, 9, z, DAUB_FRAME)
        b.set("02 Archive Hall/Upper walls", 10, 10, z, DAUB_FRAME)

    # Mezzanine-to-Veranda partition wall (X=4, Z=-3..3): grand 3-wide open portal at Z=-1..1 flanked by (4, ±2) columns!
    for z in (-3, 3):
        b.set("02 Archive Hall/Upper walls", 4, 8, z, SANDSTONE)
        b.pane("02 Archive Hall/Upper windows", 4, 9, z, north=True, south=True)
        b.set("02 Archive Hall/Upper walls", 4, 10, z, DAUB_FRAME)
    # Framing transom over the veranda portal (Z=-1..1) using survival-placeable top dark-oak slabs
    for z in (-1, 0, 1):
        b.slab("02 Archive Hall/Veranda portal", 4, 10, z, DARK_SLAB, "top")

    # Upper Exterior Viewing Veranda balustrade (X=1, Z=-4..4 and Z=-4/4, X=2..3)
    veranda_rail = (
        {(1, z) for z in range(-3, 4) if (1, z) not in UPPER_POSTS}
        | {(x, -4) for x in (2, 3)}
        | {(x, 4) for x in (2, 3)}
    )
    b.fence("02 Archive Hall/Upper veranda rail", veranda_rail, 8, UPPER_POSTS)

    # Warm hanging veranda lanterns suspended directly beneath the X=1 perimeter tie beam (Y=11)
    for z in (-2, 2):
        b.lantern("02 Archive Hall/Upper lanterns", 1, 10, z, hanging=True)


def build_lantern_belvedere(b: ArchiveBuilder):
    """03 Lantern Belvedere — covered timber gallery bridge, cantilevered pavilion & glowing lantern cupola."""
    # Covered Gallery Bridge deck (X=-3..0, Z=-2..2, Y=2)
    for x in range(-3, 0):
        for z in range(-2, 3):
            mat = DARK_PLANKS if abs(z) == 2 else (LIMESTONE if z == 0 else SPRUCE_PLANKS)
            b.set("03 Lantern Belvedere/Gallery bridge deck", x, 2, z, mat)
    # Bridge side railings (Z=-2 and Z=2, X=-2..-1)
    bridge_rail = {(x, z) for x in (-2, -1) for z in (-2, 2)}
    b.fence("03 Lantern Belvedere/Gallery bridge rails", bridge_rail, 3, {(-3, -2), (-3, 2), (0, -2), (0, 2)})
    # Bridge tie beams (Y=5), continuous ridge beam (Y=6) and narrow cyan-shingled waist hood (X=-2..0, Y=6..7)
    for x in (-2, -1, 0):
        if x != 0:
            for z in (-2, 2):
                b.log("03 Lantern Belvedere/Gallery bridge roof", x, 5, z, DARK_LOG, "x")
        b.log("03 Lantern Belvedere/Gallery bridge roof", x, 6, 0, DARK_LOG, "x")
        edge_mat = CYAN_SHINGLES if x in (-2, -1) else BLACK_SHINGLES
        ridge_mat = CYAN_SHINGLES if x in (-2, -1) else BLACK_SHINGLES
        b.stair("03 Lantern Belvedere/Gallery bridge roof", x, 6, -2, edge_mat + "_stairs", "south", "bottom")
        b.stair("03 Lantern Belvedere/Gallery bridge roof", x, 6, 2, edge_mat + "_stairs", "north", "bottom")
        b.set("03 Lantern Belvedere/Gallery bridge roof", x, 6, -1, CYAN_SHINGLES)
        b.set("03 Lantern Belvedere/Gallery bridge roof", x, 6, 1, CYAN_SHINGLES)
        b.slab("03 Lantern Belvedere/Gallery bridge roof", x, 7, -1, CYAN_SHINGLES + "_slab", "bottom")
        b.slab("03 Lantern Belvedere/Gallery bridge roof", x, 7, 1, CYAN_SHINGLES + "_slab", "bottom")
        b.slab("03 Lantern Belvedere/Gallery bridge roof", x, 7, 0, ridge_mat + "_slab", "bottom")
    b.lantern("03 Lantern Belvedere/Bridge lantern", -2, 5, 0, hanging=True)

    # Cantilevered Belvedere chamfered deck (Y=2)
    deck_edge = perimeter(BELVEDERE_DECK)
    for x, z in BELVEDERE_DECK:
        if (x, z) in deck_edge:
            mat = DARK_PLANKS
        elif x == -5 and z == 0:
            mat = LIMESTONE
        elif abs(x + 5) <= 1 and abs(z) <= 1:
            mat = VERTICAL_SPRUCE
        else:
            mat = SPRUCE_PLANKS
        b.set("03 Lantern Belvedere/Cantilever deck", x, 2, z, mat)

    # Belvedere outer viewing balustrade (keep bridge entry X=-3, Z=-1..1 open!)
    bridge_entry = {(-3, z) for z in (-1, 0, 1)}
    bollards = {(-8, -2), (-8, 2)}
    belvedere_rail = deck_edge - bridge_entry - BELVEDERE_POSTS - bollards
    b.fence("03 Lantern Belvedere/Viewing balustrade", belvedere_rail | bollards, 3, BELVEDERE_POSTS)
    for bx, bz in bollards:
        b.lantern("03 Lantern Belvedere/Deck lanterns", bx, 4, bz, hanging=False)

    # Belvedere 4 main timber columns (Y=3..6) and tie beams (Y=6)
    for x, z in BELVEDERE_POSTS:
        for y in range(3, 6):
            b.log("03 Lantern Belvedere/Pavilion columns", x, y, z, DARK_LOG, "y")
        b.set("03 Lantern Belvedere/Pavilion beams", x, 6, z, DARK_PLANKS)

    for x in range(-6, -3):
        b.log("03 Lantern Belvedere/Pavilion beams", x, 6, -2, DARK_LOG, "x")
        b.log("03 Lantern Belvedere/Pavilion beams", x, 6, 2, DARK_LOG, "x")
    for z in range(-1, 2):
        b.log("03 Lantern Belvedere/Pavilion beams", -7, 6, z, DARK_LOG, "z")
        b.log("03 Lantern Belvedere/Pavilion beams", -3, 6, z, DARK_LOG, "z")

    # Under-eave timber brackets projecting from Belvedere columns at Y=5
    for x, z in BELVEDERE_POSTS:
        if x == -7:
            b.stair("03 Lantern Belvedere/Eave brackets", -8, 5, z, DARK_STAIRS, "east", "top")
        if z == -2:
            b.stair("03 Lantern Belvedere/Eave brackets", x, 5, -3, DARK_STAIRS, "south", "top")
        elif z == 2:
            b.stair("03 Lantern Belvedere/Eave brackets", x, 5, 3, DARK_STAIRS, "north", "top")

    # Glowing Lantern Cupola (X=-6..-4, Z=-1..1, Y=7..8) with shroomlight core & open trapdoor fretwork
    for x in (-6, -4):
        for z in (-1, 1):
            b.log("03 Lantern Belvedere/Lantern cupola", x, 7, z, DARK_LOG, "y")
            b.log("03 Lantern Belvedere/Lantern cupola", x, 8, z, DARK_LOG, "y")
    # Warm glowing shroomlight core + hanging lantern suspended below
    b.set("03 Lantern Belvedere/Lantern cupola", -5, 7, 0, SHROOMLIGHT)
    b.set("03 Lantern Belvedere/Lantern cupola", -5, 8, 0, SHROOMLIGHT)
    b.set("03 Lantern Belvedere/Lantern cupola", -5, 6, 0, DARK_PLANKS)
    b.lantern("03 Lantern Belvedere/Lantern cupola", -5, 5, 0, hanging=True)
    # Open bamboo-lattice trapdoor screens rotated 180 deg so thin mullions sit FLUSH on the outer column plane!
    for y in (7, 8):
        b.trapdoor("03 Lantern Belvedere/Lantern cupola", -6, y, 0, "east", block=BAMBOO_TRAPDOOR, open_state=True)
        b.trapdoor("03 Lantern Belvedere/Lantern cupola", -4, y, 0, "west", block=BAMBOO_TRAPDOOR, open_state=True)
        b.trapdoor("03 Lantern Belvedere/Lantern cupola", -5, y, -1, "south", block=BAMBOO_TRAPDOOR, open_state=True)
        b.trapdoor("03 Lantern Belvedere/Lantern cupola", -5, y, 1, "north", block=BAMBOO_TRAPDOOR, open_state=True)

    # Exterior tea seating on the Belvedere deck (clear walk path around to west edge (-7, 2, 0)!)
    b.set("03 Lantern Belvedere/Tea seating", -5, 3, -2, BENCH,
          facing="south", color="none", shape="single", waterlogged="false")
    b.set("03 Lantern Belvedere/Tea seating", -5, 3, 2, BENCH,
          facing="north", color="none", shape="single", waterlogged="false")
    b.set("03 Lantern Belvedere/Tea seating", -5, 3, 0, TEA_TABLE,
          table_leg1="true", table_leg2="true", table_leg3="true", table_leg4="true")
    b.set("03 Lantern Belvedere/Tea seating", -5, 4, 0, BAMBOO_POT)


def _corner_kick(x, z, cx, cz, rx, rz, strength=2.0):
    u = max(0.0, min(3.0, abs(x - cx) - (rx - 3.0))) / 3.0
    v = max(0.0, min(3.0, abs(z - cz) - (rz - 3.0))) / 3.0
    return round(strength * (u ** 1.5) * (v ** 1.5))


def _place_roof_surface(
    b: ArchiveBuilder, heights, label, *, rim_fn, ridge_fn, finial_fn, gable_fn=None, preserve_existing_backing=False
):
    for (x, y, z), form, state in roof_courses(heights, connect_steps=True):
        if form == "backing":
            if gable_fn is not None:
                gable_mat = gable_fn(x, y, z, heights)
                if gable_mat is not None:
                    if gable_mat == DARK_LOG:
                        b.log(label + "/Timber gable", x, y, z, DARK_LOG, "y")
                    else:
                        b.set(label + "/Timber gable", x, y, z, gable_mat)
                    continue
            if preserve_existing_backing:
                b.set_if_empty(label + "/Backing courses", x, y, z, CYAN_SHINGLES)
            else:
                b.set(label + "/Backing courses", x, y, z, CYAN_SHINGLES)
            continue
        is_finial = finial_fn(x, z)
        is_ridge = ridge_fn(x, z)
        is_rim = rim_fn(x, z)
        if is_finial:
            mat = BLACK_SHINGLES
            group = label + "/Corner finials"
        elif is_ridge:
            mat = BLACK_SHINGLES
            group = label + "/Ridge spine"
        elif is_rim:
            mat = BLACK_SHINGLES
            group = label + "/Drip edge and hip ribs"
        else:
            mat = CYAN_SHINGLES
            group = label + "/Tile courses"
        block = mat if form == "block" else f"{mat}_{form}"
        b.set(group, x, y, z, block, **state)


def build_swept_roofs(b: ArchiveBuilder):
    """04 Swept Roof — Archive Hall lower skirt eave, upper hip-and-gable roof & Belvedere cupola roofs."""
    # 1. Archive Hall Lower Skirt Eave (Y=6..7) wrapping outside upper floor core (X=1..10, Z=-4..4)
    lower_heights = {}
    for x in range(-1, 13):
        for z in range(-6, 7):
            if 1 <= x <= 10 and -4 <= z <= 4:
                continue
            # Leave bridge roof junction clear on west side & notch outer bridge waist at (-1, ±3)
            if x <= 0 and -2 <= z <= 2:
                continue
            if x == -1 and abs(z) == 3:
                continue
            # Chamfer outermost corner tips slightly for crisp overhang silhouette
            if x in (-1, 12) and z in (-6, 6):
                continue
            # Preserve continuous timber architrave (X=3..8, Y=6, Z=-5) by stepping roof cleanly to Y=7 bottom slabs (h=15)
            if z == -5 and 3 <= x <= 8:
                lower_heights[x, z] = 15
                continue
            inset_x = min(x - (-1), 12 - x)
            inset_z = min(z - (-6), 6 - z)
            inset = min(inset_x, inset_z)
            kick = 1 if (x in (-1, 12) and z in (-5, 5)) or (z in (-6, 6) and x in (0, 11)) else 0
            lower_heights[x, z] = 13 + min(2, inset) + kick

    _place_roof_surface(
        b, lower_heights, "04 Swept Roof/Lower skirt eave",
        rim_fn=lambda x, z: x in (-1, 12) or z in (-6, 6),
        ridge_fn=lambda x, z: False,
        finial_fn=lambda x, z: (x in (-1, 12) and z in (-5, 5)) or (z in (-6, 6) and x in (0, 11)),
        preserve_existing_backing=True,
    )

    # 2. Archive Hall Upper Swept Hip-and-Gable Roof (歇山起翘主屋面, Y=12..17)
    upper_heights = {}
    rise_by_z = (9, 8, 6, 4, 2, 1, 0)  # |z| = 0..6 (concave East Asian sweep!)
    for x in range(-1, 13):
        for z in range(-6, 7):
            az = abs(z)
            slope = rise_by_z[az]
            # Hip-and-gable transition outside X=2..9
            if x < 2:
                slope = min(slope, 2 * (x - (-1)))
            elif x > 9:
                slope = min(slope, 2 * (12 - x))
            kick = _corner_kick(x, z, 5.5, 0.0, 6.5, 6.0, strength=2.0)
            # Subtle +1 half-block upturned gable ridge tips at X=2 and X=9 (sleek traditional eaves, no bulky chimneys)
            gable_lift = 1 if (x in (2, 9) and az == 0) else 0
            upper_heights[x, z] = 25 + slope + kick + gable_lift

    def upper_gable(x, y, z, heights):
        if x in (2, 9) and abs(z) <= 3:
            if 2 * (y + 1) <= min(heights[x, z - 1], heights[x, z + 1]):
                if z == 0:
                    return DARK_LOG
                return SANDSTONE if abs(z) == 1 else DAUB_FRAME
        return None

    def upper_hip(x, z):
        if x in (-1, 12) or z in (-6, 6):
            return True
        if x < 2 and abs((x - (-1)) - (6 - abs(z))) == 0 and abs(z) >= 3:
            return True
        if x > 9 and abs((12 - x) - (6 - abs(z))) == 0 and abs(z) >= 3:
            return True
        return False

    _place_roof_surface(
        b, upper_heights, "04 Swept Roof/Upper main roof",
        rim_fn=upper_hip,
        ridge_fn=lambda x, z: 2 <= x <= 9 and z == 0,
        finial_fn=lambda x, z: (x in (-1, 12) and abs(z) == 6) or (x in (2, 9) and z == 0),
        gable_fn=upper_gable,
    )

    # Exposed timber ridge beam & king posts
    for x in range(2, 10):
        b.set_if_empty("04 Swept Roof/Roof framing", x, 15, 0, DARK_LOG, axis="x")
    for x in (4, 7):
        for y in range(14, 16):
            b.set_if_empty("04 Swept Roof/Roof framing", x, y, 0, DARK_LOG, axis="y")

    # 3. Belvedere Lower Skirt Eave (Y=6..7) wrapping around the Lantern Cupola (X=-6..-4, Z=-1..1)
    belv_lower = {}
    for x in range(-9, -1):
        for z in range(-4, 5):
            if -6 <= x <= -4 and -1 <= z <= 1:
                continue
            # Leave gallery bridge neck completely articulated at X=-2 (omit -2, ±3 waist slabs & keep -2, ±2 bridge stairs!)
            if x == -2:
                continue
            # Chamfer outer corners to keep cantilever Manhattan span <= 4 and silhouette crisp
            if x in (-9, -8) and z in (-4, 4):
                continue
            if x == -9 and z in (-3, 3):
                continue
            dist_edge = min(x - (-9), (-2) - x, z - (-4), 4 - z)
            kick = 1 if (x == -8 and abs(z) == 3) or (x == -3 and abs(z) == 3) else 0
            belv_lower[x, z] = 13 + min(2, dist_edge) + kick

    _place_roof_surface(
        b, belv_lower, "04 Swept Roof/Belvedere skirt",
        rim_fn=lambda x, z: x == -9 or z in (-4, 4) or (x == -8 and abs(z) == 3) or (x == -3 and abs(z) >= 3),
        ridge_fn=lambda x, z: False,
        finial_fn=lambda x, z: (x == -8 and abs(z) == 3) or (x == -3 and abs(z) == 3),
    )

    # 4. Belvedere Lantern Cupola Pyramid Roof (X=-7..-3, Z=-2..2, Y=9..11) — lightened cyan-shingle canopy, dark apex only
    cupola_heights = {}
    for x in range(-7, -2):
        for z in range(-2, 3):
            dx = abs(x - (-5))
            dz = abs(z)
            d = max(dx, dz)
            rise = (4, 2, 0)[d]  # outer corners h=19 (bottom slabs Y=9), inner ring h=21 (Y=10), apex h=23 (Y=11)
            cupola_heights[x, z] = 19 + rise

    _place_roof_surface(
        b, cupola_heights, "04 Swept Roof/Cupola roof",
        rim_fn=lambda x, z: False,
        ridge_fn=lambda x, z: x == -5 and z == 0,
        finial_fn=lambda x, z: x == -5 and z == 0,
    )
    # Central king-post tie directly under cupola apex backing (-5, 10, 0) for full vertical structural support
    b.log("04 Swept Roof/Cupola roof", -5, 9, 0, DARK_LOG, "y")


def build_interior_and_stairs(b: ArchiveBuilder):
    """05 Interior & Reading Stacks — 2-wide staircase, reading tables, scroll shelves & lanterns."""
    # 1. Generous 2-block-wide interior timber staircase (X=8..9, Z=-2..2, rising smoothly Y=3 -> Y=7)
    for x in (8, 9):
        for step_idx, z in enumerate(range(-2, 3)):
            y = 3 + step_idx
            b.stair("05 Interior & Reading Stacks/Interior stair", x, y, z, SPRUCE_STAIRS, "south", "bottom")
            # Structural dark oak stringer directly beneath treads 2..5
            if y >= 4:
                b.log("05 Interior & Reading Stacks/Stair stringers", x, y - 1, z, DARK_LOG, "z")
        # Close under-stair void with neat floor-to-stringer scroll storage shelves at Z=2,3
        b.set("05 Interior & Reading Stacks/Under-stair stacks", x, 3, 2, DARK_SHELF)
        b.set("05 Interior & Reading Stacks/Under-stair stacks", x, 4, 2, SPRUCE_SHELF)
        b.set("05 Interior & Reading Stacks/Under-stair stacks", x, 5, 2, DARK_PLANKS)
        b.set("05 Interior & Reading Stacks/Under-stair stacks", x, 3, 3, DARK_SHELF)
        b.set("05 Interior & Reading Stacks/Under-stair stacks", x, 4, 3, SPRUCE_SHELF)
        b.set("05 Interior & Reading Stacks/Under-stair stacks", x, 5, 3, DARK_SHELF)

    # Upper stair well protective guardrail along X=7, Z=-1..1 (Y=8), leaving Z=2..3 wide open for egress
    stair_guard = {(7, z) for z in (-1, 0, 1)}
    b.fence("05 Interior & Reading Stacks/Stairwell guard", stair_guard, 8, set())

    # 2. Ground-Floor Reading Hall (Y=3..6): 3-tier archive bookshelves, central reading table & chairs
    # South wall archive stacks (Z=3, X=2..4 & X=7)
    for x in (2, 3, 4, 7):
        b.set("05 Interior & Reading Stacks/Ground archive stacks", x, 3, 3, DARK_SHELF)
        b.set("05 Interior & Reading Stacks/Ground archive stacks", x, 4, 3, SPRUCE_SHELF)
        b.set("05 Interior & Reading Stacks/Ground archive stacks", x, 5, 3, DARK_SHELF)
    # North-west archive stacks flanking the north window (Z=-3, X=2..3)
    for x in (2, 3):
        b.set("05 Interior & Reading Stacks/Ground archive stacks", x, 3, -3, SPRUCE_SHELF)
        b.set("05 Interior & Reading Stacks/Ground archive stacks", x, 4, -3, DARK_SHELF)
        b.set("05 Interior & Reading Stacks/Ground archive stacks", x, 5, -3, SPRUCE_SHELF)

    # Paired reading table tucked under the sunlit south window (X=5..6, Z=3) so the central west vista stays open!
    b.set("05 Interior & Reading Stacks/Reading tables", 5, 3, 3, TABLE,
          color="none", shape="west_side", waterlogged="false")
    b.set("05 Interior & Reading Stacks/Reading tables", 6, 3, 3, TABLE,
          color="none", shape="east_side", waterlogged="false")
    b.lantern("05 Interior & Reading Stacks/Reading lamps", 5, 4, 3, hanging=False)
    b.set("05 Interior & Reading Stacks/Reading lamps", 6, 4, 3, BAMBOO_POT)
    b.set("05 Interior & Reading Stacks/Reading chairs", 5, 3, 2, CHAIR,
          color="none", facing="south", waterlogged="false")
    b.set("05 Interior & Reading Stacks/Reading chairs", 6, 3, 2, CHAIR,
          color="none", facing="south", waterlogged="false")

    # Warm overhead ground-floor reading lanterns
    for x, z in ((3, 0), (6, -1), (6, 2)):
        b.lantern("05 Interior & Reading Stacks/Reading lamps", x, 6, z, hanging=True)

    # 3. Upper Rare-Scroll Mezzanine (Y=8..10): rare-scroll shelves, quiet study desk & lanterns
    # Leave (7, 7, 3) wide open for smooth stair-top landing egress!
    for x in (5, 6):
        b.set("05 Interior & Reading Stacks/Upper rare-scroll stacks", x, 8, 3, DARK_SHELF)
        b.set("05 Interior & Reading Stacks/Upper rare-scroll stacks", x, 9, 3, DARK_SHELF)
        b.set("05 Interior & Reading Stacks/Upper rare-scroll stacks", x, 10, 3, SPRUCE_SHELF)
    # North study desk under the north upper window (X=5..6, Z=-3), chair at (5, 8, -2) leaving (6..7, 7, -2) open!
    b.set("05 Interior & Reading Stacks/Upper study desk", 5, 8, -3, TABLE,
          color="none", shape="west_side", waterlogged="false")
    b.set("05 Interior & Reading Stacks/Upper study desk", 6, 8, -3, TABLE,
          color="none", shape="east_side", waterlogged="false")
    b.lantern("05 Interior & Reading Stacks/Upper study desk", 5, 9, -3, hanging=False)
    b.set("05 Interior & Reading Stacks/Upper study desk", 5, 8, -2, CHAIR,
          color="none", facing="north", waterlogged="false")
    # Overhead mezzanine lanterns hanging directly beneath vaulted collar beams (Y=13)
    b.lantern("05 Interior & Reading Stacks/Upper study desk", 7, 12, 0, hanging=True)
    b.lantern("05 Interior & Reading Stacks/Upper study desk", 4, 12, 0, hanging=True)


def build():
    builder = ArchiveBuilder()
    build_cliff_plinth(builder)
    build_archive_hall(builder)
    build_lantern_belvedere(builder)
    build_swept_roofs(builder)
    build_interior_and_stairs(builder)
    return builder.building, builder.parts
