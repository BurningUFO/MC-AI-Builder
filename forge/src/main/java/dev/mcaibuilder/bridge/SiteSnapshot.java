package dev.mcaibuilder.bridge;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import dev.mcaibuilder.bridge.sim.ConnectedStateMatcher;
import dev.mcaibuilder.bridge.sim.SimBlockState;
import net.minecraft.core.BlockPos;
import net.minecraft.world.level.block.Block;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraftforge.registries.ForgeRegistries;

import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;
import java.util.function.Predicate;

/** Records the positions, block IDs, and canonical states a job placed so later revisions only retire NPC-owned blocks. */
final class SiteSnapshot {
    private final Set<BlockPos> footprint = new HashSet<>();
    private final Set<BlockPos> built = new HashSet<>();
    private final Map<BlockPos, String> builtBlockIds = new HashMap<>();
    private final Map<BlockPos, String> builtStateStrings = new HashMap<>();

    void track(BuildPlan plan) {
        footprint.addAll(plan.byPosition().keySet());
    }

    void track(Iterable<WorkStep> steps) {
        for (WorkStep step : steps) {
            footprint.addAll(step.affected());
        }
    }

    Set<BlockPos> footprint() {
        return Set.copyOf(footprint);
    }

    boolean owns(BlockPos pos) {
        return built.contains(pos);
    }

    void recordBuilt(BlockPos pos, String blockId, boolean pairedLower) {
        recordBuilt(pos, blockId, null, pairedLower, null);
    }

    void recordBuilt(BlockPos pos, String blockId, String stateString, boolean pairedLower, String upperStateString) {
        built.add(pos);
        if (blockId != null && !blockId.isEmpty()) {
            builtBlockIds.put(pos, blockId);
        }
        if (stateString != null && !stateString.isEmpty()) {
            builtStateStrings.put(pos, stateString);
        } else {
            builtStateStrings.remove(pos);
        }
        if (pairedLower) {
            BlockPos upper = pos.above();
            built.add(upper);
            if (blockId != null && !blockId.isEmpty()) {
                builtBlockIds.put(upper, blockId);
            }
            if (upperStateString != null && !upperStateString.isEmpty()) {
                builtStateStrings.put(upper, upperStateString);
            } else {
                builtStateStrings.remove(upper);
            }
        }
    }

    void recordRemoved(BlockPos pos, boolean pairedLower, boolean upperHalf) {
        built.remove(pos);
        builtBlockIds.remove(pos);
        builtStateStrings.remove(pos);
        if (pairedLower) {
            BlockPos upper = pos.above();
            built.remove(upper);
            builtBlockIds.remove(upper);
            builtStateStrings.remove(upper);
        }
        if (upperHalf) {
            BlockPos lower = pos.below();
            built.remove(lower);
            builtBlockIds.remove(lower);
            builtStateStrings.remove(lower);
        }
    }

    void revokeExternal(BlockPos pos) {
        if (pos == null) {
            return;
        }
        String blockId = builtBlockIds.get(pos);
        String stateString = builtStateStrings.get(pos);
        SimBlockState parsed = parseStateString(stateString);
        if (blockId == null && parsed != null) {
            blockId = parsed.id();
        }
        built.remove(pos);
        builtBlockIds.remove(pos);
        builtStateStrings.remove(pos);
        if (isDoorBlockId(blockId)) {
            String half = parsed != null ? parsed.properties().get("half") : null;
            if (!"upper".equals(half)) {
                BlockPos above = pos.above();
                if (blockId.equals(builtBlockIds.get(above))) {
                    built.remove(above);
                    builtBlockIds.remove(above);
                    builtStateStrings.remove(above);
                }
            }
            if (!"lower".equals(half)) {
                BlockPos below = pos.below();
                if (blockId.equals(builtBlockIds.get(below))) {
                    built.remove(below);
                    builtBlockIds.remove(below);
                    builtStateStrings.remove(below);
                }
            }
        }
    }

    private static boolean isDoorBlockId(String blockId) {
        if (blockId == null || blockId.isEmpty()) {
            return false;
        }
        int colon = blockId.indexOf(':');
        String path = colon >= 0 ? blockId.substring(colon + 1) : blockId;
        return "door".equals(path) || path.endsWith("_door");
    }

    static String canonicalStateString(BlockState state) {
        if (state == null) {
            return null;
        }
        JsonObject wire = Wire.state(state);
        String id = wire.get("id").getAsString();
        JsonObject props = wire.getAsJsonObject("properties");
        if (props == null || props.size() == 0) {
            return id;
        }
        TreeMap<String, String> sorted = new TreeMap<>();
        for (var entry : props.entrySet()) {
            sorted.put(entry.getKey(), entry.getValue().getAsString());
        }
        StringBuilder out = new StringBuilder(id).append('[');
        boolean first = true;
        for (var entry : sorted.entrySet()) {
            if (!first) {
                out.append(',');
            }
            first = false;
            out.append(entry.getKey()).append('=').append(entry.getValue());
        }
        return out.append(']').toString();
    }

    static SimBlockState parseStateString(String stateString) {
        if (stateString == null || stateString.isBlank()) {
            return null;
        }
        int bracket = stateString.indexOf('[');
        if (bracket < 0) {
            return SimBlockState.of(stateString.trim());
        }
        String id = stateString.substring(0, bracket).trim();
        int end = stateString.lastIndexOf(']');
        String body = end > bracket ? stateString.substring(bracket + 1, end) : stateString.substring(bracket + 1);
        Map<String, String> props = new LinkedHashMap<>();
        if (!body.isBlank()) {
            for (String pair : body.split(",")) {
                int eq = pair.indexOf('=');
                if (eq > 0 && eq < pair.length() - 1) {
                    props.put(pair.substring(0, eq).trim(), pair.substring(eq + 1).trim());
                }
            }
        }
        return SimBlockState.of(id, props);
    }

    private static boolean matchesRecordedState(SimBlockState actualSim, SimBlockState recordedSim) {
        if (actualSim == null || recordedSim == null) {
            return false;
        }
        if (recordedSim.isHandOpenableDoor() && actualSim.isHandOpenableDoor()) {
            return ConnectedStateMatcher.matchesInstalledDoor(actualSim, recordedSim);
        }
        return ConnectedStateMatcher.matches(actualSim, recordedSim);
    }

    boolean ownsBlockId(BlockPos pos, String actualBlockId, String fallbackOldBlockId) {
        if (!built.contains(pos) || actualBlockId == null || "minecraft:air".equals(actualBlockId)) {
            return false;
        }
        String recorded = builtBlockIds.get(pos);
        if (recorded != null) {
            return recorded.equals(actualBlockId);
        }
        return fallbackOldBlockId != null && fallbackOldBlockId.equals(actualBlockId);
    }

    boolean ownsStateString(BlockPos pos, String actualBlockId, String actualStateString,
                            String fallbackOldBlockId, String fallbackOldStateString) {
        if (!built.contains(pos) || actualBlockId == null || "minecraft:air".equals(actualBlockId)) {
            return false;
        }
        String recordedState = builtStateStrings.get(pos);
        if (recordedState != null) {
            if (actualStateString == null || actualStateString.isBlank()) {
                return false;
            }
            if (recordedState.equals(actualStateString)) {
                return true;
            }
            return matchesRecordedState(parseStateString(actualStateString), parseStateString(recordedState));
        }
        String recordedId = builtBlockIds.get(pos);
        if (recordedId != null) {
            return recordedId.equals(actualBlockId);
        }
        if (fallbackOldStateString != null && !fallbackOldStateString.isBlank()
                && actualStateString != null && !actualStateString.isBlank()) {
            if (fallbackOldStateString.equals(actualStateString)) {
                return true;
            }
            return matchesRecordedState(parseStateString(actualStateString), parseStateString(fallbackOldStateString));
        }
        return fallbackOldBlockId != null && fallbackOldBlockId.equals(actualBlockId);
    }

    boolean ownsBlock(BlockPos pos, Block actualBlock, BuildPlan old) {
        if (!built.contains(pos) || actualBlock == null || actualBlock == Blocks.AIR) {
            return false;
        }
        var actualKey = ForgeRegistries.BLOCKS.getKey(actualBlock);
        String actualId = actualKey != null ? actualKey.toString() : null;
        String fallbackOldId = null;
        if (old != null) {
            BuildPlan.Target prev = old.at(pos);
            if (prev != null) {
                var prevKey = ForgeRegistries.BLOCKS.getKey(prev.state().getBlock());
                fallbackOldId = prevKey != null ? prevKey.toString() : null;
            }
        }
        return ownsBlockId(pos, actualId, fallbackOldId);
    }

    boolean ownsBlockState(BlockPos pos, BlockState actual, BuildPlan old) {
        if (!built.contains(pos) || actual == null || actual.isAir()) {
            return false;
        }
        var actualKey = ForgeRegistries.BLOCKS.getKey(actual.getBlock());
        String actualId = actualKey != null ? actualKey.toString() : null;
        String actualState = canonicalStateString(actual);
        String fallbackOldId = null;
        String fallbackOldState = null;
        if (old != null) {
            BuildPlan.Target prev = old.at(pos);
            if (prev != null) {
                var prevKey = ForgeRegistries.BLOCKS.getKey(prev.state().getBlock());
                fallbackOldId = prevKey != null ? prevKey.toString() : null;
                fallbackOldState = canonicalStateString(prev.state());
            }
        }
        return ownsStateString(pos, actualId, actualState, fallbackOldId, fallbackOldState);
    }

    void written(WorkStep step) {
        if (step.remove()) {
            boolean pairedLower = !step.clearance() && step.target().paired();
            boolean upperHalf = ProjectBlocks.upper(step.before());
            for (BlockPos affected : step.affected()) {
                built.remove(affected);
                builtBlockIds.remove(affected);
                builtStateStrings.remove(affected);
            }
            recordRemoved(step.pos(), pairedLower, upperHalf);
        } else {
            var key = ForgeRegistries.BLOCKS.getKey(step.after().getBlock());
            String blockId = key != null ? key.toString() : null;
            String stateString = canonicalStateString(step.after());
            boolean pairedLower = step.target().paired();
            String upperStateString = null;
            if (pairedLower && ProjectBlocks.doubleHigh(step.after())) {
                upperStateString = canonicalStateString(ProjectBlocks.otherHalf(step.after()));
            }
            recordBuilt(step.pos(), blockId, stateString, pairedLower, upperStateString);
        }
    }

    JsonObject json() {
        JsonObject data = new JsonObject();
        data.add("footprint", positions(footprint));
        data.add("built", positions(built));
        JsonArray typed = new JsonArray();
        built.stream().sorted(BuildPlan.BUILD_ORDER).forEach(pos -> {
            String blockId = builtBlockIds.get(pos);
            String stateString = builtStateStrings.get(pos);
            if (blockId != null || stateString != null) {
                JsonObject row = new JsonObject();
                row.add("pos", Wire.position(pos));
                if (blockId != null) {
                    row.addProperty("id", blockId);
                }
                if (stateString != null) {
                    row.addProperty("state", stateString);
                }
                typed.add(row);
            }
        });
        data.add("built_blocks", typed);
        return data;
    }

    static SiteSnapshot read(JsonObject value, BuildSite site) {
        return read(value, pos -> site.area().contains(pos));
    }

    static SiteSnapshot read(JsonObject value, Predicate<BlockPos> inArea) {
        SiteSnapshot snapshot = new SiteSnapshot();
        Wire.array(value.get("footprint"), "footprint").forEach(row ->
                readPosition(snapshot.footprint, row, inArea));
        if (value.has("built")) {
            Wire.array(value.get("built"), "built").forEach(row -> readPosition(snapshot.built, row, inArea));
        } else if (value.has("written")) {
            Wire.array(value.get("written"), "written").forEach(element -> {
                JsonObject row = element.getAsJsonObject();
                var state = Wire.readState(row.getAsJsonObject("state"));
                if (!state.isAir()) {
                    BlockPos pos = Wire.position(row.get("pos"), "work position");
                    if (!inArea.test(pos) || !snapshot.built.add(pos)) {
                        throw Wire.invalid("Invalid coordinate in the construction journal");
                    }
                    var key = ForgeRegistries.BLOCKS.getKey(state.getBlock());
                    if (key != null) {
                        snapshot.builtBlockIds.put(pos, key.toString());
                    }
                    String stateStr = canonicalStateString(state);
                    if (stateStr != null) {
                        snapshot.builtStateStrings.put(pos, stateStr);
                    }
                }
            });
        }
        readTypedBuiltArray(value, "built_blocks", inArea, snapshot);
        readTypedBuiltArray(value, "typed_built", inArea, snapshot);
        return snapshot;
    }

    private static void readTypedBuiltArray(JsonObject value, String fieldName,
                                            Predicate<BlockPos> inArea, SiteSnapshot snapshot) {
        if (!value.has(fieldName)) {
            return;
        }
        Wire.array(value.get(fieldName), fieldName).forEach(element -> {
            JsonObject row = element.getAsJsonObject();
            BlockPos pos = Wire.position(row.get("pos"), fieldName + ".pos");
            String id = row.has("id") && !row.get("id").isJsonNull()
                    ? Wire.string(row.get("id"), fieldName + ".id")
                    : (row.has("block") && !row.get("block").isJsonNull()
                    ? Wire.string(row.get("block"), fieldName + ".block") : null);
            String state = row.has("state") && !row.get("state").isJsonNull()
                    ? Wire.string(row.get("state"), fieldName + ".state") : null;
            if (id == null && state != null) {
                SimBlockState parsed = parseStateString(state);
                id = parsed != null ? parsed.id() : null;
            }
            if (inArea.test(pos) && snapshot.built.contains(pos)) {
                if (id != null && !id.isEmpty()) {
                    snapshot.builtBlockIds.put(pos, id);
                }
                if (state != null && !state.isEmpty()) {
                    snapshot.builtStateStrings.put(pos, state);
                }
            }
        });
    }

    private static void readPosition(Set<BlockPos> positions, com.google.gson.JsonElement value,
                                     Predicate<BlockPos> inArea) {
        BlockPos pos = Wire.position(value, "work position");
        if (!inArea.test(pos) || !positions.add(pos)) {
            throw Wire.invalid("Invalid coordinate in the construction journal");
        }
    }

    private static JsonArray positions(Set<BlockPos> positions) {
        JsonArray rows = new JsonArray();
        positions.stream().sorted(BuildPlan.BUILD_ORDER).forEach(pos -> rows.add(Wire.position(pos)));
        return rows;
    }
}
