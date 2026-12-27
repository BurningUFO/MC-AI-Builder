package dev.mcaibuilder.bridge.sim;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import dev.mcaibuilder.bridge.contracts.BuildPhase;
import dev.mcaibuilder.bridge.contracts.StepContract;
import org.junit.Test;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNotNull;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;

/**
 * Permanent 14-case Sim-to-Real regression suite locking down exact survival movement,
 * scaffold lifecycle, attic soffit reopen/reclose, backpack windowing, connected-state
 * verification, sneak placement, 1x1 pillar drop limits, scaffold dirt budgeting,
 * deep 2-block roof shaft reopen/reclose without RECLOSE_CLUSTER_ID seal deadlocks,
 * isolated bottom-slab roof-eave escape ladder preservation, 2-high soffit column
 * bottom-up ordering without sealing lower blocks, fail-closed large-chamber escape &amp;
 * hypothetical AIR removal standability, oriented multi-box stair outline raycast parity,
 * and SimBatchCli non-deferrable shortage + 27-slot chest eviction / urgent slot parity.
 */
public class SimToRealRegressionTest {

    @Test
    public void bottomSlabAndDirectionalStairTreadRouting() {
        // 1. Verify directional hasStepTreadForStep(dx, dz) across all 4 cardinal bottom stairs, top stairs, and slabs.
        SimBlockState eastBottom = SimBlockState.of("minecraft:stone_brick_stairs",
                Map.of("facing", "east", "half", "bottom"));
        assertTrue(eastBottom.hasStepTreadForStep(1, 0));
        assertFalse(eastBottom.hasStepTreadForStep(-1, 0));
        assertFalse(eastBottom.hasStepTreadForStep(0, 1));
        assertFalse(eastBottom.hasStepTreadForStep(0, -1));

        SimBlockState westBottom = SimBlockState.of("minecraft:stone_brick_stairs",
                Map.of("facing", "west", "half", "bottom"));
        assertTrue(westBottom.hasStepTreadForStep(-1, 0));
        assertFalse(westBottom.hasStepTreadForStep(1, 0));

        SimBlockState northBottom = SimBlockState.of("minecraft:stone_brick_stairs",
                Map.of("facing", "north", "half", "bottom"));
        assertTrue(northBottom.hasStepTreadForStep(0, -1));
        assertFalse(northBottom.hasStepTreadForStep(0, 1));

        SimBlockState southBottom = SimBlockState.of("minecraft:stone_brick_stairs",
                Map.of("facing", "south", "half", "bottom"));
        assertTrue(southBottom.hasStepTreadForStep(0, 1));
        assertFalse(southBottom.hasStepTreadForStep(0, -1));

        SimBlockState eastTop = SimBlockState.of("minecraft:stone_brick_stairs",
                Map.of("facing", "east", "half", "top"));
        assertFalse(eastTop.hasStepTreadForStep(1, 0));

        SimBlockState bottomSlab = SimBlockState.of("minecraft:stone_brick_slab",
                Map.of("type", "bottom"));
        assertFalse(bottomSlab.hasStepTreadForStep(1, 0));

        // 2. Verify VoxelPathfinder steps up a bottom stair under a low ceiling (from.above(2) blocked)
        //    ONLY when walking in the stair's facing direction.
        InMemoryVoxelWorld world = new InMemoryVoxelWorld(
                new SimPos(-6, 60, -6), new SimPos(12, 74, 10),
                new SimPos(0, 64, 0), new SimPos(0, 64, 0), new SimPos(0, 64, 0)
        );
        // Enclose a 1-block-wide corridor at z=0 with side walls at z=-1 and z=+1 so no detour exists.
        for (int x = -1; x <= 3; x++) {
            for (int y = 63; y <= 68; y++) {
                world.setBlock(new SimPos(x, y, -1), SimBlockState.STONE);
                world.setBlock(new SimPos(x, y, 1), SimBlockState.STONE);
            }
        }
        world.setBlock(new SimPos(-1, 64, 0), SimBlockState.STONE);
        world.setBlock(new SimPos(-1, 65, 0), SimBlockState.STONE);
        world.setBlock(new SimPos(2, 65, 0), SimBlockState.STONE);
        world.setBlock(new SimPos(2, 66, 0), SimBlockState.STONE);

        world.setBlock(new SimPos(0, 63, 0), SimBlockState.STONE);
        world.setBlock(new SimPos(0, 66, 0), SimBlockState.STONE); // Blocks jump clearance at start.above(2)
        world.setBlock(new SimPos(1, 63, 0), SimBlockState.STONE);

        SimPos stairStart = new SimPos(0, 64, 0);
        SimPos stairGoal = new SimPos(1, 65, 0);

        // Aligned bottom stair (facing=east, stepping dx=+1): smooth auto-step up & down without jump clearance.
        world.setBlock(new SimPos(1, 64, 0), eastBottom);
        VoxelPathfinder.PathResult alignedUp = VoxelPathfinder.findPath(world, stairStart, stairGoal, 16);
        assertTrue("Aligned bottom stair must step up smoothly without jump headroom", alignedUp.reachable());
        assertEquals(1, alignedUp.steps());
        VoxelPathfinder.PathResult alignedDown = VoxelPathfinder.findPath(world, stairGoal, stairStart, 16);
        assertTrue("Aligned bottom stair must descend smoothly under stair ceiling", alignedDown.reachable());
        assertEquals(1, alignedDown.steps());

        // Reversed high-back stair (facing=west) and perpendicular stairs (north/south) + full 1.0 block must be rejected.
        for (SimBlockState rejectedStep : List.of(westBottom, northBottom, southBottom, eastTop, SimBlockState.STONE)) {
            world.setBlock(new SimPos(1, 64, 0), rejectedStep);
            assertFalse("Wrong-way stair or 1.0 block without jump clearance must be rejected: " + rejectedStep,
                    VoxelPathfinder.findPath(world, stairStart, stairGoal, 16).reachable());
            assertFalse("Wrong-way stair descent under low ceiling must be rejected: " + rejectedStep,
                    VoxelPathfinder.findPath(world, stairGoal, stairStart, 16).reachable());
        }

        // 3. Verify 0.5 bottom-slab standY transitions: 63.5 -> 64.0 -> 64.5 -> 65.0 along z=5.
        for (int x = -1; x <= 4; x++) {
            for (int y = 62; y <= 68; y++) {
                world.setBlock(new SimPos(x, y, 4), SimBlockState.STONE);
                world.setBlock(new SimPos(x, y, 6), SimBlockState.STONE);
            }
        }
        world.setBlock(new SimPos(0, 63, 5), bottomSlab);
        world.setBlock(new SimPos(0, 66, 5), SimBlockState.STONE); // Same-Y 0.5 step-up needs no jump headroom
        world.setBlock(new SimPos(1, 63, 5), SimBlockState.STONE);
        world.setBlock(new SimPos(2, 63, 5), SimBlockState.STONE);
        world.setBlock(new SimPos(2, 64, 5), bottomSlab);
        world.setBlock(new SimPos(2, 67, 5), SimBlockState.STONE); // Same-Y 0.5 step-up needs no jump headroom
        world.setBlock(new SimPos(3, 63, 5), SimBlockState.STONE);
        world.setBlock(new SimPos(3, 64, 5), SimBlockState.STONE);

        SimPos slabFeet0 = new SimPos(0, 64, 5);
        SimPos slabFeet1 = new SimPos(1, 64, 5);
        SimPos slabFeet2 = new SimPos(2, 65, 5);
        SimPos slabFeet3 = new SimPos(3, 65, 5);

        assertEquals(63.5, world.standY(slabFeet0), 1e-6);
        assertEquals(64.0, world.standY(slabFeet1), 1e-6);
        assertEquals(64.5, world.standY(slabFeet2), 1e-6);
        assertEquals(65.0, world.standY(slabFeet3), 1e-6);

        VoxelPathfinder.PathResult slabRoute = VoxelPathfinder.findPath(world, slabFeet0, slabFeet3, 16);
        assertTrue("0.5 bottom-slab staircase must be traversable", slabRoute.reachable());
        assertEquals(3, slabRoute.steps());
        assertEquals(3.0 * Math.sqrt(1.25), slabRoute.distance(), 1e-6);
    }

    @Test
    public void tallExteriorScaffoldCompletesWithZeroLeftoversAndNoFalseSelfTrap() {
        SimPos origin = new SimPos(0, 64, 0);
        SimPos spawn = new SimPos(0, 64, -6);
        SimPos supply = new SimPos(0, 64, -7);
        InMemoryVoxelWorld world = new InMemoryVoxelWorld(
                new SimPos(-12, 60, -12), new SimPos(12, 90, 12),
                origin, spawn, supply
        );
        for (int x = -10; x <= 10; x++) {
            for (int z = -10; z <= 10; z++) {
                world.setBlock(new SimPos(x, 62, z), SimBlockState.STONE);
                world.setBlock(new SimPos(x, 63, z), SimBlockState.GRASS_BLOCK);
            }
        }
        world.addSupplyContainer(new SimPos(2, 64, -7), Map.of(
                "minecraft:stone_bricks", 128,
                "quark:blue_shingles", 32,
                "minecraft:dirt", 64
        ));

        // Direct safety invariant check: standing atop a 12-block-high active exterior dirt scaffold
        // resolving to open-sky ground must NEVER be falsely rejected as a chamber self-trap.
        Set<SimPos> hypotheticalScaffold = new LinkedHashSet<>();
        VoxelWorldView hypoView = world;
        for (int y = 64; y <= 75; y++) {
            SimPos dirt = new SimPos(-1, y, 0);
            hypotheticalScaffold.add(dirt);
            hypoView = SimConstructionSafety.withHypotheticalPlacement(hypoView, dirt, SimBlockState.DIRT);
        }
        assertFalse("Tall exterior dirt scaffold grounded in open air must not trigger false self-trap",
                SimConstructionSafety.wouldTrapWorkerInChamber(
                        hypoView,
                        spawn,
                        world.areaMax().y(),
                        hypotheticalScaffold::contains,
                        new SimPos(-1, 76, 0),
                        new SimPos(0, 77, 0),
                        SimBlockState.of("minecraft:stone_bricks"),
                        6
                ));

        // Build a 14-block-high (ly=0..13, world Y=64..77) exterior 2x2 tower wall with top overhanging eave.
        List<PhaseClusterScheduler.SimTarget> raw = new ArrayList<>();
        int idx = 0;
        for (int ly = 0; ly < 14; ly++) {
            for (int lx = 0; lx <= 1; lx++) {
                for (int lz = 0; lz <= 1; lz++) {
                    SimPos lp = new SimPos(lx, ly, lz);
                    raw.add(new PhaseClusterScheduler.SimTarget(
                            idx++, lp, origin.offset(lx, ly, lz),
                            SimBlockState.of("minecraft:stone_bricks"),
                            StepContract.DEFAULT, false
                    ));
                }
            }
        }
        for (int lx = 0; lx <= 1; lx++) {
            SimPos eaveLocal = new SimPos(lx, 13, -1);
            raw.add(new PhaseClusterScheduler.SimTarget(
                    idx++, eaveLocal, origin.offset(eaveLocal.x(), eaveLocal.y(), eaveLocal.z()),
                    SimBlockState.of("quark:blue_shingles"),
                    StepContract.DEFAULT, false
            ));
        }

        List<PhaseClusterScheduler.ScheduledTarget> scheduled =
                PhaseClusterScheduler.schedule(raw, Set.of(), List.of(spawn));
        CpuConstructionSimulator sim = new CpuConstructionSimulator(world, scheduled, Set.of(), true);
        CpuConstructionSimulator.SimulationMetrics metrics = sim.runUntilBlockedOrComplete();

        assertEquals("COMPLETED", metrics.status());
        assertEquals(raw.size(), metrics.placedBlocks());
        assertEquals(0, metrics.llmRescueTurns());
        assertTrue("14-high tower wall must erect a tall temporary dirt scaffold column",
                metrics.scaffoldsPlaced() >= 10);
        assertEquals("Every placed temporary dirt scaffold must be reclaimed",
                metrics.scaffoldsPlaced(), metrics.scaffoldsReclaimed());
        assertEquals(0, metrics.activeScaffoldsRemaining());
        assertTrue(sim.activeScaffoldPositions().isEmpty());
        assertTrue(metrics.worldVerified());
    }

    @Test
    public void multiColumnHighGableRidgeZipperScaffoldCleanupReclaimsAllDirt() {
        SimPos origin = new SimPos(0, 64, 0);
        SimPos spawn = new SimPos(0, 64, -6);
        SimPos supply = new SimPos(0, 64, -7);
        InMemoryVoxelWorld world = new InMemoryVoxelWorld(
                new SimPos(-14, 60, -12), new SimPos(14, 92, 16),
                origin, spawn, supply
        );
        for (int x = -12; x <= 12; x++) {
            for (int z = -10; z <= 14; z++) {
                world.setBlock(new SimPos(x, 62, z), SimBlockState.STONE);
                world.setBlock(new SimPos(x, 63, z), SimBlockState.GRASS_BLOCK);
            }
        }
        world.addSupplyContainer(new SimPos(3, 64, -7), Map.of(
                "minecraft:stone_bricks", 512,
                "quark:blue_shingles", 256,
                "quark:blue_shingles_stairs", 256,
                "minecraft:dirt", 192
        ));

        // Build a 9-wide (x=-4..4) by 6-long (z=0..5) hall topped by a multi-step gable roof & ridge at Y+10..Y+14.
        Map<SimPos, SimBlockState> localPlan = new LinkedHashMap<>();
        SimBlockState wallStone = SimBlockState.of("minecraft:stone_bricks");
        SimBlockState shingleFull = SimBlockState.of("quark:blue_shingles");
        SimBlockState eastRoofStair = SimBlockState.of("quark:blue_shingles_stairs",
                Map.of("facing", "east", "half", "bottom"));
        SimBlockState westRoofStair = SimBlockState.of("quark:blue_shingles_stairs",
                Map.of("facing", "west", "half", "bottom"));

        // Side walls at x=-4 and x=+4 up to ly=9
        for (int z = 0; z <= 5; z++) {
            for (int ly = 0; ly <= 9; ly++) {
                localPlan.put(new SimPos(-4, ly, z), wallStone);
                localPlan.put(new SimPos(4, ly, z), wallStone);
            }
        }
        // Gable end walls at z=0 and z=5 rising beneath the Y+10..Y+14 roof slopes, with open 3x3 entry archways
        for (int z : new int[]{0, 5}) {
            for (int x = -3; x <= 3; x++) {
                int maxWallY = 12 - Math.abs(x);
                for (int ly = 0; ly <= maxWallY; ly++) {
                    if (Math.abs(x) <= 1 && ly <= 2) {
                        continue; // Open walk-through archway for interior ridge scaffold access & cleanup
                    }
                    localPlan.put(new SimPos(x, ly, z), wallStone);
                }
            }
        }
        // Multi-step gable courses rising across Y+10..Y+14 (ly=10..14)
        for (int z = 0; z <= 5; z++) {
            localPlan.put(new SimPos(-4, 10, z), eastRoofStair);
            localPlan.put(new SimPos(4, 10, z), westRoofStair);
            for (int absX : new int[]{3, 2, 1}) {
                int courseY = 14 - absX; // ly = 11, 12, 13
                localPlan.put(new SimPos(-absX, courseY - 1, z), shingleFull);
                localPlan.put(new SimPos(-absX, courseY, z), eastRoofStair);
                localPlan.put(new SimPos(absX, courseY - 1, z), shingleFull);
                localPlan.put(new SimPos(absX, courseY, z), westRoofStair);
            }
            localPlan.put(new SimPos(0, 13, z), shingleFull);
            localPlan.put(new SimPos(0, 14, z), shingleFull); // Ridge at Y+14
        }

        List<PhaseClusterScheduler.SimTarget> raw = new ArrayList<>(localPlan.size());
        int idx = 0;
        for (Map.Entry<SimPos, SimBlockState> entry : localPlan.entrySet()) {
            SimPos lp = entry.getKey();
            raw.add(new PhaseClusterScheduler.SimTarget(
                    idx++, lp, origin.offset(lp.x(), lp.y(), lp.z()),
                    entry.getValue(), StepContract.DEFAULT, false
            ));
        }

        List<PhaseClusterScheduler.ScheduledTarget> scheduled =
                PhaseClusterScheduler.schedule(raw, Set.of(), List.of(spawn));
        CpuConstructionSimulator sim = new CpuConstructionSimulator(world, scheduled, Set.of(), true);
        CpuConstructionSimulator.SimulationMetrics metrics = sim.runUntilBlockedOrComplete();

        assertEquals("COMPLETED", metrics.status());
        assertEquals(raw.size(), metrics.placedBlocks());
        assertEquals(0, metrics.llmRescueTurns());
        assertTrue("Elevated multi-column Y+10..Y+14 gable ridge must use multiple dirt scaffolds",
                metrics.scaffoldsPlaced() >= 16);
        assertEquals(metrics.scaffoldsPlaced(), metrics.scaffoldsReclaimed());
        assertEquals(0, metrics.activeScaffoldsRemaining());
        assertTrue(metrics.worldVerified());
    }

    @Test
    public void atticOneBlockSoffitCorridorOpensPlacesBookshelfAndRecloses() {
        SimPos origin = new SimPos(0, 64, 0);
        SimPos spawn = new SimPos(0, 64, 6);
        SimPos supply = new SimPos(0, 64, 7);
        InMemoryVoxelWorld world = new InMemoryVoxelWorld(
                new SimPos(-8, 60, -8), new SimPos(8, 78, 10),
                origin, spawn, supply
        );
        for (int x = -6; x <= 6; x++) {
            for (int z = -6; z <= 8; z++) {
                world.setBlock(new SimPos(x, 62, z), SimBlockState.STONE);
                world.setBlock(new SimPos(x, 63, z), SimBlockState.GRASS_BLOCK);
            }
        }
        SimPos chestPos = new SimPos(2, 64, 7);
        // Initially withhold quark:dark_oak_bookshelf so ROOF seals the 1-block-high soffit first (exact M11 flow).
        world.addSupplyContainer(chestPos, Map.of(
                "minecraft:spruce_planks", 128,
                "minecraft:spruce_stairs", 16,
                "quark:blue_shingles", 64,
                "minecraft:dirt", 32
        ));

        Map<SimPos, SimBlockState> localPlan = new LinkedHashMap<>();
        SimBlockState planks = SimBlockState.of("minecraft:spruce_planks");
        SimBlockState shingles = SimBlockState.of("quark:blue_shingles");
        SimBlockState bookshelf = SimBlockState.of("quark:dark_oak_bookshelf");

        // Attic floor deck at Y+0 (world y=64) across x=-2..2, z=-1..4 + access stair at (0, 0, 5)
        for (int x = -2; x <= 2; x++) {
            for (int z = -1; z <= 4; z++) {
                localPlan.put(new SimPos(x, 0, z), planks);
            }
        }
        localPlan.put(new SimPos(0, 0, 5),
                SimBlockState.of("minecraft:spruce_stairs", Map.of("facing", "north", "half", "bottom")));

        // Solid back wall at z=-1 and flanking walls at x=-1, +1 along z=0..2 sealing the 1-wide soffit pocket
        for (int x = -2; x <= 2; x++) {
            for (int ly = 1; ly <= 3; ly++) {
                localPlan.put(new SimPos(x, ly, -1), planks);
            }
        }
        for (int z = 0; z <= 2; z++) {
            for (int ly = 1; ly <= 3; ly++) {
                localPlan.put(new SimPos(-1, ly, z), planks);
                localPlan.put(new SimPos(1, ly, z), planks);
            }
        }
        // Flanking walls for the adjacent 2-block-high hallway (z=3..4, Y+1 & Y+2 air, Y+3 roof)
        for (int z = 3; z <= 4; z++) {
            for (int ly = 1; ly <= 3; ly++) {
                localPlan.put(new SimPos(-2, ly, z), planks);
                localPlan.put(new SimPos(2, ly, z), planks);
            }
        }

        // Unplaced target bookshelf at (0, 1, 0) (Y+1) tucked behind 2-block-deep, 1-block-high soffit (z=1..2):
        // z=1..2 has Y+1 (y=65) AIR and Y+2 (y=66) quark:blue_shingles!
        localPlan.put(new SimPos(0, 1, 0), bookshelf);
        localPlan.put(new SimPos(0, 2, 0), shingles);
        localPlan.put(new SimPos(0, 2, 1), shingles);
        localPlan.put(new SimPos(0, 2, 2), shingles);
        // Upper roof slope at Y+3 (y=67) over z=0..4 so the pocket is genuinely under a pitched shingle roof
        for (int z = 0; z <= 4; z++) {
            for (int x = -1; x <= 1; x++) {
                localPlan.put(new SimPos(x, 3, z), shingles);
            }
        }

        List<PhaseClusterScheduler.SimTarget> raw = new ArrayList<>(localPlan.size());
        int idx = 0;
        for (Map.Entry<SimPos, SimBlockState> entry : localPlan.entrySet()) {
            SimPos lp = entry.getKey();
            raw.add(new PhaseClusterScheduler.SimTarget(
                    idx++, lp, origin.offset(lp.x(), lp.y(), lp.z()),
                    entry.getValue(), StepContract.DEFAULT, false
            ));
        }
        List<PhaseClusterScheduler.ScheduledTarget> scheduled =
                PhaseClusterScheduler.schedule(raw, Set.of(), List.of(spawn));

        CpuConstructionSimulator sim = new CpuConstructionSimulator(world, scheduled, Set.of(), true);
        CpuConstructionSimulator.SimulationMetrics toppedOut = sim.runUntilBlockedOrComplete();
        assertEquals("PAUSED", toppedOut.status());
        assertEquals("awaiting_materials", toppedOut.pauseReason());
        assertEquals(1, toppedOut.deferredShortageCount());

        SimPos bookshelfWorld = new SimPos(0, 65, 0);
        SimPos innerSoffit = new SimPos(0, 66, 1);
        SimPos outerSoffit = new SimPos(0, 66, 2);
        assertTrue("Bookshelf cell must still be unplaced air behind closed soffit",
                world.getBlock(bookshelfWorld).isAir());
        assertEquals("quark:blue_shingles", world.getBlock(innerSoffit).id());
        assertEquals("quark:blue_shingles", world.getBlock(outerSoffit).id());

        // Verify SimConstructionSafety.canRecloseBreakOrder approves outside-in break order (reclosing inner -> outer)
        // and rejects inside-out break order (which would seal innerSoffit before it can be reinstalled).
        Map<SimPos, SimBlockState> expectedWorld = Map.of(
                outerSoffit, shingles,
                innerSoffit, shingles
        );
        assertTrue("Outside-in soffit break order must be verifiable as reclosable",
                SimConstructionSafety.canRecloseBreakOrder(
                        world,
                        List.of(outerSoffit, innerSoffit),
                        expectedWorld::get,
                        bookshelfWorld,
                        bookshelf,
                        world.areaMin().y(),
                        world.areaMax().y()
                ));
        assertFalse("Closing outer soffit before inner soffit under roof cap must fail reclose check",
                SimConstructionSafety.canRecloseBreakOrder(
                        world,
                        List.of(innerSoffit, outerSoffit),
                        expectedWorld::get,
                        bookshelfWorld,
                        bookshelf,
                        world.areaMin().y(),
                        world.areaMax().y()
                ));

        // Restock the missing bookshelf: simulator opens the 2-deep quark:blue_shingles soffit, places bookshelf, and recloses.
        sim.restock(chestPos, Map.of("quark:dark_oak_bookshelf", 1));
        CpuConstructionSimulator.SimulationMetrics completed = sim.resumeUntilComplete();

        assertEquals("COMPLETED", completed.status());
        assertEquals(raw.size(), completed.placedBlocks());
        assertEquals(0, completed.deferredShortageCount());
        assertEquals(0, completed.llmRescueTurns());
        assertEquals(0, completed.activeScaffoldsRemaining());
        assertEquals("quark:dark_oak_bookshelf", world.getBlock(bookshelfWorld).id());
        assertEquals("quark:blue_shingles", world.getBlock(innerSoffit).id());
        assertEquals("quark:blue_shingles", world.getBlock(outerSoffit).id());
        assertTrue(completed.worldVerified());
    }

    @Test
    public void thirtyOneDistinctMaterialsCompleteUnderBackpackWindowing() {
        SimPos origin = new SimPos(0, 64, 0);
        SimPos spawn = new SimPos(0, 64, -5);
        SimPos supply = new SimPos(0, 64, -6);
        InMemoryVoxelWorld world = new InMemoryVoxelWorld(
                new SimPos(-12, 60, -12), new SimPos(16, 78, 12),
                origin, spawn, supply
        );
        for (int x = -10; x <= 14; x++) {
            for (int z = -10; z <= 10; z++) {
                world.setBlock(new SimPos(x, 62, z), SimBlockState.STONE);
                world.setBlock(new SimPos(x, 63, z), SimBlockState.GRASS_BLOCK);
            }
        }

        List<String> phase1Materials = List.of(
                "minecraft:cobblestone",
                "minecraft:mossy_cobblestone",
                "minecraft:stone_bricks",
                "minecraft:mossy_stone_bricks",
                "minecraft:cracked_stone_bricks",
                "minecraft:chiseled_stone_bricks",
                "minecraft:andesite",
                "minecraft:polished_andesite",
                "minecraft:diorite",
                "minecraft:polished_diorite",
                "minecraft:granite",
                "minecraft:polished_granite"
        );
        List<String> phase2Materials = List.of(
                "minecraft:oak_planks",
                "minecraft:spruce_planks",
                "minecraft:birch_planks",
                "minecraft:jungle_planks",
                "minecraft:acacia_planks",
                "minecraft:dark_oak_planks",
                "minecraft:mangrove_planks",
                "minecraft:cherry_planks",
                "minecraft:bricks",
                "minecraft:mud_bricks",
                "minecraft:deepslate_bricks",
                "minecraft:deepslate_tiles"
        );
        List<String> phase3Materials = List.of(
                "quark:blue_shingles",
                "quark:red_shingles",
                "quark:brown_shingles",
                "quark:green_shingles"
        );
        List<String> phase4Materials = List.of(
                "minecraft:light_blue_stained_glass",
                "minecraft:blue_stained_glass",
                "quark:spruce_bookshelf",
                "quark:dark_oak_bookshelf",
                "handcrafted:spruce_table",
                "minecraft:lantern"
        );

        Map<SimPos, SimBlockState> localPlan = new LinkedHashMap<>();
        // Phase 1 (FOUNDATION_STAIRS): 6x4 floor pad at ly=0 using 12 distinct masonry materials + 1 stair = 13 IDs
        int p1Idx = 0;
        for (int x = 0; x < 6; x++) {
            for (int z = 0; z < 4; z++) {
                String mat = phase1Materials.get((p1Idx++) % phase1Materials.size());
                localPlan.put(new SimPos(x, 0, z), SimBlockState.of(mat));
            }
        }
        localPlan.put(new SimPos(2, 0, -1),
                SimBlockState.of("minecraft:stone_brick_stairs", Map.of("facing", "south", "half", "bottom")));

        // Phase 2 (STRUCTURE): back wall at z=3 (x=0..5, ly=1..2) using 12 distinct plank/brick materials
        int p2Idx = 0;
        for (int ly = 1; ly <= 2; ly++) {
            for (int x = 0; x < 6; x++) {
                localPlan.put(new SimPos(x, ly, 3), SimBlockState.of(phase2Materials.get(p2Idx++)));
            }
        }

        // Phase 3 (ROOF): shingle cornice cap along z=3 (x=0..5, ly=3) using 4 distinct shingle IDs
        for (int x = 0; x < 6; x++) {
            localPlan.put(new SimPos(x, 3, 3), SimBlockState.of(phase3Materials.get(x % phase3Materials.size())));
        }

        // Phase 4 (FURNISHING): 6 distinct interior/glazing materials along front open deck (z=1, x=0..5, ly=1)
        for (int x = 0; x < phase4Materials.size(); x++) {
            String mat = phase4Materials.get(x);
            SimBlockState state = "minecraft:lantern".equals(mat)
                    ? SimBlockState.of(mat, Map.of("hanging", "false"))
                    : ("handcrafted:spruce_table".equals(mat)
                        ? SimBlockState.of(mat, Map.of("color", "none", "shape", "single", "waterlogged", "false"))
                        : SimBlockState.of(mat));
            localPlan.put(new SimPos(x, 1, 1), state);
        }

        Set<String> distinctIds = new LinkedHashSet<>();
        List<PhaseClusterScheduler.SimTarget> raw = new ArrayList<>(localPlan.size());
        int idx = 0;
        for (Map.Entry<SimPos, SimBlockState> entry : localPlan.entrySet()) {
            distinctIds.add(entry.getValue().id());
            SimPos lp = entry.getKey();
            raw.add(new PhaseClusterScheduler.SimTarget(
                    idx++, lp, origin.offset(lp.x(), lp.y(), lp.z()),
                    entry.getValue(), StepContract.DEFAULT, false
            ));
        }
        assertTrue("Expected >= 31 distinct block IDs exceeding 27-slot backpack, got " + distinctIds.size(),
                distinctIds.size() >= 31);

        // Split the >= 31 distinct materials across two supply chests + dirt for any temporary scaffolds.
        Map<String, Integer> chestA = new LinkedHashMap<>();
        Map<String, Integer> chestB = new LinkedHashMap<>();
        int itemCounter = 0;
        for (String id : distinctIds) {
            if ((itemCounter++ & 1) == 0) {
                chestA.put(id, 16);
            } else {
                chestB.put(id, 16);
            }
        }
        chestA.put("minecraft:dirt", 64);
        world.addSupplyContainer(new SimPos(-2, 64, -6), chestA);
        world.addSupplyContainer(new SimPos(3, 64, -6), chestB);

        List<PhaseClusterScheduler.ScheduledTarget> scheduled =
                PhaseClusterScheduler.schedule(raw, Set.of(), List.of(spawn));
        CpuConstructionSimulator sim = new CpuConstructionSimulator(world, scheduled, Set.of(), true);
        CpuConstructionSimulator.SimulationMetrics metrics = sim.runUntilBlockedOrComplete();

        assertEquals("COMPLETED", metrics.status());
        assertEquals(raw.size(), metrics.placedBlocks());
        assertEquals(0, metrics.deferredShortageCount());
        assertEquals(0, metrics.llmRescueTurns());
        assertEquals(0, metrics.activeScaffoldsRemaining());
        for (BuildPhase phase : BuildPhase.values()) {
            assertTrue("Expected placements in phase " + phase,
                    metrics.placedByPhase().getOrDefault(phase, 0) > 0);
        }
        assertTrue(metrics.worldVerified());
    }

    @Test
    public void pairedDoubleDoorsAndSneakAtopConnectedTablesVerifyStrictly() {
        // 1. Verify SimSneakRule anti-swallow sneak check when clicking handcrafted:spruce_table
        SimBlockState expectedTable = SimBlockState.of("handcrafted:spruce_table",
                Map.of("color", "none", "shape", "single", "waterlogged", "false"));
        assertTrue(SimSneakRule.isInteractiveBlockId("handcrafted:spruce_table"));
        assertTrue(SimSneakRule.shouldSneak(expectedTable, false));

        // 2. Build paired left/right-hinge minecraft:spruce_door (facing=north) + adjacent handcrafted:spruce_table
        //    pair + quark:spruce_bookshelf placed directly atop handcrafted:spruce_table.
        SimPos origin = new SimPos(0, 64, 0);
        SimPos spawn = new SimPos(1, 64, 4);
        InMemoryVoxelWorld world = new InMemoryVoxelWorld(
                new SimPos(-6, 60, -6), new SimPos(10, 74, 8),
                origin, spawn, spawn
        );
        for (int x = -4; x <= 8; x++) {
            for (int z = -4; z <= 6; z++) {
                world.setBlock(new SimPos(x, 63, z), SimBlockState.STONE);
            }
        }

        SimBlockState leftLower = SimBlockState.of("minecraft:spruce_door",
                Map.of("facing", "north", "half", "lower", "hinge", "left", "open", "false", "powered", "false"));
        SimBlockState leftUpper = SimBlockState.of("minecraft:spruce_door",
                Map.of("facing", "north", "half", "upper", "hinge", "left", "open", "false", "powered", "false"));
        SimBlockState rightLower = SimBlockState.of("minecraft:spruce_door",
                Map.of("facing", "north", "half", "lower", "hinge", "right", "open", "false", "powered", "false"));
        SimBlockState rightUpper = SimBlockState.of("minecraft:spruce_door",
                Map.of("facing", "north", "half", "upper", "hinge", "right", "open", "false", "powered", "false"));
        SimBlockState bookshelf = SimBlockState.of("quark:spruce_bookshelf");

        // Direct placement-aim verification: placing quark:spruce_bookshelf atop handcrafted:spruce_table forces sneak!
        world.setBlock(new SimPos(3, 64, 0), expectedTable);
        VoxelReach.AimHit bookshelfAtopTableAim = VoxelReach.choosePlacementAim(
                world, new SimPos(3, 65, 0), bookshelf, false, new SimPos(3, 64, 2)
        );
        assertNotNull("Bookshelf must be placeable directly atop handcrafted:spruce_table", bookshelfAtopTableAim);
        assertEquals(new SimPos(3, 64, 0), bookshelfAtopTableAim.clicked());
        assertEquals(SimFace.UP, bookshelfAtopTableAim.face());
        assertTrue("Placing bookshelf atop interactive handcrafted:spruce_table must force Shift sneak",
                bookshelfAtopTableAim.secondaryUse());
        world.setBlock(new SimPos(3, 64, 0), SimBlockState.AIR);

        List<PhaseClusterScheduler.ScheduledTarget> steps = List.of(
                new PhaseClusterScheduler.ScheduledTarget(
                        0, new SimPos(0, 0, 0), new SimPos(0, 64, 0), leftLower,
                        new StepContract(BuildPhase.FURNISHING, "entry_doors", false)
                ),
                new PhaseClusterScheduler.ScheduledTarget(
                        1, new SimPos(0, 1, 0), new SimPos(0, 65, 0), leftUpper,
                        new StepContract(BuildPhase.FURNISHING, "entry_doors", false)
                ),
                new PhaseClusterScheduler.ScheduledTarget(
                        2, new SimPos(1, 0, 0), new SimPos(1, 64, 0), rightLower,
                        new StepContract(BuildPhase.FURNISHING, "entry_doors", false)
                ),
                new PhaseClusterScheduler.ScheduledTarget(
                        3, new SimPos(1, 1, 0), new SimPos(1, 65, 0), rightUpper,
                        new StepContract(BuildPhase.FURNISHING, "entry_doors", false)
                ),
                new PhaseClusterScheduler.ScheduledTarget(
                        4, new SimPos(3, 0, 0), new SimPos(3, 64, 0), expectedTable,
                        new StepContract(BuildPhase.FURNISHING, "study_tables", true)
                ),
                new PhaseClusterScheduler.ScheduledTarget(
                        5, new SimPos(4, 0, 0), new SimPos(4, 64, 0), expectedTable,
                        new StepContract(BuildPhase.FURNISHING, "study_tables", true)
                ),
                new PhaseClusterScheduler.ScheduledTarget(
                        6, new SimPos(3, 1, 0), new SimPos(3, 65, 0), bookshelf,
                        new StepContract(BuildPhase.FURNISHING, "study_tables", true)
                )
        );

        CpuConstructionSimulator sim = new CpuConstructionSimulator(world, steps, Set.of(), false);
        CpuConstructionSimulator.SimulationMetrics metrics = sim.runUntilBlockedOrComplete();

        assertEquals("COMPLETED", metrics.status());
        assertEquals(7, metrics.placedBlocks());
        assertEquals(0, metrics.furnitureSwallowedEvents());
        assertTrue("Simulator must record sneak placement when clicking spruce_table",
                metrics.sneakPlacements() >= 1);
        assertTrue(metrics.worldVerified());

        // Simulate neighbor-joined table shape updates in live world and verify ConnectedStateMatcher tolerates them.
        SimBlockState joinedWestTable = SimBlockState.of("handcrafted:spruce_table",
                Map.of("color", "none", "shape", "east_side", "table_leg2", "false", "waterlogged", "false"));
        SimBlockState joinedEastTable = SimBlockState.of("handcrafted:spruce_table",
                Map.of("color", "none", "shape", "west_side", "table_leg1", "false", "waterlogged", "false"));
        world.setBlock(new SimPos(3, 64, 0), joinedWestTable);
        world.setBlock(new SimPos(4, 64, 0), joinedEastTable);
        assertTrue(ConnectedStateMatcher.matches(joinedWestTable, expectedTable));
        assertTrue(ConnectedStateMatcher.matches(joinedEastTable, expectedTable));
        assertTrue("Joined table shapes must still pass full world verification", sim.verifyAllTargets());

        // Strictly reject wrong block ID, facing, half, hinge, or open=true on paired double doors.
        assertFalse("Wrong door block ID must fail verification",
                ConnectedStateMatcher.matches(
                        SimBlockState.of("minecraft:dark_oak_door", leftLower.properties()), leftLower));
        assertFalse("Wrong door facing must fail verification",
                ConnectedStateMatcher.matches(
                        SimBlockState.of("minecraft:spruce_door",
                                Map.of("facing", "south", "half", "lower", "hinge", "left", "open", "false")),
                        leftLower));
        assertFalse("Wrong door half must fail verification",
                ConnectedStateMatcher.matches(
                        SimBlockState.of("minecraft:spruce_door",
                                Map.of("facing", "north", "half", "upper", "hinge", "left", "open", "false")),
                        leftLower));
        assertFalse("Swapped door hinge must fail verification",
                ConnectedStateMatcher.matches(
                        SimBlockState.of("minecraft:spruce_door",
                                Map.of("facing", "north", "half", "lower", "hinge", "right", "open", "false")),
                        leftLower));
        assertFalse("Open door when closed is expected must fail strict verification",
                ConnectedStateMatcher.matches(
                        SimBlockState.of("minecraft:spruce_door",
                                Map.of("facing", "north", "half", "lower", "hinge", "left", "open", "true")),
                        leftLower));
    }

    @Test
    public void oneByOnePillarDropRespectsThreeBlockSafeDropLimit() {
        InMemoryVoxelWorld world = new InMemoryVoxelWorld(
                new SimPos(-6, 60, -6), new SimPos(8, 82, 6),
                new SimPos(0, 64, 0), new SimPos(0, 74, 0), new SimPos(0, 74, 0)
        );
        // Isolated 1x1 starting pillar at (0, 61..73, 0) -> worker stands at (0, 74, 0)
        for (int y = 61; y <= 73; y++) {
            world.setBlock(new SimPos(0, y, 0), SimBlockState.STONE);
        }
        SimPos start = new SimPos(0, 74, 0);
        assertTrue(world.canStand(start));

        // Drops of 1, 2, and 3 blocks onto an adjacent isolated 1x1 pillar top at (1, *, 0) must succeed.
        for (int drop = 1; drop <= VoxelPathfinder.MAX_SAFE_DROP; drop++) {
            for (int y = 61; y <= 74; y++) {
                world.setBlock(new SimPos(1, y, 0), SimBlockState.AIR);
            }
            int goalFeetY = start.y() - drop;
            for (int y = 61; y <= goalFeetY - 1; y++) {
                world.setBlock(new SimPos(1, y, 0), SimBlockState.STONE);
            }
            SimPos goal = new SimPos(1, goalFeetY, 0);
            VoxelPathfinder.PathResult single = VoxelPathfinder.findPath(world, start, goal, 16);
            assertTrue("Expected " + drop + "-block drop onto 1x1 pillar to be reachable", single.reachable());
            assertEquals(1, single.steps());
            assertTrue(VoxelPathfinder.findPathToAny(world, start, List.of(goal), goal, 16).reachable());
        }

        // Unsafe freefall drops of >= 4 blocks onto an isolated 1x1 pillar top must be strictly rejected.
        for (int unsafeDrop : new int[]{4, 5, 8}) {
            for (int y = 61; y <= 74; y++) {
                world.setBlock(new SimPos(1, y, 0), SimBlockState.AIR);
            }
            int goalFeetY = start.y() - unsafeDrop;
            for (int y = 61; y <= goalFeetY - 1; y++) {
                world.setBlock(new SimPos(1, y, 0), SimBlockState.STONE);
            }
            SimPos unsafeGoal = new SimPos(1, goalFeetY, 0);
            assertTrue(world.canStand(unsafeGoal));
            assertFalse("Unsafe " + unsafeDrop + "-block freefall drop onto 1x1 pillar must be rejected",
                    VoxelPathfinder.findPath(world, start, unsafeGoal, 16).reachable());
            assertFalse("Multi-goal pathfinder must also reject " + unsafeDrop + "-block freefall drop",
                    VoxelPathfinder.findPathToAny(world, start, List.of(unsafeGoal), unsafeGoal, 16).reachable());
        }
    }

    @Test
    public void desiredScaffoldDirtTotalUsesAbsoluteTarget() {
        assertEquals(40, SimConstructionSafety.desiredScaffoldDirtTotal(40, 25));
        assertEquals(32, SimConstructionSafety.desiredScaffoldDirtTotal(12, 5));
        assertEquals(40, SimConstructionSafety.desiredScaffoldDirtTotal(40, 40));
        assertEquals(20, SimConstructionSafety.desiredScaffoldDirtTotal(20, 25));
    }

    @Test
    public void deepTwoBlockRoofShaftPlacesBookshelfAndReclosesWithoutSealDeadlock() {
        // Part A: Direct RECLOSE_CLUSTER_ID parity check — placing the inner target inside an already-opened
        // 2-block roof shaft must NEVER deadlock as would_seal_neighbor against its own __reclose_access__ steps,
        // and must succeed from roof stances 2..3 blocks above targetY (with outer Y+1 eave stair blocking horizontal LOS).
        SimPos originA = new SimPos(0, 64, 0);
        SimPos spawnA = new SimPos(-3, 64, 0);
        InMemoryVoxelWorld shaftWorld = new InMemoryVoxelWorld(
                new SimPos(-6, 60, -6), new SimPos(6, 76, 6),
                originA, spawnA, spawnA
        );
        for (int x = -5; x <= 5; x++) {
            for (int z = -5; z <= 5; z++) {
                shaftWorld.setBlock(new SimPos(x, 62, z), SimBlockState.STONE);
                shaftWorld.setBlock(new SimPos(x, 63, z), SimBlockState.GRASS_BLOCK);
            }
        }
        SimBlockState planks = SimBlockState.of("minecraft:spruce_planks");
        SimBlockState shingles = SimBlockState.of("quark:blue_shingles");
        SimBlockState eastRoofStair = SimBlockState.of("quark:blue_shingles_stairs",
                Map.of("facing", "east", "half", "bottom"));
        SimBlockState bookshelf = SimBlockState.of("quark:dark_oak_bookshelf");

        // Floor deck at Y=64 and enclosed alcove walls around target (0, 65, 0)
        for (int x = -1; x <= 2; x++) {
            for (int z = -2; z <= 2; z++) {
                shaftWorld.setBlock(new SimPos(x, 64, z), planks);
            }
        }
        for (int z = -2; z <= 2; z++) {
            // West exterior wall at x=-1, Y=65 and outer Y+1 eave stair at (-1, 66, z) blocking horizontal sightlines
            shaftWorld.setBlock(new SimPos(-1, 65, z), planks);
            shaftWorld.setBlock(new SimPos(-1, 66, z), eastRoofStair);
            // East interior wall at x=1, Y=65..66 and rising roof course at Y=67..68
            shaftWorld.setBlock(new SimPos(1, 65, z), planks);
            shaftWorld.setBlock(new SimPos(1, 66, z), planks);
            shaftWorld.setBlock(new SimPos(1, 67, z), shingles);
            shaftWorld.setBlock(new SimPos(1, 68, z), eastRoofStair);
            // Flanking roof columns along x=0, z != 0 (providing targetY+3 = 68 roof stances at (0, 68, +-1))
            if (z != 0) {
                shaftWorld.setBlock(new SimPos(0, 65, z), planks);
                shaftWorld.setBlock(new SimPos(0, 66, z), shingles);
                shaftWorld.setBlock(new SimPos(0, 67, z), eastRoofStair);
            }
        }
        // Exterior stair climb up to the roof so worker can reach roof stances at Y=67..68 cleanly
        shaftWorld.setBlock(new SimPos(-2, 64, 1), planks);
        shaftWorld.setBlock(new SimPos(-2, 65, 1), eastRoofStair);
        shaftWorld.setBlock(new SimPos(-2, 64, 2), eastRoofStair);

        SimPos targetA = new SimPos(0, 65, 0);
        SimPos capLowerA = new SimPos(0, 66, 0);
        SimPos capUpperA = new SimPos(0, 67, 0);
        // Verify a roof stance at targetY+3 = 68 can aim down into the reopened 2-block shaft!
        List<SimPos> stancesAbove3 = VoxelReach.candidateStances(shaftWorld, targetA, null, 3);
        assertTrue("Roof stance at targetY+3 must be enumerated for 2-block shaft placement",
                stancesAbove3.contains(new SimPos(0, 68, 1)));
        assertNotNull("Stance at targetY+3 must have a valid downward placement aim into the 2-block roof shaft",
                VoxelReach.choosePlacementAim(shaftWorld, targetA, bookshelf, false, new SimPos(0, 68, 1)));

        List<PhaseClusterScheduler.ScheduledTarget> recloseQueue = List.of(
                new PhaseClusterScheduler.ScheduledTarget(
                        0, new SimPos(0, 1, 0), targetA, bookshelf,
                        new StepContract(BuildPhase.FURNISHING, "alcove_bookshelf", false)
                ),
                new PhaseClusterScheduler.ScheduledTarget(
                        1, new SimPos(0, 2, 0), capLowerA, shingles,
                        new StepContract(BuildPhase.ROOF, CpuConstructionSimulator.RECLOSE_CLUSTER_ID, false)
                ),
                new PhaseClusterScheduler.ScheduledTarget(
                        2, new SimPos(0, 3, 0), capUpperA, eastRoofStair,
                        new StepContract(BuildPhase.ROOF, CpuConstructionSimulator.RECLOSE_CLUSTER_ID, false)
                )
        );
        CpuConstructionSimulator directSim = new CpuConstructionSimulator(shaftWorld, recloseQueue, Set.of(), false);
        CpuConstructionSimulator.SimulationMetrics directMetrics = directSim.runUntilBlockedOrComplete();
        assertEquals("COMPLETED", directMetrics.status());
        assertEquals(3, directMetrics.placedBlocks());
        assertEquals(0, directMetrics.activeScaffoldsRemaining());
        assertEquals("quark:dark_oak_bookshelf", shaftWorld.getBlock(targetA).id());
        assertEquals("quark:blue_shingles", shaftWorld.getBlock(capLowerA).id());
        assertEquals("quark:blue_shingles_stairs", shaftWorld.getBlock(capUpperA).id());
        assertTrue(directMetrics.worldVerified());

        // Part B: Full M11 [-12, 11, 5] end-to-end reopen + reclose — initially withhold bookshelf so ROOF builds
        // the complete 2-layer roof [Y+1 shingle, Y+2 east-facing roof stair] and outer Y+1 eave stair first.
        SimPos originB = new SimPos(0, 64, 0);
        SimPos spawnB = new SimPos(-4, 64, 0);
        SimPos supplyB = new SimPos(-4, 64, -2);
        InMemoryVoxelWorld worldB = new InMemoryVoxelWorld(
                new SimPos(-8, 60, -6), new SimPos(6, 78, 6),
                originB, spawnB, supplyB
        );
        for (int x = -6; x <= 5; x++) {
            for (int z = -5; z <= 5; z++) {
                worldB.setBlock(new SimPos(x, 62, z), SimBlockState.STONE);
                worldB.setBlock(new SimPos(x, 63, z), SimBlockState.GRASS_BLOCK);
            }
        }
        SimPos chestB = new SimPos(-4, 64, -2);
        worldB.addSupplyContainer(chestB, Map.of(
                "minecraft:spruce_planks", 128,
                "quark:blue_shingles", 64,
                "quark:blue_shingles_stairs", 64,
                "minecraft:dirt", 64
        ));

        Map<SimPos, SimBlockState> localPlan = new LinkedHashMap<>();
        for (int x = -1; x <= 1; x++) {
            for (int z = -2; z <= 2; z++) {
                localPlan.put(new SimPos(x, 0, z), planks);
            }
        }
        for (int z = -2; z <= 2; z++) {
            // West wall + outer Y+1 eave stair blocking horizontal sightlines into target (0, 1, 0)
            localPlan.put(new SimPos(-1, 1, z), planks);
            localPlan.put(new SimPos(-1, 2, z), eastRoofStair);
            // East wall + rising roof course
            localPlan.put(new SimPos(1, 1, z), planks);
            localPlan.put(new SimPos(1, 2, z), planks);
            localPlan.put(new SimPos(1, 3, z), shingles);
            localPlan.put(new SimPos(1, 4, z), eastRoofStair);
            // Center alcove column (x=0): target bookshelf at (0, 1, 0), 1-block-high enclosed alcove air pocket
            // at (0, 1, 1) (so ROOF does not 6-face-seal pending target before shortage deferral, yet no 2-high
            // standing stance exists inside the alcove), solid walls at z=-2,-1,2, and 2-layer roof
            // [Y+1 shingle at ly=2, Y+2 east-facing roof stair at ly=3] across all z.
            if (z == 0) {
                localPlan.put(new SimPos(0, 1, z), bookshelf);
            } else if (z != 1) {
                localPlan.put(new SimPos(0, 1, z), planks);
            }
            localPlan.put(new SimPos(0, 2, z), shingles);
            localPlan.put(new SimPos(0, 3, z), eastRoofStair);
        }

        List<PhaseClusterScheduler.SimTarget> raw = new ArrayList<>(localPlan.size());
        int idx = 0;
        for (Map.Entry<SimPos, SimBlockState> entry : localPlan.entrySet()) {
            SimPos lp = entry.getKey();
            raw.add(new PhaseClusterScheduler.SimTarget(
                    idx++, lp, originB.offset(lp.x(), lp.y(), lp.z()),
                    entry.getValue(), StepContract.DEFAULT, false
            ));
        }
        List<PhaseClusterScheduler.ScheduledTarget> scheduled =
                PhaseClusterScheduler.schedule(raw, Set.of(), List.of(spawnB));
        CpuConstructionSimulator simB = new CpuConstructionSimulator(worldB, scheduled, Set.of(), true);
        CpuConstructionSimulator.SimulationMetrics paused = simB.runUntilBlockedOrComplete();
        assertEquals("PAUSED", paused.status());
        assertEquals("blockedTarget=" + paused.blockedTarget(), "awaiting_materials", paused.pauseReason());
        assertEquals(1, paused.deferredShortageCount());

        SimPos targetB = new SimPos(0, 65, 0);
        SimPos capLowerB = new SimPos(0, 66, 0);
        SimPos capUpperB = new SimPos(0, 67, 0);
        assertTrue("Alcove bookshelf cell must still be unplaced air beneath closed 2-layer roof",
                worldB.getBlock(targetB).isAir());
        assertEquals("quark:blue_shingles", worldB.getBlock(capLowerB).id());
        assertEquals("quark:blue_shingles_stairs", worldB.getBlock(capUpperB).id());

        simB.restock(chestB, Map.of("quark:dark_oak_bookshelf", 1));
        CpuConstructionSimulator.SimulationMetrics completed = simB.resumeUntilComplete();
        assertEquals("COMPLETED", completed.status());
        assertEquals(raw.size(), completed.placedBlocks());
        assertEquals(0, completed.deferredShortageCount());
        assertEquals(0, completed.llmRescueTurns());
        assertEquals(0, completed.activeScaffoldsRemaining());
        assertTrue(simB.activeScaffoldPositions().isEmpty());
        assertEquals("quark:dark_oak_bookshelf", worldB.getBlock(targetB).id());
        assertEquals("quark:blue_shingles", worldB.getBlock(capLowerB).id());
        assertEquals("quark:blue_shingles_stairs", worldB.getBlock(capUpperB).id());
        assertTrue(completed.worldVerified());
    }

    @Test
    public void isolatedBottomSlabRoofEavePreservesEscapeScaffoldLadderToZero() {
        // Part A: Direct Cliffside [27, -53, 21] escape-ladder check on an isolated type=bottom slab roof eave
        // 6.5 blocks above ground (exceeding maxSafeDrop = 5) where an adjacent 1x1 scaffold tower is the sole descent.
        SimPos origin = new SimPos(0, 64, 0);
        SimPos spawn = new SimPos(0, 64, -5);
        SimPos supply = new SimPos(0, 64, -6);
        InMemoryVoxelWorld checkWorld = new InMemoryVoxelWorld(
                new SimPos(-8, 60, -8), new SimPos(8, 84, 8),
                origin, spawn, supply
        );
        for (int x = -6; x <= 6; x++) {
            for (int z = -6; z <= 6; z++) {
                checkWorld.setBlock(new SimPos(x, 62, z), SimBlockState.STONE);
                checkWorld.setBlock(new SimPos(x, 63, z), SimBlockState.GRASS_BLOCK);
            }
        }
        SimBlockState stoneBricks = SimBlockState.of("minecraft:stone_bricks");
        SimBlockState bottomSlab = SimBlockState.of("minecraft:spruce_slab", Map.of("type", "bottom"));
        // Rear support column at (0, 64..72, 1) blocks stepping inward from the isolated eave slab (0, 70, 0).
        for (int y = 64; y <= 72; y++) {
            checkWorld.setBlock(new SimPos(0, y, 1), stoneBricks);
        }
        checkWorld.setBlock(new SimPos(0, 70, 0), bottomSlab);

        SimPos eaveFeet = new SimPos(0, 71, 0);
        assertTrue("Worker must be able to stand on isolated bottom-slab roof eave", checkWorld.canStand(eaveFeet));
        assertEquals(6.5, checkWorld.standY(eaveFeet) - checkWorld.standY(spawn), 1e-6);

        // Adjacent 1x1 scaffold ladder at (0, 64..69, -1) is the sole <5-block stepping-stone descent.
        Set<SimPos> ladder = new LinkedHashSet<>();
        for (int y = 64; y <= 69; y++) {
            SimPos sc = new SimPos(0, y, -1);
            checkWorld.setBlock(sc, SimBlockState.DIRT);
            ladder.add(sc);
        }
        final int maxSafeDrop = 5;
        assertTrue("Intact 1x1 scaffold tower must provide a legal roof-eave escape route",
                SimConstructionSafety.canEscapeChamber(
                        checkWorld, spawn, checkWorld.areaMax().y(), ladder::contains, eaveFeet, maxSafeDrop));

        // Removing the top rung from active scaffolds without boarding it first must be detected as ladder severing!
        SimPos topRung = new SimPos(0, 69, -1);
        assertFalse("Excluding top scaffold rung from active ladder must detect severed roof escape",
                SimConstructionSafety.canEscapeChamber(
                        checkWorld, spawn, checkWorld.areaMax().y(),
                        sp -> !sp.equals(topRung) && ladder.contains(sp), eaveFeet, maxSafeDrop));

        // Physically mining the top rungs (65..69) leaves a 6-block drop (> maxSafeDrop = 5) and severs escape.
        Set<SimPos> minedTopRungs = Set.of(
                new SimPos(0, 69, -1), new SimPos(0, 68, -1), new SimPos(0, 67, -1),
                new SimPos(0, 66, -1), new SimPos(0, 65, -1)
        );
        VoxelWorldView severedView = SimConstructionSafety.withClearedCells(checkWorld, minedTopRungs);
        assertFalse("Physically severing top rungs to leave >5-block drop must fail canEscapeChamber",
                SimConstructionSafety.canEscapeChamber(
                        severedView, spawn, checkWorld.areaMax().y(),
                        sp -> !minedTopRungs.contains(sp) && ladder.contains(sp), eaveFeet, maxSafeDrop));

        // Part B: Full Cliffside simulation building the 7-block-high tower with an isolated type=bottom slab
        // roof eave 6.5 blocks above ground and upper overhang cap, verifying 100% scaffold reclamation to 0.
        InMemoryVoxelWorld buildWorld = new InMemoryVoxelWorld(
                new SimPos(-8, 60, -8), new SimPos(8, 84, 8),
                origin, spawn, supply
        );
        for (int x = -6; x <= 6; x++) {
            for (int z = -6; z <= 6; z++) {
                buildWorld.setBlock(new SimPos(x, 62, z), SimBlockState.STONE);
                buildWorld.setBlock(new SimPos(x, 63, z), SimBlockState.GRASS_BLOCK);
            }
        }
        buildWorld.addSupplyContainer(new SimPos(2, 64, -6), Map.of(
                "minecraft:stone_bricks", 128,
                "minecraft:spruce_slab", 16,
                "quark:blue_shingles", 32,
                "minecraft:dirt", 64
        ));

        Map<SimPos, SimBlockState> localPlan = new LinkedHashMap<>();
        // Narrow 2x1 cliffside pier at x=0..1, z=1 rising to ly=8 (world Y=72)
        for (int ly = 0; ly <= 8; ly++) {
            localPlan.put(new SimPos(0, ly, 1), stoneBricks);
            localPlan.put(new SimPos(1, ly, 1), stoneBricks);
        }
        // Isolated type=bottom slab roof eave at ly=6 (world Y=70, standY=70.5 -> 6.5 blocks above ground)
        localPlan.put(new SimPos(0, 6, 0), bottomSlab);
        localPlan.put(new SimPos(1, 6, 0), bottomSlab);
        // Upper roof overhang crest above the pier at ly=9 (world Y=73) requiring elevated scaffold ascent
        localPlan.put(new SimPos(0, 9, 1), SimBlockState.of("quark:blue_shingles"));
        localPlan.put(new SimPos(1, 9, 1), SimBlockState.of("quark:blue_shingles"));

        List<PhaseClusterScheduler.SimTarget> raw = new ArrayList<>(localPlan.size());
        int idx = 0;
        for (Map.Entry<SimPos, SimBlockState> entry : localPlan.entrySet()) {
            SimPos lp = entry.getKey();
            raw.add(new PhaseClusterScheduler.SimTarget(
                    idx++, lp, origin.offset(lp.x(), lp.y(), lp.z()),
                    entry.getValue(), StepContract.DEFAULT, false
            ));
        }
        List<PhaseClusterScheduler.ScheduledTarget> scheduled =
                PhaseClusterScheduler.schedule(raw, Set.of(), List.of(spawn));
        CpuConstructionSimulator sim = new CpuConstructionSimulator(buildWorld, scheduled, Set.of(), true);
        CpuConstructionSimulator.SimulationMetrics metrics = sim.runUntilBlockedOrComplete();

        assertEquals("COMPLETED", metrics.status());
        assertEquals(raw.size(), metrics.placedBlocks());
        assertEquals(0, metrics.llmRescueTurns());
        assertTrue("Isolated 6.5m-high roof eave build must erect an elevated scaffold tower",
                metrics.scaffoldsPlaced() >= 5);
        assertEquals("100% of temporary scaffolds must be reclaimed",
                metrics.scaffoldsPlaced(), metrics.scaffoldsReclaimed());
        assertEquals(0, metrics.activeScaffoldsRemaining());
        assertTrue(sim.activeScaffoldPositions().isEmpty());
        assertTrue(metrics.worldVerified());
    }

    @Test
    public void soffitReopenColocatedTwoHighColumnNeverSealsLowerBlock() {
        // Models the M11 [1..3, 14..15, -6] 2-high bookshelf wall under a roof soffit where column x=1 lies
        // at the end of a 3-block soffit trench, verifying lower Y is never deferred behind upper Y+1 in the
        // same (X, Z) column and all 6 bookshelves + soffit blocks finish COMPLETED & worldVerified == true.
        SimPos origin = new SimPos(0, 64, 0);
        SimPos spawn = new SimPos(4, 64, 4);
        SimPos supply = new SimPos(4, 64, 5);
        SimBlockState planks = SimBlockState.of("minecraft:spruce_planks");
        SimBlockState shingles = SimBlockState.of("quark:blue_shingles");
        SimBlockState bookshelf = SimBlockState.of("quark:dark_oak_bookshelf");
        SimBlockState entryStair = SimBlockState.of("minecraft:spruce_stairs",
                Map.of("facing", "north", "half", "bottom"));

        // Part A: Explicit step-by-step column-ordering invariant check when column x=1 (blocked at trench end)
        // sits at the head of FURNISHING ahead of reachable column x=3 — rotating x=1 lower Y MUST keep x=1
        // upper Y+1 behind it so upper Y+1 is NEVER placed before lower Y in any (X, Z) column.
        InMemoryVoxelWorld stepWorld = new InMemoryVoxelWorld(
                new SimPos(-4, 60, -6), new SimPos(10, 76, 8),
                origin, spawn, supply
        );
        for (int x = -3; x <= 8; x++) {
            for (int z = -5; z <= 7; z++) {
                stepWorld.setBlock(new SimPos(x, 62, z), SimBlockState.STONE);
                stepWorld.setBlock(new SimPos(x, 63, z), SimBlockState.GRASS_BLOCK);
            }
        }
        Map<SimPos, SimBlockState> shellPlan = new LinkedHashMap<>();
        // Floor deck at ly=0 (y=64) across x=0..5, z=-2..2 + access stair at (4, 0, 3)
        for (int x = 0; x <= 5; x++) {
            for (int z = -2; z <= 2; z++) {
                shellPlan.put(new SimPos(x, 0, z), planks);
            }
        }
        shellPlan.put(new SimPos(4, 0, 3), entryStair);
        // Back wall at z=-2 (x=0..5, ly=1..3), west end wall at x=0 (z=-2..1, ly=1..3), east wall at x=5 (z=-2..1, ly=1..3)
        for (int x = 0; x <= 5; x++) {
            for (int ly = 1; ly <= 3; ly++) {
                shellPlan.put(new SimPos(x, ly, -2), planks);
            }
        }
        for (int z = -1; z <= 1; z++) {
            for (int ly = 1; ly <= 3; ly++) {
                shellPlan.put(new SimPos(0, ly, z), planks);
                shellPlan.put(new SimPos(5, ly, z), planks);
            }
        }
        // Front wall at z=1 along x=1..3 (ly=1..3) so the ONLY access to z=0, x=1..3 is through the x=4 hallway!
        for (int x = 1; x <= 3; x++) {
            for (int ly = 1; ly <= 3; ly++) {
                shellPlan.put(new SimPos(x, ly, 1), planks);
            }
        }
        // 1-block-high soffit shingles at ly=2 (y=66) along x=1..2, z=0 (leaving x=3, z=0 open 2-high in Part A
        // so column x=3 is immediately reachable while columns x=1..2 require soffit trench reopen!)
        shellPlan.put(new SimPos(1, 2, 0), shingles);
        shellPlan.put(new SimPos(2, 2, 0), shingles);
        // Roof cap at ly=3 (y=67) over the entire alcove & trench (x=1..4, z=-1..0)
        for (int x = 1; x <= 4; x++) {
            for (int z = -1; z <= 0; z++) {
                shellPlan.put(new SimPos(x, 3, z), shingles);
            }
        }
        // Pre-populate the already-built shell into stepWorld so we step through the 6 bookshelf placements directly.
        List<PhaseClusterScheduler.ScheduledTarget> stepQueue = new ArrayList<>();
        int stepIdx = 0;
        for (Map.Entry<SimPos, SimBlockState> entry : shellPlan.entrySet()) {
            SimPos lp = entry.getKey();
            SimPos wp = origin.offset(lp.x(), lp.y(), lp.z());
            stepWorld.setBlock(wp, entry.getValue());
            stepQueue.add(new PhaseClusterScheduler.ScheduledTarget(
                    stepIdx++, lp, wp, entry.getValue(),
                    new StepContract(lp.y() >= 2 ? BuildPhase.ROOF : BuildPhase.STRUCTURE, "shell", false)
            ));
        }
        // Queue 2-high bookshelves with far-end column x=1 FIRST (lower Y then upper Y+1), then x=2, then x=3.
        for (int x = 1; x <= 3; x++) {
            for (int ly = 1; ly <= 2; ly++) {
                SimPos lp = new SimPos(x, ly, -1);
                stepQueue.add(new PhaseClusterScheduler.ScheduledTarget(
                        stepIdx++, lp, origin.offset(lp.x(), lp.y(), lp.z()), bookshelf,
                        new StepContract(BuildPhase.FURNISHING, "attic_shelves", true)
                ));
            }
        }
        CpuConstructionSimulator stepSim = new CpuConstructionSimulator(stepWorld, stepQueue, Set.of(), false);
        int safetyGuard = 0;
        while (safetyGuard++ < 32) {
            int curProcessed = stepSim.currentCursorState().processed();
            CpuConstructionSimulator.SimulationMetrics tick = stepSim.runUntilProcessedCount(curProcessed + 1);
            for (int x = 1; x <= 3; x++) {
                SimPos lower = origin.offset(x, 1, -1);
                SimPos upper = origin.offset(x, 2, -1);
                if (!stepWorld.getBlock(upper).isAir()) {
                    assertFalse("Upper bookshelf at " + upper + " was placed before lower bookshelf at " + lower,
                            stepWorld.getBlock(lower).isAir());
                }
            }
            if ("COMPLETED".equals(tick.status())) {
                assertTrue(tick.worldVerified());
                assertEquals(0, tick.activeScaffoldsRemaining());
                break;
            }
            assertEquals("Expected pause-by-request while stepping through bookshelves",
                    "paused_by_request", tick.pauseReason());
        }
        for (int x = 1; x <= 3; x++) {
            assertEquals("quark:dark_oak_bookshelf", stepWorld.getBlock(origin.offset(x, 1, -1)).id());
            assertEquals("quark:dark_oak_bookshelf", stepWorld.getBlock(origin.offset(x, 2, -1)).id());
        }
        assertEquals("quark:blue_shingles", stepWorld.getBlock(origin.offset(1, 2, 0)).id());
        assertEquals("quark:blue_shingles", stepWorld.getBlock(origin.offset(2, 2, 0)).id());

        // Part B: Full M11 survival withhold + soffit reopen/reclose with ALL 3 trench soffits (x=1..3, ly=2, z=0)
        // closed over the 2-high bookshelf wall (x=1..3, ly=1..2, z=-1).
        InMemoryVoxelWorld fullWorld = new InMemoryVoxelWorld(
                new SimPos(-4, 60, -6), new SimPos(10, 76, 8),
                origin, spawn, supply
        );
        for (int x = -3; x <= 8; x++) {
            for (int z = -5; z <= 7; z++) {
                fullWorld.setBlock(new SimPos(x, 62, z), SimBlockState.STONE);
                fullWorld.setBlock(new SimPos(x, 63, z), SimBlockState.GRASS_BLOCK);
            }
        }
        SimPos chestPos = new SimPos(4, 64, 5);
        fullWorld.addSupplyContainer(chestPos, Map.of(
                "minecraft:spruce_planks", 192,
                "minecraft:spruce_stairs", 16,
                "quark:blue_shingles", 64,
                "minecraft:dirt", 32
        ));

        Map<SimPos, SimBlockState> fullPlan = new LinkedHashMap<>(shellPlan);
        fullPlan.put(new SimPos(3, 2, 0), shingles); // Close all 3 soffit blocks along x=1..3, z=0!
        for (int x = 1; x <= 3; x++) {
            fullPlan.put(new SimPos(x, 1, -1), bookshelf);
            fullPlan.put(new SimPos(x, 2, -1), bookshelf);
        }

        List<PhaseClusterScheduler.SimTarget> rawFull = new ArrayList<>(fullPlan.size());
        int fullIdx = 0;
        for (Map.Entry<SimPos, SimBlockState> entry : fullPlan.entrySet()) {
            SimPos lp = entry.getKey();
            rawFull.add(new PhaseClusterScheduler.SimTarget(
                    fullIdx++, lp, origin.offset(lp.x(), lp.y(), lp.z()),
                    entry.getValue(), StepContract.DEFAULT, false
            ));
        }
        List<PhaseClusterScheduler.ScheduledTarget> scheduledFull =
                PhaseClusterScheduler.schedule(rawFull, Set.of(), List.of(spawn));
        CpuConstructionSimulator fullSim = new CpuConstructionSimulator(fullWorld, scheduledFull, Set.of(), true);
        CpuConstructionSimulator.SimulationMetrics paused = fullSim.runUntilBlockedOrComplete();
        assertEquals("PAUSED", paused.status());
        assertEquals("blockedTarget=" + paused.blockedTarget(), "awaiting_materials", paused.pauseReason());
        assertEquals(6, paused.deferredShortageCount());
        for (int x = 1; x <= 3; x++) {
            assertTrue(fullWorld.getBlock(origin.offset(x, 1, -1)).isAir());
            assertTrue(fullWorld.getBlock(origin.offset(x, 2, -1)).isAir());
            assertEquals("quark:blue_shingles", fullWorld.getBlock(origin.offset(x, 2, 0)).id());
        }

        fullSim.restock(chestPos, Map.of("quark:dark_oak_bookshelf", 6));
        CpuConstructionSimulator.SimulationMetrics completed = fullSim.resumeUntilComplete();
        assertEquals("COMPLETED", completed.status());
        assertEquals(rawFull.size(), completed.placedBlocks());
        assertEquals(0, completed.deferredShortageCount());
        assertEquals(0, completed.llmRescueTurns());
        assertEquals(0, completed.activeScaffoldsRemaining());
        for (int x = 1; x <= 3; x++) {
            assertEquals("quark:dark_oak_bookshelf", fullWorld.getBlock(origin.offset(x, 1, -1)).id());
            assertEquals("quark:dark_oak_bookshelf", fullWorld.getBlock(origin.offset(x, 2, -1)).id());
            assertEquals("quark:blue_shingles", fullWorld.getBlock(origin.offset(x, 2, 0)).id());
        }
        assertTrue(completed.worldVerified());
    }

    @Test
    public void largeSealedChamberFailsClosedAndHypotheticalAirRemovalUpdatesStandability() {
        // Case 12: A 25x25 = 625 standable-cell completely roofed/walled room (> 580 cells) MUST fail
        // canEscapeChamber (wouldTrapWorkerInChamber == true) when closing its sole exit from inside,
        // while opening a 2-block exterior doorway to sky allows escape (wouldTrapWorkerInChamber == false).
        SimPos origin = new SimPos(0, 64, 0);
        SimPos spawn = new SimPos(13, 64, -3);
        InMemoryVoxelWorld world = new InMemoryVoxelWorld(
                new SimPos(-4, 60, -8), new SimPos(32, 74, 32),
                origin, spawn, spawn
        );
        for (int x = -2; x <= 30; x++) {
            for (int z = -6; z <= 30; z++) {
                world.setBlock(new SimPos(x, 62, z), SimBlockState.STONE);
                world.setBlock(new SimPos(x, 63, z), SimBlockState.GRASS_BLOCK);
            }
        }
        // Build 25x25 interior room (x=1..25, z=1..25 -> 625 standable interior cells at y=64), walls y=64..66, roof y=66.
        for (int x = 0; x <= 26; x++) {
            for (int y = 64; y <= 66; y++) {
                world.setBlock(new SimPos(x, y, 0), SimBlockState.STONE);
                world.setBlock(new SimPos(x, y, 26), SimBlockState.STONE);
            }
        }
        for (int z = 0; z <= 26; z++) {
            for (int y = 64; y <= 66; y++) {
                world.setBlock(new SimPos(0, y, z), SimBlockState.STONE);
                world.setBlock(new SimPos(26, y, z), SimBlockState.STONE);
            }
        }
        for (int x = 0; x <= 26; x++) {
            for (int z = 0; z <= 26; z++) {
                world.setBlock(new SimPos(x, 66, z), SimBlockState.STONE);
            }
        }
        // Carve sole 1x2 exterior doorway at (13, 64..65, 0)
        SimPos doorwayLower = new SimPos(13, 64, 0);
        SimPos doorwayUpper = new SimPos(13, 65, 0);
        world.setBlock(doorwayLower, SimBlockState.AIR);
        world.setBlock(doorwayUpper, SimBlockState.AIR);

        SimPos insideFeet = new SimPos(13, 64, 2);
        assertTrue("Worker standing inside open doorway room must be able to escape before closing exit",
                SimConstructionSafety.canEscapeChamber(world, spawn, world.areaMax().y(), null, insideFeet, 6));

        // Closing the sole doorway from inside seals 625 > 580 interior cells and must FAIL-CLOSED.
        assertTrue("Sealing 625-cell chamber's sole doorway from inside must be flagged as self-trap",
                SimConstructionSafety.wouldTrapWorkerInChamber(
                        world, spawn, world.areaMax().y(), null, insideFeet, doorwayLower, SimBlockState.STONE, 6));
        VoxelWorldView sealedView = SimConstructionSafety.withHypotheticalPlacement(world, doorwayLower, SimBlockState.STONE);
        assertFalse("canEscapeChamber must fail-closed on 625-cell completely sealed chamber",
                SimConstructionSafety.canEscapeChamber(sealedView, spawn, world.areaMax().y(), null, insideFeet, 6));

        // Verify CpuConstructionSimulator also refuses to seal the 625-cell chamber from inside:
        // force the worker inside first (STRUCTURE) to place (13, 64, 6), then close doorwayLower (ROOF).
        // The simulator must walk outside before sealing doorwayLower instead of entombing itself!
        List<PhaseClusterScheduler.ScheduledTarget> simSteps = List.of(
                new PhaseClusterScheduler.ScheduledTarget(
                        0, new SimPos(13, 0, 6), new SimPos(13, 64, 6), SimBlockState.STONE,
                        new StepContract(BuildPhase.STRUCTURE, "interior_marker", false)
                ),
                new PhaseClusterScheduler.ScheduledTarget(
                        1, new SimPos(13, 0, 0), doorwayLower, SimBlockState.STONE,
                        new StepContract(BuildPhase.ROOF, "doorway_seal", false)
                )
        );
        CpuConstructionSimulator sim = new CpuConstructionSimulator(world, simSteps, Set.of(), false);
        CpuConstructionSimulator.SimulationMetrics afterInterior = sim.runUntilProcessedCount(1);
        assertEquals("PAUSED", afterInterior.status());
        assertTrue("Worker must be standing inside the 625-cell chamber after placing interior marker, at "
                        + sim.currentCursorState().npcFeet(),
                sim.currentCursorState().npcFeet().z() > 0);
        CpuConstructionSimulator.SimulationMetrics metrics = sim.resumeUntilComplete();
        assertEquals("pauseReason=" + metrics.pauseReason() + " blocked=" + metrics.blockedTarget()
                + " npcFeet=" + sim.currentCursorState().npcFeet(),
                "COMPLETED", metrics.status());
        assertEquals("minecraft:stone", world.getBlock(doorwayLower).id());
        assertTrue("Worker must exit the 625-cell chamber before sealing its sole doorway, ended at "
                        + sim.currentCursorState().npcFeet(),
                sim.currentCursorState().npcFeet().z() < 0);

        // Reopen doorwayLower and open a second 2-block exterior doorway to sky at (26, 64..65, 13):
        // now closing doorwayLower from inside MUST allow escape via the second doorway.
        world.setBlock(doorwayLower, SimBlockState.AIR);
        world.setBlock(new SimPos(26, 64, 13), SimBlockState.AIR);
        world.setBlock(new SimPos(26, 65, 13), SimBlockState.AIR);
        assertFalse("Opening a 2-block exterior doorway to sky must allow escaping the 625-cell room",
                SimConstructionSafety.wouldTrapWorkerInChamber(
                        world, spawn, world.areaMax().y(), null, insideFeet, doorwayLower, SimBlockState.STONE, 6));

        // Verify withHypotheticalPlacement(base, scaffoldPos, SimBlockState.AIR) makes scaffoldPos.above()
        // non-standable even when base overrides canStand/standY (as LiveVoxelView does), while preserving
        // base.canStand on untouched cells (e.g. a live player-occupied cell).
        SimPos scaffoldPos = new SimPos(10, 64, -3);
        SimPos blockedByPlayerCell = new SimPos(8, 64, -3);
        world.setBlock(scaffoldPos, SimBlockState.DIRT);
        assertTrue(world.canStand(scaffoldPos.above()));

        VoxelWorldView liveLikeBase = new VoxelWorldView() {
            @Override public boolean inBounds(SimPos pos) { return world.inBounds(pos); }
            @Override public boolean canTravelAt(SimPos pos) { return world.canTravelAt(pos); }
            @Override public boolean canBuildAt(SimPos pos) { return world.canBuildAt(pos); }
            @Override public SimBlockState getBlock(SimPos pos) { return world.getBlock(pos); }
            @Override public boolean isProtectedFacility(SimPos pos) { return world.isProtectedFacility(pos); }
            @Override public boolean canStand(SimPos feet) {
                if (feet.equals(blockedByPlayerCell)) {
                    return false; // Simulates live entity collision on untouched cell
                }
                return world.canStand(feet);
            }
            @Override public double standY(SimPos feet) {
                return world.standY(feet);
            }
        };

        VoxelWorldView afterRemoval = SimConstructionSafety.withHypotheticalPlacement(
                liveLikeBase, scaffoldPos, SimBlockState.AIR);
        assertTrue("Hypothetical AIR placement must report AIR at scaffoldPos",
                afterRemoval.getBlock(scaffoldPos).isAir());
        assertFalse("Removing scaffoldPos hypothetically must make scaffoldPos.above() non-standable",
                afterRemoval.canStand(scaffoldPos.above()));
        assertFalse("Untouched cells must still delegate to base.canStand (preserving live entity checks)",
                afterRemoval.canStand(blockedByPlayerCell));
        assertTrue("Other untouched standable cells must remain standable",
                afterRemoval.canStand(spawn));

        SimBlockState bottomSlab = SimBlockState.of("minecraft:spruce_slab", Map.of("type", "bottom"));
        SimPos slabPos = new SimPos(11, 64, -3);
        VoxelWorldView withSlab = SimConstructionSafety.withHypotheticalPlacement(liveLikeBase, slabPos, bottomSlab);
        assertTrue(withSlab.canStand(slabPos.above()));
        assertEquals(64.5, withSlab.standY(slabPos.above()), 1e-6);
    }

    @Test
    public void orientedStairOutlineRaycastParity() {
        // Case 13: Verify 3D DDA raycast clips against oriented multi-box stair outlines rather than a full cube.
        SimPos origin = new SimPos(0, 64, 0);
        SimPos spawn = new SimPos(2, 64, 1);
        InMemoryVoxelWorld world = new InMemoryVoxelWorld(
                new SimPos(-4, 60, -4), new SimPos(6, 72, 4),
                origin, spawn, spawn
        );
        for (int x = -3; x <= 5; x++) {
            for (int z = -3; z <= 3; z++) {
                world.setBlock(new SimPos(x, 62, z), SimBlockState.STONE);
                world.setBlock(new SimPos(x, 63, z), SimBlockState.STONE);
            }
        }
        // Solid wall support block at (-1, 65, 0) behind stair at (1, 65, 0); target is wall_torch[facing=east]
        // at (0, 65, 0), which can ONLY attach by raycasting onto (-1, 65, 0)'s EAST face.
        world.setBlock(new SimPos(-1, 64, 0), SimBlockState.STONE);
        world.setBlock(new SimPos(-1, 65, 0), SimBlockState.STONE);
        world.setBlock(new SimPos(1, 64, 0), SimBlockState.STONE);

        SimPos stairPos = new SimPos(1, 65, 0);
        SimPos targetPos = new SimPos(0, 65, 0);
        SimPos supportPos = new SimPos(-1, 65, 0);
        SimBlockState eastTorch = SimBlockState.of("minecraft:wall_torch", Map.of("facing", "east"));
        SimBlockState northBottomStair = SimBlockState.of("minecraft:oak_stairs",
                Map.of("facing", "north", "half", "bottom"));
        SimBlockState southBottomStair = SimBlockState.of("minecraft:oak_stairs",
                Map.of("facing", "south", "half", "bottom"));
        SimBlockState northTopStair = SimBlockState.of("minecraft:oak_stairs",
                Map.of("facing", "north", "half", "top"));

        world.setBlock(stairPos, northBottomStair);

        // 1. Ray from south-east stance (2, 64, 1) passes through the empty upper-south half
        //    (y in [65.5, 66.0], z in [0.5, 1.0]) of oak_stairs[facing=north,half=bottom] and hits support behind it.
        VoxelReach.AimHit throughEmptyHalf = VoxelReach.choosePlacementAim(
                world, targetPos, eastTorch, false, new SimPos(2, 64, 1));
        assertNotNull("Ray through empty upper-south half of north/bottom stair must hit support behind it",
                throughEmptyHalf);
        assertEquals(supportPos, throughEmptyHalf.clicked());
        assertEquals(SimFace.EAST, throughEmptyHalf.face());

        // 2. Ray from north-east stance (2, 64, -1) passes through the occupied z in [0.0, 0.5] riser of the
        //    same oak_stairs[facing=north,half=bottom] and MUST be blocked by the stair.
        assertNull("Ray through occupied north riser (z in [0, 0.5]) must be blocked by stair",
                VoxelReach.choosePlacementAim(world, targetPos, eastTorch, false, new SimPos(2, 64, -1)));

        // 3. Lower stance at (2, 63, 1) sends rays through the occupied y in [0.0, 0.5] base slab (and stone
        //    underneath) of oak_stairs[facing=north,half=bottom] and MUST be blocked.
        world.setBlock(new SimPos(2, 63, 1), SimBlockState.AIR);
        assertTrue(world.canStand(new SimPos(2, 63, 1)));
        assertNull("Ray through occupied bottom base slab (y in [0, 0.5]) must be blocked by stair",
                VoxelReach.choosePlacementAim(world, targetPos, eastTorch, false, new SimPos(2, 63, 1)));
        world.setBlock(new SimPos(2, 63, 1), SimBlockState.STONE);

        // 4. Flipping the stair to facing=south fills the upper-south half and blocks the ray from (2, 64, 1);
        //    facing=north,half=top blocks the upper half [0.5, 1.0] while opening the lower-south half [0, 0.5];
        //    facing=south,half=top fills both the upper slab and lower-south riser so ALL rays are blocked.
        world.setBlock(stairPos, southBottomStair);
        assertNull("South-facing bottom stair fills upper-south half and must block ray",
                VoxelReach.choosePlacementAim(world, targetPos, eastTorch, false, new SimPos(2, 64, 1)));

        world.setBlock(stairPos, northTopStair);
        VoxelReach.AimHit throughLowerHalf = VoxelReach.choosePlacementAim(
                world, targetPos, eastTorch, false, new SimPos(2, 64, 1));
        assertNotNull("North top stair leaves lower-south half open for low-offset ray", throughLowerHalf);
        assertTrue("Ray through north top stair must pass through lower half (y < 65.5), got "
                        + throughLowerHalf.hitLocation().y(),
                throughLowerHalf.hitLocation().y() < 65.5);

        SimBlockState southTopStair = SimBlockState.of("minecraft:oak_stairs",
                Map.of("facing", "south", "half", "top"));
        world.setBlock(stairPos, southTopStair);
        assertNull("South top stair fills both upper slab and lower-south riser and must block all rays",
                VoxelReach.choosePlacementAim(world, targetPos, eastTorch, false, new SimPos(2, 64, 1)));

        // 5. Corner shape parity: facing=south, shape=outer_left occupies only SE [0.5..1, 0.5..1] in upper half,
        //    leaving SW [0..0.5, 0.5..1] empty, whereas inner_right fills SW+SE and blocks!
        //    From (2, 64, 1) the ray crosses stairPos at x in [1.0, 1.25], z in [0.9, 1.0] (SW octant!).
        SimBlockState southOuterLeft = SimBlockState.of("minecraft:oak_stairs",
                Map.of("facing", "south", "half", "bottom", "shape", "outer_left"));
        world.setBlock(stairPos, southOuterLeft);
        assertNotNull("Outer-left south stair leaves SW octant open so ray must pass through",
                VoxelReach.choosePlacementAim(world, targetPos, eastTorch, false, new SimPos(2, 64, 1)));

        SimBlockState southOuterRight = SimBlockState.of("minecraft:oak_stairs",
                Map.of("facing", "south", "half", "bottom", "shape", "outer_right"));
        world.setBlock(stairPos, southOuterRight);
        assertNull("Outer-right south stair occupies SW octant and must block ray",
                VoxelReach.choosePlacementAim(world, targetPos, eastTorch, false, new SimPos(2, 64, 1)));
    }

    @Test
    public void simBatchCliNonDeferrableShortageAndTwentySevenSlotChestEvictionParity() {
        // Case 14A: SimBatchCli shortage scenario on a structure-only blueprint with zero deferrable targets
        // must report shortageApplicable=false, status="NOT_APPLICABLE", and toppedOutUnderShortage=null.
        JsonObject terrain = new JsonObject();
        JsonObject site = new JsonObject();
        site.add("origin", intTriple(0, 64, 0));
        site.add("spawn", intTriple(0, 64, -3));
        JsonObject area = new JsonObject();
        area.add("min", intTriple(-4, 60, -6));
        area.add("max", intTriple(6, 72, 6));
        site.add("area", area);
        terrain.add("site", site);
        terrain.add("min", intTriple(-4, 0, -6));
        JsonArray surfaceY = new JsonArray();
        JsonArray surfaceBlock = new JsonArray();
        JsonArray solidDepth = new JsonArray();
        for (int rz = 0; rz <= 12; rz++) {
            JsonArray yRow = new JsonArray();
            JsonArray bRow = new JsonArray();
            JsonArray dRow = new JsonArray();
            for (int rx = 0; rx <= 10; rx++) {
                yRow.add(-1);
                bRow.add("minecraft:grass_block");
                dRow.add(5);
            }
            surfaceY.add(yRow);
            surfaceBlock.add(bRow);
            solidDepth.add(dRow);
        }
        terrain.add("surface_y", surfaceY);
        terrain.add("surface_block", surfaceBlock);
        terrain.add("solid_depth_capped_at_5", solidDepth);

        JsonObject blueprint = new JsonObject();
        blueprint.add("origin", intTriple(0, 64, 0));
        blueprint.addProperty("rotation", 0);
        JsonArray blocks = new JsonArray();
        for (int x = 0; x < 3; x++) {
            JsonObject row = new JsonObject();
            row.addProperty("x", x);
            row.addProperty("y", 0);
            row.addProperty("z", 0);
            row.addProperty("id", "minecraft:stone_bricks");
            blocks.add(row);
        }
        blueprint.add("blocks", blocks);

        JsonObject inventory = new JsonObject();
        inventory.add("scan_center", intTriple(0, 64, -4));
        JsonArray containers = new JsonArray();
        JsonObject c0 = new JsonObject();
        c0.add("position", intTriple(2, 64, -4));
        JsonObject items = new JsonObject();
        items.addProperty("minecraft:stone_bricks", 64);
        c0.add("items", items);
        containers.add(c0);
        inventory.add("containers", containers);

        JsonObject cliReport = SimBatchCli.simulatePlanJson(terrain, blueprint, inventory, false, true);
        assertTrue("Main structure-only simulation must pass", cliReport.get("passed").getAsBoolean());
        JsonObject shortageStage = cliReport.getAsJsonObject("shortageStage");
        assertNotNull(shortageStage);
        assertFalse("Zero deferrable targets must set shortageApplicable=false",
                shortageStage.get("shortageApplicable").getAsBoolean());
        assertEquals("NOT_APPLICABLE", shortageStage.get("status").getAsString());
        assertTrue("toppedOutUnderShortage must be JSON null when not applicable",
                shortageStage.get("toppedOutUnderShortage").isJsonNull());
        assertEquals(0, shortageStage.get("deferredShortageCount").getAsInt());
        assertEquals(3, shortageStage.get("targetBlocks").getAsInt());
        assertTrue(shortageStage.get("restockedStage").isJsonNull());
        assertFalse(shortageStage.get("restockedCompleted").getAsBoolean());

        // Case 14B: Direct 27-slot chest capacity helper checks (stackable=64, non-stackable tool=1).
        Map<String, Integer> fullChestBag = new LinkedHashMap<>();
        for (int i = 0; i < 27; i++) {
            fullChestBag.put("minecraft:wool_slot_" + i, 64);
        }
        assertEquals(27, CpuConstructionSimulator.chestUsedSlots(fullChestBag));
        assertFalse(CpuConstructionSimulator.canFitInChest(fullChestBag, "minecraft:oak_planks", 1));
        assertEquals(0, CpuConstructionSimulator.maxFitInChest(fullChestBag, "minecraft:oak_planks", 64));

        fullChestBag.put("minecraft:wool_slot_0", 50); // Partial stack with 14 room, 0 free slots
        assertEquals(27, CpuConstructionSimulator.chestUsedSlots(fullChestBag));
        assertEquals(14, CpuConstructionSimulator.maxFitInChest(fullChestBag, "minecraft:wool_slot_0", 32));
        assertFalse(CpuConstructionSimulator.canFitInChest(fullChestBag, "minecraft:wool_slot_0", 15));
        assertTrue(CpuConstructionSimulator.canFitInChest(fullChestBag, "minecraft:wool_slot_0", 14));

        Map<String, Integer> toolChestBag = new LinkedHashMap<>();
        for (int i = 0; i < 25; i++) {
            toolChestBag.put("minecraft:block_" + i, 64);
        }
        toolChestBag.put("minecraft:iron_pickaxe", 1); // Slot 26 -> 1 free slot left
        assertEquals(26, CpuConstructionSimulator.chestUsedSlots(toolChestBag));
        assertEquals(1, CpuConstructionSimulator.maxFitInChest(toolChestBag, "minecraft:iron_pickaxe", 3));

        // Case 14C: End-to-end CpuConstructionSimulator with 32 filled material slots + completely full 27-slot
        // chest holding the 33rd primary item. Eviction MUST NOT overfill the 27-slot chest, and urgentPrimary
        // slot borrowing MUST still allow fetching and placing the 33rd material!
        SimPos origin = new SimPos(0, 64, 0);
        SimPos spawn = new SimPos(0, 64, -5);
        SimPos supply = new SimPos(0, 64, -6);
        InMemoryVoxelWorld world = new InMemoryVoxelWorld(
                new SimPos(-10, 60, -10), new SimPos(40, 76, 10),
                origin, spawn, supply
        );
        for (int x = -8; x <= 38; x++) {
            for (int z = -8; z <= 8; z++) {
                world.setBlock(new SimPos(x, 62, z), SimBlockState.STONE);
                world.setBlock(new SimPos(x, 63, z), SimBlockState.GRASS_BLOCK);
            }
        }

        List<String> thirtyThreeMaterials = List.of(
                "minecraft:stone", "minecraft:granite", "minecraft:polished_granite", "minecraft:diorite",
                "minecraft:polished_diorite", "minecraft:andesite", "minecraft:polished_andesite", "minecraft:cobblestone",
                "minecraft:mossy_cobblestone", "minecraft:stone_bricks", "minecraft:mossy_stone_bricks", "minecraft:cracked_stone_bricks",
                "minecraft:chiseled_stone_bricks", "minecraft:deepslate", "minecraft:cobbled_deepslate", "minecraft:polished_deepslate",
                "minecraft:deepslate_bricks", "minecraft:deepslate_tiles", "minecraft:oak_planks", "minecraft:spruce_planks",
                "minecraft:birch_planks", "minecraft:jungle_planks", "minecraft:acacia_planks", "minecraft:dark_oak_planks",
                "minecraft:mangrove_planks", "minecraft:cherry_planks", "minecraft:bricks", "minecraft:mud_bricks",
                "minecraft:sandstone", "minecraft:cut_sandstone", "minecraft:red_sandstone", "minecraft:cut_red_sandstone",
                "minecraft:prismarine_bricks"
        );
        assertEquals(33, thirtyThreeMaterials.size());

        // Split first 32 materials across 2 chests (16 full stacks each -> each chest has 16/27 slots),
        // and put the 33rd material (prismarine_bricks) inside a completely FULL 27/27 chest with 26 filler stacks!
        Map<String, Integer> chestB1 = new LinkedHashMap<>();
        Map<String, Integer> chestB2 = new LinkedHashMap<>();
        for (int i = 0; i < 16; i++) {
            chestB1.put(thirtyThreeMaterials.get(i), 64);
            chestB2.put(thirtyThreeMaterials.get(16 + i), 64);
        }
        Map<String, Integer> fullChestA = new LinkedHashMap<>();
        for (int f = 0; f < 26; f++) {
            fullChestA.put("minecraft:white_terracotta_" + f, 64);
        }
        fullChestA.put(thirtyThreeMaterials.get(32), 64); // 27th slot!
        assertEquals(27, CpuConstructionSimulator.chestUsedSlots(fullChestA));

        SimPos chestB1Pos = new SimPos(-3, 64, -6);
        SimPos chestB2Pos = new SimPos(0, 64, -6);
        SimPos fullChestAPos = new SimPos(3, 64, -6);
        world.addSupplyContainer(chestB1Pos, chestB1);
        world.addSupplyContainer(chestB2Pos, chestB2);
        world.addSupplyContainer(fullChestAPos, fullChestA);

        // Place 1 block of each m0..m31 (steps 0..31), then m32 (step 32), then a 2nd block of m1..m31
        // (steps 33..63) so at step 32:
        // - m0 still has 63 carried (outside wanted -> triggers Pass 1 eviction against fullChestAPos),
        // - m1..m31 each have 1 carried (still wanted -> triggers Pass 3 eviction against fullChestAPos),
        // - all 32 regular material slots are 100% occupied, and fullChestAPos is 27/27 full!
        List<PhaseClusterScheduler.ScheduledTarget> steps = new ArrayList<>(64);
        int stepIdx = 0;
        for (int i = 0; i < 32; i++) {
            SimPos lp = new SimPos(i, 0, 0);
            steps.add(new PhaseClusterScheduler.ScheduledTarget(
                    stepIdx++, lp, origin.offset(i, 0, 0), SimBlockState.of(thirtyThreeMaterials.get(i)),
                    new StepContract(BuildPhase.STRUCTURE, "row_a", false)
            ));
        }
        steps.add(new PhaseClusterScheduler.ScheduledTarget(
                stepIdx++, new SimPos(32, 0, 0), origin.offset(32, 0, 0), SimBlockState.of(thirtyThreeMaterials.get(32)),
                new StepContract(BuildPhase.STRUCTURE, "row_33rd", false)
        ));
        for (int i = 1; i < 32; i++) {
            SimPos lp = new SimPos(i, 0, 1);
            steps.add(new PhaseClusterScheduler.ScheduledTarget(
                    stepIdx++, lp, origin.offset(i, 0, 1), SimBlockState.of(thirtyThreeMaterials.get(i)),
                    new StepContract(BuildPhase.STRUCTURE, "row_b", false)
            ));
        }

        CpuConstructionSimulator sim = new CpuConstructionSimulator(world, steps, Set.of(), true);
        // Step through the first 32 placements so all 32 regular material slots remain occupied.
        CpuConstructionSimulator.SimulationMetrics after32 = sim.runUntilProcessedCount(32);
        assertEquals("PAUSED", after32.status());
        assertEquals(32, after32.placedBlocks());
        assertEquals("With 32 material slots full, non-urgent room for 33rd material must be 0",
                0, sim.backpackRoomFor(thirtyThreeMaterials.get(32), false));
        assertEquals("With 32 material slots full, urgentPrimary must borrow 1 unallocated utility slot",
                64, sim.backpackRoomFor(thirtyThreeMaterials.get(32), true));

        // Now complete step 32 (33rd material from fullChestAPos, 27/27 full before withdrawal) and steps 33..63:
        // eviction must respect 27-slot capacity and urgentPrimary slot borrowing must succeed.
        CpuConstructionSimulator.SimulationMetrics done = sim.resumeUntilComplete();
        assertEquals("COMPLETED", done.status());
        assertEquals(steps.size(), done.placedBlocks());
        assertTrue(done.worldVerified());
        assertTrue("Full 27-slot chest must never exceed 27 occupied slots after eviction",
                CpuConstructionSimulator.chestUsedSlots(world.containers().get(fullChestAPos)) <= 27);
        for (int i = 0; i < 32; i++) {
            assertFalse("Eviction must not illegally stuff carried materials into a full 27-slot chest",
                    world.containers().get(fullChestAPos).containsKey(thirtyThreeMaterials.get(i)));
        }
    }

    @Test
    public void canopyBottomStairRequiredSupportMonotonicityAndLoadBearingGlassDomeClosure() {
        // Case 15A: Cantilevered porch canopy half=bottom stair with hanging lantern underneath
        // (projects/medieval_house [6, 2, -1] lantern under [6, 3, -1] spruce_stairs[half=bottom]).
        // Canopy stair must NOT be misclassified as FURNISHING, must schedule BEFORE the hanging lantern,
        // while a genuine floor-backed interior chair stair stays FURNISHING, and simulation completes 100%.
        SimPos originA = new SimPos(0, 64, 0);
        SimPos spawnA = new SimPos(2, 64, -5);
        SimPos supplyA = new SimPos(2, 64, -6);
        InMemoryVoxelWorld worldA = new InMemoryVoxelWorld(
                new SimPos(-6, 60, -8), new SimPos(10, 76, 8),
                originA, spawnA, supplyA
        );
        for (int x = -5; x <= 9; x++) {
            for (int z = -7; z <= 7; z++) {
                worldA.setBlock(new SimPos(x, 62, z), SimBlockState.STONE);
                worldA.setBlock(new SimPos(x, 63, z), SimBlockState.GRASS_BLOCK);
            }
        }
        worldA.addSupplyContainer(new SimPos(4, 64, -6), Map.of(
                "minecraft:stone_bricks", 64,
                "minecraft:spruce_planks", 128,
                "minecraft:spruce_stairs", 16,
                "minecraft:lantern", 8,
                "minecraft:dirt", 64
        ));

        SimBlockState stone = SimBlockState.of("minecraft:stone_bricks");
        SimBlockState planks = SimBlockState.of("minecraft:spruce_planks");
        SimBlockState canopyStair = SimBlockState.of("minecraft:spruce_stairs",
                Map.of("facing", "south", "half", "bottom", "shape", "straight"));
        SimBlockState chairStair = SimBlockState.of("minecraft:spruce_stairs",
                Map.of("facing", "north", "half", "bottom", "shape", "straight"));
        SimBlockState hangingLantern = SimBlockState.of("minecraft:lantern",
                Map.of("hanging", "true"));

        Map<SimPos, SimBlockState> canopyPlan = new LinkedHashMap<>();
        // Ground foundation & floor deck (ly=0..1)
        for (int x = 0; x <= 4; x++) {
            for (int z = 0; z <= 3; z++) {
                canopyPlan.put(new SimPos(x, 0, z), stone);
                if (z >= 1 && x >= 1 && x <= 3) {
                    canopyPlan.put(new SimPos(x, 1, z), planks);
                }
            }
        }
        // Front wall at z=0 (ly=1..4) with doorway gap at (2, 1..2, 0)
        for (int x = 0; x <= 4; x++) {
            for (int ly = 1; ly <= 4; ly++) {
                if (x == 2 && (ly == 1 || ly == 2)) {
                    continue;
                }
                canopyPlan.put(new SimPos(x, ly, 0), planks);
            }
        }
        // Cantilevered porch canopy stairs at ly=3, z=-1 (AIR above at ly=4, AIR or hanging lantern below at ly=2!)
        for (int x = 1; x <= 3; x++) {
            canopyPlan.put(new SimPos(x, 3, -1), canopyStair);
        }
        // Hanging lantern directly beneath the center canopy stair (2, 3, -1), with AIR below at (2, 1, -1)
        canopyPlan.put(new SimPos(2, 2, -1), hangingLantern);
        // Genuine floor-backed interior chair stair at (1, 2, 2) sitting on solid planks at (1, 1, 2) with AIR above
        canopyPlan.put(new SimPos(1, 2, 2), chairStair);

        List<PhaseClusterScheduler.SimTarget> rawA = new ArrayList<>(canopyPlan.size());
        int idxA = 0;
        for (Map.Entry<SimPos, SimBlockState> entry : canopyPlan.entrySet()) {
            SimPos lp = entry.getKey();
            rawA.add(new PhaseClusterScheduler.SimTarget(
                    idxA++, lp, originA.offset(lp.x(), lp.y(), lp.z()),
                    entry.getValue(), StepContract.DEFAULT, false
            ));
        }

        List<PhaseClusterScheduler.ScheduledTarget> scheduledA =
                PhaseClusterScheduler.schedule(rawA, Set.of(), List.of(spawnA));
        SimPos canopyWorld = originA.offset(2, 3, -1);
        SimPos lanternWorld = originA.offset(2, 2, -1);
        SimPos chairWorld = originA.offset(1, 2, 2);

        int canopyOrder = -1;
        int lanternOrder = -1;
        BuildPhase canopyPhase = null;
        BuildPhase lanternPhase = null;
        BuildPhase chairPhase = null;
        for (int i = 0; i < scheduledA.size(); i++) {
            PhaseClusterScheduler.ScheduledTarget st = scheduledA.get(i);
            if (st.world().equals(canopyWorld)) {
                canopyOrder = i;
                canopyPhase = st.contract().phase();
            } else if (st.world().equals(lanternWorld)) {
                lanternOrder = i;
                lanternPhase = st.contract().phase();
            } else if (st.world().equals(chairWorld)) {
                chairPhase = st.contract().phase();
            }
        }
        assertNotNull(canopyPhase);
        assertNotNull(lanternPhase);
        assertNotNull(chairPhase);
        assertFalse("Cantilevered porch canopy stair over hanging lantern must not classify as FURNISHING",
                canopyPhase == BuildPhase.FURNISHING);
        assertEquals("Floor-backed interior chair stair must remain FURNISHING",
                BuildPhase.FURNISHING, chairPhase);
        assertTrue("Canopy stair must schedule in same or earlier phase than hanging lantern",
                canopyPhase.ordinal() <= lanternPhase.ordinal());
        assertTrue("Canopy stair must schedule strictly before its hanging lantern: canopy="
                        + canopyOrder + " lantern=" + lanternOrder,
                canopyOrder >= 0 && canopyOrder < lanternOrder);

        // Also verify global required-support phase monotonicity when lantern has an explicit early STRUCTURE contract
        // while its canopy stair ceiling is explicitly ROOF.
        List<PhaseClusterScheduler.SimTarget> adversarialA = new ArrayList<>(rawA.size());
        for (PhaseClusterScheduler.SimTarget t : rawA) {
            if (t.world().equals(canopyWorld)) {
                adversarialA.add(new PhaseClusterScheduler.SimTarget(
                        t.index(), t.local(), t.world(), t.state(),
                        new StepContract(BuildPhase.ROOF, null, false), true));
            } else if (t.world().equals(lanternWorld)) {
                adversarialA.add(new PhaseClusterScheduler.SimTarget(
                        t.index(), t.local(), t.world(), t.state(),
                        new StepContract(BuildPhase.STRUCTURE, null, false), true));
            } else {
                adversarialA.add(t);
            }
        }
        List<PhaseClusterScheduler.ScheduledTarget> advScheduled =
                PhaseClusterScheduler.schedule(adversarialA, Set.of(), List.of(spawnA));
        int advCanopy = -1, advLantern = -1;
        for (int i = 0; i < advScheduled.size(); i++) {
            if (advScheduled.get(i).world().equals(canopyWorld)) advCanopy = i;
            if (advScheduled.get(i).world().equals(lanternWorld)) advLantern = i;
        }
        assertTrue("Required-support monotonicity must keep ROOF canopy stair before hanging lantern",
                advCanopy >= 0 && advCanopy < advLantern);

        CpuConstructionSimulator simA = new CpuConstructionSimulator(worldA, scheduledA, Set.of(), true);
        CpuConstructionSimulator.SimulationMetrics metricsA = simA.runUntilBlockedOrComplete();
        assertEquals("pauseReason=" + metricsA.pauseReason() + " blocked=" + metricsA.blockedTarget(),
                "COMPLETED", metricsA.status());
        assertEquals(rawA.size(), metricsA.placedBlocks());
        assertEquals(0, metricsA.activeScaffoldsRemaining());
        assertEquals(0, metricsA.llmRescueTurns());
        assertEquals("minecraft:spruce_stairs", worldA.getBlock(canopyWorld).id());
        assertEquals("minecraft:lantern", worldA.getBlock(lanternWorld).id());
        assertEquals("true", worldA.getBlock(lanternWorld).properties().get("hanging"));
        assertTrue(metricsA.worldVerified());

        // Case 15B: Copper-and-glass dome where ROOF copper ribs rest ONLY on minecraft:glass panels
        // (projects/grain_tower [4, 22, 5] waxed_weathered_cut_copper over curved glass dome panels).
        // Load-bearing glass panels must be promoted out of FURNISHING and the dome must complete 100%.
        SimPos originB = new SimPos(0, 64, 0);
        SimPos spawnB = new SimPos(3, 64, -5);
        SimPos supplyB = new SimPos(3, 64, -6);
        InMemoryVoxelWorld worldB = new InMemoryVoxelWorld(
                new SimPos(-6, 60, -8), new SimPos(12, 78, 12),
                originB, spawnB, supplyB
        );
        for (int x = -5; x <= 11; x++) {
            for (int z = -7; z <= 11; z++) {
                worldB.setBlock(new SimPos(x, 62, z), SimBlockState.STONE);
                worldB.setBlock(new SimPos(x, 63, z), SimBlockState.GRASS_BLOCK);
            }
        }
        worldB.addSupplyContainer(new SimPos(5, 64, -6), Map.of(
                "minecraft:stone_bricks", 64,
                "minecraft:glass", 128,
                "minecraft:waxed_weathered_cut_copper", 64,
                "minecraft:dirt", 64
        ));

        SimBlockState glass = SimBlockState.of("minecraft:glass");
        SimBlockState cutCopper = SimBlockState.of("minecraft:waxed_weathered_cut_copper");
        List<PhaseClusterScheduler.SimTarget> rawB = new ArrayList<>();
        int idxB = 0;
        // Grounded stone base ring at ly=0 (perimeter x=0..6, z=0..6, with level doorway at (3, 0..1, 0))
        for (int x = 0; x <= 6; x++) {
            for (int z = 0; z <= 6; z++) {
                if ((x == 0 || x == 6 || z == 0 || z == 6) && !(x == 3 && z == 0)) {
                    SimPos lp = new SimPos(x, 0, z);
                    rawB.add(new PhaseClusterScheduler.SimTarget(
                            idxB++, lp, originB.offset(x, 0, z), stone, StepContract.DEFAULT, false));
                }
            }
        }
        // Lower glass dome wall at ly=1 (perimeter x=0..6, z=0..6, leaving a walk-through entry at (3, 1, 0))
        for (int x = 0; x <= 6; x++) {
            for (int z = 0; z <= 6; z++) {
                if ((x == 0 || x == 6 || z == 0 || z == 6) && !(x == 3 && z == 0)) {
                    SimPos lp = new SimPos(x, 1, z);
                    rawB.add(new PhaseClusterScheduler.SimTarget(
                            idxB++, lp, originB.offset(x, 1, z), glass, StepContract.DEFAULT, false));
                }
            }
        }
        // Curved inward glass dome tier at ly=2 (perimeter x=1..5, z=1..5 -> stepped inward over air,
        // connected only via glass bridges at ly=1 to the outer glass wall, leaving entry headroom at (3, 1, 1))
        for (int x = 1; x <= 5; x++) {
            for (int z = 1; z <= 5; z++) {
                if (x == 1 || x == 5 || z == 1 || z == 5) {
                    SimPos lp = new SimPos(x, 2, z);
                    rawB.add(new PhaseClusterScheduler.SimTarget(
                            idxB++, lp, originB.offset(x, 2, z), glass, StepContract.DEFAULT, false));
                }
            }
        }
        // Connect stepped ly=2 glass ring horizontally at ly=1 on 3 sides (east, west, south)
        for (SimPos bridge : List.of(
                new SimPos(3, 1, 5), new SimPos(1, 1, 3), new SimPos(5, 1, 3))) {
            rawB.add(new PhaseClusterScheduler.SimTarget(
                    idxB++, bridge, originB.offset(bridge.x(), bridge.y(), bridge.z()),
                    glass, StepContract.DEFAULT, false));
        }
        // ROOF copper ribs at ly=3 resting EXCLUSIVELY on the ly=2 glass dome panels!
        List<SimPos> copperRibWorlds = new ArrayList<>();
        for (int x = 1; x <= 5; x++) {
            for (int z = 1; z <= 5; z++) {
                if (x == 1 || x == 5 || z == 1 || z == 5) {
                    SimPos lp = new SimPos(x, 3, z);
                    SimPos wp = originB.offset(x, 3, z);
                    copperRibWorlds.add(wp);
                    rawB.add(new PhaseClusterScheduler.SimTarget(
                            idxB++, lp, wp, cutCopper,
                            new StepContract(BuildPhase.ROOF, null, false), true));
                }
            }
        }

        List<PhaseClusterScheduler.ScheduledTarget> scheduledB =
                PhaseClusterScheduler.schedule(rawB, Set.of(), List.of(spawnB));
        int promotedGlassCount = 0;
        Map<SimPos, Integer> orderB = new LinkedHashMap<>();
        for (int i = 0; i < scheduledB.size(); i++) {
            PhaseClusterScheduler.ScheduledTarget st = scheduledB.get(i);
            orderB.put(st.world(), i);
            if ("minecraft:glass".equals(st.state().id()) && st.contract().phase() != BuildPhase.FURNISHING) {
                assertFalse("Promoted load-bearing glass must not defer on shortage",
                        st.contract().deferOnShortage());
                promotedGlassCount++;
            }
        }
        assertTrue("Load-bearing glass dome panels under ROOF copper ribs must be promoted out of FURNISHING",
                promotedGlassCount >= copperRibWorlds.size());
        for (SimPos ribPos : copperRibWorlds) {
            Integer ribIdx = orderB.get(ribPos);
            Integer glassBelowIdx = orderB.get(ribPos.below());
            assertNotNull(ribIdx);
            assertNotNull(glassBelowIdx);
            assertTrue("Supporting glass panel below " + ribPos + " must schedule before copper rib",
                    glassBelowIdx < ribIdx);
        }

        CpuConstructionSimulator simB = new CpuConstructionSimulator(worldB, scheduledB, Set.of(), true);
        CpuConstructionSimulator.SimulationMetrics metricsB = simB.runUntilBlockedOrComplete();
        assertEquals("pauseReason=" + metricsB.pauseReason() + " blocked=" + metricsB.blockedTarget(),
                "COMPLETED", metricsB.status());
        assertEquals(rawB.size(), metricsB.placedBlocks());
        assertEquals(0, metricsB.activeScaffoldsRemaining());
        assertEquals(0, metricsB.llmRescueTurns());
        assertTrue(metricsB.worldVerified());
    }

    private static JsonArray intTriple(int x, int y, int z) {
        JsonArray arr = new JsonArray();
        arr.add(x);
        arr.add(y);
        arr.add(z);
        return arr;
    }
}
