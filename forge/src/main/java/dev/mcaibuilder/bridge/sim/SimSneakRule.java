package dev.mcaibuilder.bridge.sim;

import java.util.Set;

/**
 * Shared anti-swallow sneak rule: forces Shift sneak ({@code secondaryUse = true}) whenever right-clicking
 * against an interactive neighbor block (chairs, benches, tables, chests, barrels, crafting tables,
 * furnaces, doors, trapdoors, fence gates, beds, workstations, redstone controls, etc.) so block placement
 * is never swallowed by the neighbor's {@code use()} handler returning {@code CONSUME}/{@code SUCCESS}.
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

    private static final String[] INTERACTIVE_SUFFIXES = {
            "_chair", "_bench", "_couch", "_sofa", "_stool", "_seat", "_cushion",
            "_table", "_desk", "_nightstand", "_counter", "_cupboard", "_drawer", "_cabinet", "_wardrobe",
            "_chest", "_barrel", "_shulker_box", "_crate", "_basket", "_safe", "_sack",
            "_door", "_trapdoor", "_fence_gate", "_bed", "_fancy_bed",
            "_button", "_sign", "_hanging_sign", "_anvil", "_furnace", "_stove"
    };

    private SimSneakRule() {}

    public static boolean isInteractiveBlockId(String blockId) {
        if (blockId == null || blockId.isEmpty()) {
            return false;
        }
        int colon = blockId.indexOf(':');
        String path = colon >= 0 ? blockId.substring(colon + 1) : blockId;
        if (INTERACTIVE_PATHS.contains(path) || path.startsWith("potted_")) {
            return true;
        }
        for (String suffix : INTERACTIVE_SUFFIXES) {
            if (path.endsWith(suffix)) {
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
