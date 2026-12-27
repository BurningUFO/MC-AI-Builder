package dev.mcaibuilder.bridge.sim;

import java.util.Locale;
import java.util.Set;

/**
 * Shared anti-swallow sneak rule: forces Shift sneak ({@code secondaryUse = true}) whenever right-clicking
 * against an interactive neighbor block (chairs, benches, tables, stools, chests, barrels, crafting tables,
 * furnaces, stoves, doors, trapdoors, fence gates, beds, workstations, redstone controls, etc.) whether
 * standalone (e.g. {@code quark:stool}) or underscore-suffixed (e.g. {@code handcrafted:spruce_chair}).
 */
public final class SimSneakRule {
    private static final Set<String> INTERACTIVE_PATHS = Set.of(
            "crafting_table", "furnace", "blast_furnace", "smoker",
            "chest", "trapped_chest", "ender_chest", "barrel",
            "anvil", "chipped_anvil", "damaged_anvil",
            "grindstone", "loom", "cartography_table", "smithing_table", "stonecutter",
            "brewing_stand", "enchanting_table", "lectern", "beacon",
            "hopper", "dispenser", "dropper", "composter",
            "cauldron", "water_cauldron", "lava_cauldron", "powder_snow_cauldron",
            "jukebox", "note_block", "bell", "respawn_anchor", "flower_pot", "cake",
            "lever", "repeater", "comparator", "daylight_detector", "chiseled_bookshelf",
            "decorated_pot"
    );

    private static final String[] INTERACTIVE_ROOTS = {
            "chair", "bench", "couch", "sofa", "stool", "seat", "cushion",
            "table", "desk", "nightstand", "counter", "cupboard", "drawer", "cabinet", "wardrobe",
            "chest", "barrel", "shulker_box", "crate", "basket", "safe", "sack",
            "pedestal", "display", "lectern",
            "door", "trapdoor", "fence_gate", "gate", "bed", "fancy_bed",
            "button", "sign", "hanging_sign", "anvil", "furnace", "stove", "oven", "kiln"
    };

    private SimSneakRule() {}

    public static boolean isInteractiveBlockId(String blockId) {
        if (blockId == null || blockId.isEmpty()) {
            return false;
        }
        int colon = blockId.indexOf(':');
        String rawPath = colon >= 0 ? blockId.substring(colon + 1) : blockId;
        String path = rawPath.toLowerCase(Locale.ROOT);
        if (INTERACTIVE_PATHS.contains(path) || path.startsWith("potted_")) {
            return true;
        }
        for (String root : INTERACTIVE_ROOTS) {
            if (path.equals(root) || path.endsWith("_" + root)) {
                return true;
            }
        }
        return false;
    }

    public static boolean shouldSneak(SimBlockState clickedNeighbor, boolean replica) {
        if (replica) {
            return true;
        }
        return clickedNeighbor != null && isInteractiveBlockId(clickedNeighbor.id());
    }
}
