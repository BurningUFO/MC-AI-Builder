"""Inventory-aware autonomous architectural material substitution advisor.

Analyzes Forge survival `materials` snapshots (requirements, warehouse_items, npc_items)
and proposes geometry- and BlockState-preserving substitutions drawn strictly from
unallocated surplus stock in nearby chests and the Builder NPC's backpack.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
import re
from typing import Any

from src.architect.persona import is_deferrable_furnishing, short_item_name
from src.core.building import Building
from src.core.contracts import (
    SAFE_TOKEN_RE,
    ChatActionButton,
    ChatActionEnvelope,
    ChatActionKind,
)

# ---------------------------------------------------------------------------
# Tool & non-block filtering
# ---------------------------------------------------------------------------

_TOOL_SUFFIXES = (
    "_pickaxe",
    "_axe",
    "_shovel",
    "_hoe",
    "_sword",
)

_EXACT_TOOLS = frozenset({
    "shears",
    "flint_and_steel",
    "brush",
    "fishing_rod",
    "bow",
    "crossbow",
    "shield",
    "trident",
    "elytra",
    "spyglass",
    "compass",
    "clock",
    "lead",
    "name_tag",
})

_NON_SUBSTITUTABLE_UTILITY_OR_ITEM_EXACT = frozenset({
    "air",
    "cave_air",
    "void_air",
    "stick",
    "coal",
    "charcoal",
    "diamond",
    "emerald",
    "lapis_lazuli",
    "redstone",
    "glowstone_dust",
    "quartz",
    "amethyst_shard",
    "flint",
    "clay_ball",
    "brick",
    "nether_brick",
    "book",
    "paper",
    "leather",
    "string",
    "feather",
    "bone",
    "bone_meal",
    "gunpowder",
    "slime_ball",
    "ender_pearl",
    "blaze_rod",
    "blaze_powder",
    "bucket",
    "water_bucket",
    "lava_bucket",
    "milk_bucket",
    "crafting_table",
    "furnace",
    "blast_furnace",
    "smoker",
    "chest",
    "trapped_chest",
    "barrel",
    "ender_chest",
    "shulker_box",
    "anvil",
    "chipped_anvil",
    "damaged_anvil",
    "enchanting_table",
    "brewing_stand",
    "beacon",
    "lectern",
    "grindstone",
    "stonecutter",
    "smithing_table",
    "cartography_table",
    "fletching_table",
    "loom",
    "composter",
    "jukebox",
    "note_block",
    "bell",
    "sand",
    "red_sand",
    "gravel",
    "dirt",
    "coarse_dirt",
    "rooted_dirt",
    "grass_block",
    "podzol",
    "mycelium",
    "mud",
})

_NON_BLOCK_SUFFIXES = (
    "_ingot",
    "_nugget",
    "_dye",
    "_bucket",
    "_seeds",
    "_sapling",
    "_shulker_box",
    "_bed",
    "_boat",
    "_chest_boat",
    "_minecart",
    "_sign",
    "_hanging_sign",
    "_banner",
    "_concrete_powder",
    "_glazed_terracotta",
    "_ore",
    "_spawn_egg",
    "_helmet",
    "_chestplate",
    "_leggings",
    "_boots",
    "_horse_armor",
)

# ---------------------------------------------------------------------------
# Strict geometry / BlockState classes
# ---------------------------------------------------------------------------

_MASONRY_FULL_EXACT = frozenset({
    "stone",
    "smooth_stone",
    "cobblestone",
    "mossy_cobblestone",
    "stone_bricks",
    "mossy_stone_bricks",
    "cracked_stone_bricks",
    "chiseled_stone_bricks",
    "andesite",
    "polished_andesite",
    "diorite",
    "polished_diorite",
    "granite",
    "polished_granite",
    "deepslate",
    "cobbled_deepslate",
    "polished_deepslate",
    "deepslate_bricks",
    "cracked_deepslate_bricks",
    "deepslate_tiles",
    "cracked_deepslate_tiles",
    "chiseled_deepslate",
    "bricks",
    "mud_bricks",
    "packed_mud",
    "sandstone",
    "smooth_sandstone",
    "cut_sandstone",
    "chiseled_sandstone",
    "red_sandstone",
    "smooth_red_sandstone",
    "cut_red_sandstone",
    "chiseled_red_sandstone",
    "terracotta",
    "blackstone",
    "polished_blackstone",
    "polished_blackstone_bricks",
    "cracked_polished_blackstone_bricks",
    "chiseled_polished_blackstone",
    "tuff",
    "calcite",
    "dripstone_block",
    "prismarine",
    "prismarine_bricks",
    "dark_prismarine",
    "end_stone",
    "end_stone_bricks",
    "quartz_block",
    "smooth_quartz",
    "quartz_bricks",
    "chiseled_quartz_block",
    "purpur_block",
    "nether_bricks",
    "red_nether_bricks",
    "cracked_nether_bricks",
    "chiseled_nether_bricks",
})

_LIGHT_BLOCKS = frozenset({
    "lantern",
    "soul_lantern",
    "torch",
    "soul_torch",
})

GEOMETRY_CLASS_LABELS_ZH: dict[str, str] = {
    "stairs": "楼梯/坡瓦构件",
    "slab": "半砖构件",
    "log_axis": "原木/梁柱构件",
    "planks_full": "木板整块",
    "masonry_full": "砖石砌体整块",
    "wall": "石墙/矮墙构件",
    "fence": "栅栏构件",
    "fence_gate": "栅栏门构件",
    "trapdoor": "活板门构件",
    "door": "房门构件",
    "glass_full": "整块玻璃",
    "glass_pane": "玻璃板",
    "light_hanging_or_standing": "照明灯具",
    "bookshelf_block": "书架构件",
    "wool_full": "羊毛整块",
    "concrete_full": "混凝土整块",
    "carpet": "地毯构件",
    "leaves": "树叶构件",
    "shingles_full": "瓦面整块",
}

# ---------------------------------------------------------------------------
# Palette & aesthetic affinity tables
# ---------------------------------------------------------------------------

_TIMBER_DARK = frozenset({"dark_oak", "spruce", "mangrove", "crimson"})
_TIMBER_WARM = frozenset({"oak", "birch", "jungle", "acacia", "bamboo"})
_TIMBER_ACCENT = frozenset({"cherry", "warped", "crimson", "mangrove", "acacia"})
_ALL_TIMBER = _TIMBER_DARK | _TIMBER_WARM | _TIMBER_ACCENT

_STONE_CLASSIC = frozenset({
    "stone_brick",
    "stone_bricks",
    "mossy_stone_brick",
    "mossy_stone_bricks",
    "cracked_stone_bricks",
    "chiseled_stone_bricks",
    "polished_andesite",
    "andesite",
    "cobblestone",
    "mossy_cobblestone",
    "stone",
    "smooth_stone",
    "tuff",
})
_STONE_DARK = frozenset({
    "deepslate_brick",
    "deepslate_bricks",
    "deepslate_tile",
    "deepslate_tiles",
    "cobbled_deepslate",
    "polished_deepslate",
    "deepslate",
    "blackstone",
    "polished_blackstone",
    "polished_blackstone_brick",
    "polished_blackstone_bricks",
    "dark_prismarine",
})
_STONE_WARM = frozenset({
    "brick",
    "bricks",
    "mud_brick",
    "mud_bricks",
    "packed_mud",
    "sandstone",
    "smooth_sandstone",
    "cut_sandstone",
    "red_sandstone",
    "smooth_red_sandstone",
    "terracotta",
    "granite",
    "polished_granite",
    "nether_brick",
    "nether_bricks",
    "red_nether_brick",
    "red_nether_bricks",
})
_STONE_LIGHT = frozenset({
    "diorite",
    "polished_diorite",
    "calcite",
    "quartz",
    "quartz_block",
    "smooth_quartz",
    "quartz_bricks",
    "sandstone",
    "smooth_sandstone",
    "end_stone",
    "end_stone_brick",
    "end_stone_bricks",
})
_ALL_STONE = _STONE_CLASSIC | _STONE_DARK | _STONE_WARM | _STONE_LIGHT

_PAIR_AFFINITY: dict[frozenset[str], tuple[float, str]] = {
    # Dark timber affinities
    frozenset({"dark_oak", "spruce"}): (0.96, "同属深色木系，色调与木构轮廓高度接近"),
    frozenset({"dark_oak", "mangrove"}): (0.90, "同属深暖木系，可保持厚重木构层次"),
    frozenset({"spruce", "mangrove"}): (0.88, "同属深色木系，与深木收边衔接自然"),
    frozenset({"dark_oak", "crimson"}): (0.82, "同属暗调木系，立面明暗对比相近"),
    # Warm timber affinities
    frozenset({"oak", "birch"}): (0.93, "同属浅暖木系，采光观感自然明快"),
    frozenset({"oak", "jungle"}): (0.91, "同属暖调原木系，木纹与色温贴近"),
    frozenset({"birch", "jungle"}): (0.87, "同属浅暖木系，整体材质语言协调"),
    frozenset({"oak", "spruce"}): (0.84, "经典原木与云杉搭配，建筑过渡自然"),
    frozenset({"oak", "acacia"}): (0.83, "同属暖木系，色彩衔接顺滑"),
    frozenset({"jungle", "acacia"}): (0.86, "同属暖棕木系，质感统一"),
    frozenset({"birch", "bamboo"}): (0.86, "同属明亮浅木系，保持清爽立面"),
    frozenset({"oak", "bamboo"}): (0.83, "同属暖黄木系，亮度接近"),
    frozenset({"spruce", "dark_oak"}): (0.96, "同属深色木系，色调与木构轮廓高度接近"),
    frozenset({"dark_oak", "oak"}): (0.78, "同为实木构件，略有明暗对比但结构协调"),
    # Classic & dark stone affinities
    frozenset({"stone_bricks", "polished_andesite"}): (0.95, "同属冷灰石材系，砌体光洁度与色阶贴近"),
    frozenset({"stone_brick", "polished_andesite"}): (0.95, "同属冷灰石材系，砌体光洁度与色阶贴近"),
    frozenset({"stone_bricks", "cobblestone"}): (0.92, "同属经典灰石系，保持稳重石砌质感"),
    frozenset({"stone_brick", "cobblestone"}): (0.92, "同属经典灰石系，保持稳重石砌质感"),
    frozenset({"stone_bricks", "mossy_stone_bricks"}): (0.97, "同源石砖纹理，仅增少量苔蚀层次"),
    frozenset({"stone_brick", "mossy_stone_brick"}): (0.97, "同源石砖纹理，仅增少量苔蚀层次"),
    frozenset({"stone_bricks", "stone"}): (0.91, "同属标准灰石系，色调完全统一"),
    frozenset({"stone_brick", "stone"}): (0.91, "同属标准灰石系，色调完全统一"),
    frozenset({"stone_bricks", "andesite"}): (0.92, "同属中性灰石系，墙面过渡柔和"),
    frozenset({"stone_brick", "andesite"}): (0.92, "同属中性灰石系，墙面过渡柔和"),
    frozenset({"stone_bricks", "deepslate_bricks"}): (0.87, "同属规整石砖砌体，深浅灰过渡稳重"),
    frozenset({"stone_brick", "deepslate_brick"}): (0.87, "同属规整石砖砌体，深浅灰过渡稳重"),
    frozenset({"polished_andesite", "cobblestone"}): (0.90, "同属灰石系，体量观感接近"),
    frozenset({"polished_andesite", "andesite"}): (0.96, "同源安山岩石材，仅表面打磨度略有差别"),
    frozenset({"polished_andesite", "stone"}): (0.93, "同属平整灰石系，视觉一致性高"),
    frozenset({"cobblestone", "andesite"}): (0.92, "同属粗面灰石系，肌理自然相融"),
    frozenset({"cobblestone", "mossy_cobblestone"}): (0.96, "同源圆石砌体，自然过渡无违和感"),
    frozenset({"cobblestone", "cobbled_deepslate"}): (0.86, "同属粗砌碎石肌理，仅色调略深"),
    frozenset({"deepslate_bricks", "deepslate_tiles"}): (0.96, "同属深板岩精砌系，深灰质感高度统一"),
    frozenset({"deepslate_brick", "deepslate_tile"}): (0.96, "同属深板岩精砌系，深灰质感高度统一"),
    frozenset({"deepslate_bricks", "polished_deepslate"}): (0.94, "同源深板岩石材，立面色阶一致"),
    frozenset({"deepslate_bricks", "cobbled_deepslate"}): (0.90, "同源深板岩系，保持深沉石材基调"),
    frozenset({"deepslate_bricks", "polished_blackstone_bricks"}): (0.91, "同属深色精砌石砖系，气场稳重"),
    # Warm masonry affinities
    frozenset({"bricks", "mud_bricks"}): (0.90, "同属暖陶砖砌系，质感温润"),
    frozenset({"brick", "mud_brick"}): (0.90, "同属暖陶砖砌系，质感温润"),
    frozenset({"sandstone", "smooth_sandstone"}): (0.97, "同源砂岩材质，色泽完全统一"),
    frozenset({"sandstone", "cut_sandstone"}): (0.96, "同源砂岩材质，肌理协调"),
    frozenset({"mud_bricks", "sandstone"}): (0.86, "同属暖沙土砌体系，色调温和"),
    frozenset({"mud_brick", "sandstone"}): (0.86, "同属暖沙土砌体系，色调温和"),
    frozenset({"bricks", "terracotta"}): (0.87, "同属暖红陶土系，建筑风格协调"),
    # Light fixtures
    frozenset({"lantern", "soul_lantern"}): (0.95, "同为悬挂/立式灯笼，安装状态完全一致"),
    frozenset({"torch", "soul_torch"}): (0.95, "同为火把类照明，安装位一致"),
    frozenset({"lantern", "torch"}): (0.72, "同属基础照明构件，可保证室内外亮度达标"),
}

_GLASS_COOL = frozenset({"glass", "light_blue", "cyan", "blue", "white", "light_gray"})
_GLASS_WARM = frozenset({"yellow", "orange", "red", "pink", "magenta", "brown"})
_GLASS_DARK = frozenset({"tinted_glass", "gray", "black", "purple", "green", "lime"})

_STRIP_SUFFIX_RE = re.compile(
    r"_(?:fence_gate|trapdoor|stairs|slab|planks|wall|fence|door|log|wood|stem|hyphae|shingles|wool|concrete|carpet|leaves|bookshelf)$"
)


def _canonical_id(item_id: str) -> str:
    cleaned = str(item_id).strip()
    if not cleaned:
        return cleaned
    return cleaned if ":" in cleaned else f"minecraft:{cleaned}"


def _item_path(item_id: str) -> str:
    return str(item_id).strip().split(":", 1)[-1].lower()


def is_tool_item(item_id: str, row: Mapping[str, Any] | None = None) -> bool:
    """Return True if an item/requirement represents a durability tool rather than a building block."""
    if isinstance(row, Mapping) and str(row.get("unit", "")).strip().lower() == "durability":
        return True
    path = _item_path(item_id)
    if not path:
        return False
    return path in _EXACT_TOOLS or path.endswith(_TOOL_SUFFIXES)


def classify_geometry_class(item_id: str) -> str | None:
    """Classify a block/item ID into its strict BlockState & geometry compatibility class.

    Returns None for tools, non-placeable consumables, utility block entities, gravity blocks,
    or bespoke blocks that must not be blindly substituted across incompatible states.
    """
    if not isinstance(item_id, str) or not item_id.strip():
        return None
    if is_tool_item(item_id):
        return None
    path = _item_path(item_id)
    if path in _NON_SUBSTITUTABLE_UTILITY_OR_ITEM_EXACT or path.endswith(_NON_BLOCK_SUFFIXES):
        return None

    # Order matters: check more-specific compound suffixes before shorter suffixes or full blocks.
    if path.endswith("_fence_gate"):
        return "fence_gate"
    if path.endswith("_trapdoor"):
        return "trapdoor"
    if path.endswith("_stairs"):
        return "stairs"
    if path.endswith("_slab"):
        return "slab"
    if path.endswith("_wall"):
        return "wall"
    if path.endswith("_fence"):
        return "fence"
    if path.endswith("_door"):
        return "door"
    if path == "glass_pane" or path.endswith("_stained_glass_pane") or path.endswith("_glass_pane"):
        return "glass_pane"
    if path in ("glass", "tinted_glass") or path.endswith("_stained_glass") or path.endswith("_glass"):
        return "glass_full"
    if path.endswith("_planks"):
        return "planks_full"
    if (
        path.endswith(("_log", "_wood", "_stem", "_hyphae"))
        or path.startswith("stripped_")
        or path == "bamboo_block"
    ):
        return "log_axis"
    if path in _LIGHT_BLOCKS:
        return "light_hanging_or_standing"
    if path == "bookshelf" or "bookshelf" in path:
        return "bookshelf_block"
    if (
        path in _MASONRY_FULL_EXACT
        or path.endswith("_terracotta")
        or path.startswith("mossy_")
        or path.endswith(("_bricks", "_tiles"))
    ):
        return "masonry_full"
    if path.endswith("_wool"):
        return "wool_full"
    if path.endswith("_concrete"):
        return "concrete_full"
    if path.endswith("_carpet"):
        return "carpet"
    if path.endswith("_leaves"):
        return "leaves"
    if path.endswith("_shingles"):
        return "shingles_full"
    return None


def _material_stem(item_id: str, geometry_class: str) -> str:
    path = _item_path(item_id)
    if geometry_class in ("glass_full", "glass_pane"):
        if path in ("glass", "glass_pane"):
            return "glass"
        if path == "tinted_glass":
            return "tinted_glass"
        for suffix in ("_stained_glass_pane", "_stained_glass", "_glass_pane", "_glass"):
            if path.endswith(suffix):
                return path[: -len(suffix)]
        return path
    if geometry_class == "light_hanging_or_standing":
        return path
    if geometry_class == "bookshelf_block":
        if path == "bookshelf":
            return "oak"
        return path.removesuffix("_bookshelf").removesuffix("bookshelf").strip("_") or "oak"
    if geometry_class == "log_axis":
        stem = path.removeprefix("stripped_")
        stem = _STRIP_SUFFIX_RE.sub("", stem)
        return stem.removesuffix("_block") or stem
    if geometry_class == "masonry_full":
        if path.endswith("_terracotta") and path != "terracotta":
            return "terracotta"
        return path
    stem = _STRIP_SUFFIX_RE.sub("", path)
    if stem.endswith("_brick"):
        return stem
    return stem


def _broad_family(stem: str, geometry_class: str) -> str:
    if geometry_class in ("planks_full", "log_axis", "fence", "fence_gate", "door", "trapdoor"):
        if stem in _TIMBER_DARK:
            return "timber_dark"
        if stem in _TIMBER_WARM:
            return "timber_warm"
        if stem in _TIMBER_ACCENT:
            return "timber_accent"
        if stem in ("iron", "copper", "exposed_copper", "weathered_copper", "oxidized_copper"):
            return "metal"
        return "timber_other"
    if geometry_class in ("glass_full", "glass_pane"):
        if stem in _GLASS_COOL:
            return "glass_cool"
        if stem in _GLASS_WARM:
            return "glass_warm"
        if stem in _GLASS_DARK:
            return "glass_dark"
        return "glass_other"
    if geometry_class == "light_hanging_or_standing":
        return "lantern" if "lantern" in stem else "torch"
    if geometry_class == "bookshelf_block":
        return "bookshelf"
    if stem in _TIMBER_DARK:
        return "timber_dark"
    if stem in _TIMBER_WARM:
        return "timber_warm"
    if stem in _TIMBER_ACCENT:
        return "timber_accent"
    if stem in _STONE_CLASSIC:
        return "stone_classic"
    if stem in _STONE_DARK:
        return "stone_dark"
    if stem in _STONE_WARM:
        return "stone_warm"
    if stem in _STONE_LIGHT:
        return "stone_light"
    return "other"


def palette_affinity(missing_item: str, candidate_item: str, geometry_class: str) -> tuple[float, str]:
    """Score aesthetic & material-family affinity in [0.0, 1.0] within the same geometry class."""
    s1 = _material_stem(missing_item, geometry_class)
    s2 = _material_stem(candidate_item, geometry_class)
    if s1 == s2:
        return 0.98, f"同源材质 {s1} 的同型构件，视觉与属性完全一致"

    pair_key = frozenset({s1, s2})
    if pair_key in _PAIR_AFFINITY:
        score, reason = _PAIR_AFFINITY[pair_key]
    else:
        f1 = _broad_family(s1, geometry_class)
        f2 = _broad_family(s2, geometry_class)
        if geometry_class == "bookshelf_block":
            if _item_path(candidate_item) == "bookshelf" or _item_path(missing_item) == "bookshelf":
                score, reason = 0.95, "同属书架家具构件，替换为原版/同系书架观感自然"
            elif f1 == f2:
                score, reason = 0.93, "同属相近木色书架，室内风格高度统一"
            else:
                score, reason = 0.85, "同属书架构件，可完整保留书房/室内陈设功能"
        elif geometry_class in ("glass_full", "glass_pane"):
            if "glass" in (s1, s2):
                score, reason = 0.90, "清玻与染色玻璃同型互换，采光通透且不改窗框结构"
            elif f1 == f2:
                score, reason = 0.92, "同色系玻璃构件，窗面色调一致"
            else:
                score, reason = 0.78, "同型玻璃构件，可保持完整采光与窗洞密封"
        elif f1 == f2 and f1 != "other":
            family_label = {
                "timber_dark": "深色木系",
                "timber_warm": "浅暖木系",
                "timber_accent": "特色木系",
                "stone_classic": "经典灰石系",
                "stone_dark": "深色石材系",
                "stone_warm": "暖色砖石系",
                "stone_light": "浅色石材系",
                "metal": "金属构件系",
            }.get(f1, "同系材质")
            score, reason = 0.89, f"同属{family_label}，整体色温与建筑质感协调"
        elif f1.startswith("timber_") and f2.startswith("timber_"):
            score, reason = 0.76, "同属实木材质体系，结构比例与木作语言一致"
        elif f1.startswith("stone_") and f2.startswith("stone_"):
            score, reason = 0.78, "同属砖石砌体体系，承重观感稳重协调"
        else:
            class_label = GEOMETRY_CLASS_LABELS_ZH.get(geometry_class, geometry_class)
            score, reason = 0.52, f"同属{class_label}，满足几何形态与方块状态兼容要求"

    # Fine-grained BlockState polish bonus for log_axis (stripped vs barked, log vs wood)
    if geometry_class == "log_axis":
        p1, p2 = _item_path(missing_item), _item_path(candidate_item)
        same_stripped = p1.startswith("stripped_") == p2.startswith("stripped_")
        same_form = (p1.endswith("_log") and p2.endswith("_log")) or (p1.endswith("_wood") and p2.endswith("_wood"))
        if same_stripped:
            score = min(0.99, score + 0.03)
        else:
            score = max(0.40, score - 0.05)
        if same_form:
            score = min(0.99, score + 0.01)

    return round(score, 4), reason


# ---------------------------------------------------------------------------
# Dataclasses
# ---------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class MaterialSubstitution:
    missing_item: str
    missing_count: int
    substitute_item: str
    available_surplus: int
    allocated_count: int
    geometry_class: str
    affinity_reason: str
    affinity_score: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "missing_item": self.missing_item,
            "missing_count": self.missing_count,
            "substitute_item": self.substitute_item,
            "available_surplus": self.available_surplus,
            "allocated_count": self.allocated_count,
            "geometry_class": self.geometry_class,
            "affinity_reason": self.affinity_reason,
            "affinity_score": self.affinity_score,
        }


@dataclass(slots=True)
class ShortageResolutionPlan:
    has_shortage: bool
    fully_resolvable_by_substitution: bool
    substitutions: list[MaterialSubstitution] = field(default_factory=list)
    unresolved_items: list[dict[str, Any]] = field(default_factory=list)
    replace_blocks_rules: list[dict[str, str]] = field(default_factory=list)
    player_pitch_zh: str = ""
    suggested_buttons: list[ChatActionButton] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "has_shortage": self.has_shortage,
            "fully_resolvable_by_substitution": self.fully_resolvable_by_substitution,
            "substitutions": [sub.to_dict() for sub in self.substitutions],
            "unresolved_items": [dict(item) for item in self.unresolved_items],
            "replace_blocks_rules": [dict(rule) for rule in self.replace_blocks_rules],
            "player_pitch_zh": self.player_pitch_zh,
            "suggested_buttons": [btn.to_dict() for btn in self.suggested_buttons],
        }

    def to_chat_envelope(self, material_lines: Sequence[str] = ()) -> ChatActionEnvelope:
        reply = (self.player_pitch_zh or "已完成当前库存与缺料核对。").strip()[:600]
        return ChatActionEnvelope(
            reply_text=reply,
            buttons=tuple(self.suggested_buttons[:8]),
            material_lines=tuple(str(line)[:300] for line in material_lines[:16]),
        )


# ---------------------------------------------------------------------------
# Surplus accounting & requirement extraction
# ---------------------------------------------------------------------------

def _as_nonneg_int(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        return max(0, int(value))
    return 0


def _derive_requirements_from_blueprint(
    *,
    plan_actions: Sequence[Mapping[str, Any]] | None = None,
    building: Building | None = None,
    npc_items: Mapping[str, int],
    warehouse_items: Mapping[str, int],
) -> dict[str, dict[str, Any]]:
    counts: Counter[str] = Counter()
    if plan_actions:
        for step in plan_actions:
            if not isinstance(step, Mapping):
                continue
            item_id = step.get("item_id")
            if item_id is None:
                if step.get("block_entity") is not None:
                    continue
                item_id = step.get("id")
            if not isinstance(item_id, str) or not item_id.strip():
                continue
            props = step.get("properties") if isinstance(step.get("properties"), Mapping) else {}
            if _item_path(item_id).endswith("_door") and props.get("half") == "upper":
                continue
            canon = _canonical_id(item_id)
            if _item_path(canon) in ("air", "cave_air", "void_air"):
                continue
            units = 2 if (_item_path(canon).endswith("_slab") and props.get("type") == "double") else 1
            counts[canon] += units
    elif building is not None:
        for block in building.blocks.values():
            state = block.state
            canon = _canonical_id(state.block_id)
            path = _item_path(canon)
            if path in ("air", "cave_air", "void_air"):
                continue
            props = dict(state.properties)
            if path.endswith("_door") and props.get("half") == "upper":
                continue
            units = 2 if (path.endswith("_slab") and props.get("type") == "double") else 1
            counts[canon] += units

    derived: dict[str, dict[str, Any]] = {}
    for item_id, req in sorted(counts.items()):
        owned_npc = _as_nonneg_int(npc_items.get(item_id, 0))
        owned_wh = _as_nonneg_int(warehouse_items.get(item_id, 0))
        missing = max(0, req - owned_npc - owned_wh)
        derived[item_id] = {
            "unit": "durability" if is_tool_item(item_id) else "items",
            "required": req,
            "npc": owned_npc,
            "warehouse": owned_wh,
            "craftable": 0,
            "missing": missing,
        }
    return derived


def _normalize_item_counts(raw: Mapping[str, Any] | None) -> dict[str, int]:
    if not isinstance(raw, Mapping):
        return {}
    out: dict[str, int] = {}
    for k, v in raw.items():
        if not isinstance(k, str) or not k.strip():
            continue
        count = _as_nonneg_int(v)
        if count > 0:
            canon = _canonical_id(k)
            out[canon] = out.get(canon, 0) + count
    return out


def _normalize_requirements(
    materials_status: Mapping[str, Any],
    *,
    npc_items: Mapping[str, int],
    warehouse_items: Mapping[str, int],
    plan_actions: Sequence[Mapping[str, Any]] | None = None,
    building: Building | None = None,
) -> dict[str, dict[str, Any]]:
    raw_reqs = materials_status.get("requirements")
    if isinstance(raw_reqs, Mapping) and raw_reqs:
        normalized: dict[str, dict[str, Any]] = {}
        for item_id, row in raw_reqs.items():
            if not isinstance(item_id, str) or not isinstance(row, Mapping):
                continue
            canon = _canonical_id(item_id)
            normalized[canon] = {
                "unit": str(row.get("unit") or ("durability" if is_tool_item(canon) else "items")),
                "required": _as_nonneg_int(row.get("required", 0)),
                "npc": _as_nonneg_int(row.get("npc", npc_items.get(canon, 0))),
                "warehouse": _as_nonneg_int(row.get("warehouse", warehouse_items.get(canon, 0))),
                "craftable": _as_nonneg_int(row.get("craftable", 0)),
                "missing": _as_nonneg_int(row.get("missing", 0)),
                **({"equivalent": _canonical_id(str(row["equivalent"]))} if row.get("equivalent") else {}),
                **({"alternate_owned": _as_nonneg_int(row.get("alternate_owned", 0))} if "alternate_owned" in row else {}),
            }
        return normalized
    return _derive_requirements_from_blueprint(
        plan_actions=plan_actions,
        building=building,
        npc_items=npc_items,
        warehouse_items=warehouse_items,
    )


def compute_free_surplus(
    materials_status: Mapping[str, Any],
    *,
    requirements: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, int]:
    """Compute true unallocated surplus per stocked item:
    free_surplus(cand) = max(0, (npc_items[cand] + warehouse_items[cand]) - requirements[cand].required).
    """
    npc_items = _normalize_item_counts(materials_status.get("npc_items"))
    warehouse_items = _normalize_item_counts(
        materials_status.get("warehouse_items") or materials_status.get("stocked_totals")
    )
    reqs = (
        { _canonical_id(k): v for k, v in requirements.items() if isinstance(v, Mapping) }
        if requirements is not None
        else _normalize_requirements(materials_status, npc_items=npc_items, warehouse_items=warehouse_items)
    )

    all_stocked = set(npc_items) | set(warehouse_items)
    surplus: dict[str, int] = {}
    for cand in sorted(all_stocked):
        total_have = npc_items.get(cand, 0) + warehouse_items.get(cand, 0)
        required = _as_nonneg_int(reqs.get(cand, {}).get("required", 0))
        free = total_have - required
        if free > 0:
            surplus[cand] = free
    return surplus


# ---------------------------------------------------------------------------
# Pitch & Button builders
# ---------------------------------------------------------------------------

def _safe_target_id(target_id: str | None) -> str:
    if isinstance(target_id, str) and SAFE_TOKEN_RE.fullmatch(target_id):
        return target_id
    return "active_job"


def _compose_pitch_zh(
    *,
    has_shortage: bool,
    fully_resolvable: bool,
    substitutions: Sequence[MaterialSubstitution],
    unresolved_items: Sequence[Mapping[str, Any]],
) -> str:
    if not has_shortage:
        return "我盘点了附近箱子和随身背包，当前所需材料都已备齐，无需替换，可以直接继续施工。"

    parts: list[str] = []
    if substitutions:
        swap_clauses = []
        for sub in substitutions[:4]:
            miss_name = short_item_name(sub.missing_item)
            sub_name = short_item_name(sub.substitute_item)
            partial_note = (
                f"（先用现有余量顶上 {sub.allocated_count}/{sub.missing_count} 个）"
                if sub.allocated_count < sub.missing_count
                else ""
            )
            swap_clauses.append(
                f"缺 {miss_name} ×{sub.missing_count} → 建议换用箱内余量 {sub_name}"
                f"（余 {sub.available_surplus} 个，{sub.affinity_reason}）{partial_note}"
            )
        extra = f" 等共 {len(substitutions)} 项替换" if len(substitutions) > 4 else ""
        if fully_resolvable:
            parts.append(
                "我盘点了附近供料箱和背包余量，当前缺料都可以用同型同状态材料无损替换："
                + "；".join(swap_clauses)
                + f"{extra}。这样既保留原有构件朝向与建筑层次，又不用停工等料，确认后我就直接热替换继续建。"
            )
        else:
            parts.append(
                "我盘点了附近供料箱，其中部分缺料可用箱内同型余量替代："
                + "；".join(swap_clauses)
                + f"{extra}。"
            )

    if unresolved_items:
        tools = [u for u in unresolved_items if u.get("kind") == "tool"]
        blocks = [u for u in unresolved_items if u.get("kind") != "tool"]
        if tools:
            tool_desc = "、".join(
                f"{short_item_name(str(t['item']))} ×{t['missing_count']}"
                + (" 耐久" if t.get("unit") == "durability" else "")
                for t in tools[:4]
            )
            parts.append(f"另外还缺少施工工具 {tool_desc}（工具不可用建筑方块替代，需补充或合成到附近箱子）。")
        if blocks:
            blk_desc = "、".join(
                f"{short_item_name(str(b['item']))} ×{b['missing_count']}"
                for b in blocks[:4]
            )
            deferrable_only = all(bool(b.get("deferrable")) for b in blocks)
            if deferrable_only:
                parts.append(
                    f"箱内暂无同型余量可替换的软装有：{blk_desc}，不影响主体封顶，可先跳过后置或补进箱子。"
                )
            else:
                parts.append(
                    f"以下缺料目前箱内暂无足额同型余量：{blk_desc}，请补放进附近供料箱后再让我重扫。"
                )

    return "".join(parts)[:580]


def _build_suggested_buttons(
    *,
    has_shortage: bool,
    replace_blocks_rules: Sequence[Mapping[str, str]],
    unresolved_items: Sequence[Mapping[str, Any]],
    target_id: str | None,
) -> list[ChatActionButton]:
    if not has_shortage:
        return []

    buttons: list[ChatActionButton] = []
    if replace_blocks_rules:
        first_rule = replace_blocks_rules[0]
        payload: dict[str, str] = {}
        from_val = str(first_rule.get("match", ""))
        to_val = str(first_rule.get("block", ""))
        if SAFE_TOKEN_RE.fullmatch(from_val) and SAFE_TOKEN_RE.fullmatch(to_val):
            payload = {"from": from_val, "to": to_val}
        if len(replace_blocks_rules) > 1:
            payload["rules_count"] = str(len(replace_blocks_rules))
        buttons.append(
            ChatActionButton(
                kind=ChatActionKind.APPROVE_MATERIAL_SWAP,
                label="确认替换为箱内同型材料继续",
                target_id=_safe_target_id(target_id),
                payload=payload,
                style="primary",
                hover_text="@Builder 把缺的材料替换成箱子里的现有同型材料继续施工",
            )
        )

    if any(bool(item.get("deferrable")) for item in unresolved_items):
        buttons.append(
            ChatActionButton(
                kind=ChatActionKind.SKIP_SHORTAGE_FURNISHING,
                label="跳过缺料软装继续施工",
                target_id=target_id if (isinstance(target_id, str) and SAFE_TOKEN_RE.fullmatch(target_id)) else None,
                style="secondary",
                hover_text="暂缓紧缺非承重软装，优先完成主体与屋顶施工",
            )
        )

    buttons.append(
        ChatActionButton(
            kind=ChatActionKind.RESCAN_SUPPLY,
            label="补料后重扫箱子",
            target_id=None,
            style="secondary" if buttons else "primary",
            hover_text="将缺口材料或工具放入附近箱子后重新盘点库存",
        )
    )
    return buttons


# ---------------------------------------------------------------------------
# Main public advisor entry point
# ---------------------------------------------------------------------------

def advise_material_shortages(
    materials_status: Mapping[str, Any],
    *,
    plan_actions: Sequence[Mapping[str, Any]] | None = None,
    building: Building | None = None,
    target_id: str | None = None,
    available_mod_blocks: Sequence[str] | Mapping[str, Any] = (),
) -> ShortageResolutionPlan:
    """Analyze missing materials and compute a geometry-safe, non-double-counted substitution plan."""
    if not isinstance(materials_status, Mapping):
        materials_status = {}

    npc_items = _normalize_item_counts(materials_status.get("npc_items"))
    warehouse_items = _normalize_item_counts(
        materials_status.get("warehouse_items") or materials_status.get("stocked_totals")
    )
    requirements = _normalize_requirements(
        materials_status,
        npc_items=npc_items,
        warehouse_items=warehouse_items,
        plan_actions=plan_actions,
        building=building,
    )

    mod_set = set(
        available_mod_blocks.keys()
        if isinstance(available_mod_blocks, Mapping)
        else available_mod_blocks
    )

    def _is_usable_candidate(cand: str) -> bool:
        if cand.startswith("minecraft:"):
            return True
        return not mod_set or cand in mod_set

    missing_entries: list[tuple[str, int, dict[str, Any]]] = []
    for item_id, row in sorted(requirements.items()):
        miss = _as_nonneg_int(row.get("missing", 0))
        if miss > 0:
            missing_entries.append((item_id, miss, row))

    if not missing_entries:
        return ShortageResolutionPlan(
            has_shortage=False,
            fully_resolvable_by_substitution=True,
            substitutions=[],
            unresolved_items=[],
            replace_blocks_rules=[],
            player_pitch_zh=_compose_pitch_zh(
                has_shortage=False,
                fully_resolvable=True,
                substitutions=[],
                unresolved_items=[],
            ),
            suggested_buttons=[],
        )

    # Track remaining free surplus per candidate so cumulative allocations NEVER double-count.
    remaining_surplus = compute_free_surplus(materials_status, requirements=requirements)

    # Pre-classify all surplus candidates by strict geometry class.
    candidates_by_class: dict[str, list[str]] = {}
    for cand, free_qty in remaining_surplus.items():
        if free_qty <= 0 or not _is_usable_candidate(cand):
            continue
        gclass = classify_geometry_class(cand)
        if gclass is not None:
            candidates_by_class.setdefault(gclass, []).append(cand)

    # Separate tools / unclassifiable items from substitutable block classes.
    unresolved_items: list[dict[str, Any]] = []
    block_shortages: list[tuple[str, int, dict[str, Any], str]] = []

    for item_id, miss_count, row in missing_entries:
        if is_tool_item(item_id, row):
            entry: dict[str, Any] = {
                "item": item_id,
                "missing_count": miss_count,
                "original_missing": miss_count,
                "kind": "tool",
                "unit": str(row.get("unit") or "durability"),
                "geometry_class": None,
                "reason": "缺少耐久工具，不可用建筑方块替代，需补充或合成工具。",
                "deferrable": False,
            }
            if row.get("equivalent"):
                entry["equivalent"] = row["equivalent"]
            unresolved_items.append(entry)
            continue

        gclass = classify_geometry_class(item_id)
        if gclass is None:
            unresolved_items.append({
                "item": item_id,
                "missing_count": miss_count,
                "original_missing": miss_count,
                "kind": "block",
                "unit": str(row.get("unit") or "items"),
                "geometry_class": None,
                "reason": "该方块属于特殊功能或独立形态，不自动跨类替换。",
                "deferrable": is_deferrable_furnishing(item_id),
            })
            continue

        block_shortages.append((item_id, miss_count, row, gclass))

    # Order missing items deterministically so the tightest / highest-affinity matches allocate first.
    def _shortage_priority(entry: tuple[str, int, dict[str, Any], str]) -> tuple[int, float, int, str]:
        item_id, miss_count, _, gclass = entry
        compat = [c for c in candidates_by_class.get(gclass, ()) if c != item_id]
        full_count = sum(1 for c in compat if remaining_surplus.get(c, 0) >= miss_count)
        best_aff = max((palette_affinity(item_id, c, gclass)[0] for c in compat), default=0.0)
        return (
            0 if full_count > 0 else 1,
            -best_aff,
            -miss_count,
            item_id,
        )

    block_shortages.sort(key=_shortage_priority)

    substitutions: list[MaterialSubstitution] = []
    replace_blocks_rules: list[dict[str, str]] = []
    # Keep track of blueprint block IDs if a Building was supplied (to ensure clean rule formatting).
    building_block_ids = (
        {_canonical_id(blk.state.block_id) for blk in building.blocks.values()}
        if building is not None
        else None
    )

    for item_id, miss_count, row, gclass in block_shortages:
        compat_cands = [
            c for c in candidates_by_class.get(gclass, ())
            if c != item_id and remaining_surplus.get(c, 0) > 0
        ]
        if not compat_cands:
            unresolved_items.append({
                "item": item_id,
                "missing_count": miss_count,
                "original_missing": miss_count,
                "kind": "block",
                "unit": str(row.get("unit") or "items"),
                "geometry_class": gclass,
                "reason": f"附近箱子与背包暂无可用的同型（{GEOMETRY_CLASS_LABELS_ZH.get(gclass, gclass)}）余量。",
                "deferrable": is_deferrable_furnishing(item_id),
            })
            continue

        # Score compatible candidates by:
        # 1) Aesthetic/material palette affinity (with full single-material coverage prioritized
        #    among harmonious candidates so a single replace_blocks rule cleanly resolves the shortage),
        # 2) Full single-material coverage (free_surplus >= missing_count),
        # 3) Total surplus margin.
        scored: list[tuple[tuple[Any, ...], str, float, str, int]] = []
        for cand in compat_cands:
            avail = remaining_surplus.get(cand, 0)
            aff_score, aff_reason = palette_affinity(item_id, cand, gclass)
            covers_full = avail >= miss_count
            harmonious = aff_score >= 0.65
            # Ranking tuple (descending):
            # - Full coverage with harmonious palette beats partial coverage
            # - Among full-coverage harmonious candidates, higher aesthetic affinity wins first!
            # - If no harmonious full candidate exists, full coverage still beats partial split
            # - Finally, larger surplus margin wins ties
            rank_key = (
                1 if (covers_full and harmonious) else 0,
                1 if covers_full else 0,
                aff_score,
                avail - miss_count,
                avail,
                cand,
            )
            scored.append((rank_key, cand, aff_score, aff_reason, avail))

        scored.sort(key=lambda item: (-item[0][0], -item[0][1], -item[0][2], -item[0][3], -item[0][4], item[1]))

        best_key, best_cand, best_aff, best_reason, best_avail = scored[0]
        if best_avail >= miss_count:
            remaining_surplus[best_cand] = best_avail - miss_count
            substitutions.append(
                MaterialSubstitution(
                    missing_item=item_id,
                    missing_count=miss_count,
                    substitute_item=best_cand,
                    available_surplus=best_avail,
                    allocated_count=miss_count,
                    geometry_class=gclass,
                    affinity_reason=best_reason,
                    affinity_score=best_aff,
                )
            )
            if building_block_ids is None or item_id in building_block_ids:
                replace_blocks_rules.append({"match": item_id, "block": best_cand})
        else:
            # No single candidate covers the entire missing count; allocate greedily without
            # double-counting and report any remaining uncovered deficit in unresolved_items.
            still_needed = miss_count
            # Re-rank for partial allocation: aesthetic affinity first, then largest available surplus.
            partial_ranked = sorted(
                scored,
                key=lambda item: (-item[2], -item[4], item[1]),
            )
            for _, cand, aff_score, aff_reason, _ in partial_ranked:
                if still_needed <= 0:
                    break
                avail_now = remaining_surplus.get(cand, 0)
                if avail_now <= 0:
                    continue
                take = min(still_needed, avail_now)
                remaining_surplus[cand] = avail_now - take
                still_needed -= take
                substitutions.append(
                    MaterialSubstitution(
                        missing_item=item_id,
                        missing_count=miss_count,
                        substitute_item=cand,
                        available_surplus=avail_now,
                        allocated_count=take,
                        geometry_class=gclass,
                        affinity_reason=aff_reason,
                        affinity_score=aff_score,
                    )
                )
            if still_needed > 0:
                unresolved_items.append({
                    "item": item_id,
                    "missing_count": still_needed,
                    "original_missing": miss_count,
                    "covered_by_substitution": miss_count - still_needed,
                    "kind": "block",
                    "unit": str(row.get("unit") or "items"),
                    "geometry_class": gclass,
                    "reason": f"同型库存余量不足以完全覆盖缺口，仍差 {still_needed} 个。",
                    "deferrable": is_deferrable_furnishing(item_id),
                })

    # Stable ordering for output readability
    unresolved_items.sort(key=lambda u: (0 if u.get("kind") == "tool" else 1, -int(u["missing_count"]), str(u["item"])))

    fully_resolvable = len(unresolved_items) == 0
    pitch = _compose_pitch_zh(
        has_shortage=True,
        fully_resolvable=fully_resolvable,
        substitutions=substitutions,
        unresolved_items=unresolved_items,
    )
    buttons = _build_suggested_buttons(
        has_shortage=True,
        replace_blocks_rules=replace_blocks_rules,
        unresolved_items=unresolved_items,
        target_id=target_id,
    )

    return ShortageResolutionPlan(
        has_shortage=True,
        fully_resolvable_by_substitution=fully_resolvable,
        substitutions=substitutions,
        unresolved_items=unresolved_items,
        replace_blocks_rules=replace_blocks_rules,
        player_pitch_zh=pitch,
        suggested_buttons=buttons,
    )
