package dev.mcaibuilder.bridge.sim;

import java.util.LinkedHashMap;
import java.util.Map;
import java.util.Objects;
import java.util.Set;

/**
 * Connected-block property normalizer and matcher tolerating automatic Minecraft/mod neighbor-join
 * state updates (stair shape, fence/wall/glass_pane/iron_bars N/E/S/W/up, and table/chair join legs)
 * while strictly checking block identity, facing, half, slab type, axis, and waterlogged state.
 */
public final class ConnectedStateMatcher {
    public static final Set<String> DIRECTIONAL_JOIN_PROPERTIES = Set.of(
            "north", "east", "south", "west", "up"
    );
    public static final Set<String> FURNITURE_JOIN_PROPERTIES = Set.of(
            "shape", "table_leg1", "table_leg2", "table_leg3", "table_leg4"
    );

    private ConnectedStateMatcher() {}

    public static boolean isConnectedJoinBlockId(String blockId) {
        if (blockId == null) {
            return false;
        }
        int colon = blockId.indexOf(':');
        String path = colon >= 0 ? blockId.substring(colon + 1) : blockId;
        return path.endsWith("_stairs")
                || path.endsWith("_fence")
                || path.endsWith("_wall")
                || path.endsWith("_pane")
                || "glass_pane".equals(path)
                || "iron_bars".equals(path)
                || path.endsWith("_bars")
                || path.endsWith("_table")
                || path.endsWith("_chair")
                || path.endsWith("_bench")
                || path.endsWith("_couch")
                || path.endsWith("_sofa")
                || path.endsWith("_counter");
    }

    public static boolean isIgnorableJoinProperty(String blockId, String propertyName) {
        if (blockId == null || propertyName == null) {
            return false;
        }
        int colon = blockId.indexOf(':');
        String path = colon >= 0 ? blockId.substring(colon + 1) : blockId;
        if ("shape".equals(propertyName)) {
            return path.endsWith("_stairs")
                    || path.endsWith("_table")
                    || path.endsWith("_chair")
                    || path.endsWith("_bench")
                    || path.endsWith("_couch")
                    || path.endsWith("_sofa")
                    || path.endsWith("_counter");
        }
        if (FURNITURE_JOIN_PROPERTIES.contains(propertyName)) {
            return true;
        }
        if (DIRECTIONAL_JOIN_PROPERTIES.contains(propertyName)) {
            return path.endsWith("_fence")
                    || path.endsWith("_wall")
                    || path.endsWith("_pane")
                    || "glass_pane".equals(path)
                    || "iron_bars".equals(path)
                    || path.endsWith("_bars");
        }
        return false;
    }

    public static SimBlockState normalize(SimBlockState state) {
        if (state == null || state.isAir() || state.properties().isEmpty() || !isConnectedJoinBlockId(state.id())) {
            return state;
        }
        Map<String, String> filtered = new LinkedHashMap<>();
        for (Map.Entry<String, String> entry : state.properties().entrySet()) {
            if (!isIgnorableJoinProperty(state.id(), entry.getKey())) {
                filtered.put(entry.getKey(), entry.getValue());
            }
        }
        return SimBlockState.of(state.id(), filtered);
    }

    public static boolean matches(SimBlockState actual, SimBlockState expected) {
        if (expected == null) {
            return actual == null;
        }
        if (expected.isAir()) {
            return actual != null && actual.isAir();
        }
        if (actual == null || !Objects.equals(actual.id(), expected.id())) {
            return false;
        }
        if (actual.properties().equals(expected.properties())) {
            return true;
        }
        for (Map.Entry<String, String> entry : expected.properties().entrySet()) {
            String key = entry.getKey();
            if (isIgnorableJoinProperty(expected.id(), key)) {
                continue;
            }
            String actualVal = actual.properties().get(key);
            if (actualVal != null && !Objects.equals(actualVal, entry.getValue())) {
                return false;
            }
        }
        for (Map.Entry<String, String> entry : actual.properties().entrySet()) {
            String key = entry.getKey();
            if (isIgnorableJoinProperty(actual.id(), key)) {
                continue;
            }
            String expectedVal = expected.properties().get(key);
            if (expectedVal != null && !Objects.equals(entry.getValue(), expectedVal)) {
                return false;
            }
        }
        return true;
    }

    /**
     * Matches an installed hand-openable door whose {@code open} state may be temporarily toggled
     * during construction traversal while strictly preserving block ID, facing, half, hinge, and powered.
     */
    public static boolean matchesInstalledDoor(SimBlockState actual, SimBlockState expected) {
        if (matches(actual, expected)) {
            return true;
        }
        if (actual == null || expected == null
                || !actual.isHandOpenableDoor() || !expected.isHandOpenableDoor()
                || !Objects.equals(actual.id(), expected.id())) {
            return false;
        }
        Map<String, String> aligned = new LinkedHashMap<>(actual.properties());
        String expectedOpen = expected.properties().get("open");
        if (expectedOpen != null) {
            aligned.put("open", expectedOpen);
        } else {
            aligned.remove("open");
        }
        return matches(SimBlockState.of(actual.id(), aligned), expected);
    }
}
