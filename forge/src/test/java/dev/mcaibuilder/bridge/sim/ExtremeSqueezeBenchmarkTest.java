package dev.mcaibuilder.bridge.sim;

import dev.mcaibuilder.bridge.contracts.BuildPhase;
import dev.mcaibuilder.bridge.contracts.StepContract;
import org.junit.Test;

import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.PriorityQueue;
import java.util.Random;
import java.util.Set;
import java.util.concurrent.atomic.AtomicBoolean;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

/**
 * V1.2 Extreme Algorithmic Squeeze microbenchmark and parity suite covering:
 * 1. O(1) stamp-reset ThreadLocal A* &amp; LocalDistanceField throughput, parity, and re-entrancy;
 * 2. 2D any-angle swept-footprint sprint corridor string-pulling, 1-block porch vs 4-block cliff, and multi-Y stairs;
 * 3. VoxelReach analytical back-face culling + 3D DDA throughput, 1,000/1,000 parity, and hub-stance co-reachability;
 * 4. CpuConstructionSimulator hub-stance set-cover &amp; multi-chest Nearest-Neighbor TSP tour verification.
 */
public class ExtremeSqueezeBenchmarkTest {
    private static final SimBlockState STONE = SimBlockState.STONE;
    private static final SimBlockState SLAB = SimBlockState.of("minecraft:stone_slab", Map.of("type", "bottom"));
    private static final SimBlockState STAIR_E = SimBlockState.of("minecraft:stone_stairs",
            Map.of("half", "bottom", "facing", "east", "shape", "straight"));
    private static final SimBlockState STAIR_W = SimBlockState.of("minecraft:stone_stairs",
            Map.of("half", "bottom", "facing", "west", "shape", "straight"));
    private static final SimBlockState DOOR_LO = SimBlockState.of("minecraft:oak_door",
            Map.of("half", "lower", "open", "false", "facing", "east", "hinge", "left"));
    private static final SimBlockState DOOR_HI = SimBlockState.of("minecraft:oak_door",
            Map.of("half", "upper", "open", "false", "facing", "east", "hinge", "left"));
    private static final SimFace[] CLICK_ORDER = {
            SimFace.UP, SimFace.NORTH, SimFace.SOUTH, SimFace.WEST, SimFace.EAST, SimFace.DOWN
    };
    private static final double EPS = 1e-6;

    @Test
    public void stampResetPathfinderAndDistanceFieldThroughputParityAndReentrancy() {
        InMemoryVoxelWorld world = new InMemoryVoxelWorld(
                p(-10, -4, -6), p(18, 16, 14), SimPos.ZERO, SimPos.ZERO, SimPos.ZERO);
        for (int y : new int[]{0, 4, 8}) {
            fillFloor(world, 0, 12, y, 0, 10);
            for (int z = 1; z <= 9; z++) {
                world.setBlock(p(6, y + 1, z), z == 5 ? DOOR_LO : STONE);
                world.setBlock(p(6, y + 2, z), z == 5 ? DOOR_HI : STONE);
            }
        }
        for (int i = 0; i <= 4; i++) {
            world.setBlock(p(1 + i, i, -1), i == 0 ? STONE : STAIR_E);
            world.setBlock(p(1 + i, i + 4, 11), i == 0 ? STONE : STAIR_E);
        }
        for (int x = 2; x <= 4; x++) {
            world.setBlock(p(x, 0, 4), SLAB);
        }
        world.setBlock(p(3, 1, 6), STONE);

        List<SimPos> standable = new ArrayList<>();
        for (int y = 1; y <= 9; y++) {
            for (int x = 0; x <= 12; x++) {
                for (int z = -1; z <= 11; z++) {
                    SimPos pos = p(x, y, z);
                    if (world.canStand(pos)) {
                        standable.add(pos);
                    }
                }
            }
        }

        Random rng = new Random(20261227L);
        List<SimPos[]> queries = new ArrayList<>(500);
        for (int i = 0; i < 500; i++) {
            queries.add(new SimPos[]{
                    standable.get(rng.nextInt(standable.size())),
                    standable.get(rng.nextInt(standable.size()))
            });
        }

        // 1. Verify 100% reachability & optimal-cost parity on first 100 queries against independent Dijkstra.
        int parityChecked = 0;
        int parityReachable = 0;
        for (int i = 0; i < 100; i++) {
            SimPos s = queries.get(i)[0];
            SimPos g = queries.get(i)[1];
            double expected = referenceDijkstraCost(world, s, g);
            VoxelPathfinder.PathResult actual = VoxelPathfinder.findPath(world, s, g);
            assertEquals("Reachability mismatch at query " + i + " " + s + "->" + g,
                    Double.isFinite(expected), actual.reachable());
            if (actual.reachable()) {
                assertEquals("Optimal cost mismatch at query " + i,
                        expected, verifiedSearchCost(world, actual.waypoints(), s, g), 1e-5);
                parityReachable++;
            }
            parityChecked++;
        }
        assertEquals(100, parityChecked);
        assertTrue("Expected >= 80 reachable parity queries, got " + parityReachable, parityReachable >= 80);

        // 2. Verify re-entrancy safety (nested findPath inside VoxelWorldView callback must not corrupt outer scratch).
        AtomicBoolean triggeredNested = new AtomicBoolean(false);
        SimPos outerStart = p(1, 1, 0);
        SimPos outerGoal = p(10, 9, 9);
        SimPos innerStart = p(2, 5, 2);
        SimPos innerGoal = p(10, 5, 8);
        VoxelPathfinder.PathResult expectedOuter = VoxelPathfinder.findPath(world, outerStart, outerGoal);
        VoxelPathfinder.PathResult expectedInner = VoxelPathfinder.findPath(world, innerStart, innerGoal);
        assertTrue(expectedOuter.reachable());
        assertTrue(expectedInner.reachable());

        VoxelWorldView reentrantView = new VoxelWorldView() {
            @Override public boolean inBounds(SimPos pos) { return world.inBounds(pos); }
            @Override public boolean canTravelAt(SimPos pos) { return world.canTravelAt(pos); }
            @Override public boolean canBuildAt(SimPos pos) { return world.canBuildAt(pos); }
            @Override public SimBlockState getBlock(SimPos pos) { return world.getBlock(pos); }
            @Override public boolean isProtectedFacility(SimPos pos) { return world.isProtectedFacility(pos); }

            @Override
            public boolean canTraverse(SimPos feet) {
                if (triggeredNested.compareAndSet(false, true)) {
                    VoxelPathfinder.PathResult nested = VoxelPathfinder.findPath(world, innerStart, innerGoal);
                    assertTrue(nested.reachable());
                    assertEquals(expectedInner.distance(), nested.distance(), EPS);
                }
                return world.canTraverse(feet);
            }
        };
        VoxelPathfinder.PathResult actualOuter = VoxelPathfinder.findPath(reentrantView, outerStart, outerGoal);
        assertTrue(triggeredNested.get());
        assertTrue(actualOuter.reachable());
        assertEquals(expectedOuter.distance(), actualOuter.distance(), EPS);

        // 3. Warmup + benchmark 500 A* path queries and 200 LocalDistanceField queries.
        for (int i = 0; i < 100; i++) {
            VoxelPathfinder.findPath(world, queries.get(i)[0], queries.get(i)[1]);
        }
        for (int i = 0; i < 40; i++) {
            VoxelPathfinder.computeLocalDistanceField(world, standable.get(i % standable.size()), 14, 36, 1024);
        }

        int astarReachable = 0;
        long tAstar0 = System.nanoTime();
        for (SimPos[] q : queries) {
            if (VoxelPathfinder.findPath(world, q[0], q[1]).reachable()) {
                astarReachable++;
            }
        }
        long astarNanos = System.nanoTime() - tAstar0;
        double astarMs = astarNanos / 1_000_000.0;
        double astarQps = 500.0 * 1e9 / Math.max(1L, astarNanos);

        int totalFieldNodes = 0;
        long tField0 = System.nanoTime();
        for (int i = 0; i < 200; i++) {
            SimPos origin = standable.get((i * 7) % standable.size());
            VoxelPathfinder.LocalDistanceField field =
                    VoxelPathfinder.computeLocalDistanceField(world, origin, 14, 36, 1024);
            totalFieldNodes += field.reachableCount();
        }
        long fieldNanos = System.nanoTime() - tField0;
        double fieldMs = fieldNanos / 1_000_000.0;
        double fieldQps = 200.0 * 1e9 / Math.max(1L, fieldNanos);

        assertTrue(astarReachable > 300);
        assertTrue(totalFieldNodes > 2000);
        System.out.printf(
                "EXTREME_ASTAR_BENCH: 500 queries (%d reachable) in %.3f ms (%.0f queries/s); "
                        + "200 LocalDistanceField queries (%d total nodes) in %.3f ms (%.0f fields/s)%n",
                astarReachable, astarMs, astarQps, totalFieldNodes, fieldMs, fieldQps);
    }

    @Test
    public void diagonalAnyAngleCorridorPorchStepVsCliffAndMultiYStairs() {
        // 1. 20x20 flat courtyard: diagonal (2,1,2) -> (18,1,16) collapses to sprint cruise + braking waypoint.
        InMemoryVoxelWorld courtyard = new InMemoryVoxelWorld(
                p(-2, -6, -2), p(24, 12, 24), SimPos.ZERO, SimPos.ZERO, SimPos.ZERO);
        fillFloor(courtyard, 0, 20, 0, 0, 20);

        VoxelPathfinder.PathResult rawDiag = VoxelPathfinder.findPath(courtyard, p(2, 1, 2), p(18, 1, 16));
        assertTrue(rawDiag.reachable());
        assertEquals(30, rawDiag.steps());

        List<VoxelPathfinder.CorridorWaypoint> diagCorridor =
                VoxelPathfinder.buildSprintCorridor(courtyard, rawDiag.waypoints());
        System.out.printf("EXTREME_DIAGONAL_CORRIDOR: raw=%d nodes -> collapsed=%d waypoints: %s%n",
                rawDiag.waypoints().size(), diagCorridor.size(), diagCorridor);

        assertEquals(p(2, 1, 2), diagCorridor.get(0).pos());
        assertEquals(p(18, 1, 16), diagCorridor.get(diagCorridor.size() - 1).pos());
        assertTrue("Diagonal 20x20 corridor should collapse to <= 3 waypoints, got " + diagCorridor,
                diagCorridor.size() <= 3);
        assertTrue("Diagonal courtyard must have a sprintSafe cruise segment with recommendedSpeed >= 1.45",
                diagCorridor.stream().anyMatch(w -> w.sprintSafe() && w.recommendedSpeed() >= 1.45));
        assertFalse("Final arrival waypoint must brake cleanly (sprintSafe=false)",
                diagCorridor.get(diagCorridor.size() - 1).sprintSafe());

        // 2. 1-block porch step alongside a flat walkway MUST stay sprintSafe=true;
        //    a 4-block unguarded cliff drop alongside the same walkway MUST set sprintSafe=false.
        InMemoryVoxelWorld porchWorld = new InMemoryVoxelWorld(
                p(-2, -8, -4), p(20, 10, 8), SimPos.ZERO, SimPos.ZERO, SimPos.ZERO);
        fillFloor(porchWorld, 0, 16, 0, 0, 4);
        // 1-block porch step at z=-1 (floor at y=-1 -> 1-block step down from y=0)
        fillFloor(porchWorld, 0, 16, -1, -1, -1);

        List<SimPos> edgeRun = new ArrayList<>();
        for (int x = 1; x <= 14; x++) {
            edgeRun.add(p(x, 1, 0));
        }
        List<VoxelPathfinder.CorridorWaypoint> porchCorridor =
                VoxelPathfinder.buildSprintCorridor(porchWorld, edgeRun);
        assertTrue("1-block porch step next to corridor must remain sprintSafe=true: " + porchCorridor,
                porchCorridor.stream().anyMatch(w -> w.sprintSafe() && w.recommendedSpeed() >= 1.45));

        // Now carve a 4-block unguarded cliff drop at z=-1 (y=0, -1, -2, -3 air; floor at y=-5)
        for (int x = 0; x <= 16; x++) {
            for (int y = -4; y <= 0; y++) {
                porchWorld.setBlock(p(x, y, -1), SimBlockState.AIR);
            }
            porchWorld.setBlock(p(x, -5, -1), STONE);
        }
        List<VoxelPathfinder.CorridorWaypoint> cliffCorridor =
                VoxelPathfinder.buildSprintCorridor(porchWorld, edgeRun);
        assertTrue("4-block unguarded cliff drop next to corridor must disable sprintSafe: " + cliffCorridor,
                cliffCorridor.stream().noneMatch(VoxelPathfinder.CorridorWaypoint::sprintSafe));

        // 3. Multi-Y path: stairs UP -> 10-block flat deck -> stairs DOWN must still sprint on the flat middle deck.
        InMemoryVoxelWorld stairWorld = new InMemoryVoxelWorld(
                p(-2, -2, -2), p(24, 10, 6), SimPos.ZERO, SimPos.ZERO, SimPos.ZERO);
        fillFloor(stairWorld, 0, 2, 0, 0, 4);
        // Ascending stairs at x=3 (y=1), x=4 (y=2), flat deck x=5..15 at y=2 (stand at y=3), descending stairs x=16..17
        for (int z = 0; z <= 4; z++) {
            stairWorld.setBlock(p(3, 0, z), STONE);
            stairWorld.setBlock(p(3, 1, z), STAIR_E);
            stairWorld.setBlock(p(4, 1, z), STONE);
            stairWorld.setBlock(p(4, 2, z), STAIR_E);
            for (int x = 5; x <= 15; x++) {
                stairWorld.setBlock(p(x, 2, z), STONE);
            }
            stairWorld.setBlock(p(16, 1, z), STONE);
            stairWorld.setBlock(p(16, 2, z), STAIR_W);
            stairWorld.setBlock(p(17, 0, z), STONE);
            stairWorld.setBlock(p(17, 1, z), STAIR_W);
            stairWorld.setBlock(p(18, 0, z), STONE);
            stairWorld.setBlock(p(19, 0, z), STONE);
        }
        VoxelPathfinder.PathResult stairPath = VoxelPathfinder.findPath(stairWorld, p(1, 1, 2), p(19, 1, 2));
        assertTrue(stairPath.reachable());
        List<VoxelPathfinder.CorridorWaypoint> stairCorridor =
                VoxelPathfinder.buildSprintCorridor(stairWorld, stairPath.waypoints());
        assertTrue("Flat deck between ascending and descending stairs must enable sprinting: " + stairCorridor,
                stairCorridor.stream().anyMatch(w -> w.sprintSafe() && w.recommendedSpeed() >= 1.45 && w.pos().y() == 3));
        assertFalse("Must brake before descending stairs at x=15",
                stairCorridor.stream().anyMatch(w -> w.pos().equals(p(15, 3, 2)) && w.sprintSafe()));
    }

    @Test
    public void voxelReachBackFaceCullingParityThroughputAndHubStanceScoring() {
        InMemoryVoxelWorld world = new InMemoryVoxelWorld(
                p(-12, -4, -12), p(12, 14, 12), SimPos.ZERO, SimPos.ZERO, SimPos.ZERO);
        fillFloor(world, -12, 12, 0, -12, 12);
        world.setBlock(p(1, 0, 4), SLAB);
        world.setBlock(p(1, 1, 2), STONE);
        world.setBlock(p(1, 2, 2), STONE);
        world.setBlock(p(1, 3, 2), SimBlockState.of("minecraft:oak_fence"));
        world.setBlock(p(-3, 1, -3), STONE);
        world.setBlock(p(4, 0, 3), SimBlockState.of("minecraft:water"));
        world.setBlock(p(-1, 1, 1), DOOR_LO);
        world.setBlock(p(-1, 2, 1), DOOR_HI);
        world.markProtected(p(-3, 1, -3));

        List<SimBlockState> materials = List.of(
                STONE,
                STAIR_E,
                SLAB,
                DOOR_LO,
                SimBlockState.of("minecraft:torch"),
                SimBlockState.of("minecraft:lantern", Map.of("hanging", "true")),
                SimBlockState.of("minecraft:wall_torch", Map.of("facing", "north")),
                SimBlockState.of("minecraft:spruce_trapdoor", Map.of("facing", "south", "half", "bottom", "open", "false"))
        );

        record Query(SimPos stance, SimPos target, SimBlockState state, boolean replica) {}
        List<Query> queries = new ArrayList<>(1000);
        Random rng = new Random(99173L);
        for (int i = 0; i < 1000; i++) {
            int r = i < 650 ? 4 : 9;
            SimPos target = p(rng.nextInt(7) - 3, 1 + rng.nextInt(4), rng.nextInt(7) - 3);
            SimPos stance = target.offset(rng.nextInt(2 * r + 1) - r, 1 - target.y(), rng.nextInt(2 * r + 1) - r);
            queries.add(new Query(stance, target, materials.get(rng.nextInt(materials.size())), (i & 1) == 0));
        }

        // 1. 1,000/1,000 exact aim parity against unculled exhaustive face loop + independent triple-loop raycast check.
        int placedCount = 0;
        int rayParityHits = 0;
        for (int i = 0; i < queries.size(); i++) {
            Query q = queries.get(i);
            VoxelReach.AimHit expected = bruteForceReferenceAim(world, q.target, q.state, q.replica, q.stance);
            VoxelReach.AimHit actual = VoxelReach.choosePlacementAim(world, q.target, q.state, q.replica, q.stance);
            assertEquals("Aim parity mismatch at query #" + i + " " + q, expected, actual);
            if (actual != null) {
                placedCount++;
                // Independently verify unculled triple-loop raycast hits the exact same clicked block.
                SimVec3 eye = world.standPoint(q.stance).add(0.0, VoxelReach.EYE_HEIGHT, 0.0);
                SimVec3 hitLoc = actual.hitLocation();
                SimVec3 probeEnd = new SimVec3(
                        hitLoc.x() + (hitLoc.x() - eye.x()) * 1e-3,
                        hitLoc.y() + (hitLoc.y() - eye.y()) * 1e-3,
                        hitLoc.z() + (hitLoc.z() - eye.z()) * 1e-3
                );
                SimPos firstHit = referenceTripleLoopFirstHit(world, eye, probeEnd);
                assertEquals("Independent triple-loop raycast mismatch at query #" + i, actual.clicked(), firstHit);
                rayParityHits++;
            }
        }
        assertEquals(placedCount, rayParityHits);
        assertTrue("Fixture must exercise >= 50 reachable placements, got " + placedCount, placedCount >= 50);

        // 2. 50,000-query throughput benchmark (after warmup).
        int sink = 0;
        for (int r = 0; r < 10; r++) {
            for (Query q : queries) {
                if (VoxelReach.choosePlacementAim(world, q.target, q.state, q.replica, q.stance) != null) {
                    sink++;
                }
            }
        }
        long t0 = System.nanoTime();
        for (int r = 0; r < 50; r++) {
            for (Query q : queries) {
                if (VoxelReach.choosePlacementAim(world, q.target, q.state, q.replica, q.stance) != null) {
                    sink++;
                }
            }
        }
        long elapsedNanos = System.nanoTime() - t0;
        double elapsedMs = elapsedNanos / 1_000_000.0;
        double qps = 50_000.0 * 1e9 / Math.max(1L, elapsedNanos);
        assertTrue(sink > 0);
        System.out.printf("EXTREME_REACH_BENCH: 50,000 queries (%d/1000 parity matched) in %.3f ms (%.0f queries/s)%n",
                placedCount, elapsedMs, qps);

        // 3. Hub-stance countCoReachableTargets preference test.
        InMemoryVoxelWorld hubWorld = new InMemoryVoxelWorld(
                p(-2, 0, -2), p(16, 8, 12), SimPos.ZERO, SimPos.ZERO, SimPos.ZERO);
        fillFloor(hubWorld, 0, 14, 0, 0, 10);
        List<SimPos> wallTargets = new ArrayList<>();
        for (int x = 3; x <= 11; x++) {
            wallTargets.add(p(x, 1, 2)); // All air cells resting on solid floor at y=0
        }
        // Central hub stance at (7, 1, 4) covers nearly the entire wall (x=3..11),
        // whereas corner stance at (2, 1, 5) only reaches the far-left end!
        int hubCount = VoxelReach.countCoReachableTargets(hubWorld, p(7, 1, 4), wallTargets, 24);
        int cornerCount = VoxelReach.countCoReachableTargets(hubWorld, p(2, 1, 5), wallTargets, 24);
        assertTrue("Central hub stance (" + hubCount + ") must outscore corner stance (" + cornerCount + ")",
                hubCount > cornerCount && hubCount >= 7);
        // Verify worker-occupied cell is excluded from co-reachable count.
        List<SimPos> selfOccupied = List.of(p(7, 1, 4), p(7, 2, 4), p(7, 1, 2));
        assertEquals(1, VoxelReach.countCoReachableTargets(hubWorld, p(7, 1, 4), selfOccupied, 24));
        // Verify floating target with zero adjacent solid supports returns 0.
        assertEquals(0, VoxelReach.countCoReachableTargets(hubWorld, p(7, 1, 4), List.of(p(7, 4, 4)), 24));
    }

    @Test
    public void multiChestNearestNeighborTspAndHubStanceEndToEndSimulation() {
        // 1. Direct Nearest-Neighbor TSP chest sweep test.
        SimPos start = p(0, 64, 0);
        List<SimPos> unsorted = List.of(p(14, 64, 0), p(2, 64, 0), p(10, 64, 0), p(6, 64, 0));
        List<SimPos> ordered = CpuConstructionSimulator.orderChestsNearestNeighbor(start, unsorted);
        assertEquals(List.of(p(2, 64, 0), p(6, 64, 0), p(10, 64, 0), p(14, 64, 0)), ordered);

        double rawTourDist = tourLength(start, unsorted);
        double nnTourDist = tourLength(start, ordered);
        assertTrue("Nearest-neighbor chest sweep (" + nnTourDist + ") must be strictly shorter than raw order ("
                + rawTourDist + ")", nnTourDist < rawTourDist * 0.5);

        // 2. End-to-end survival construction with 4 chests registered in zigzag order & hub-friendly 10x4x2 hall.
        SimPos origin = p(0, 64, 0);
        SimPos spawn = p(0, 64, -5);
        InMemoryVoxelWorld world = new InMemoryVoxelWorld(
                p(-14, 60, -14), p(20, 78, 14), origin, spawn, spawn);
        for (int x = -12; x <= 18; x++) {
            for (int z = -12; z <= 12; z++) {
                world.setBlock(p(x, 62, z), STONE);
                world.setBlock(p(x, 63, z), SimBlockState.GRASS_BLOCK);
            }
        }
        // Register 4 chests intentionally out of geographic order so NN-TSP must reorder them.
        world.addSupplyContainer(p(12, 64, -6), Map.of("minecraft:spruce_planks", 128));
        world.addSupplyContainer(p(2, 64, -6), Map.of("minecraft:stone_bricks", 128, "minecraft:dirt", 32));
        world.addSupplyContainer(p(9, 64, -6), Map.of("minecraft:oak_planks", 128));
        world.addSupplyContainer(p(5, 64, -6), Map.of("minecraft:cobblestone", 128));

        Map<SimPos, SimBlockState> plan = new LinkedHashMap<>();
        for (int x = 0; x < 10; x++) {
            for (int z = 0; z < 4; z++) {
                plan.put(p(x, 0, z), SimBlockState.of((x & 1) == 0 ? "minecraft:stone_bricks" : "minecraft:cobblestone"));
            }
        }
        for (int x = 0; x < 10; x++) {
            for (int ly = 1; ly <= 2; ly++) {
                plan.put(p(x, ly, 3), SimBlockState.of(ly == 1 ? "minecraft:oak_planks" : "minecraft:spruce_planks"));
            }
        }
        List<PhaseClusterScheduler.SimTarget> raw = new ArrayList<>(plan.size());
        int idx = 0;
        for (Map.Entry<SimPos, SimBlockState> e : plan.entrySet()) {
            SimPos lp = e.getKey();
            raw.add(new PhaseClusterScheduler.SimTarget(
                    idx++, lp, origin.offset(lp.x(), lp.y(), lp.z()), e.getValue(), StepContract.DEFAULT, false));
        }
        List<PhaseClusterScheduler.ScheduledTarget> scheduled =
                PhaseClusterScheduler.schedule(raw, Set.of(), List.of(spawn));

        CpuConstructionSimulator sim = new CpuConstructionSimulator(world, scheduled, Set.of(), true);
        CpuConstructionSimulator.SimulationMetrics m = sim.runUntilBlockedOrComplete();
        assertEquals("COMPLETED", m.status());
        assertEquals(raw.size(), m.placedBlocks());
        assertEquals(0, m.activeScaffoldsRemaining());
        assertEquals(0, m.llmRescueTurns());
        assertTrue(m.worldVerified());
        assertEquals(1, m.supplyTrips());
        System.out.printf("EXTREME_SIM_BENCH: %d blocks, supplyTrips=%d, travel=%.2f, elapsed=%d ms%n",
                m.placedBlocks(), m.supplyTrips(), m.totalTravelDistance(), m.elapsedMillis());
    }

    private static double tourLength(SimPos start, List<SimPos> pts) {
        double sum = 0.0;
        SimPos cur = start;
        for (SimPos pt : pts) {
            sum += Math.sqrt(cur.distSqr(pt));
            cur = pt;
        }
        return sum;
    }

    private static void fillFloor(InMemoryVoxelWorld world, int minX, int maxX, int y, int minZ, int maxZ) {
        for (int z = minZ; z <= maxZ; z++) {
            for (int x = minX; x <= maxX; x++) {
                world.setBlock(p(x, y, z), STONE);
            }
        }
    }

    private static SimPos p(int x, int y, int z) {
        return new SimPos(x, y, z);
    }

    private record NodeCost(SimPos pos, double cost) {}

    private static double referenceDijkstraCost(VoxelWorldView world, SimPos start, SimPos goal) {
        if (start.equals(goal)) {
            return (world.canStand(goal) || world.canTraverse(goal)) ? 0.0 : Double.POSITIVE_INFINITY;
        }
        if (!world.canStand(goal)) {
            return Double.POSITIVE_INFINITY;
        }
        PriorityQueue<NodeCost> pq = new PriorityQueue<>(Comparator.comparingDouble(NodeCost::cost));
        Map<SimPos, Double> best = new HashMap<>();
        best.put(start, 0.0);
        pq.add(new NodeCost(start, 0.0));
        while (!pq.isEmpty()) {
            NodeCost cur = pq.remove();
            if (cur.cost > best.get(cur.pos) + EPS) {
                continue;
            }
            if (cur.pos.equals(goal)) {
                return cur.cost;
            }
            for (SimFace dir : SimFace.HORIZONTAL) {
                SimPos next = referenceStep(world, cur.pos, dir, goal);
                if (next == null) {
                    continue;
                }
                double dy = world.standY(next) - world.standY(cur.pos);
                double penalty = dy < -1.1 ? (-dy - 1.0) * 1.35
                        : (dy > 0.6 && !world.getBlock(next.below()).hasStepTreadForStep(dir.stepX(), dir.stepZ()) ? 0.2 : 0.0);
                double nextCost = cur.cost + Math.sqrt(1.0 + dy * dy) + penalty;
                if (nextCost + EPS < best.getOrDefault(next, Double.POSITIVE_INFINITY)) {
                    best.put(next, nextCost);
                    pq.add(new NodeCost(next, nextCost));
                }
            }
        }
        return Double.POSITIVE_INFINITY;
    }

    private static SimPos referenceStep(VoxelWorldView world, SimPos from, SimFace dir, SimPos goal) {
        SimPos flat = from.relative(dir);
        double y = world.standY(from);
        boolean jumpHead = world.isPassable(from.above(2));
        if (flat.equals(goal) ? world.canStand(flat) : world.canTraverse(flat)) {
            double rise = world.standY(flat) - y;
            if (Math.abs(rise) <= 1.001 && (rise <= 0.501 || jumpHead)) {
                return flat;
            }
        }
        SimPos up = flat.above();
        if (up.equals(goal) ? world.canStand(up) : world.canTraverse(up)) {
            double rise = world.standY(up) - y;
            if (rise >= -0.5 && rise <= 1.001
                    && (jumpHead || world.getBlock(flat).hasStepTreadForStep(dir.stepX(), dir.stepZ()))) {
                return up;
            }
        }
        if (!world.isTraversableFoot(flat)) {
            return null;
        }
        int maxDrop = world.isTraversableFoot(up) ? 3
                : (world.getBlock(from.below()).hasStepTreadForStep(-dir.stepX(), -dir.stepZ()) ? 1 : 0);
        for (int d = 1; d <= maxDrop; d++) {
            SimPos cand = flat.below(d);
            if (!world.inBounds(cand)) {
                return null;
            }
            if (cand.equals(goal) ? world.canStand(cand) : world.canTraverse(cand)) {
                return y - world.standY(cand) <= 3.5 ? cand : null;
            }
            if (!world.isTraversableFoot(cand)) {
                return null;
            }
        }
        return null;
    }

    private static double verifiedSearchCost(VoxelWorldView world, List<SimPos> waypoints, SimPos start, SimPos goal) {
        assertEquals(start, waypoints.get(0));
        assertEquals(goal, waypoints.get(waypoints.size() - 1));
        double cost = 0.0;
        for (int i = 1; i < waypoints.size(); i++) {
            SimPos from = waypoints.get(i - 1);
            SimPos to = waypoints.get(i);
            int dx = to.x() - from.x();
            int dz = to.z() - from.z();
            double dy = world.standY(to) - world.standY(from);
            double penalty = dy < -1.1 ? (-dy - 1.0) * 1.35
                    : (dy > 0.6 && !world.getBlock(to.below()).hasStepTreadForStep(dx, dz) ? 0.2 : 0.0);
            cost += Math.sqrt(1.0 + dy * dy) + penalty;
        }
        return cost;
    }

    private static SimPos referenceTripleLoopFirstHit(VoxelWorldView world, SimVec3 start, SimVec3 end) {
        int minX = (int) Math.floor(Math.min(start.x(), end.x()));
        int maxX = (int) Math.floor(Math.max(start.x(), end.x()));
        int minY = (int) Math.floor(Math.min(start.y(), end.y()));
        int maxY = (int) Math.floor(Math.max(start.y(), end.y()));
        int minZ = (int) Math.floor(Math.min(start.z(), end.z()));
        int maxZ = (int) Math.floor(Math.max(start.z(), end.z()));
        double dx = end.x() - start.x();
        double dy = end.y() - start.y();
        double dz = end.z() - start.z();
        SimPos bestPos = null;
        double bestT = Double.POSITIVE_INFINITY;
        for (int y = minY; y <= maxY; y++) {
            for (int z = minZ; z <= maxZ; z++) {
                for (int x = minX; x <= maxX; x++) {
                    if (!world.inBounds(x, y, z)) {
                        continue;
                    }
                    SimBlockState s = world.getBlock(x, y, z);
                    if (s.isAir() || s.isLiquid() || s.isReplaceableGroundCover()) {
                        continue;
                    }
                    double minBx = 0.0, maxBx = 1.0, minBz = 0.0, maxBz = 1.0;
                    double minBy = s.isTopSlab() ? 0.5 : 0.0;
                    double maxBy = s.isBottomSlab() ? 0.5 : (s.collisionMaxY() > 0.0 && s.collisionMaxY() < 1.0 ? s.collisionMaxY() : 1.0);
                    if (s.isDoor() && "east".equals(s.properties().get("facing")) && !"true".equals(s.properties().get("open"))) {
                        maxBx = 0.1875;
                    }
                    double t = referenceAabbT(start, dx, dy, dz, x + minBx, y + minBy, z + minBz, x + maxBx, y + maxBy, z + maxBz);
                    if (t >= 0.0 && t < bestT) {
                        bestT = t;
                        bestPos = new SimPos(x, y, z);
                    }
                }
            }
        }
        return bestPos;
    }

    private static double referenceAabbT(SimVec3 start, double dx, double dy, double dz,
                                         double minX, double minY, double minZ,
                                         double maxX, double maxY, double maxZ) {
        double tMin = 0.0;
        double tMax = 1.0;
        double[][] slabs = {
                {start.x(), dx, minX, maxX},
                {start.y(), dy, minY, maxY},
                {start.z(), dz, minZ, maxZ}
        };
        for (double[] slab : slabs) {
            if (Math.abs(slab[1]) < 1e-9) {
                if (slab[0] < slab[2] || slab[0] > slab[3]) {
                    return -1.0;
                }
            } else {
                double t1 = (slab[2] - slab[0]) / slab[1];
                double t2 = (slab[3] - slab[0]) / slab[1];
                if (t1 > t2) {
                    double tmp = t1;
                    t1 = t2;
                    t2 = tmp;
                }
                tMin = Math.max(tMin, t1);
                tMax = Math.min(tMax, t2);
                if (tMin > tMax) {
                    return -1.0;
                }
            }
        }
        return tMin <= 1e-7 ? 0.0 : tMin;
    }

    /** Standalone brute-force reference aim check (no back-face culling, no DDA shortcut) for 1,000/1,000 parity. */
    private static VoxelReach.AimHit bruteForceReferenceAim(VoxelWorldView world, SimPos target,
                                                            SimBlockState desired, boolean replica,
                                                            SimPos stance) {
        if (stance.equals(target) || stance.above().equals(target)) {
            return null;
        }
        if (!world.inBounds(stance.below()) || !world.canStand(stance)
                || VoxelReach.intersectsActorAt(world, stance, target)
                || (desired.isPairedLower() && VoxelReach.intersectsActorAt(world, stance, target.above()))
                || !VoxelReach.canSurviveAt(world, target, desired)
                || VoxelReach.wouldEntombStance(world, stance, target, desired)) {
            return null;
        }
        SimVec3 eye = world.standPoint(stance).add(0.0, VoxelReach.EYE_HEIGHT, 0.0);
        SimPos anchor = desired.isLight() ? VoxelReach.requiredLightAttachment(target, desired)
                : (desired.isPairedLower() ? target.below() : null);
        for (SimFace face : CLICK_ORDER) {
            SimPos clicked = target.relative(face.opposite());
            if ((anchor != null && !anchor.equals(clicked))
                    || !world.inBounds(clicked) || world.isProtectedFacility(clicked)) {
                continue;
            }
            SimBlockState support = world.getBlock(clicked);
            if (!support.canClickForSupport()) {
                continue;
            }
            if (desired.isLight() && !support.canSupportCenter(face) && !support.isFaceSturdy(face)) {
                continue;
            }
            VoxelReach.AimHit hit = VoxelReach.tracePlacementFace(
                    world, target, desired, replica, stance, eye, clicked, support, face);
            if (hit != null) {
                return hit;
            }
        }
        return null;
    }
}
