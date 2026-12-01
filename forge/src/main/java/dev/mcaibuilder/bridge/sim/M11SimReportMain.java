package dev.mcaibuilder.bridge.sim;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import dev.mcaibuilder.bridge.contracts.BuildPhase;
import dev.mcaibuilder.bridge.contracts.PlanContract;
import dev.mcaibuilder.bridge.contracts.StepContract;
import dev.mcaibuilder.bridge.contracts.WorldDigest;

import java.io.BufferedReader;
import java.io.IOException;
import java.io.InputStreamReader;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.EnumSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;

/**
 * Offline CLI entry point running the full M11 manor shortage + restock simulation and legacy Y-layer
 * travel-distance benchmark, outputting deterministic JSON metrics in &lt;2s with zero Minecraft boot.
 */
public final class M11SimReportMain {
    private M11SimReportMain() {}

    public static JsonObject runM11Benchmark(Path fixturesDir) throws IOException {
        JsonObject terrain = JsonParser.parseString(
                Files.readString(fixturesDir.resolve("terrain_snapshot.json"), StandardCharsets.UTF_8)
        ).getAsJsonObject();
        JsonObject blueprint = JsonParser.parseString(
                Files.readString(fixturesDir.resolve("manor_blueprint.json"), StandardCharsets.UTF_8)
        ).getAsJsonObject();
        JsonObject inventory = JsonParser.parseString(
                Files.readString(fixturesDir.resolve("inventory_snapshot.json"), StandardCharsets.UTF_8)
        ).getAsJsonObject();

        // 1. Full-stock A/B travel distance comparison: 4-Phase Reach-Cluster vs Legacy Y-Layer order
        //    (also warms HotSpot C1/C2 JIT before timing the <2s shortage_stage SLA).
        JsonObject fullInventory = inventory.deepCopy();
        JsonObject firstChestItems = fullInventory.getAsJsonArray("containers")
                .get(0).getAsJsonObject().getAsJsonObject("items");
        firstChestItems.addProperty("quark:spruce_bookshelf", 112);
        firstChestItems.addProperty("quark:dark_oak_bookshelf", 30);

        CpuConstructionSimulator fullClusterSim = CpuConstructionSimulator.fromM11Fixtures(
                terrain, blueprint, fullInventory, CpuConstructionSimulator.ScheduleMode.FOUR_PHASE_CLUSTER
        );
        CpuConstructionSimulator.SimulationMetrics fullClusterMetrics = fullClusterSim.runUntilBlockedOrComplete();

        CpuConstructionSimulator legacySim = CpuConstructionSimulator.fromM11Fixtures(
                terrain, blueprint, fullInventory, CpuConstructionSimulator.ScheduleMode.LEGACY_Y_LAYER
        );
        CpuConstructionSimulator.SimulationMetrics legacyMetrics = legacySim.runUntilBlockedOrComplete();

        // 2. 4-Phase Reach-Cluster run under real M11 bookshelf shortage -> restock -> 100% completion.
        CpuConstructionSimulator sim = CpuConstructionSimulator.fromM11Fixtures(
                terrain, blueprint, inventory, CpuConstructionSimulator.ScheduleMode.FOUR_PHASE_CLUSTER
        );
        CpuConstructionSimulator.SimulationMetrics stage1 = sim.runUntilBlockedOrComplete();
        boolean toppedOutUnderShortage = sim.verifyPhasesComplete(
                EnumSet.of(BuildPhase.FOUNDATION_STAIRS, BuildPhase.STRUCTURE, BuildPhase.ROOF)
        );

        sim.restock(new SimPos(256, 81, 24), Map.of(
                "quark:spruce_bookshelf", 112,
                "quark:dark_oak_bookshelf", 30
        ));
        CpuConstructionSimulator.SimulationMetrics stage2 = sim.resumeUntilComplete();

        JsonObject report = new JsonObject();
        report.addProperty("topped_out_under_shortage", toppedOutUnderShortage);
        report.add("shortage_stage", toJson(stage1));
        report.add("restocked_stage", toJson(stage2));
        report.add("full_stock_4phase", toJson(fullClusterMetrics));
        report.add("full_stock_legacy_ylayer", toJson(legacyMetrics));
        double reductionPct = legacyMetrics.totalTravelDistance() > 0
                ? (1.0 - fullClusterMetrics.totalTravelDistance() / legacyMetrics.totalTravelDistance()) * 100.0
                : 0.0;
        report.addProperty("travel_distance_reduction_percent", Math.round(reductionPct * 100.0) / 100.0);
        return report;
    }

    public static JsonObject toJson(CpuConstructionSimulator.SimulationMetrics m) {
        JsonObject o = new JsonObject();
        o.addProperty("status", m.status());
        if (m.pauseReason() != null) {
            o.addProperty("pause_reason", m.pauseReason());
        }
        if (m.blockedTarget() != null) {
            o.addProperty("blocked_target", m.blockedTarget());
        }
        o.addProperty("total_targets", m.totalTargets());
        o.addProperty("placed_blocks", m.placedBlocks());
        o.addProperty("cleared_blocks", m.clearedBlocks());
        o.addProperty("auto_merged_vegetation", m.autoMergedVegetation());
        o.addProperty("deferred_shortage_count", m.deferredShortageCount());
        o.addProperty("llm_rescue_turns", m.llmRescueTurns());
        o.addProperty("furniture_swallowed_events", m.furnitureSwallowedEvents());
        o.addProperty("sneak_placements", m.sneakPlacements());
        o.addProperty("scaffolds_placed", m.scaffoldsPlaced());
        o.addProperty("scaffolds_reclaimed", m.scaffoldsReclaimed());
        o.addProperty("active_scaffolds_remaining", m.activeScaffoldsRemaining());
        o.addProperty("supply_trips", m.supplyTrips());
        o.addProperty("total_travel_distance", m.totalTravelDistance());
        o.addProperty("elapsed_ms", m.elapsedMillis());
        o.addProperty("world_verified", m.worldVerified());
        JsonObject phases = new JsonObject();
        m.placedByPhase().forEach((k, v) -> phases.addProperty(k.name(), v));
        o.add("placed_by_phase", phases);
        return o;
    }

    private static JsonObject readJsonFile(String pathStr) throws IOException {
        return JsonParser.parseString(Files.readString(Path.of(pathStr), StandardCharsets.UTF_8)).getAsJsonObject();
    }

    private static void verifyBuildingMatchesPlan(JsonObject building, JsonObject plan) {
        JsonArray rawBlocks = building.getAsJsonArray("blocks");
        JsonArray planActions = plan.getAsJsonArray("actions");
        if (rawBlocks.size() != planActions.size()) {
            throw new IllegalArgumentException(
                    "building.json block count (" + rawBlocks.size() + ") != plan actions (" + planActions.size() + ")"
            );
        }
        JsonArray modelActions = new JsonArray();
        for (JsonElement el : rawBlocks) {
            JsonObject b = el.getAsJsonObject();
            JsonObject act = new JsonObject();
            JsonArray local = new JsonArray(3);
            local.add(b.get("x").getAsInt());
            local.add(b.get("y").getAsInt());
            local.add(b.get("z").getAsInt());
            act.add("local", local);
            act.add("id", b.get("id"));
            act.add("properties", b.get("properties"));
            modelActions.add(act);
        }
        String buildingSha = PlanContract.canonicalModelSha256(modelActions);
        String planSha = plan.get("model_sha256").getAsString();
        if (!buildingSha.equals(planSha)) {
            throw new IllegalArgumentException("building.json canonical hash mismatch vs construction-plan.json");
        }
    }

    private static JsonObject cursorProgressJson(String jobId,
                                                 String stateWire,
                                                 CpuConstructionSimulator.CursorState cs) {
        WorldDigest.CursorProgress cp = new WorldDigest.CursorProgress(
                jobId,
                stateWire,
                cs.processed(),
                cs.totalSteps(),
                cs.placedBlocks(),
                cs.clearedBlocks(),
                cs.deferredShortageCount(),
                cs.currentPhase(),
                cs.currentClusterId()
        );
        return cp.toJson();
    }

    private static void runInteractiveSession() throws IOException {
        BufferedReader reader = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8));
        CpuConstructionSimulator sim = null;
        String currentJobId = null;
        SimPos currentOrigin = null;
        int currentRotation = 0;

        String line;
        while ((line = reader.readLine()) != null) {
            String trimmed = line.strip();
            if (trimmed.isEmpty()) {
                continue;
            }
            JsonObject cmd = JsonParser.parseString(trimmed).getAsJsonObject();
            String op = cmd.get("op").getAsString();
            if ("quit".equals(op)) {
                JsonObject bye = new JsonObject();
                bye.addProperty("ok", true);
                System.out.println(bye);
                System.out.flush();
                return;
            }
            JsonObject resp = new JsonObject();
            try {
                switch (op) {
                    case "start" -> {
                        JsonObject terrain = readJsonFile(cmd.get("terrain_path").getAsString());
                        JsonObject plan = readJsonFile(cmd.get("plan_path").getAsString());
                        JsonObject inventory = cmd.has("inventory_path") && !cmd.get("inventory_path").isJsonNull()
                                ? readJsonFile(cmd.get("inventory_path").getAsString()) : null;
                        Map<List<Integer>, StepContract> contracts = PlanContract.parseStepContracts(plan);
                        if (cmd.has("building_path") && !cmd.get("building_path").isJsonNull()) {
                            verifyBuildingMatchesPlan(readJsonFile(cmd.get("building_path").getAsString()), plan);
                        }
                        currentJobId = plan.get("plan_id").getAsString();
                        currentOrigin = InMemoryVoxelWorld.readPos(plan.getAsJsonArray("origin"));
                        currentRotation = plan.has("rotation") ? plan.get("rotation").getAsInt() : 0;

                        sim = CpuConstructionSimulator.fromM11Fixtures(
                                terrain, plan, inventory, CpuConstructionSimulator.ScheduleMode.FOUR_PHASE_CLUSTER
                        );
                        int maxProcessed = cmd.has("max_processed") ? cmd.get("max_processed").getAsInt() : Integer.MAX_VALUE;
                        CpuConstructionSimulator.SimulationMetrics m = maxProcessed < Integer.MAX_VALUE
                                ? sim.runUntilProcessedCount(maxProcessed)
                                : sim.runUntilBlockedOrComplete();

                        JsonObject metricsJson = toJson(m);
                        metricsJson.addProperty("duplicate_placements", sim.duplicatePlacements());
                        resp.addProperty("ok", true);
                        resp.addProperty("plan_schema_version", plan.get("schema_version").getAsInt());
                        resp.addProperty("validated_step_contracts_count", contracts.size());
                        resp.add("metrics", metricsJson);
                        resp.add("cursor_progress", cursorProgressJson(
                                currentJobId,
                                m.status().toLowerCase(Locale.ROOT),
                                sim.currentCursorState()
                        ));
                    }
                    case "hot_swap_and_run" -> {
                        if (sim == null) {
                            throw new IllegalStateException("Simulator not started");
                        }
                        JsonObject v2Plan = readJsonFile(cmd.get("plan_path").getAsString());
                        Map<List<Integer>, StepContract> v2Contracts = PlanContract.parseStepContracts(v2Plan);
                        if (cmd.has("building_path") && !cmd.get("building_path").isJsonNull()) {
                            verifyBuildingMatchesPlan(readJsonFile(cmd.get("building_path").getAsString()), v2Plan);
                        }
                        currentJobId = v2Plan.get("plan_id").getAsString();
                        CpuConstructionSimulator.HotSwapSummary swap = sim.applyHotRevision(
                                v2Plan, CpuConstructionSimulator.ScheduleMode.FOUR_PHASE_CLUSTER
                        );
                        int maxProcessed = cmd.has("max_processed") ? cmd.get("max_processed").getAsInt() : Integer.MAX_VALUE;
                        CpuConstructionSimulator.SimulationMetrics m = maxProcessed < Integer.MAX_VALUE
                                ? sim.runUntilProcessedCount(maxProcessed)
                                : sim.runUntilBlockedOrComplete();
                        boolean toppedOut = sim.verifyPhasesComplete(
                                EnumSet.of(BuildPhase.FOUNDATION_STAIRS, BuildPhase.STRUCTURE, BuildPhase.ROOF)
                        );

                        JsonObject swapJson = new JsonObject();
                        swapJson.addProperty("total_targets", swap.totalTargets());
                        swapJson.addProperty("inherited_keep_count", swap.inheritedKeepCount());
                        swapJson.addProperty("remaining_add_count", swap.remainingAddCount());
                        swapJson.addProperty("replace_count", swap.replaceCount());
                        swapJson.addProperty("remove_count", swap.removeCount());
                        swapJson.addProperty("active_scaffolds_inherited", swap.activeScaffoldsInherited());

                        JsonObject metricsJson = toJson(m);
                        metricsJson.addProperty("duplicate_placements", sim.duplicatePlacements());

                        resp.addProperty("ok", true);
                        resp.addProperty("plan_schema_version", v2Plan.get("schema_version").getAsInt());
                        resp.addProperty("validated_step_contracts_count", v2Contracts.size());
                        resp.addProperty("topped_out_under_shortage", toppedOut);
                        resp.add("hot_swap", swapJson);
                        resp.add("metrics", metricsJson);
                        resp.add("cursor_progress", cursorProgressJson(
                                currentJobId,
                                m.status().toLowerCase(Locale.ROOT),
                                sim.currentCursorState()
                        ));
                    }
                    case "restock_and_complete" -> {
                        if (sim == null) {
                            throw new IllegalStateException("Simulator not started");
                        }
                        SimPos chestPos = InMemoryVoxelWorld.readPos(cmd.getAsJsonArray("chest"));
                        Map<String, Integer> items = new LinkedHashMap<>();
                        for (Map.Entry<String, JsonElement> entry : cmd.getAsJsonObject("items").entrySet()) {
                            items.put(entry.getKey(), entry.getValue().getAsInt());
                        }
                        sim.restock(chestPos, items);
                        CpuConstructionSimulator.SimulationMetrics m = sim.resumeUntilComplete();

                        JsonObject metricsJson = toJson(m);
                        metricsJson.addProperty("duplicate_placements", sim.duplicatePlacements());
                        resp.addProperty("ok", true);
                        resp.add("metrics", metricsJson);
                        resp.add("cursor_progress", cursorProgressJson(
                                currentJobId,
                                m.status().toLowerCase(Locale.ROOT),
                                sim.currentCursorState()
                        ));
                        if (cmd.has("inspect_locals") && cmd.get("inspect_locals").isJsonArray()) {
                            JsonArray inspected = new JsonArray();
                            for (JsonElement locEl : cmd.getAsJsonArray("inspect_locals")) {
                                SimPos lp = InMemoryVoxelWorld.readPos(locEl.getAsJsonArray()).rotate(currentRotation);
                                SimPos wp = currentOrigin.offset(lp.x(), lp.y(), lp.z());
                                JsonObject cell = new JsonObject();
                                cell.add("local", locEl);
                                cell.addProperty("id", sim.world().getBlock(wp).id());
                                inspected.add(cell);
                            }
                            resp.add("inspected_blocks", inspected);
                        }
                    }
                    default -> throw new IllegalArgumentException("Unsupported interactive op: " + op);
                }
            } catch (RuntimeException | IOException err) {
                resp.addProperty("ok", false);
                resp.addProperty("error", err.getClass().getSimpleName() + ": " + err.getMessage());
            }
            System.out.println(resp);
            System.out.flush();
        }
    }

    public static void main(String[] args) throws IOException {
        if (args.length > 0 && "--interactive".equals(args[0])) {
            runInteractiveSession();
            return;
        }
        Path fixtures = args.length > 0 ? Path.of(args[0]) : Path.of("tests", "fixtures", "m11_manor");
        if (!Files.isDirectory(fixtures)) {
            fixtures = Path.of("..", "tests", "fixtures", "m11_manor");
        }
        System.out.println(runM11Benchmark(fixtures).toString());
    }
}
