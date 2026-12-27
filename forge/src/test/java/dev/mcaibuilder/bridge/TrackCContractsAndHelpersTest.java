package dev.mcaibuilder.bridge;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import dev.mcaibuilder.bridge.contracts.BuildPhase;
import dev.mcaibuilder.bridge.contracts.ChatActionButton;
import dev.mcaibuilder.bridge.contracts.ChatActionKind;
import dev.mcaibuilder.bridge.contracts.StepContract;
import dev.mcaibuilder.bridge.contracts.WorldDigest;
import dev.mcaibuilder.bridge.sim.InMemoryVoxelWorld;
import dev.mcaibuilder.bridge.sim.SimBlockState;
import dev.mcaibuilder.bridge.sim.SimConstructionSafety;
import dev.mcaibuilder.bridge.sim.SimFace;
import dev.mcaibuilder.bridge.sim.SimPos;
import dev.mcaibuilder.bridge.sim.VoxelReach;
import net.minecraft.core.BlockPos;
import org.junit.Test;

import java.lang.reflect.Method;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNotEquals;
import static org.junit.Assert.assertNotNull;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;

/**
 * Offline unit tests for Track C contracts, concurrency classification, inventory scope/net-missing,
 * unified blocker deduplication/category helpers, and Stage R3 production seam invariants.
 */
public class TrackCContractsAndHelpersTest {
    private static Class<?> loadArchitectLogicIfCompiled() throws ClassNotFoundException {
        return Class.forName("dev.mcaibuilder.bridge.ArchitectService$Logic");
    }

    @Test
    public void extendedInventoryDigestSerializesPresetAuthorizedAndNearbyScopes() {
        WorldDigest.InventoryDigest preset = new WorldDigest.InventoryDigest(
                16, 0, true, Map.of(), Map.of(), List.of(), "preset", false, true, null
        );
        JsonObject presetJson = preset.toJson();
        assertEquals("preset", presetJson.get("scan_scope").getAsString());
        assertFalse(presetJson.get("includes_site_area").getAsBoolean());
        assertTrue(presetJson.get("loaded_chunks_only").getAsBoolean());
        assertTrue(presetJson.get("scan_center").isJsonNull());
        assertEquals(preset, WorldDigest.InventoryDigest.fromJson(presetJson));

        WorldDigest.InventoryDigest authorized = new WorldDigest.InventoryDigest(
                16, 3, true,
                Map.of("quark:limestone_bricks", 1081),
                Map.of("quark:spruce_bookshelf", 14),
                List.of("quark:spruce_bookshelf"),
                "authorized_supply_and_site", true, true, List.of(254, 81, 25)
        );
        WorldDigest.InventoryDigest roundTripAuth = WorldDigest.InventoryDigest.fromJson(authorized.toJson());
        assertEquals(authorized, roundTripAuth);
        assertEquals("authorized_supply_and_site", roundTripAuth.scanScope());
        assertTrue(roundTripAuth.includesSiteArea());
        assertEquals(List.of(254, 81, 25), roundTripAuth.scanCenter());

        WorldDigest.InventoryDigest nearby = new WorldDigest.InventoryDigest(
                16, 2, false,
                Map.of("minecraft:spruce_planks", 512),
                Map.of(),
                List.of(),
                "nearby_radius", false, true, List.of(250, 80, 22)
        );
        WorldDigest.InventoryDigest roundTripNearby = WorldDigest.InventoryDigest.fromJson(nearby.toJson());
        assertEquals(nearby, roundTripNearby);
        assertEquals("nearby_radius", roundTripNearby.scanScope());
        assertFalse(roundTripNearby.includesSiteArea());
        assertNull(preset.scanCenter());
    }

    @Test
    public void inFlightTurnClassifierSeparatesCheckinQueryCancelSupersedeAndAddendum() throws Exception {
        Class<?> svc = loadArchitectLogicIfCompiled();
        assertNotNull(svc);
        Method classify = svc.getDeclaredMethod("classifyInFlightTurnName", String.class);
        classify.setAccessible(true);

        assertEquals("PROGRESS_CHECKIN", String.valueOf(classify.invoke(null, "好了吗")));
        assertEquals("PROGRESS_CHECKIN", String.valueOf(classify.invoke(null, "快好了吗？")));
        assertEquals("PROGRESS_CHECKIN", String.valueOf(classify.invoke(null, "建到哪了")));
        assertEquals("PROGRESS_CHECKIN", String.valueOf(classify.invoke(null, "还要多久")));
        assertEquals("PROGRESS_CHECKIN", String.valueOf(classify.invoke(null, "status")));

        assertEquals("READ_ONLY_QUERY", String.valueOf(classify.invoke(null, "还差什么材料？")));
        assertEquals("READ_ONLY_QUERY", String.valueOf(classify.invoke(null, "箱子里有什么")));
        assertEquals("READ_ONLY_QUERY", String.valueOf(classify.invoke(null, "你能做什么")));

        assertEquals("CANCEL_IN_FLIGHT", String.valueOf(classify.invoke(null, "取消")));
        assertEquals("CANCEL_IN_FLIGHT", String.valueOf(classify.invoke(null, "算了")));
        assertEquals("CANCEL_IN_FLIGHT", String.valueOf(classify.invoke(null, "别建了")));
        assertEquals("CANCEL_IN_FLIGHT", String.valueOf(classify.invoke(null, "停下")));

        assertEquals("SUPERSEDE_DESIGN", String.valueOf(classify.invoke(null, "重来，改成建一座木屋")));
        assertEquals("SUPERSEDE_DESIGN", String.valueOf(classify.invoke(null, "换个方案，不要庄园了")));
        assertEquals("SUPERSEDE_DESIGN", String.valueOf(classify.invoke(null, "取消重做")));

        assertEquals("ADDENDUM_OR_MUTATION", String.valueOf(classify.invoke(null, "顺便加个烟囱")));
        assertEquals("ADDENDUM_OR_MUTATION", String.valueOf(classify.invoke(null, "窗户做大一点")));

        assertEquals("APPROVAL_ATTEMPT", String.valueOf(classify.invoke(null, "建吧")));
    }

    @Test
    public void scanScopeAndNetMissingEliminateUnapprovedStockedVsMissingContradiction() throws Exception {
        Class<?> svc = loadArchitectLogicIfCompiled();
        assertNotNull(svc);
        Method scanScope = svc.getDeclaredMethod(
                "withinScanScopeCoords",
                int.class, int.class, int.class,
                int.class, int.class, int.class,
                int.class, int.class, int.class,
                int.class, int.class, int.class,
                boolean.class
        );
        scanScope.setAccessible(true);

        // Chest 28 blocks away from player, inside site area [236..272]:
        // excluded in nearby_radius (!includeSiteArea), included in authorized_supply_and_site (includeSiteArea)
        boolean nearbyRemoteSiteChest = (boolean) scanScope.invoke(
                null, 270, 80, 50, 240, 80, 22, 236, 70, 19, 272, 110, 55, false
        );
        boolean authorizedRemoteSiteChest = (boolean) scanScope.invoke(
                null, 270, 80, 50, 240, 80, 22, 236, 70, 19, 272, 110, 55, true
        );
        boolean nearbyChestWithin16 = (boolean) scanScope.invoke(
                null, 250, 80, 22, 240, 80, 22, 236, 70, 19, 272, 110, 55, false
        );
        assertFalse(nearbyRemoteSiteChest);
        assertTrue(authorizedRemoteSiteChest);
        assertTrue(nearbyChestWithin16);

        Method computeMissing = svc.getDeclaredMethod("computeDigestMissing", JsonObject.class, boolean.class, Map.class);
        computeMissing.setAccessible(true);

        JsonObject unapprovedSupply = JsonParser.parseString("""
                {
                  "mode": "survival",
                  "warehouse_approved": false,
                  "requirements": {
                    "quark:limestone_bricks": {"unit": "items", "required": 500, "npc": 0, "warehouse": 0, "craftable": 0, "missing": 500},
                    "quark:spruce_bookshelf": {"unit": "items", "required": 30, "npc": 4, "warehouse": 0, "craftable": 0, "missing": 26}
                  }
                }
                """).getAsJsonObject();
        Map<String, Integer> previewChests = Map.of(
                "quark:limestone_bricks", 1081,
                "quark:spruce_bookshelf", 10
        );
        @SuppressWarnings("unchecked")
        Map<String, Integer> netMissing = (Map<String, Integer>) computeMissing.invoke(null, unapprovedSupply, false, previewChests);
        assertFalse("Stocked chest items must never appear as full missing", netMissing.containsKey("quark:limestone_bricks"));
        assertEquals(Integer.valueOf(16), netMissing.get("quark:spruce_bookshelf"));
    }

    @Test
    public void blockerProblemKeyAndCategoryAlignAcrossStepRotationAndScaffoldPriority() throws Exception {
        Class<?> svc = loadArchitectLogicIfCompiled();
        assertNotNull(svc);
        Method keyMethod = svc.getDeclaredMethod("blockerProblemKey", UUID.class, JsonObject.class, JsonObject.class);
        keyMethod.setAccessible(true);
        Method catSingle = svc.getDeclaredMethod("blockerCategory", String.class);
        catSingle.setAccessible(true);
        Method catPair = svc.getDeclaredMethod("blockerCategory", JsonObject.class, JsonObject.class);
        catPair.setAccessible(true);
        Method buttonsMethod = svc.getDeclaredMethod("fallbackBlockerButtons", UUID.class, String.class, boolean.class);
        buttonsMethod.setAccessible(true);

        for (String supplyReason : List.of("scaffold_material", "out_of_material", "out_of_tool", "material_preparation_timeout")) {
            assertEquals("supply_shortage", catSingle.invoke(null, supplyReason));
        }
        assertEquals("scaffold_blocker", catSingle.invoke(null, "scaffold_cleanup_unreachable"));
        assertEquals("site_protection", catSingle.invoke(null, "outside_approved_area"));
        assertEquals("site_protection", catSingle.invoke(null, "unsafe_interaction"));
        assertEquals("site_protection", catSingle.invoke(null, "terrain_clearance_changed"));
        assertEquals("reach_or_stance", catSingle.invoke(null, "planning_group_no_stance"));
        assertEquals("reach_or_stance", catSingle.invoke(null, "planning_stance_changed"));
        assertEquals("reach_or_stance", catSingle.invoke(null, "survey_unreachable"));
        assertEquals("placement_rejected", catSingle.invoke(null, "placement_rejected"));

        // remove_scaffold + protected_facility -> scaffold_blocker
        JsonObject jobProtected = JsonParser.parseString("""
                {"processed": 5973, "total": 5973, "reason": "protected_facility"}
                """).getAsJsonObject();
        JsonObject taskScaffold = JsonParser.parseString("""
                {"last_failure": {"operation": "remove_scaffold", "reason": "protected_facility", "local": [3, 6, 4]}}
                """).getAsJsonObject();
        assertEquals("scaffold_blocker", catPair.invoke(null, jobProtected, taskScaffold));

        // Same cursor index, rotated step target -> distinct blockerProblemKey!
        UUID jobId = UUID.fromString("430d949b-6eec-5e9d-8335-c2fc6aef3cc7");
        JsonObject jobAt120 = JsonParser.parseString("""
                {"processed": 120, "total": 500, "reason": "awaiting_materials"}
                """).getAsJsonObject();
        JsonObject stepBookshelf = new JsonObject();
        JsonObject nextA = new JsonObject();
        JsonArray posA = new JsonArray();
        posA.add(2); posA.add(1); posA.add(3);
        nextA.add("local", posA);
        nextA.addProperty("operation", "place");
        nextA.addProperty("block", "quark:spruce_bookshelf");
        stepBookshelf.add("next_step", nextA);

        JsonObject stepShingles = new JsonObject();
        JsonObject nextB = new JsonObject();
        JsonArray posB = new JsonArray();
        posB.add(5); posB.add(8); posB.add(1);
        nextB.add("local", posB);
        nextB.addProperty("operation", "place");
        nextB.addProperty("block", "quark:blue_shingles");
        stepShingles.add("next_step", nextB);

        String keyA = (String) keyMethod.invoke(null, jobId, jobAt120, stepBookshelf);
        String keyA2 = (String) keyMethod.invoke(null, jobId, jobAt120, stepBookshelf);
        String keyB = (String) keyMethod.invoke(null, jobId, jobAt120, stepShingles);
        assertEquals(keyA, keyA2);
        assertNotEquals("Step rotation at same cursor must produce distinct dedup key", keyA, keyB);

        @SuppressWarnings("unchecked")
        List<ChatActionButton> supplyBtns = (List<ChatActionButton>) buttonsMethod.invoke(null, jobId, "supply_shortage", true);
        assertEquals(
                List.of(
                        ChatActionKind.SKIP_SHORTAGE_FURNISHING,
                        ChatActionKind.RESCAN_SUPPLY,
                        ChatActionKind.RESUME_JOB,
                        ChatActionKind.CANCEL_JOB
                ),
                supplyBtns.stream().map(ChatActionButton::kind).toList()
        );
    }

    @Test
    public void scaffoldDirtWantedUsesAbsoluteInventoryTarget() throws Exception {
        Class<?> workerCls = Class.forName(
                "dev.mcaibuilder.bridge.FakePlayersWorker", false, getClass().getClassLoader()
        );
        assertNotNull(workerCls.getDeclaredMethod("desiredScaffoldDirtTotal", int.class, int.class));

        // required=40, carried=25 -> must ask Warehouse.transfer for total 40 (not 32 delta cap!)
        assertEquals(40, SimConstructionSafety.desiredScaffoldDirtTotal(40, 25));
        // required=40, carried=32 -> still asks for 40 so remaining 8 dirt are transferred
        assertEquals(40, SimConstructionSafety.desiredScaffoldDirtTotal(40, 32));
        // required=10, carried=5 -> asks for 32 batch target (> carried)
        assertEquals(32, SimConstructionSafety.desiredScaffoldDirtTotal(10, 5));
        // already satisfied -> returns required without overshooting
        assertEquals(10, SimConstructionSafety.desiredScaffoldDirtTotal(10, 12));
    }

    @Test
    public void siteSnapshotTracksBlockIdsAndClearsPairedDoorHalves() {
        SiteSnapshot snapshot = new SiteSnapshot();
        BlockPos wallPos = new BlockPos(10, 64, 10);
        snapshot.recordBuilt(wallPos, "minecraft:stone_bricks", false);

        // Owns exact block placed in V1 even if V2 changed old plan target to spruce_planks
        assertTrue(snapshot.ownsBlockId(wallPos, "minecraft:stone_bricks", "minecraft:spruce_planks"));
        // Rejects player-replaced block at the same coordinate!
        assertFalse(snapshot.ownsBlockId(wallPos, "minecraft:oak_planks", "minecraft:stone_bricks"));
        assertFalse(snapshot.ownsBlockId(wallPos, "minecraft:chest", "minecraft:stone_bricks"));

        // Paired door records both lower and upper halves, and upper-first removal clears lower bit too
        BlockPos doorLower = new BlockPos(12, 64, 10);
        BlockPos doorUpper = doorLower.above();
        snapshot.recordBuilt(doorLower, "minecraft:spruce_door", true);
        assertTrue(snapshot.ownsBlockId(doorLower, "minecraft:spruce_door", null));
        assertTrue(snapshot.ownsBlockId(doorUpper, "minecraft:spruce_door", null));

        snapshot.recordRemoved(doorUpper, false, true);
        assertFalse("Removing upper door half must clear lower door ownership bit", snapshot.owns(doorLower));
        assertFalse(snapshot.owns(doorUpper));
    }

    @Test
    public void reclosePrecheckRejectsSixSidedSealedCavityAndAcceptsTopDownColumn() {
        InMemoryVoxelWorld world = new InMemoryVoxelWorld(
                new SimPos(-16, 60, -16), new SimPos(16, 80, 16),
                new SimPos(-14, 61, -14), new SimPos(14, 78, 14),
                new SimPos(0, 64, -4)
        );
        for (int x = -8; x <= 8; x++) {
            for (int z = -8; z <= 8; z++) {
                world.setBlock(new SimPos(x, 63, z), SimBlockState.of("minecraft:stone"));
            }
        }
        SimPos bookshelfPos = new SimPos(0, 64, 0);
        SimPos midCap = new SimPos(0, 65, 0);
        SimPos topStair = new SimPos(0, 66, 0);
        SimBlockState shingles = SimBlockState.of("quark:blue_shingles");
        SimBlockState roofStair = SimBlockState.of("quark:blue_shingles_stairs",
                Map.of("facing", "east", "half", "bottom", "shape", "straight", "waterlogged", "false"));
        world.setBlock(midCap, shingles);
        world.setBlock(topStair, roofStair);
        for (SimFace side : SimFace.HORIZONTAL) {
            world.setBlock(midCap.relative(side), shingles);
            world.setBlock(bookshelfPos.relative(side), SimBlockState.of("quark:limestone_bricks"));
        }
        Map<SimPos, SimBlockState> expected = Map.of(
                midCap, shingles,
                topStair, roofStair
        );
        SimBlockState shelf = SimBlockState.of("quark:dark_oak_bookshelf");

        // Breaking ONLY midCap under topStair leaves a 6-sided sealed cavity once bookshelfPos is placed -> FALSE!
        assertFalse(SimConstructionSafety.canRecloseBreakOrder(
                world, List.of(midCap), expected::get, bookshelfPos, shelf, 61, 78
        ));
        // Breaking [topStair, midCap] top-down allows midCap then topStair to be re-installed from exterior -> TRUE!
        assertTrue(SimConstructionSafety.canRecloseBreakOrder(
                world, List.of(topStair, midCap), expected::get, bookshelfPos, shelf, 61, 78
        ));
    }

    @Test
    public void siteSnapshotTracksExactStateStringsRoundTripsJsonAndRevokesExternalEdits() {
        SiteSnapshot snapshot = new SiteSnapshot();
        BlockPos stairPos = new BlockPos(4, 65, 8);
        BlockPos doorLower = new BlockPos(6, 64, 8);
        BlockPos doorUpper = doorLower.above();

        snapshot.recordBuilt(
                stairPos,
                "minecraft:oak_stairs",
                "minecraft:oak_stairs[facing=north,half=bottom,shape=straight,waterlogged=false]",
                false,
                null
        );
        snapshot.recordBuilt(
                doorLower,
                "minecraft:spruce_door",
                "minecraft:spruce_door[facing=south,half=lower,hinge=left,open=false,powered=false]",
                true,
                "minecraft:spruce_door[facing=south,half=upper,hinge=left,open=false,powered=false]"
        );

        // Exact state and neighbor-join shape update stay NPC-owned
        assertTrue(snapshot.ownsStateString(
                stairPos, "minecraft:oak_stairs",
                "minecraft:oak_stairs[facing=north,half=bottom,shape=straight,waterlogged=false]",
                null, null
        ));
        assertTrue(snapshot.ownsStateString(
                stairPos, "minecraft:oak_stairs",
                "minecraft:oak_stairs[facing=north,half=bottom,shape=inner_left,waterlogged=false]",
                null, null
        ));
        // Player replacing facing=north with facing=east MUST NOT remain NPC-owned!
        assertFalse(snapshot.ownsStateString(
                stairPos, "minecraft:oak_stairs",
                "minecraft:oak_stairs[facing=east,half=bottom,shape=straight,waterlogged=false]",
                "minecraft:oak_stairs",
                "minecraft:oak_stairs[facing=north,half=bottom,shape=straight,waterlogged=false]"
        ));
        // Hand-openable door allows open toggle parity, rejects facing/hinge mutation
        assertTrue(snapshot.ownsStateString(
                doorLower, "minecraft:spruce_door",
                "minecraft:spruce_door[facing=south,half=lower,hinge=left,open=true,powered=false]",
                null, null
        ));
        assertFalse(snapshot.ownsStateString(
                doorLower, "minecraft:spruce_door",
                "minecraft:spruce_door[facing=west,half=lower,hinge=left,open=false,powered=false]",
                null, null
        ));

        // JSON round-trip preserves "state" in built_blocks
        JsonObject serialized = snapshot.json();
        SiteSnapshot restored = SiteSnapshot.read(serialized, pos -> true);
        assertTrue(restored.ownsStateString(
                stairPos, "minecraft:oak_stairs",
                "minecraft:oak_stairs[facing=north,half=bottom,shape=straight,waterlogged=false]",
                null, null
        ));
        assertFalse(restored.ownsStateString(
                stairPos, "minecraft:oak_stairs",
                "minecraft:oak_stairs[facing=east,half=bottom,shape=straight,waterlogged=false]",
                null, null
        ));

        // Backward compatibility with legacy typed_built JSON that only specifies "block" (no "state")
        JsonObject legacyJson = JsonParser.parseString("""
                {
                  "footprint": [[1, 64, 1]],
                  "built": [[1, 64, 1]],
                  "typed_built": [{"pos": [1, 64, 1], "block": "minecraft:stone_bricks"}]
                }
                """).getAsJsonObject();
        SiteSnapshot legacy = SiteSnapshot.read(legacyJson, pos -> true);
        assertTrue(legacy.ownsStateString(
                new BlockPos(1, 64, 1), "minecraft:stone_bricks", "minecraft:stone_bricks", null, null
        ));
        assertFalse(legacy.ownsStateString(
                new BlockPos(1, 64, 1), "minecraft:oak_planks", "minecraft:oak_planks", null, null
        ));

        // revokeExternal clears single cells and both halves of a paired door
        restored.revokeExternal(stairPos);
        assertFalse(restored.owns(stairPos));
        assertFalse(restored.ownsStateString(
                stairPos, "minecraft:oak_stairs",
                "minecraft:oak_stairs[facing=north,half=bottom,shape=straight,waterlogged=false]",
                null, null
        ));

        restored.revokeExternal(doorUpper);
        assertFalse("Revoking upper door half must clear upper half", restored.owns(doorUpper));
        assertFalse("Revoking upper door half must clear paired lower half", restored.owns(doorLower));

        SiteSnapshot doorLowerRevoke = SiteSnapshot.read(serialized, pos -> true);
        doorLowerRevoke.revokeExternal(doorLower);
        assertFalse("Revoking lower door half must clear lower half", doorLowerRevoke.owns(doorLower));
        assertFalse("Revoking lower door half must clear paired upper half", doorLowerRevoke.owns(doorUpper));
    }

    @Test
    public void warehouseUsableEmptySlotsReservesUtilitiesNormallyAndGrantsEmergencySlotForUrgentPrimary() {
        // 4 empty slots + 0 carried utilities -> non-urgent gets 0, urgent primary gets 1
        assertEquals(0, Warehouse.usableEmptySlots(4, 0, false));
        assertEquals(1, Warehouse.usableEmptySlots(4, 0, true));

        // 1..3 empty slots + 0 carried utilities -> non-urgent gets 0, urgent primary still gets 1
        assertEquals(0, Warehouse.usableEmptySlots(1, 0, false));
        assertEquals(1, Warehouse.usableEmptySlots(1, 0, true));
        assertEquals(0, Warehouse.usableEmptySlots(3, 0, false));
        assertEquals(1, Warehouse.usableEmptySlots(3, 0, true));

        // 0 physically empty slots -> 0 even when urgent
        assertEquals(0, Warehouse.usableEmptySlots(0, 0, true));
        assertEquals(0, Warehouse.usableEmptySlots(0, 0xF, true));

        // More empty slots than missing utilities -> normal surplus preserved
        assertEquals(2, Warehouse.usableEmptySlots(6, 0, false));
        assertEquals(2, Warehouse.usableEmptySlots(6, 0, true));
        assertEquals(2, Warehouse.usableEmptySlots(2, 0xF, false));
        assertEquals(2, Warehouse.usableEmptySlots(2, 0xF, true));
    }

    private static WorkStep testPlacementStep(int x, int y, int z, BuildPhase phase, String clusterId) {
        BlockPos pos = new BlockPos(x, y, z);
        StepContract contract = new StepContract(phase, clusterId, false);
        BuildPlan.Target target = new BuildPlan.Target(pos, pos, null, null, false, contract);
        return new WorkStep(target, null, false, false, contract);
    }

    @Test
    public void reopenCandidateFiltersEnforcePhaseRecloseBarrierAndColumnDependencies() {
        WorkStep anchor = testPlacementStep(0, 70, 0, BuildPhase.ROOF, "roof_a");
        WorkStep unsplicedLowerSameCol = testPlacementStep(2, 70, 2, BuildPhase.ROOF, "roof_a");
        WorkStep blockedUpperSameCol = testPlacementStep(2, 71, 2, BuildPhase.ROOF, "roof_a");
        WorkStep pendantUpperSameCol = testPlacementStep(2, 72, 2, BuildPhase.ROOF, "roof_a");
        WorkStep splicedLowerOtherCol = testPlacementStep(3, 70, 3, BuildPhase.ROOF, "roof_a");
        WorkStep splicedUpperOtherCol = testPlacementStep(3, 71, 3, BuildPhase.ROOF, "roof_a");
        WorkStep crossPhaseFurnishing = testPlacementStep(4, 70, 4, BuildPhase.FURNISHING, "furn_a");
        WorkStep recloseBarrier = testPlacementStep(5, 70, 5, BuildPhase.ROOF, ConstructionService.RECLOSE_CLUSTER_ID);
        WorkStep afterBarrier = testPlacementStep(6, 70, 6, BuildPhase.ROOF, "roof_a");

        List<WorkStep> steps = List.of(
                anchor,
                unsplicedLowerSameCol,
                blockedUpperSameCol,
                pendantUpperSameCol,
                splicedLowerOtherCol,
                splicedUpperOtherCol,
                crossPhaseFurnishing,
                recloseBarrier,
                afterBarrier
        );

        // Colocated filter:
        // - unsplicedLowerSameCol fails eligible -> blocks blockedUpperSameCol, does NOT block pendantUpperSameCol
        // - splicedLowerOtherCol IS spliced -> allows splicedUpperOtherCol right above it
        // - crossPhaseFurnishing rejected because phase != ROOF
        // - stops at recloseBarrier -> never reaches afterBarrier
        List<WorkStep> colocated = ConstructionService.selectColocatedReopenCandidates(
                steps,
                0,
                256,
                24,
                BuildPhase.ROOF,
                ws -> ws == pendantUpperSameCol,
                ws -> ws != unsplicedLowerSameCol
        );
        assertEquals(List.of(pendantUpperSameCol, splicedLowerOtherCol, splicedUpperOtherCol), colocated);

        // Prolonged-deferral reopen candidate filter:
        // - anchor at (0, 70, 0) blocks later (0, 71, 0) in same column unless top-hung pendant
        // - unsplicedLowerSameCol (2, 70, 2) is eligible (no lower pending in col 2,2), blocks blockedUpperSameCol (2, 71, 2)
        // - pendantUpperSameCol (2, 72, 2) allowed because topHungPendant == true
        // - splicedLowerOtherCol (3, 70, 3) eligible, blocks splicedUpperOtherCol (3, 71, 3) because lower is still pending!
        // - crossPhaseFurnishing rejected (phase != ROOF)
        // - stops at recloseBarrier -> never reaches afterBarrier
        WorkStep aboveAnchor = testPlacementStep(0, 71, 0, BuildPhase.ROOF, "roof_a");
        List<WorkStep> deferredSteps = List.of(
                anchor,
                aboveAnchor,
                unsplicedLowerSameCol,
                blockedUpperSameCol,
                pendantUpperSameCol,
                splicedLowerOtherCol,
                splicedUpperOtherCol,
                crossPhaseFurnishing,
                recloseBarrier,
                afterBarrier
        );
        List<Integer> candIndices = ConstructionService.selectDeferredReopenCandidateIndices(
                deferredSteps,
                0,
                deferredSteps.size(),
                BuildPhase.ROOF,
                Set.of(),
                ws -> ws == pendantUpperSameCol
        );
        List<WorkStep> deferredCandidates = candIndices.stream().map(deferredSteps::get).toList();
        assertEquals(List.of(unsplicedLowerSameCol, pendantUpperSameCol, splicedLowerOtherCol), deferredCandidates);
    }
}
