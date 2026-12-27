package dev.mcaibuilder.bridge.sim;

import com.google.gson.Gson;
import com.google.gson.GsonBuilder;
import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonNull;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import dev.mcaibuilder.bridge.contracts.BuildPhase;

import java.io.IOException;
import java.io.PrintStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.EnumSet;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * Headless pure-Java CLI and programmatic entry point for verifying any blueprint against the
 * cheat-free {@link CpuConstructionSimulator} without booting Minecraft or Forge.
 */
public final class SimBatchCli {
    private static final Gson PRETTY_GSON = new GsonBuilder()
            .setPrettyPrinting()
            .serializeNulls()
            .create();

    private SimBatchCli() {}

    public static JsonObject simulatePlanJson(JsonObject terrainSnapshot,
                                              JsonObject blueprintJson,
                                              JsonObject inventorySnapshot,
                                              boolean compareLegacyYLayer,
                                              boolean testShortageTopout) {
        if (terrainSnapshot == null) {
            throw new IllegalArgumentException("terrainSnapshot must not be null");
        }
        if (blueprintJson == null) {
            throw new IllegalArgumentException("blueprintJson must not be null");
        }

        int fallbackTargets = countBlueprintTargets(blueprintJson);
        JsonObject report = runSingleMode(
                terrainSnapshot,
                blueprintJson,
                inventorySnapshot,
                CpuConstructionSimulator.ScheduleMode.FOUR_PHASE_CLUSTER,
                fallbackTargets
        );

        if (compareLegacyYLayer) {
            JsonObject legacyReport = runSingleMode(
                    terrainSnapshot,
                    blueprintJson,
                    inventorySnapshot,
                    CpuConstructionSimulator.ScheduleMode.LEGACY_Y_LAYER,
                    fallbackTargets
            );
            report.add("legacyYLayer", legacyReport);
            double primaryDist = report.get("travelDistance").getAsDouble();
            double legacyDist = legacyReport.get("travelDistance").getAsDouble();
            double reductionPct = legacyDist > 0.0
                    ? Math.round((1.0 - primaryDist / legacyDist) * 10000.0) / 100.0
                    : 0.0;
            report.addProperty("travelDistanceReductionPercent", reductionPct);
        }

        if (testShortageTopout) {
            JsonObject shortageStage = runShortageTopout(
                    terrainSnapshot,
                    blueprintJson,
                    inventorySnapshot,
                    fallbackTargets
            );
            report.add("shortageStage", shortageStage);
        }

        return report;
    }

    private static JsonObject runSingleMode(JsonObject terrainSnapshot,
                                            JsonObject blueprintJson,
                                            JsonObject inventorySnapshot,
                                            CpuConstructionSimulator.ScheduleMode mode,
                                            int fallbackTargets) {
        long t0 = System.nanoTime();
        try {
            CpuConstructionSimulator sim = CpuConstructionSimulator.fromM11Fixtures(
                    terrainSnapshot,
                    blueprintJson,
                    inventorySnapshot,
                    mode
            );
            CpuConstructionSimulator.SimulationMetrics metrics = sim.runUntilBlockedOrComplete();
            return metricsToJson(metrics);
        } catch (RuntimeException ex) {
            long elapsedMs = (System.nanoTime() - t0) / 1_000_000L;
            return blockedResultJson(fallbackTargets, ex.getMessage(), elapsedMs);
        }
    }

    private static JsonObject runShortageTopout(JsonObject terrainSnapshot,
                                                JsonObject blueprintJson,
                                                JsonObject inventorySnapshot,
                                                int fallbackTargets) {
        long t0 = System.nanoTime();
        JsonObject out = new JsonObject();
        try {
            JsonObject shortageInventory = inventorySnapshot != null ? inventorySnapshot.deepCopy() : null;
            Map<SimPos, Map<String, Integer>> removedPerChest = new LinkedHashMap<>();
            Map<String, Integer> withheldTotals = new LinkedHashMap<>();
            int targetBlocks = fallbackTargets;

            if (shortageInventory != null && shortageInventory.has("containers")) {
                List<PhaseClusterScheduler.ScheduledTarget> scheduled =
                        scheduleTargets(terrainSnapshot, blueprintJson, inventorySnapshot);
                targetBlocks = scheduled.size();
                Map<String, Integer> nonDeferrableNeeded = new LinkedHashMap<>();
                Map<String, Integer> deferrableNeeded = new LinkedHashMap<>();
                for (PhaseClusterScheduler.ScheduledTarget st : scheduled) {
                    Map<String, Integer> bucket = st.contract().deferOnShortage()
                            ? deferrableNeeded
                            : nonDeferrableNeeded;
                    String primary = st.state().primaryItemId();
                    int units = st.state().itemUnits();
                    if (primary != null && units > 0) {
                        bucket.merge(primary, units, Integer::sum);
                    }
                    String potPlant = st.state().pottedPlantItemId();
                    if (potPlant != null) {
                        bucket.merge(potPlant, 1, Integer::sum);
                    }
                }

                Map<String, Integer> keepRemaining = new LinkedHashMap<>();
                for (String itemId : deferrableNeeded.keySet()) {
                    if ("minecraft:dirt".equals(itemId)) {
                        continue;
                    }
                    keepRemaining.put(itemId, nonDeferrableNeeded.getOrDefault(itemId, 0));
                }

                for (JsonElement el : shortageInventory.getAsJsonArray("containers")) {
                    JsonObject container = el.getAsJsonObject();
                    SimPos chestPos = InMemoryVoxelWorld.readPos(container.getAsJsonArray("position"));
                    JsonObject itemsObj = container.getAsJsonObject("items");
                    if (itemsObj == null) {
                        continue;
                    }
                    List<String> keysToCheck = new ArrayList<>(itemsObj.keySet());
                    for (String itemId : keysToCheck) {
                        if (!keepRemaining.containsKey(itemId)) {
                            continue;
                        }
                        int stocked = itemsObj.get(itemId).getAsInt();
                        int allowKeep = keepRemaining.get(itemId);
                        int keptHere = Math.min(stocked, allowKeep);
                        int removedHere = stocked - keptHere;
                        keepRemaining.put(itemId, allowKeep - keptHere);
                        if (removedHere > 0) {
                            if (keptHere == 0) {
                                itemsObj.remove(itemId);
                            } else {
                                itemsObj.addProperty(itemId, keptHere);
                            }
                            removedPerChest.computeIfAbsent(chestPos, p -> new LinkedHashMap<>())
                                    .merge(itemId, removedHere, Integer::sum);
                            withheldTotals.merge(itemId, removedHere, Integer::sum);
                        }
                    }
                }
            }

            if (withheldTotals.isEmpty()) {
                out.addProperty("shortageApplicable", false);
                out.addProperty("status", "NOT_APPLICABLE");
                out.add("toppedOutUnderShortage", JsonNull.INSTANCE);
                out.addProperty("deferredShortageCount", 0);
                out.add("blockedReason", JsonNull.INSTANCE);
                out.add("blockedTarget", JsonNull.INSTANCE);
                out.addProperty("targetBlocks", targetBlocks);
                out.addProperty("placedBlocks", 0);
                out.addProperty("activeScaffolds", 0);
                out.addProperty("elapsedMs", 0L);
                out.add("withheldItems", new JsonObject());
                out.add("restockedStage", JsonNull.INSTANCE);
                out.addProperty("restockedCompleted", false);
                return out;
            }

            CpuConstructionSimulator sim = CpuConstructionSimulator.fromM11Fixtures(
                    terrainSnapshot,
                    blueprintJson,
                    shortageInventory,
                    CpuConstructionSimulator.ScheduleMode.FOUR_PHASE_CLUSTER
            );
            CpuConstructionSimulator.SimulationMetrics stage1 = sim.runUntilBlockedOrComplete();
            boolean toppedOut = sim.verifyPhasesComplete(
                    EnumSet.of(BuildPhase.FOUNDATION_STAIRS, BuildPhase.STRUCTURE, BuildPhase.ROOF)
            );

            for (Map.Entry<SimPos, Map<String, Integer>> entry : removedPerChest.entrySet()) {
                sim.restock(entry.getKey(), entry.getValue());
            }
            CpuConstructionSimulator.SimulationMetrics stage2 = sim.resumeUntilComplete();
            JsonObject restockedJson = metricsToJson(stage2);

            out.addProperty("shortageApplicable", true);
            out.addProperty("toppedOutUnderShortage", toppedOut);
            out.addProperty("deferredShortageCount", stage1.deferredShortageCount());
            out.addProperty("status", stage1.status());
            addNullableString(out, "blockedReason", stage1.pauseReason());
            addNullableString(out, "blockedTarget", stage1.blockedTarget());
            out.addProperty("targetBlocks", stage1.totalTargets());
            out.addProperty("placedBlocks", stage1.placedBlocks());
            out.addProperty("activeScaffolds", stage1.activeScaffoldsRemaining());
            out.addProperty("elapsedMs", stage1.elapsedMillis());

            JsonObject withheldJson = new JsonObject();
            withheldTotals.forEach(withheldJson::addProperty);
            out.add("withheldItems", withheldJson);
            out.add("restockedStage", restockedJson);
            out.addProperty("restockedCompleted", restockedJson.get("passed").getAsBoolean());
            return out;
        } catch (RuntimeException ex) {
            long elapsedMs = (System.nanoTime() - t0) / 1_000_000L;
            out.addProperty("shortageApplicable", false);
            out.addProperty("toppedOutUnderShortage", false);
            out.addProperty("deferredShortageCount", 0);
            out.addProperty("status", "BLOCKED");
            addNullableString(out, "blockedReason", ex.getMessage());
            out.add("blockedTarget", JsonNull.INSTANCE);
            out.addProperty("targetBlocks", fallbackTargets);
            out.addProperty("placedBlocks", 0);
            out.addProperty("activeScaffolds", 0);
            out.addProperty("elapsedMs", elapsedMs);
            out.add("withheldItems", new JsonObject());
            out.add("restockedStage", blockedResultJson(fallbackTargets, ex.getMessage(), elapsedMs));
            out.addProperty("restockedCompleted", false);
            return out;
        }
    }

    private static List<PhaseClusterScheduler.ScheduledTarget> scheduleTargets(JsonObject terrainSnapshot,
                                                                               JsonObject blueprintJson,
                                                                               JsonObject inventorySnapshot) {
        InMemoryVoxelWorld world = InMemoryVoxelWorld.fromTerrainAndInventory(terrainSnapshot, inventorySnapshot);
        SimPos origin = InMemoryVoxelWorld.readPos(blueprintJson.getAsJsonArray("origin"));
        int rotation = blueprintJson.has("rotation") ? blueprintJson.get("rotation").getAsInt() : 0;

        Set<SimPos> foundation = new HashSet<>();
        Set<SimPos> excavation = new HashSet<>();
        List<SimPos> landings = new ArrayList<>();
        if (blueprintJson.has("terrain") && blueprintJson.get("terrain").isJsonObject()) {
            JsonObject terrain = blueprintJson.getAsJsonObject("terrain");
            if (terrain.has("foundation")) {
                for (JsonElement e : terrain.getAsJsonArray("foundation")) {
                    SimPos rp = InMemoryVoxelWorld.readPos(e.getAsJsonArray()).rotate(rotation);
                    foundation.add(origin.offset(rp.x(), rp.y(), rp.z()));
                }
            }
            if (terrain.has("excavation")) {
                for (JsonElement e : terrain.getAsJsonArray("excavation")) {
                    SimPos rp = InMemoryVoxelWorld.readPos(e.getAsJsonArray()).rotate(rotation);
                    excavation.add(origin.offset(rp.x(), rp.y(), rp.z()));
                }
            }
            if (terrain.has("landings")) {
                for (JsonElement e : terrain.getAsJsonArray("landings")) {
                    SimPos rp = InMemoryVoxelWorld.readPos(e.getAsJsonArray()).rotate(rotation);
                    landings.add(origin.offset(rp.x(), rp.y(), rp.z()));
                }
            }
        }

        List<PhaseClusterScheduler.SimTarget> rawTargets =
                CpuConstructionSimulator.readBlueprintTargets(blueprintJson, origin, rotation);
        Map<SimPos, SimBlockState> plannedMap = new LinkedHashMap<>(rawTargets.size() * 2);
        for (PhaseClusterScheduler.SimTarget t : rawTargets) {
            plannedMap.put(t.world(), t.state());
        }
        SimPhysics.ClearancePlan preClear = SimPhysics.planClearance(world, plannedMap, excavation);
        Set<SimPos> clearingSet = preClear.toClear().keySet();

        return PhaseClusterScheduler.schedule(rawTargets, foundation, landings, pos -> {
            for (SimFace f : SimFace.values()) {
                SimPos nb = pos.relative(f);
                if (plannedMap.containsKey(nb) || clearingSet.contains(nb)) {
                    continue;
                }
                if (world.inBounds(nb) && world.getBlock(nb).canClickForSupport()) {
                    return true;
                }
            }
            return false;
        });
    }

    private static int countBlueprintTargets(JsonObject blueprintJson) {
        if (blueprintJson.has("actions") && blueprintJson.get("actions").isJsonArray()) {
            return blueprintJson.getAsJsonArray("actions").size();
        }
        if (blueprintJson.has("blocks") && blueprintJson.get("blocks").isJsonArray()) {
            return blueprintJson.getAsJsonArray("blocks").size();
        }
        return 0;
    }

    private static JsonObject metricsToJson(CpuConstructionSimulator.SimulationMetrics m) {
        boolean passed = "COMPLETED".equals(m.status())
                && m.activeScaffoldsRemaining() == 0
                && m.worldVerified();
        JsonObject o = new JsonObject();
        o.addProperty("status", m.status());
        o.addProperty("passed", passed);
        o.addProperty("targetBlocks", m.totalTargets());
        o.addProperty("placedBlocks", m.placedBlocks());
        o.addProperty("clearedBlocks", m.clearedBlocks());
        o.addProperty("supplyTrips", m.supplyTrips());
        o.addProperty("travelDistance", m.totalTravelDistance());
        o.addProperty("scaffoldsPlaced", m.scaffoldsPlaced());
        o.addProperty("scaffoldsRemoved", m.scaffoldsReclaimed());
        o.addProperty("activeScaffolds", m.activeScaffoldsRemaining());
        o.addProperty("sneakPlacements", m.sneakPlacements());
        o.addProperty("furnitureSwallowedEvents", m.furnitureSwallowedEvents());
        o.addProperty("llmRescueTurns", m.llmRescueTurns());
        o.addProperty("worldVerified", m.worldVerified());
        addNullableString(o, "blockedTarget", m.blockedTarget());
        addNullableString(o, "blockedReason", m.pauseReason());
        o.addProperty("elapsedMs", m.elapsedMillis());

        JsonObject phases = new JsonObject();
        for (BuildPhase phase : BuildPhase.values()) {
            phases.addProperty(phase.name(), m.placedByPhase().getOrDefault(phase, 0));
        }
        o.add("placedByPhase", phases);
        return o;
    }

    private static JsonObject blockedResultJson(int targetBlocks, String reason, long elapsedMs) {
        JsonObject o = new JsonObject();
        o.addProperty("status", "BLOCKED");
        o.addProperty("passed", false);
        o.addProperty("targetBlocks", targetBlocks);
        o.addProperty("placedBlocks", 0);
        o.addProperty("clearedBlocks", 0);
        o.addProperty("supplyTrips", 0);
        o.addProperty("travelDistance", 0.0);
        o.addProperty("scaffoldsPlaced", 0);
        o.addProperty("scaffoldsRemoved", 0);
        o.addProperty("activeScaffolds", 0);
        o.addProperty("sneakPlacements", 0);
        o.addProperty("furnitureSwallowedEvents", 0);
        o.addProperty("llmRescueTurns", 0);
        o.addProperty("worldVerified", false);
        addNullableString(o, "blockedTarget", extractBracketCoordinate(reason));
        addNullableString(o, "blockedReason", reason != null ? reason : "simulation_error");
        o.addProperty("elapsedMs", elapsedMs);
        JsonObject phases = new JsonObject();
        for (BuildPhase phase : BuildPhase.values()) {
            phases.addProperty(phase.name(), 0);
        }
        o.add("placedByPhase", phases);
        return o;
    }

    private static String extractBracketCoordinate(String message) {
        if (message == null) {
            return null;
        }
        int start = message.indexOf('[');
        int end = start >= 0 ? message.indexOf(']', start + 1) : -1;
        return (start >= 0 && end > start) ? message.substring(start, end + 1) : null;
    }

    private static void addNullableString(JsonObject target, String key, String value) {
        if (value == null) {
            target.add(key, JsonNull.INSTANCE);
        } else {
            target.addProperty(key, value);
        }
    }

    private static JsonObject readJsonObject(Path path) throws IOException {
        return JsonParser.parseString(Files.readString(path, StandardCharsets.UTF_8)).getAsJsonObject();
    }

    private static String requireValue(String[] args, int index, String flag) {
        if (index >= args.length) {
            throw new IllegalArgumentException("Missing value for flag " + flag);
        }
        return args[index];
    }

    public static void main(String[] args) throws IOException {
        Path terrainPath = null;
        Path blueprintPath = null;
        Path inventoryPath = null;
        Path outPath = null;
        boolean compareLegacy = false;
        boolean testShortage = false;

        for (int i = 0; i < args.length; i++) {
            switch (args[i]) {
                case "--terrain" -> terrainPath = Path.of(requireValue(args, ++i, "--terrain"));
                case "--blueprint" -> blueprintPath = Path.of(requireValue(args, ++i, "--blueprint"));
                case "--inventory" -> inventoryPath = Path.of(requireValue(args, ++i, "--inventory"));
                case "--out" -> outPath = Path.of(requireValue(args, ++i, "--out"));
                case "--compare-legacy" -> compareLegacy = true;
                case "--test-shortage" -> testShortage = true;
                default -> throw new IllegalArgumentException("Unknown argument: " + args[i]);
            }
        }

        if (terrainPath == null || blueprintPath == null) {
            throw new IllegalArgumentException(
                    "Usage: SimBatchCli --terrain <terrain.json> --blueprint <blueprint.json> "
                            + "[--inventory <inventory.json>] [--compare-legacy] [--test-shortage] [--out <result.json>]"
            );
        }

        JsonObject terrain = readJsonObject(terrainPath);
        JsonObject blueprint = readJsonObject(blueprintPath);
        JsonObject inventory = inventoryPath != null ? readJsonObject(inventoryPath) : null;

        JsonObject result = simulatePlanJson(terrain, blueprint, inventory, compareLegacy, testShortage);
        String rendered = PRETTY_GSON.toJson(result) + "\n";

        if (outPath != null) {
            Path parent = outPath.toAbsolutePath().getParent();
            if (parent != null) {
                Files.createDirectories(parent);
            }
            Files.writeString(outPath, rendered, StandardCharsets.UTF_8);
        }

        PrintStream utf8Out = new PrintStream(System.out, true, StandardCharsets.UTF_8);
        utf8Out.print(rendered);
        utf8Out.flush();
    }
}
