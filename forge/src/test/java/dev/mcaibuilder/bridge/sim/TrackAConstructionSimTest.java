package dev.mcaibuilder.bridge.sim;

import com.google.gson.JsonArray;
import com.google.gson.JsonNull;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import dev.mcaibuilder.bridge.contracts.BuildPhase;
import dev.mcaibuilder.bridge.contracts.PlanContract;
import dev.mcaibuilder.bridge.contracts.StepContract;
import org.junit.Test;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNotNull;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;

public class TrackAConstructionSimTest {
    private static Path resolveFixtures() {
        Path direct = Path.of("tests", "fixtures", "m11_manor");
        if (Files.isDirectory(direct)) {
            return direct;
        }
        Path parent = Path.of("..", "tests", "fixtures", "m11_manor");
        return Files.isDirectory(parent) ? parent : direct;
    }

    private static JsonObject readFixture(String name) throws IOException {
        Path file = resolveFixtures().resolve(name);
        assertTrue("Missing fixture: " + file.toAbsolutePath(), Files.isRegularFile(file));
        return JsonParser.parseString(Files.readString(file, StandardCharsets.UTF_8)).getAsJsonObject();
    }

    @Test
    public void m11ManorTopsOutUnderShortageAndCompletesAll5973BlocksAfterRestock() throws IOException {
        JsonObject report = M11SimReportMain.runM11Benchmark(resolveFixtures());
        System.out.println("M11_SIM_REPORT=" + report);

        assertTrue("100% of foundation, structure, and roof must top out while bookshelves are missing",
                report.get("topped_out_under_shortage").getAsBoolean());

        JsonObject shortageStage = report.getAsJsonObject("shortage_stage");
        assertEquals("PAUSED", shortageStage.get("status").getAsString());
        assertEquals("awaiting_materials", shortageStage.get("pause_reason").getAsString());
        assertEquals(5973, shortageStage.get("total_targets").getAsInt());
        assertEquals(142, shortageStage.get("deferred_shortage_count").getAsInt());
        assertEquals(5973 - 142, shortageStage.get("placed_blocks").getAsInt());
        assertEquals(0, shortageStage.get("llm_rescue_turns").getAsInt());
        assertEquals(0, shortageStage.get("furniture_swallowed_events").getAsInt());
        assertEquals(0, shortageStage.get("active_scaffolds_remaining").getAsInt());
        assertTrue("Offline M11 shortage simulation must run in <30s, took " + shortageStage.get("elapsed_ms").getAsLong() + "ms",
                shortageStage.get("elapsed_ms").getAsLong() < 30000L);

        JsonObject restockedStage = report.getAsJsonObject("restocked_stage");
        assertEquals("COMPLETED", restockedStage.get("status").getAsString());
        assertEquals(5973, restockedStage.get("placed_blocks").getAsInt());
        assertEquals(0, restockedStage.get("deferred_shortage_count").getAsInt());
        assertEquals(0, restockedStage.get("llm_rescue_turns").getAsInt());
        assertEquals(0, restockedStage.get("furniture_swallowed_events").getAsInt());
        assertEquals(0, restockedStage.get("active_scaffolds_remaining").getAsInt());
        assertTrue("All 5,973 manor blocks must pass connected-state verification",
                restockedStage.get("world_verified").getAsBoolean());

        JsonObject full4Phase = report.getAsJsonObject("full_stock_4phase");
        JsonObject fullLegacy = report.getAsJsonObject("full_stock_legacy_ylayer");
        assertEquals("COMPLETED", full4Phase.get("status").getAsString());
        assertEquals(5973, full4Phase.get("placed_blocks").getAsInt());
        assertEquals("COMPLETED", fullLegacy.get("status").getAsString());
        assertEquals(5973, fullLegacy.get("placed_blocks").getAsInt());

        double dist4Phase = full4Phase.get("total_travel_distance").getAsDouble();
        double distShortageTwoPass = restockedStage.get("total_travel_distance").getAsDouble();
        double distLegacy = fullLegacy.get("total_travel_distance").getAsDouble();
        assertTrue("4-phase reach-cluster travel distance (" + dist4Phase
                        + ") must be significantly lower than legacy Y-layer order (" + distLegacy + ")",
                dist4Phase < distLegacy * 0.85);
        assertTrue("Two-pass shortage+restock travel distance (" + distShortageTwoPass
                        + ") must also be lower than legacy Y-layer order (" + distLegacy + ")",
                distShortageTwoPass < distLegacy * 0.90);
    }

    @Test
    public void fourPhaseSchedulerPreservesCanonicalModelSha256AcrossV1AndV2() throws IOException {
        JsonObject blueprint = readFixture("manor_blueprint.json");
        SimPos origin = new SimPos(254, 82, 37);
        List<PhaseClusterScheduler.SimTarget> raw = CpuConstructionSimulator.readBlueprintTargets(blueprint, origin);
        List<PhaseClusterScheduler.ScheduledTarget> scheduled = PhaseClusterScheduler.schedule(raw, Set.of(), List.of());
        assertEquals(5973, scheduled.size());

        JsonArray v1Actions = new JsonArray();
        JsonArray v2Actions = new JsonArray();
        for (PhaseClusterScheduler.ScheduledTarget st : scheduled) {
            JsonObject base = new JsonObject();
            JsonArray loc = new JsonArray(3);
            loc.add(st.local().x());
            loc.add(st.local().y());
            loc.add(st.local().z());
            base.add("local", loc);
            base.addProperty("id", st.state().id());
            JsonObject props = new JsonObject();
            st.state().properties().forEach(props::addProperty);
            base.add("properties", props);
            base.add("item_id", JsonNull.INSTANCE);
            v1Actions.add(base.deepCopy());

            JsonObject annotated = base.deepCopy();
            st.contract().writeTo(annotated, true);
            v2Actions.add(annotated);
        }

        String expectedSha = blueprint.get("model_sha256").getAsString();
        assertEquals(expectedSha, PlanContract.canonicalModelSha256(v1Actions));
        assertEquals("v2 phase/cluster/defer metadata must never alter model_sha256",
                expectedSha, PlanContract.canonicalModelSha256(v2Actions));
    }

    @Test
    public void voxelPathfinderNavigatesLong3DMazeStairsBottomSlabsAndDoorsUpTo512Steps() {
        InMemoryVoxelWorld world = new InMemoryVoxelWorld(
                new SimPos(-40, 60, -40), new SimPos(40, 90, 40),
                new SimPos(0, 64, 0), new SimPos(0, 64, 0), new SimPos(0, 64, 0)
        );
        for (int x = -30; x <= 30; x++) {
            for (int z = -30; z <= 30; z++) {
                world.setBlock(new SimPos(x, 63, z), SimBlockState.STONE);
            }
        }
        for (int z = -20; z <= 20; z += 8) {
            for (int x = -28; x <= 24; x++) {
                world.setBlock(new SimPos(x, 64, z), SimBlockState.STONE);
                world.setBlock(new SimPos(x, 65, z), SimBlockState.STONE);
            }
        }
        for (int z = -16; z <= 16; z += 8) {
            for (int x = -24; x <= 28; x++) {
                world.setBlock(new SimPos(x, 64, z), SimBlockState.STONE);
                world.setBlock(new SimPos(x, 65, z), SimBlockState.STONE);
            }
        }
        world.setBlock(new SimPos(25, 64, -20),
                SimBlockState.of("minecraft:spruce_door", Map.of("facing", "south", "half", "lower", "open", "false")));
        world.setBlock(new SimPos(25, 65, -20),
                SimBlockState.of("minecraft:spruce_door", Map.of("facing", "south", "half", "upper", "open", "false")));

        world.setBlock(new SimPos(20, 64, 24),
                SimBlockState.of("minecraft:stone_brick_slab", Map.of("type", "bottom")));
        world.setBlock(new SimPos(21, 64, 24), SimBlockState.STONE);
        world.setBlock(new SimPos(22, 65, 24),
                SimBlockState.of("minecraft:stone_brick_stairs", Map.of("facing", "east", "half", "bottom")));
        world.setBlock(new SimPos(23, 66, 24),
                SimBlockState.of("minecraft:stone_brick_stairs", Map.of("facing", "east", "half", "bottom")));
        world.setBlock(new SimPos(24, 67, 24), SimBlockState.STONE);

        SimPos start = new SimPos(-26, 64, -24);
        SimPos goal = new SimPos(24, 68, 24);
        VoxelPathfinder.PathResult path = VoxelPathfinder.findPath(world, start, goal, VoxelPathfinder.MAX_STEPS);

        assertTrue("3D Voxel A* must solve >100-step serpentine + door + slab + stair route", path.reachable());
        assertTrue("Route must exceed legacy 13-step cap, got " + path.steps(), path.steps() > 100);
        assertTrue("Route must stay within 512-step cap", path.steps() <= VoxelPathfinder.MAX_STEPS);
    }

    @Test
    public void scaffoldsWorkInsideUnplacedDesignCellsFetchDirtFromChestAndAutoReclaim() {
        SimPos origin = new SimPos(0, 64, 0);
        InMemoryVoxelWorld world = new InMemoryVoxelWorld(
                new SimPos(-10, 60, -10), new SimPos(10, 85, 10),
                origin, new SimPos(0, 64, -4), new SimPos(0, 64, -5)
        );
        for (int x = -8; x <= 8; x++) {
            for (int z = -8; z <= 8; z++) {
                world.setBlock(new SimPos(x, 63, z), SimBlockState.GRASS_BLOCK);
            }
        }
        world.addSupplyContainer(new SimPos(2, 64, -5), Map.of(
                "minecraft:stone_bricks", 64,
                "minecraft:oak_planks", 16,
                "minecraft:dirt", 32
        ));

        List<PhaseClusterScheduler.ScheduledTarget> steps = new ArrayList<>();
        for (int y = 0; y <= 8; y++) {
            SimPos lp = new SimPos(0, y, 0);
            steps.add(new PhaseClusterScheduler.ScheduledTarget(
                    y, lp, origin.offset(lp.x(), lp.y(), lp.z()), SimBlockState.of("minecraft:stone_bricks"),
                    new StepContract(BuildPhase.STRUCTURE, "col_0", false)
            ));
        }
        steps.add(new PhaseClusterScheduler.ScheduledTarget(
                9, new SimPos(1, 0, 0), new SimPos(1, 64, 0), SimBlockState.of("minecraft:oak_planks"),
                new StepContract(BuildPhase.FURNISHING, "floor_patch", false)
        ));

        CpuConstructionSimulator sim = new CpuConstructionSimulator(world, steps, Set.of(), true);
        CpuConstructionSimulator.SimulationMetrics metrics = sim.runUntilBlockedOrComplete();

        assertEquals("COMPLETED", metrics.status());
        assertEquals(10, metrics.placedBlocks());
        assertTrue("Must have placed temporary scaffolds inside designCells air column", metrics.scaffoldsPlaced() > 0);
        assertEquals("All temporary scaffolds must be reclaimed", metrics.scaffoldsPlaced(), metrics.scaffoldsReclaimed());
        assertEquals(0, metrics.activeScaffoldsRemaining());
        assertEquals("Formal block must occupy reclaimed scaffold cell",
                "minecraft:oak_planks", world.getBlock(new SimPos(1, 64, 0)).id());
        assertTrue(metrics.worldVerified());
    }

    @Test
    public void sneakAntiSwallowForcesSecondaryUseWhenClickingChairsTablesChestsAndDoors() {
        for (String id : List.of(
                "handcrafted:spruce_chair", "handcrafted:spruce_table", "handcrafted:dark_oak_table",
                "minecraft:chest", "minecraft:barrel", "minecraft:crafting_table",
                "minecraft:furnace", "minecraft:spruce_door", "minecraft:oak_trapdoor", "minecraft:red_bed"
        )) {
            assertTrue("Expected interactive block: " + id,
                    SimSneakRule.shouldSneak(SimBlockState.of(id), false));
        }
        assertFalse(SimSneakRule.shouldSneak(SimBlockState.STONE, false));
        assertTrue(SimSneakRule.shouldSneak(SimBlockState.STONE, true));

        SimPos origin = new SimPos(0, 64, 0);
        InMemoryVoxelWorld world = new InMemoryVoxelWorld(
                new SimPos(-6, 60, -6), new SimPos(6, 72, 6),
                origin, new SimPos(0, 64, -3), new SimPos(0, 64, -3)
        );
        for (int x = -5; x <= 5; x++) {
            for (int z = -5; z <= 5; z++) {
                world.setBlock(new SimPos(x, 63, z), SimBlockState.STONE);
            }
        }
        world.setBlock(new SimPos(0, 63, 0), SimBlockState.AIR);
        List<PhaseClusterScheduler.ScheduledTarget> steps = List.of(
                new PhaseClusterScheduler.ScheduledTarget(
                        0, new SimPos(0, 0, 1), new SimPos(0, 64, 1),
                        SimBlockState.of("handcrafted:spruce_chair", Map.of("facing", "north")),
                        new StepContract(BuildPhase.FURNISHING, "dining", true)
                ),
                new PhaseClusterScheduler.ScheduledTarget(
                        1, new SimPos(0, 0, 0), new SimPos(0, 64, 0),
                        SimBlockState.of("handcrafted:spruce_table", Map.of("shape", "single")),
                        new StepContract(BuildPhase.FURNISHING, "dining", true)
                )
        );
        CpuConstructionSimulator sim = new CpuConstructionSimulator(world, steps, Set.of(), false);
        CpuConstructionSimulator.SimulationMetrics m = sim.runUntilBlockedOrComplete();
        assertEquals("COMPLETED", m.status());
        assertEquals(0, m.furnitureSwallowedEvents());
        assertTrue("Clicking spruce_chair to place spruce_table must force Shift sneak", m.sneakPlacements() >= 1);
    }

    @Test
    public void structuralPhysicsValidatesCantileverSpanGravityBlocksAndAutoMergesVegetation() {
        Map<SimPos, SimBlockState> longCantilever = new LinkedHashMap<>();
        for (int x = 0; x <= 14; x++) {
            longCantilever.put(new SimPos(x, 65, 0), SimBlockState.STONE);
        }
        Map<SimPos, String> cantileverErrors = SimPhysics.checkStructuralSupport(
                longCantilever,
                Set.of(),
                (neighbor, face) -> neighbor.equals(new SimPos(0, 64, 0)) && face == SimFace.UP,
                SimPhysics.DEFAULT_MAX_CANTILEVER_SPAN
        );
        assertEquals("cantilever_span_exceeded", cantileverErrors.get(new SimPos(14, 65, 0)));
        assertFalse(cantileverErrors.containsKey(new SimPos(5, 65, 0)));

        for (String gravityId : List.of(
                "minecraft:sand", "minecraft:red_sand", "minecraft:gravel", "minecraft:blue_concrete_powder"
        )) {
            Map<SimPos, SimBlockState> gravityPlan = new LinkedHashMap<>();
            gravityPlan.put(new SimPos(0, 65, 0), SimBlockState.STONE);
            gravityPlan.put(new SimPos(1, 65, 0), SimBlockState.of(gravityId));
            Map<SimPos, String> gravErrors = SimPhysics.checkStructuralSupport(
                    gravityPlan,
                    Set.of(),
                    (neighbor, face) -> neighbor.equals(new SimPos(0, 64, 0)) && face == SimFace.UP,
                    SimPhysics.DEFAULT_MAX_CANTILEVER_SPAN
            );
            assertEquals("Failed gravity check for " + gravityId,
                    "gravity_block_unsupported", gravErrors.get(new SimPos(1, 65, 0)));
        }

        InMemoryVoxelWorld world = new InMemoryVoxelWorld(
                new SimPos(-5, 60, -5), new SimPos(10, 75, 10),
                new SimPos(0, 64, 0), new SimPos(-3, 64, -3), new SimPos(-3, 64, -3)
        );
        world.setBlock(new SimPos(0, 64, 0), SimBlockState.of("minecraft:grass"));
        world.setBlock(new SimPos(1, 64, 0), SimBlockState.of("minecraft:tall_grass", Map.of("half", "lower")));
        world.setBlock(new SimPos(1, 65, 0), SimBlockState.of("minecraft:tall_grass", Map.of("half", "upper")));
        world.setBlock(new SimPos(2, 64, 0), SimBlockState.of("minecraft:snow", Map.of("layers", "1")));
        world.setBlock(new SimPos(3, 64, 0), SimBlockState.of("minecraft:dandelion"));

        Map<SimPos, SimBlockState> coverPlan = Map.of(
                new SimPos(0, 64, 0), SimBlockState.STONE,
                new SimPos(1, 64, 0), SimBlockState.STONE,
                new SimPos(2, 64, 0), SimBlockState.STONE,
                new SimPos(3, 64, 0), SimBlockState.STONE
        );
        SimPhysics.ClearancePlan clearOk = SimPhysics.planClearance(world, coverPlan, Set.of());
        assertTrue("Ordinary vegetation and snow layer must not trigger excavation_required",
                clearOk.obstacles().isEmpty());
        assertEquals(5, clearOk.autoMergedCover().size());

        world.setBlock(new SimPos(4, 64, 0), SimBlockState.STONE);
        SimPhysics.ClearancePlan solidBlocked = SimPhysics.planClearance(
                world,
                Map.of(new SimPos(4, 64, 0), SimBlockState.of("minecraft:oak_planks")),
                Set.of()
        );
        assertEquals("excavation_required", solidBlocked.obstacles().get(new SimPos(4, 64, 0)));
    }

    @Test
    public void connectedStateMatcherToleratesNeighborJoinsWhileRejectingOrientationMismatches() {
        SimBlockState wantedStair = SimBlockState.of("minecraft:spruce_stairs",
                Map.of("facing", "north", "half", "bottom", "shape", "straight", "waterlogged", "false"));
        SimBlockState joinedStair = SimBlockState.of("minecraft:spruce_stairs",
                Map.of("facing", "north", "half", "bottom", "shape", "inner_left", "waterlogged", "false"));
        SimBlockState wrongFacingStair = SimBlockState.of("minecraft:spruce_stairs",
                Map.of("facing", "south", "half", "bottom", "shape", "straight", "waterlogged", "false"));
        assertTrue(ConnectedStateMatcher.matches(joinedStair, wantedStair));
        assertFalse(ConnectedStateMatcher.matches(wrongFacingStair, wantedStair));

        for (String connectedId : List.of(
                "minecraft:oak_fence", "minecraft:cobblestone_wall",
                "minecraft:glass_pane", "minecraft:iron_bars"
        )) {
            SimBlockState disconnected = SimBlockState.of(connectedId,
                    Map.of("north", "false", "east", "false", "south", "false", "west", "false", "waterlogged", "false"));
            SimBlockState autoJoined = SimBlockState.of(connectedId,
                    Map.of("north", "true", "east", "true", "south", "false", "west", "true", "waterlogged", "false"));
            assertTrue("Expected connected-state tolerance for " + connectedId,
                    ConnectedStateMatcher.matches(autoJoined, disconnected));
        }

        SimBlockState singleTable = SimBlockState.of("handcrafted:spruce_table",
                Map.of("color", "none", "shape", "single", "waterlogged", "false"));
        SimBlockState joinedTable = SimBlockState.of("handcrafted:spruce_table",
                Map.of("color", "none", "shape", "north_side", "table_leg1", "false", "waterlogged", "false"));
        assertTrue(ConnectedStateMatcher.matches(joinedTable, singleTable));
    }

    @Test
    public void m11HotSwapAt1165InheritsAll1116PlacedBlocksWithZeroDuplicatesAndCompletesAll5973() throws IOException {
        JsonObject terrain = readFixture("terrain_snapshot.json");
        JsonObject v1Blueprint = readFixture("manor_blueprint.json");
        JsonObject inventory = readFixture("inventory_snapshot.json");
        JsonObject revCtx = readFixture("revision_repros/round_tower_revision_context.json");

        // Stock 24 blue_stained_glass in chest #2 so V2 round-tower glazing is available before bookshelf restock.
        inventory.getAsJsonArray("containers").get(1).getAsJsonObject()
                .getAsJsonObject("items").addProperty("minecraft:blue_stained_glass", 24);

        CpuConstructionSimulator sim = CpuConstructionSimulator.fromM11Fixtures(
                terrain, v1Blueprint, inventory, CpuConstructionSimulator.ScheduleMode.FOUR_PHASE_CLUSTER
        );
        CpuConstructionSimulator.SimulationMetrics midBuild = sim.runUntilProcessedCount(1165);
        assertEquals("PAUSED", midBuild.status());
        assertEquals(49, midBuild.clearedBlocks());
        assertEquals(1116, midBuild.placedBlocks());
        assertEquals(0, sim.duplicatePlacements());

        // Build V2 blueprint swapping the 24 round-tower windows to blue_stained_glass.
        Set<SimPos> changedLocals = new java.util.HashSet<>();
        for (var el : revCtx.getAsJsonArray("changed_cells")) {
            changedLocals.add(InMemoryVoxelWorld.readPos(el.getAsJsonArray()));
        }
        assertEquals(24, changedLocals.size());

        JsonObject v2Blueprint = v1Blueprint.deepCopy();
        v2Blueprint.addProperty("building_version", 2);
        for (var el : v2Blueprint.getAsJsonArray("blocks")) {
            JsonObject row = el.getAsJsonObject();
            SimPos lp = new SimPos(row.get("x").getAsInt(), row.get("y").getAsInt(), row.get("z").getAsInt());
            if (changedLocals.contains(lp)) {
                row.addProperty("id", "minecraft:blue_stained_glass");
            }
        }

        CpuConstructionSimulator.HotSwapSummary swap = sim.applyHotRevision(
                v2Blueprint, CpuConstructionSimulator.ScheduleMode.FOUR_PHASE_CLUSTER
        );
        assertEquals(5973, swap.totalTargets());
        assertEquals(1116, swap.inheritedKeepCount());
        assertEquals(4857, swap.remainingAddCount());
        assertEquals(0, swap.replaceCount());
        assertEquals(0, swap.removeCount());

        CpuConstructionSimulator.SimulationMetrics shortageStage = sim.runUntilBlockedOrComplete();
        assertEquals("PAUSED", shortageStage.status());
        assertEquals("awaiting_materials", shortageStage.pauseReason());
        assertTrue(sim.verifyPhasesComplete(
                java.util.EnumSet.of(BuildPhase.FOUNDATION_STAIRS, BuildPhase.STRUCTURE, BuildPhase.ROOF)
        ));
        assertEquals(5831, shortageStage.placedBlocks());
        assertEquals(142, shortageStage.deferredShortageCount());
        assertEquals(0, sim.duplicatePlacements());

        sim.restock(new SimPos(256, 81, 24), Map.of(
                "quark:spruce_bookshelf", 112,
                "quark:dark_oak_bookshelf", 30
        ));
        CpuConstructionSimulator.SimulationMetrics finalStage = sim.resumeUntilComplete();
        assertEquals("COMPLETED", finalStage.status());
        assertEquals(5973, finalStage.placedBlocks());
        assertEquals(0, finalStage.deferredShortageCount());
        assertEquals(0, finalStage.llmRescueTurns());
        assertEquals(0, finalStage.furnitureSwallowedEvents());
        assertEquals(0, finalStage.activeScaffoldsRemaining());
        assertEquals(0, sim.duplicatePlacements());
        assertTrue(finalStage.worldVerified());

        SimPos origin = InMemoryVoxelWorld.readPos(v1Blueprint.getAsJsonArray("origin"));
        for (SimPos lp : changedLocals) {
            SimPos wp = origin.offset(lp.x(), lp.y(), lp.z());
            assertEquals("minecraft:blue_stained_glass", sim.world().getBlock(wp).id());
        }
    }

    @Test
    public void hotSwapReplacesAlreadyPlacedBlocksAndRotatesPlanCoordinates() {
        assertEquals(new SimPos(-3, 2, 1), new SimPos(1, 2, 3).rotate(90));
        assertEquals(new SimPos(-1, 2, -3), new SimPos(1, 2, 3).rotate(180));
        assertEquals(new SimPos(3, 2, -1), new SimPos(1, 2, 3).rotate(270));
        assertEquals("east", SimBlockState.of("minecraft:oak_stairs", Map.of("facing", "north")).rotate(90).properties().get("facing"));

        SimPos origin = new SimPos(10, 64, 10);
        InMemoryVoxelWorld world = new InMemoryVoxelWorld(
                new SimPos(0, 60, 0), new SimPos(20, 75, 20),
                origin, new SimPos(10, 64, 6), new SimPos(10, 64, 6)
        );
        for (int x = 2; x <= 18; x++) {
            for (int z = 2; z <= 18; z++) {
                world.setBlock(new SimPos(x, 63, z), SimBlockState.STONE);
            }
        }
        JsonObject v1 = new JsonObject();
        v1.addProperty("schema_version", 2);
        JsonArray origArr = new JsonArray();
        origArr.add(10);
        origArr.add(64);
        origArr.add(10);
        v1.add("origin", origArr);
        v1.addProperty("rotation", 90);
        JsonArray actions = new JsonArray();
        for (int lx = 0; lx < 4; lx++) {
            JsonObject act = new JsonObject();
            JsonArray loc = new JsonArray();
            loc.add(lx);
            loc.add(0);
            loc.add(0);
            act.add("local", loc);
            act.addProperty("id", "minecraft:stone_bricks");
            act.add("properties", new JsonObject());
            actions.add(act);
        }
        v1.add("actions", actions);

        List<PhaseClusterScheduler.SimTarget> raw = CpuConstructionSimulator.readBlueprintTargets(v1, origin, 90);
        List<PhaseClusterScheduler.ScheduledTarget> sched = PhaseClusterScheduler.schedule(raw, Set.of(), List.of());
        CpuConstructionSimulator sim = new CpuConstructionSimulator(world, sched, Set.of(), false, origin, 90);
        // Place 2 of the 4 blocks
        CpuConstructionSimulator.SimulationMetrics mid = sim.runUntilProcessedCount(2);
        assertEquals(2, mid.placedBlocks());

        // Revise V1 -> V2 changing local [0,0,0] (already placed at world [10,64,10]) to oak_planks!
        JsonObject v2 = v1.deepCopy();
        v2.getAsJsonArray("actions").get(0).getAsJsonObject().addProperty("id", "minecraft:oak_planks");
        CpuConstructionSimulator.HotSwapSummary swap = sim.applyHotRevision(
                v2, CpuConstructionSimulator.ScheduleMode.FOUR_PHASE_CLUSTER
        );
        assertEquals(4, swap.totalTargets());
        assertEquals(1, swap.inheritedKeepCount());
        assertEquals(1, swap.replaceCount());
        assertEquals(3, swap.remainingAddCount());

        CpuConstructionSimulator.CursorState midSwapState = sim.currentCursorState();
        assertEquals(1, midSwapState.processed());
        assertEquals(5, midSwapState.totalSteps());

        CpuConstructionSimulator.SimulationMetrics done = sim.runUntilBlockedOrComplete();
        assertEquals("COMPLETED", done.status());
        assertEquals(4, done.placedBlocks());
        assertEquals(0, sim.duplicatePlacements());
        assertTrue(done.worldVerified());
        assertEquals(5, sim.currentCursorState().processed());
        assertEquals(5, sim.currentCursorState().totalSteps());
        assertEquals("minecraft:oak_planks", world.getBlock(new SimPos(10, 64, 10)).id());
        assertEquals("minecraft:stone_bricks", world.getBlock(new SimPos(10, 64, 13)).id());
    }

    @Test
    public void hotSwapHandlesPairedDoorReplacementHandOpenedDoorInheritanceAndSparseRotation() {
        // 1. Sparse directional state rotation must not leave ghost unrotated keys behind
        SimBlockState rotatedFence = SimBlockState.of("minecraft:oak_fence", Map.of("north", "true")).rotate(90);
        assertEquals(Map.of("east", "true"), rotatedFence.properties());

        // 2. Deferrable furnishing predicate must strictly exclude doors, glazing, and structural stairs
        assertFalse(PhaseClusterScheduler.isDeferrableFurnishing(SimBlockState.of("minecraft:spruce_door")));
        assertFalse(PhaseClusterScheduler.isDeferrableFurnishing(SimBlockState.of("minecraft:blue_stained_glass")));
        assertFalse(PhaseClusterScheduler.isDeferrableFurnishing(SimBlockState.of("minecraft:stone_brick_stairs")));
        assertTrue(PhaseClusterScheduler.isDeferrableFurnishing(SimBlockState.of("quark:spruce_bookshelf")));
        assertTrue(PhaseClusterScheduler.isDeferrableFurnishing(SimBlockState.of("handcrafted:spruce_chair")));
        assertTrue(PhaseClusterScheduler.isDeferrableFurnishing(SimBlockState.of("minecraft:lantern")));

        // 3. Paired 2-high door hot-swap: Door #1 hand-opened -> inherited as keep & closed at end;
        //    Door #2 replaced with dark_oak_door -> both halves atomically removed & re-placed!
        SimPos origin = new SimPos(0, 64, 0);
        InMemoryVoxelWorld world = new InMemoryVoxelWorld(
                new SimPos(-8, 60, -8), new SimPos(8, 72, 8),
                origin, new SimPos(0, 64, -3), new SimPos(0, 64, -3)
        );
        for (int x = -6; x <= 6; x++) {
            for (int z = -6; z <= 6; z++) {
                world.setBlock(new SimPos(x, 63, z), SimBlockState.STONE);
            }
        }

        JsonObject v1 = new JsonObject();
        v1.addProperty("schema_version", 2);
        JsonArray origArr = new JsonArray();
        origArr.add(0);
        origArr.add(64);
        origArr.add(0);
        v1.add("origin", origArr);
        v1.addProperty("rotation", 0);
        JsonArray v1Actions = new JsonArray();
        for (int dx : new int[]{0, 2}) {
            for (String half : List.of("lower", "upper")) {
                JsonObject act = new JsonObject();
                JsonArray loc = new JsonArray();
                loc.add(dx);
                loc.add("lower".equals(half) ? 0 : 1);
                loc.add(0);
                act.add("local", loc);
                act.addProperty("id", "minecraft:spruce_door");
                JsonObject props = new JsonObject();
                props.addProperty("facing", "north");
                props.addProperty("half", half);
                props.addProperty("hinge", "left");
                props.addProperty("open", "false");
                props.addProperty("powered", "false");
                act.add("properties", props);
                v1Actions.add(act);
            }
        }
        v1.add("actions", v1Actions);

        List<PhaseClusterScheduler.SimTarget> raw = CpuConstructionSimulator.readBlueprintTargets(v1, origin, 0);
        List<PhaseClusterScheduler.ScheduledTarget> sched = PhaseClusterScheduler.schedule(raw, Set.of(), List.of());
        CpuConstructionSimulator sim = new CpuConstructionSimulator(world, sched, Set.of(), false, origin, 0);
        CpuConstructionSimulator.SimulationMetrics builtV1 = sim.runUntilBlockedOrComplete();
        assertEquals("COMPLETED", builtV1.status());
        assertEquals(4, builtV1.placedBlocks());

        // Simulate NPC walking through Door #1 (at x=0) so both halves are currently open=true in world!
        world.setBlock(new SimPos(0, 64, 0), SimBlockState.of("minecraft:spruce_door",
                Map.of("facing", "north", "half", "lower", "hinge", "left", "open", "true", "powered", "false")));
        world.setBlock(new SimPos(0, 65, 0), SimBlockState.of("minecraft:spruce_door",
                Map.of("facing", "north", "half", "upper", "hinge", "left", "open", "true", "powered", "false")));

        // Build V2: keep Door #1 (x=0) as spruce_door[open=false], replace Door #2 (x=2) with dark_oak_door[hinge=right]!
        JsonObject v2 = v1.deepCopy();
        for (var el : v2.getAsJsonArray("actions")) {
            JsonObject act = el.getAsJsonObject();
            if (act.getAsJsonArray("local").get(0).getAsInt() == 2) {
                act.addProperty("id", "minecraft:dark_oak_door");
                act.getAsJsonObject("properties").addProperty("hinge", "right");
            }
        }

        CpuConstructionSimulator.HotSwapSummary swap = sim.applyHotRevision(
                v2, CpuConstructionSimulator.ScheduleMode.FOUR_PHASE_CLUSTER
        );
        assertEquals(4, swap.totalTargets());
        assertEquals("Hand-opened untouched spruce_door must be inherited as keep", 2, swap.inheritedKeepCount());
        assertEquals("Replaced 2-high door must schedule both halves for removal", 2, swap.replaceCount());
        assertEquals(2, swap.remainingAddCount());

        CpuConstructionSimulator.SimulationMetrics done = sim.runUntilBlockedOrComplete();
        assertEquals("COMPLETED", done.status());
        assertEquals(4, done.placedBlocks());
        assertEquals(0, sim.duplicatePlacements());
        assertTrue(done.worldVerified());
        assertEquals("false", world.getBlock(new SimPos(0, 64, 0)).properties().get("open"));
        assertEquals("minecraft:dark_oak_door", world.getBlock(new SimPos(2, 64, 0)).id());
        assertEquals("minecraft:dark_oak_door", world.getBlock(new SimPos(2, 65, 0)).id());
        assertEquals("right", world.getBlock(new SimPos(2, 65, 0)).properties().get("hinge"));
    }

    @Test
    public void cheatFreeParityRejectsCrawlSqueezeFloatingDescentAndBadPlacementAims() {
        // 1. 1-block-high crawl tunnel is strictly impassable for 0.6 x 1.8 PathfinderMob
        InMemoryVoxelWorld crawlWorld = new InMemoryVoxelWorld(
                new SimPos(-10, 60, -10), new SimPos(10, 75, 10),
                new SimPos(0, 64, 0), new SimPos(-3, 64, 0), new SimPos(-3, 64, 0)
        );
        for (int x = -5; x <= 5; x++) {
            for (int z = -3; z <= 3; z++) {
                crawlWorld.setBlock(new SimPos(x, 63, z), SimBlockState.STONE);
            }
        }
        // Build wall at x=0 leaving only a 1-block-high gap at (0, 64, 0) with stone ceiling at (0, 65, 0)
        for (int z = -3; z <= 3; z++) {
            crawlWorld.setBlock(new SimPos(0, 65, z), SimBlockState.STONE);
            if (z != 0) {
                crawlWorld.setBlock(new SimPos(0, 64, z), SimBlockState.STONE);
            }
        }
        assertFalse("1-block-high gap must not be standable", crawlWorld.canStand(new SimPos(0, 64, 0)));
        assertFalse("1-block-high gap must not be traversable", crawlWorld.canTraverse(new SimPos(0, 64, 0)));
        assertFalse("Pathfinder must not squeeze through 1-block crawl tunnel",
                VoxelPathfinder.findPath(crawlWorld, new SimPos(-2, 64, 0), new SimPos(2, 64, 0), 64).reachable());

        // 2. Floating mid-air dirt cushion descent is forbidden: worker stranded on 14-block isolated pillar
        //    with 0 dirt cannot magically place mid-air blocks to descend
        InMemoryVoxelWorld dropWorld = new InMemoryVoxelWorld(
                new SimPos(-8, 60, -8), new SimPos(8, 85, 8),
                new SimPos(0, 64, 0), new SimPos(0, 78, 0), new SimPos(4, 64, 0)
        );
        for (int x = -6; x <= 6; x++) {
            for (int z = -6; z <= 6; z++) {
                dropWorld.setBlock(new SimPos(x, 63, z), SimBlockState.STONE);
            }
        }
        for (int y = 64; y <= 77; y++) {
            dropWorld.setBlock(new SimPos(0, y, 0), SimBlockState.STONE);
        }
        dropWorld.addSupplyContainer(new SimPos(4, 64, 0), Map.of("minecraft:oak_planks", 4));
        List<PhaseClusterScheduler.ScheduledTarget> groundStep = List.of(
                new PhaseClusterScheduler.ScheduledTarget(
                        0, new SimPos(4, 0, 1), new SimPos(4, 64, 1),
                        SimBlockState.of("minecraft:oak_planks"),
                        new StepContract(BuildPhase.STRUCTURE, "g0", false)
                )
        );
        CpuConstructionSimulator strandedSim = new CpuConstructionSimulator(dropWorld, groundStep, Set.of(), true);
        CpuConstructionSimulator.SimulationMetrics strandedMetrics = strandedSim.runUntilBlockedOrComplete();
        assertEquals("PAUSED", strandedMetrics.status());
        assertEquals(0, strandedMetrics.placedBlocks());

        // 3. Directional & stateful placement physics enforced in VoxelReach.choosePlacementAim
        InMemoryVoxelWorld aimWorld = new InMemoryVoxelWorld(
                new SimPos(-8, 60, -8), new SimPos(8, 75, 8),
                new SimPos(0, 64, 0), new SimPos(0, 64, 2), new SimPos(0, 64, 2)
        );
        for (int x = -5; x <= 5; x++) {
            for (int z = -5; z <= 5; z++) {
                aimWorld.setBlock(new SimPos(x, 63, z), SimBlockState.STONE);
            }
        }
        SimPos target = new SimPos(0, 64, 0);
        // Stair facing north requires player looking north (standing south at z=+2), rejected from north (z=-2)
        SimBlockState northStair = SimBlockState.of("minecraft:spruce_stairs",
                Map.of("facing", "north", "half", "bottom", "shape", "straight"));
        assertNotNull(VoxelReach.choosePlacementAim(aimWorld, target, northStair, false, new SimPos(0, 64, 2)));
        assertNull(VoxelReach.choosePlacementAim(aimWorld, target, northStair, false, new SimPos(0, 64, -2)));

        // Top slab cannot be placed solely by clicking UP face of floor with no upper wall or ceiling support
        SimBlockState topSlab = SimBlockState.of("minecraft:stone_brick_slab", Map.of("type", "top"));
        assertNull(VoxelReach.choosePlacementAim(aimWorld, target, topSlab, false, new SimPos(0, 64, 2)));
        // Add ceiling block at (0, 66, 0) above eye height (65.62) -> clicking visible DOWN face places top slab at (0, 65, 0) legally
        aimWorld.setBlock(new SimPos(0, 66, 0), SimBlockState.STONE);
        assertNotNull(VoxelReach.choosePlacementAim(aimWorld, new SimPos(0, 65, 0), topSlab, false, new SimPos(0, 64, 2)));
        aimWorld.setBlock(new SimPos(0, 66, 0), SimBlockState.AIR);
        // Or add wall block at (0, 64, -1) -> clicking upper half of SOUTH face places top slab at (0, 64, 0) legally
        aimWorld.setBlock(new SimPos(0, 64, -1), SimBlockState.STONE);
        assertNotNull(VoxelReach.choosePlacementAim(aimWorld, target, topSlab, false, new SimPos(0, 64, 2)));
        aimWorld.setBlock(new SimPos(0, 64, -1), SimBlockState.AIR);

        // Hanging lantern requires ceiling support, rejected when only floor exists
        SimBlockState hangingLantern = SimBlockState.of("minecraft:lantern", Map.of("hanging", "true"));
        assertNull(VoxelReach.choosePlacementAim(aimWorld, new SimPos(0, 65, 0), hangingLantern, false, new SimPos(0, 64, 2)));
        aimWorld.setBlock(new SimPos(0, 66, 0), SimBlockState.STONE);
        assertNotNull(VoxelReach.choosePlacementAim(aimWorld, new SimPos(0, 65, 0), hangingLantern, false, new SimPos(0, 64, 2)));
        aimWorld.setBlock(new SimPos(0, 66, 0), SimBlockState.AIR);

        // Horizontal log axis=x requires EAST/WEST face, rejected when only floor/ceiling exist
        aimWorld.setBlock(new SimPos(0, 65, 0), SimBlockState.AIR);
        SimBlockState xLog = SimBlockState.of("minecraft:stripped_spruce_log", Map.of("axis", "x"));
        assertNull(VoxelReach.choosePlacementAim(aimWorld, target, xLog, false, new SimPos(0, 64, 2)));
        aimWorld.setBlock(new SimPos(1, 64, 0), SimBlockState.STONE);
        assertNotNull(VoxelReach.choosePlacementAim(aimWorld, target, xLog, false, new SimPos(0, 64, 2)));

        // 4. Potted plant 2-item survival semantics (flower_pot + plant item)
        InMemoryVoxelWorld potWorld = new InMemoryVoxelWorld(
                new SimPos(-6, 60, -6), new SimPos(6, 72, 6),
                new SimPos(0, 64, 0), new SimPos(0, 64, 2), new SimPos(0, 64, 3)
        );
        for (int x = -4; x <= 4; x++) {
            for (int z = -4; z <= 4; z++) {
                potWorld.setBlock(new SimPos(x, 63, z), SimBlockState.STONE);
            }
        }
        SimPos chestPos = new SimPos(0, 64, 3);
        potWorld.addSupplyContainer(chestPos, Map.of("minecraft:flower_pot", 1));
        List<PhaseClusterScheduler.ScheduledTarget> potSteps = List.of(
                new PhaseClusterScheduler.ScheduledTarget(
                        0, new SimPos(0, 0, 0), new SimPos(0, 64, 0),
                        SimBlockState.of("minecraft:potted_oak_sapling"),
                        new StepContract(BuildPhase.FURNISHING, "pot0", false)
                )
        );
        CpuConstructionSimulator potSim = new CpuConstructionSimulator(potWorld, potSteps, Set.of(), true);
        CpuConstructionSimulator.SimulationMetrics missingPlant = potSim.runUntilBlockedOrComplete();
        assertEquals("PAUSED", missingPlant.status());
        assertEquals("awaiting_materials", missingPlant.pauseReason());
        potSim.restock(chestPos, Map.of("minecraft:oak_sapling", 1));
        CpuConstructionSimulator.SimulationMetrics pottedDone = potSim.resumeUntilComplete();
        assertEquals("COMPLETED", pottedDone.status());
        assertEquals("minecraft:potted_oak_sapling", potWorld.getBlock(new SimPos(0, 64, 0)).id());
        assertTrue(pottedDone.worldVerified());
    }

    @Test
    public void edgeCasesArchVsCantileverNonLoadBearingStrictMatcherAndSneakRoot() {
        // 1. Dual-end arch/bridge (span=20 grounded at both x=0 and x=20) passes while single cantilever (14) fails
        Map<SimPos, SimBlockState> bridge20 = new LinkedHashMap<>();
        for (int x = 0; x <= 20; x++) {
            bridge20.put(new SimPos(x, 65, 0), SimBlockState.STONE);
        }
        Map<SimPos, String> bridgeErrors = SimPhysics.checkStructuralSupport(
                bridge20,
                Set.of(),
                (neighbor, face) -> face == SimFace.UP
                        && (neighbor.equals(new SimPos(0, 64, 0)) || neighbor.equals(new SimPos(20, 64, 0))),
                SimPhysics.DEFAULT_MAX_CANTILEVER_SPAN
        );
        assertTrue("Dual-anchored 20-block bridge must pass structural support, got " + bridgeErrors,
                bridgeErrors.isEmpty());

        // 2. Non-load-bearing blocks (torch, carpet, flower_pot) cannot support masonry above
        for (String weakId : List.of("minecraft:torch", "minecraft:white_carpet", "minecraft:flower_pot")) {
            Map<SimPos, SimBlockState> weakColumn = new LinkedHashMap<>();
            weakColumn.put(new SimPos(0, 64, 0), SimBlockState.of(weakId));
            weakColumn.put(new SimPos(0, 65, 0), SimBlockState.STONE);
            Map<SimPos, String> weakErrors = SimPhysics.checkStructuralSupport(
                    weakColumn,
                    Set.of(),
                    (neighbor, face) -> neighbor.equals(new SimPos(0, 63, 0)) && face == SimFace.UP,
                    SimPhysics.DEFAULT_MAX_CANTILEVER_SPAN
            );
            assertEquals("Non-load-bearing " + weakId + " must not support stone above",
                    "terrain_unsupported", weakErrors.get(new SimPos(0, 65, 0)));
        }

        // 3. ConnectedStateMatcher strictness on missing directional properties + family defaults
        SimBlockState wantedDefaultHalf = SimBlockState.of("minecraft:spruce_stairs", Map.of("facing", "east"));
        assertTrue(ConnectedStateMatcher.matches(
                SimBlockState.of("minecraft:spruce_stairs", Map.of("facing", "east", "half", "bottom", "shape", "outer_right")),
                wantedDefaultHalf));
        assertFalse(ConnectedStateMatcher.matches(
                SimBlockState.of("minecraft:spruce_stairs", Map.of("facing", "east", "half", "top", "shape", "straight")),
                wantedDefaultHalf));
        assertFalse("Indeterminate actual stair missing facing must not match",
                ConnectedStateMatcher.matches(
                        SimBlockState.of("minecraft:spruce_stairs", Map.of("half", "bottom")),
                        wantedDefaultHalf));

        // 4. SimSneakRule standalone interactive root paths without underscores (e.g. quark:stool)
        assertTrue(SimSneakRule.shouldSneak(SimBlockState.of("quark:stool"), false));
        assertTrue(SimSneakRule.shouldSneak(SimBlockState.of("supplementaries:chair"), false));
    }

    @Test
    public void hotRevisionSupportsCoordinateAdditionsDeletionsAndGroundCoverClearance() {
        SimPos origin = new SimPos(0, 64, 0);
        InMemoryVoxelWorld world = new InMemoryVoxelWorld(
                new SimPos(-10, 60, -10), new SimPos(10, 76, 10),
                origin, new SimPos(0, 64, -3), new SimPos(0, 64, -3)
        );
        for (int x = -8; x <= 8; x++) {
            for (int z = -8; z <= 8; z++) {
                world.setBlock(new SimPos(x, 63, z), SimBlockState.STONE);
            }
        }
        // Ground cover at newly added V2 coordinates (3, 64, 0) and (4, 64, 0)
        world.setBlock(new SimPos(3, 64, 0), SimBlockState.of("minecraft:tall_grass", Map.of("half", "lower")));
        world.setBlock(new SimPos(3, 65, 0), SimBlockState.of("minecraft:tall_grass", Map.of("half", "upper")));
        world.setBlock(new SimPos(4, 64, 0), SimBlockState.of("minecraft:snow", Map.of("layers", "1")));

        JsonObject v1 = new JsonObject();
        v1.addProperty("schema_version", 2);
        JsonArray origArr = new JsonArray();
        origArr.add(0);
        origArr.add(64);
        origArr.add(0);
        v1.add("origin", origArr);
        v1.addProperty("rotation", 0);
        JsonArray v1Actions = new JsonArray();
        for (int lx = 0; lx < 3; lx++) {
            JsonObject act = new JsonObject();
            JsonArray loc = new JsonArray();
            loc.add(lx);
            loc.add(0);
            loc.add(0);
            act.add("local", loc);
            act.addProperty("id", "minecraft:stone_bricks");
            act.add("properties", new JsonObject());
            v1Actions.add(act);
        }
        v1.add("actions", v1Actions);

        List<PhaseClusterScheduler.SimTarget> raw = CpuConstructionSimulator.readBlueprintTargets(v1, origin, 0);
        List<PhaseClusterScheduler.ScheduledTarget> sched = PhaseClusterScheduler.schedule(raw, Set.of(), List.of());
        CpuConstructionSimulator sim = new CpuConstructionSimulator(world, sched, Set.of(), false, origin, 0);
        assertEquals("COMPLETED", sim.runUntilBlockedOrComplete().status());
        assertEquals(3, sim.currentCursorState().placedBlocks());

        // V2: delete local [2,0,0], keep [0,0,0] & [1,0,0], and add [3,0,0] & [4,0,0] over tall_grass & snow!
        JsonObject v2 = new JsonObject();
        v2.addProperty("schema_version", 2);
        v2.add("origin", origArr);
        v2.addProperty("rotation", 0);
        JsonArray v2Actions = new JsonArray();
        for (int lx : new int[]{0, 1, 3, 4}) {
            JsonObject act = new JsonObject();
            JsonArray loc = new JsonArray();
            loc.add(lx);
            loc.add(0);
            loc.add(0);
            act.add("local", loc);
            act.addProperty("id", lx >= 3 ? "minecraft:oak_planks" : "minecraft:stone_bricks");
            act.add("properties", new JsonObject());
            v2Actions.add(act);
        }
        v2.add("actions", v2Actions);

        CpuConstructionSimulator.HotSwapSummary swap = sim.applyHotRevision(
                v2, CpuConstructionSimulator.ScheduleMode.FOUR_PHASE_CLUSTER
        );
        assertEquals(4, swap.totalTargets());
        assertEquals(2, swap.inheritedKeepCount());
        assertEquals(1, swap.removeCount());
        assertEquals(2, swap.remainingAddCount());

        CpuConstructionSimulator.SimulationMetrics done = sim.runUntilBlockedOrComplete();
        assertEquals("COMPLETED", done.status());
        assertTrue(done.worldVerified());
        assertTrue("Deleted V1 coordinate [2,64,0] must be removed to air",
                world.getBlock(new SimPos(2, 64, 0)).isAir());
        assertEquals("minecraft:oak_planks", world.getBlock(new SimPos(3, 64, 0)).id());
        assertTrue("Upper half of tall_grass above [3,64,0] must be cleared",
                world.getBlock(new SimPos(3, 65, 0)).isAir());
        assertEquals("minecraft:oak_planks", world.getBlock(new SimPos(4, 64, 0)).id());
    }
}
