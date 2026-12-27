package dev.mcaibuilder.bridge.sim;

import com.google.gson.JsonElement;
import com.google.gson.JsonObject;

import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.Locale;
import java.util.Map;
import java.util.Objects;
import java.util.Set;
import java.util.TreeMap;

/**
 * Pure, immutable, registry-free representation of a Minecraft block state for offline CPU simulation
 * and shared geometric/physical rules (zero Bootstrap, fastutil, JOML, or ForgeRegistries dependency).
 */
public record SimBlockState(String id, Map<String, String> properties) {
    public static final SimBlockState AIR = new SimBlockState("minecraft:air", Map.of());
    public static final SimBlockState DIRT = new SimBlockState("minecraft:dirt", Map.of());
    public static final SimBlockState STONE = new SimBlockState("minecraft:stone", Map.of());
    public static final SimBlockState GRASS_BLOCK = new SimBlockState("minecraft:grass_block", Map.of("snowy", "false"));

    private static final Set<String> AIR_IDS = Set.of(
            "minecraft:air", "minecraft:cave_air", "minecraft:void_air"
    );
    private static final Set<String> LIQUID_IDS = Set.of(
            "minecraft:water", "minecraft:flowing_water", "minecraft:lava", "minecraft:flowing_lava"
    );
    private static final Set<String> HAZARD_IDS = Set.of(
            "minecraft:lava", "minecraft:flowing_lava", "minecraft:fire", "minecraft:soul_fire",
            "minecraft:magma_block", "minecraft:cactus", "minecraft:campfire", "minecraft:soul_campfire",
            "minecraft:sweet_berry_bush", "minecraft:wither_rose", "minecraft:powder_snow"
    );
    /**
     * Blocks rejected as clicked placement support in {@code FakePlayersWorker.chooseAim} via
     * {@code Clearance.managed(support)} (block entities, containers, beds, redstone/signal controls, rails, portals).
     */
    private static final Set<String> MANAGED_SUPPORT_PATHS = Set.of(
            "chest", "trapped_chest", "ender_chest", "barrel", "shulker_box",
            "furnace", "blast_furnace", "smoker", "hopper", "dispenser", "dropper",
            "brewing_stand", "enchanting_table", "lectern", "beacon",
            "jukebox", "bell", "chiseled_bookshelf", "decorated_pot",
            "nether_portal", "end_portal", "end_portal_frame", "end_gateway",
            "redstone_wire", "redstone_block", "redstone_torch", "redstone_wall_torch",
            "repeater", "comparator", "redstone_lamp", "observer",
            "piston", "sticky_piston", "piston_head", "daylight_detector",
            "target", "lever", "tripwire", "tripwire_hook", "sculk_sensor", "farmland",
            "rail", "powered_rail", "detector_rail", "activator_rail"
    );

    public SimBlockState {
        Objects.requireNonNull(id, "id");
        if (properties == null || properties.isEmpty()) {
            properties = Map.of();
        } else {
            Map<String, String> sorted = new TreeMap<>(properties);
            properties = Collections.unmodifiableMap(sorted);
        }
    }

    public static SimBlockState of(String id) {
        if (AIR_IDS.contains(id)) {
            return AIR;
        }
        if ("minecraft:dirt".equals(id)) {
            return DIRT;
        }
        return new SimBlockState(id, Map.of());
    }

    public static SimBlockState of(String id, Map<String, String> properties) {
        if (AIR_IDS.contains(id) && (properties == null || properties.isEmpty())) {
            return AIR;
        }
        return new SimBlockState(id, properties);
    }

    public static SimBlockState fromJson(JsonObject json) {
        String id = json.get("id").getAsString();
        Map<String, String> props = new LinkedHashMap<>();
        if (json.has("properties") && json.get("properties").isJsonObject()) {
            for (Map.Entry<String, JsonElement> entry : json.getAsJsonObject("properties").entrySet()) {
                if (!entry.getValue().isJsonNull()) {
                    props.put(entry.getKey(), entry.getValue().getAsString());
                }
            }
        }
        return of(id, props);
    }

    public String path() {
        int colon = id.indexOf(':');
        return colon >= 0 ? id.substring(colon + 1) : id;
    }

    public String namespace() {
        int colon = id.indexOf(':');
        return colon >= 0 ? id.substring(0, colon) : "minecraft";
    }

    public boolean isAir() {
        return AIR_IDS.contains(id);
    }

    public boolean isLiquid() {
        return LIQUID_IDS.contains(id);
    }

    public boolean isHazard() {
        return HAZARD_IDS.contains(id);
    }

    public boolean isGravityBlock() {
        return SimPhysics.isGravityBlockId(id);
    }

    public boolean isReplaceableGroundCover() {
        if (!SimPhysics.isReplaceableGroundCoverId(id)) {
            return false;
        }
        if ("minecraft:snow".equals(id)) {
            String layers = properties.get("layers");
            if (layers != null) {
                try {
                    return Integer.parseInt(layers) <= 2;
                } catch (NumberFormatException ignored) {
                    return true;
                }
            }
        }
        return true;
    }

    public boolean isDoor() {
        String p = path().toLowerCase(Locale.ROOT);
        return "door".equals(p) || p.endsWith("_door");
    }

    public boolean isTrapdoor() {
        String p = path().toLowerCase(Locale.ROOT);
        return "trapdoor".equals(p) || p.endsWith("_trapdoor");
    }

    public boolean isHandOpenableDoor() {
        return isDoor() && !"minecraft:iron_door".equals(id) && !"true".equals(properties.get("powered"));
    }

    public boolean isDoubleHigh() {
        return isDoor() || "minecraft:tall_grass".equals(id) || "minecraft:large_fern".equals(id)
                || "minecraft:sunflower".equals(id) || "minecraft:lilac".equals(id)
                || "minecraft:rose_bush".equals(id) || "minecraft:peony".equals(id)
                || "biomesoplenty:goldenrod".equals(id);
    }

    public boolean isUpperHalf() {
        return "upper".equals(properties.get("half"));
    }

    public boolean isPairedLower() {
        return isDoor() && !isUpperHalf();
    }

    public boolean isStair() {
        return path().endsWith("_stairs");
    }

    public boolean isSlab() {
        return path().endsWith("_slab");
    }

    public boolean isBottomSlab() {
        return isSlab() && "bottom".equals(properties.getOrDefault("type", "bottom"));
    }

    public boolean isTopSlab() {
        return isSlab() && "top".equals(properties.get("type"));
    }

    public boolean isDoubleSlab() {
        return isSlab() && "double".equals(properties.get("type"));
    }

    public boolean isLight() {
        String p = path();
        return "torch".equals(p) || "wall_torch".equals(p) || "soul_torch".equals(p)
                || "soul_wall_torch".equals(p) || "redstone_torch".equals(p) || "redstone_wall_torch".equals(p)
                || "lantern".equals(p) || "soul_lantern".equals(p);
    }

    public boolean isLantern() {
        String p = path();
        return "lantern".equals(p) || "soul_lantern".equals(p) || p.endsWith("_lantern");
    }

    public boolean isPottedPlant() {
        return path().startsWith("potted_");
    }

    public boolean isFlowerPotOrPotted() {
        String p = path();
        return "flower_pot".equals(p) || p.startsWith("potted_");
    }

    public boolean isCarpet() {
        String p = path();
        return "carpet".equals(p) || p.endsWith("_carpet");
    }

    public boolean isInteractive() {
        return SimSneakRule.isInteractiveBlockId(id);
    }

    /** True when an entity's feet/head can occupy this voxel without solid collision. */
    public boolean isPassable() {
        if (isAir() || isReplaceableGroundCover()) {
            return true;
        }
        String p = path().toLowerCase(Locale.ROOT);
        if ("torch".equals(p) || "wall_torch".equals(p) || "soul_torch".equals(p) || "soul_wall_torch".equals(p)
                || "redstone_torch".equals(p) || "redstone_wall_torch".equals(p)
                || "button".equals(p) || p.endsWith("_button")
                || "lever".equals(p) || p.endsWith("_pressure_plate")
                || "sign".equals(p) || p.endsWith("_sign") || p.endsWith("_hanging_sign")
                || "banner".equals(p) || p.endsWith("_banner")
                || "carpet".equals(p) || p.endsWith("_carpet")
                || "ladder".equals(p) || p.endsWith("_ladder")) {
            return true;
        }
        if (isDoor() && "true".equals(properties.get("open"))) {
            return true;
        }
        if ((isTrapdoor() || "fence_gate".equals(p) || p.endsWith("_fence_gate"))
                && "true".equals(properties.get("open"))) {
            return true;
        }
        return false;
    }

    public double collisionMinY() {
        if (isPassable()) {
            return 0.0;
        }
        if (isTopSlab()) {
            return 0.5;
        }
        if (isTrapdoor() && "top".equals(properties.get("half")) && !"true".equals(properties.get("open"))) {
            return 0.8125;
        }
        return 0.0;
    }

    public double collisionMaxY() {
        if (isPassable()) {
            return 0.0;
        }
        String p = path().toLowerCase(Locale.ROOT);
        if (isBottomSlab()) {
            return 0.5;
        }
        if (p.endsWith("_fence") || p.endsWith("_wall")
                || (("fence_gate".equals(p) || p.endsWith("_fence_gate")) && !"true".equals(properties.get("open")))) {
            return 1.5;
        }
        if ("bed".equals(p) || p.endsWith("_bed")) {
            return 0.5625;
        }
        if (isLantern()) {
            return 0.625;
        }
        if (isTrapdoor() && !"true".equals(properties.get("open"))) {
            return "top".equals(properties.get("half")) ? 1.0 : 0.1875;
        }
        if (isFlowerPotOrPotted()) {
            return 0.375;
        }
        return 1.0;
    }

    public boolean hasStepTread() {
        return isStair() && !"top".equals(properties.get("half"));
    }

    /**
     * True when stepping horizontally by {@code (dx, dz)} onto this bottom stair enters its 0.5-high front tread
     * (i.e. movement aligns with {@code facing}, where {@code facing} marks the 1.0-high back of the stair).
     */
    public boolean hasStepTreadForStep(int dx, int dz) {
        if (!hasStepTread()) {
            return false;
        }
        String facing = properties.get("facing");
        if (facing == null) {
            return true;
        }
        return switch (facing) {
            case "north" -> dx == 0 && dz == -1;
            case "south" -> dx == 0 && dz == 1;
            case "west" -> dx == -1 && dz == 0;
            case "east" -> dx == 1 && dz == 0;
            default -> false;
        };
    }

    public boolean isFaceSturdy(SimFace face) {
        if (isAir() || isLiquid() || isHazard() || isPassable()) {
            return false;
        }
        String p = path().toLowerCase(Locale.ROOT);
        if (isLantern() || isFlowerPotOrPotted()
                || p.endsWith("_pane") || "glass_pane".equals(p) || "iron_bars".equals(p) || p.endsWith("_bars")
                || p.endsWith("_fence") || "fence_gate".equals(p) || p.endsWith("_fence_gate")
                || isDoor() || isTrapdoor()
                || "chair".equals(p) || p.endsWith("_chair") || "stool".equals(p) || p.endsWith("_stool")
                || "bed".equals(p) || p.endsWith("_bed")) {
            return false;
        }
        if (p.endsWith("_wall")) {
            return face == SimFace.UP || face == SimFace.DOWN;
        }
        if (isSlab()) {
            if (isDoubleSlab()) {
                return true;
            }
            return isTopSlab() ? face == SimFace.UP : face == SimFace.DOWN;
        }
        if (isStair()) {
            boolean top = "top".equals(properties.get("half"));
            if (face == (top ? SimFace.UP : SimFace.DOWN)) {
                return true;
            }
            String facing = properties.get("facing");
            return facing != null && face.wireName().equals(facing);
        }
        return true;
    }

    /** True when {@code Block.canSupportCenter(level, pos, UP/DOWN)} holds for torches, lanterns, or flower pots. */
    public boolean canSupportCenter(SimFace face) {
        if (isFaceSturdy(face)) {
            return true;
        }
        String p = path().toLowerCase(Locale.ROOT);
        if (face == SimFace.UP) {
            return p.endsWith("_fence") || p.endsWith("_wall") || "hopper".equals(p);
        }
        if (face == SimFace.DOWN) {
            return p.endsWith("_fence") || p.endsWith("_wall") || "chain".equals(p)
                    || "iron_bars".equals(p) || p.endsWith("_bars") || "hopper".equals(p);
        }
        return false;
    }

    public boolean isManagedSupportRejected() {
        String p = path().toLowerCase(Locale.ROOT);
        if (MANAGED_SUPPORT_PATHS.contains(p)) {
            return true;
        }
        return p.endsWith("_chest") || p.endsWith("_barrel") || p.endsWith("_shulker_box")
                || p.endsWith("_bed") || p.endsWith("_fancy_bed")
                || p.endsWith("_button") || p.endsWith("_pressure_plate")
                || p.endsWith("_rail") || p.endsWith("_sign") || p.endsWith("_hanging_sign")
                || p.endsWith("_banner");
    }

    /**
     * True when {@code FakePlayersWorker.chooseAim} permits right-clicking this block to place an adjacent block
     * (rejecting air, liquids, hazards, ground cover, 0-collision thin blocks, flower pots, lanterns, and
     * {@code Clearance.managed} interactive containers/beds/buttons/levers/pressure plates).
     */
    public boolean canClickForSupport() {
        if (isAir() || isLiquid() || isHazard() || isReplaceableGroundCover() || isPassable()) {
            return false;
        }
        if (isManagedSupportRejected() || isFlowerPotOrPotted() || isLantern()) {
            return false;
        }
        return true;
    }

    /**
     * True when this block can structurally bear weight and propagate cantilever/arch support to masonry/framing.
     * Excludes non-load-bearing / passable / decorative blocks (torches, lanterns, carpets, flower pots, buttons,
     * levers, signs, banners, pressure plates, doors, beds, ladders, vines, snow).
     */
    public boolean isLoadBearing() {
        if (isAir() || isLiquid() || isHazard() || isPassable()) {
            return false;
        }
        String p = path().toLowerCase(Locale.ROOT);
        if (isLight() || isLantern() || isFlowerPotOrPotted() || isDoor() || isCarpet()
                || "bed".equals(p) || p.endsWith("_bed") || p.endsWith("_fancy_bed")
                || "ladder".equals(p) || p.endsWith("_ladder")
                || "candle".equals(p) || p.endsWith("_candle")
                || "vine".equals(p) || p.endsWith("_vines") || "snow".equals(p)) {
            return false;
        }
        return true;
    }

    public String primaryItemId() {
        if (isAir() || (isDoubleHigh() && isUpperHalf())) {
            return null;
        }
        if (isPottedPlant()) {
            return "minecraft:flower_pot";
        }
        if ("minecraft:wall_torch".equals(id)) {
            return "minecraft:torch";
        }
        if ("minecraft:soul_wall_torch".equals(id)) {
            return "minecraft:soul_torch";
        }
        if ("minecraft:redstone_wall_torch".equals(id)) {
            return "minecraft:redstone_torch";
        }
        return id;
    }

    public String pottedPlantItemId() {
        if (!isPottedPlant()) {
            return null;
        }
        String plant = path().substring("potted_".length());
        if ("azalea_bush".equals(plant)) {
            plant = "azalea";
        } else if ("flowering_azalea_bush".equals(plant)) {
            plant = "flowering_azalea";
        }
        return namespace() + ":" + plant;
    }

    public int itemUnits() {
        if (isAir() || (isDoubleHigh() && isUpperHalf())) {
            return 0;
        }
        return isDoubleSlab() ? 2 : 1;
    }

    /** Rotate horizontal block state properties clockwise by 0, 90, 180, or 270 degrees. */
    public SimBlockState rotate(int clockwiseDegrees) {
        int norm = ((clockwiseDegrees % 360) + 360) % 360;
        if (norm == 0 || properties.isEmpty()) {
            return this;
        }
        int steps = norm / 90;
        String[] ring = {"north", "east", "south", "west"};
        Map<String, String> updated = new LinkedHashMap<>(properties);
        String facing = properties.get("facing");
        if (facing != null) {
            for (int i = 0; i < 4; i++) {
                if (ring[i].equals(facing)) {
                    updated.put("facing", ring[(i + steps) & 3]);
                    break;
                }
            }
        }
        String axis = properties.get("axis");
        if ((steps & 1) == 1 && ("x".equals(axis) || "z".equals(axis))) {
            updated.put("axis", "x".equals(axis) ? "z" : "x");
        }
        if (properties.containsKey("north") || properties.containsKey("east")
                || properties.containsKey("south") || properties.containsKey("west")) {
            for (String side : ring) {
                updated.remove(side);
            }
            for (int i = 0; i < 4; i++) {
                String val = properties.get(ring[i]);
                if (val != null) {
                    updated.put(ring[(i + steps) & 3], val);
                }
            }
        }
        return of(id, updated);
    }
}
