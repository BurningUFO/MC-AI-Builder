package dev.mcaibuilder.bridge.sim;

import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.Locale;
import java.util.Map;
import java.util.Objects;
import java.util.Set;

/**
 * Connected-block property normalizer and matcher tolerating automatic Minecraft/mod neighbor-join
 * state updates (stair shape, fence/wall/glass_pane/iron_bars N/E/S/W/up, and table/chair join legs)
 * while strictly checking block identity, facing, half, slab type, axis, open, hinge, hanging,
 * and waterlogged state with reliable vanilla/mod defaults and explicit rejection of indeterminate
 * directional/structural properties.
 */
public final class ConnectedStateMatcher {
    public static final Set<String> DIRECTIONAL_JOIN_PROPERTIES = Set.of(
            "north", "east", "south", "west", "up"
    );
    public static final Set<String> FURNITURE_JOIN_PROPERTIES = Set.of(
            "shape", "table_leg1", "table_leg2", "table_leg3", "table_leg4"
    );

    private ConnectedStateMatcher() {}

    private static String lowerPath(String blockId) {
        int colon = blockId.indexOf(':');
        String raw = colon >= 0 ? blockId.substring(colon + 1) : blockId;
        return raw.toLowerCase(Locale.ROOT);
    }

    private static boolean hasRootOrSuffix(String path, String root) {
        return path.equals(root) || path.endsWith("_" + root);
    }

    public static boolean isConnectedJoinBlockId(String blockId) {
        if (blockId == null) {
            return false;
        }
        String path = lowerPath(blockId);
        return path.endsWith("_stairs")
                || path.endsWith("_fence")
                || path.endsWith("_wall")
                || path.endsWith("_pane")
                || "glass_pane".equals(path)
                || "iron_bars".equals(path)
                || path.endsWith("_bars")
                || hasRootOrSuffix(path, "table")
                || hasRootOrSuffix(path, "chair")
                || hasRootOrSuffix(path, "bench")
                || hasRootOrSuffix(path, "couch")
                || hasRootOrSuffix(path, "sofa")
                || hasRootOrSuffix(path, "counter");
    }

    public static boolean isIgnorableJoinProperty(String blockId, String propertyName) {
        if (blockId == null || propertyName == null) {
            return false;
        }
        String path = lowerPath(blockId);
        if ("shape".equals(propertyName)) {
            return path.endsWith("_stairs")
                    || hasRootOrSuffix(path, "table")
                    || hasRootOrSuffix(path, "chair")
                    || hasRootOrSuffix(path, "bench")
                    || hasRootOrSuffix(path, "couch")
                    || hasRootOrSuffix(path, "sofa")
                    || hasRootOrSuffix(path, "counter");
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

    /**
     * Returns a reliable default property value for standard Minecraft/mod block families, or {@code null}
     * when the property is directional/structural without a safe universal default (e.g. {@code facing} on
     * stairs/doors/trapdoors/horizontal furniture, or {@code half} on 2-high doors/plants).
     */
    public static String defaultPropertyValue(String blockId, String propertyName) {
        if (blockId == null || propertyName == null) {
            return null;
        }
        String path = lowerPath(blockId);
        return switch (propertyName) {
            case "waterlogged" -> "false";
            case "powered" -> "false";
            case "snowy" -> "false";
            case "type" -> path.endsWith("_slab") ? "bottom" : ("chest".equals(path) || "trapped_chest".equals(path) ? "single" : null);
            case "half" -> (path.endsWith("_stairs") || hasRootOrSuffix(path, "trapdoor")) ? "bottom" : null;
            case "open" -> (hasRootOrSuffix(path, "door") || hasRootOrSuffix(path, "trapdoor")
                    || hasRootOrSuffix(path, "fence_gate") || hasRootOrSuffix(path, "barrel")) ? "false" : null;
            case "axis" -> isPillarFamily(path) ? "y" : null;
            case "hanging" -> ("lantern".equals(path) || "soul_lantern".equals(path) || path.endsWith("_lantern")) ? "false" : null;
            case "color" -> blockId.startsWith("handcrafted:") ? "none" : null;
            default -> null;
        };
    }

    private static boolean isPillarFamily(String path) {
        return path.endsWith("_log") || path.endsWith("_wood") || path.endsWith("_stem")
                || path.endsWith("_hyphae") || path.endsWith("_pillar") || path.endsWith("_beam")
                || path.endsWith("_post")
                || "hay_block".equals(path) || "bone_block".equals(path)
                || "basalt".equals(path) || "polished_basalt".equals(path)
                || "chain".equals(path) || "deepslate".equals(path) || "ochre_froglight".equals(path)
                || "verdant_froglight".equals(path) || "pearlescent_froglight".equals(path);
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
        Set<String> allKeys = new HashSet<>(expected.properties().keySet());
        allKeys.addAll(actual.properties().keySet());
        for (String key : allKeys) {
            if (isIgnorableJoinProperty(expected.id(), key)) {
                continue;
            }
            String actualVal = actual.properties().get(key);
            if (actualVal == null) {
                actualVal = defaultPropertyValue(actual.id(), key);
            }
            String expectedVal = expected.properties().get(key);
            if (expectedVal == null) {
                expectedVal = defaultPropertyValue(expected.id(), key);
            }
            if (actualVal == null || expectedVal == null || !Objects.equals(actualVal, expectedVal)) {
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
        String expectedOpen = expected.properties().getOrDefault("open", "false");
        aligned.put("open", expectedOpen);
        Map<String, String> expectedAligned = new LinkedHashMap<>(expected.properties());
        expectedAligned.putIfAbsent("open", expectedOpen);
        return matches(SimBlockState.of(actual.id(), aligned), SimBlockState.of(expected.id(), expectedAligned));
    }
}
