package dev.mcaibuilder.bridge;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import com.mojang.authlib.GameProfile;
import dev.duzo.players.entities.FakePlayerEntity;
import dev.duzo.players.entities.possession.PossessionReconciler;
import dev.mcaibuilder.bridge.sim.SimBlockState;
import dev.mcaibuilder.bridge.sim.SimConstructionSafety;
import dev.mcaibuilder.bridge.sim.SimPos;
import dev.mcaibuilder.bridge.sim.SimSneakRule;
import dev.mcaibuilder.bridge.sim.VoxelPathfinder;
import dev.mcaibuilder.bridge.sim.VoxelReach;
import dev.mcaibuilder.bridge.sim.VoxelWorldView;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.network.chat.Component;
import net.minecraft.network.protocol.game.ServerboundPlayerActionPacket;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.world.entity.Entity;
import net.minecraft.world.entity.Mob;
import net.minecraft.world.entity.ai.navigation.GroundPathNavigation;
import net.minecraft.world.entity.animal.Animal;
import net.minecraft.world.entity.item.ItemEntity;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.level.pathfinder.BlockPathTypes;
import net.minecraft.world.InteractionHand;
import net.minecraft.world.InteractionResult;
import net.minecraft.world.SimpleContainer;
import net.minecraft.world.item.Item;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.item.Items;
import net.minecraft.tags.BlockTags;
import net.minecraft.util.Mth;
import net.minecraft.world.item.context.BlockPlaceContext;
import net.minecraft.world.level.ClipContext;
import net.minecraft.world.level.GameType;
import net.minecraft.world.level.block.Block;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.level.block.DoorBlock;
import net.minecraft.world.level.block.FenceBlock;
import net.minecraft.world.level.block.FenceGateBlock;
import net.minecraft.world.level.block.StairBlock;
import net.minecraft.world.level.block.TrapDoorBlock;
import net.minecraft.world.level.block.WallBlock;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.level.block.state.properties.BlockStateProperties;
import net.minecraft.world.level.block.state.properties.DoubleBlockHalf;
import net.minecraft.world.level.block.state.properties.Property;
import net.minecraft.world.level.pathfinder.Path;
import net.minecraft.world.phys.AABB;
import net.minecraft.world.phys.BlockHitResult;
import net.minecraft.world.phys.HitResult;
import net.minecraft.world.phys.Vec3;
import net.minecraft.world.phys.shapes.CollisionContext;
import net.minecraftforge.common.ForgeHooks;
import net.minecraftforge.common.util.FakePlayer;
import net.minecraftforge.eventbus.api.Event;
import net.minecraftforge.registries.ForgeRegistries;

import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.function.BiPredicate;
import java.util.function.Predicate;
import java.util.function.Supplier;

final class FakePlayersWorker implements ConstructionWorker {
    private static final double REACH = 4.5;
    private BuildPerformance performance = new BuildPerformance();
    private static final int MOVE_LIMIT_TICKS = 900;
    private static final int MINING_LIMIT_TICKS = 300;
    private static final int STANCE_RADIUS = 4;
    private static final int NUDGE_AFTER_TICKS = 6;
    private static final int DEFER_AFTER_TICKS = 72;
    private static final int MAX_BLOCKED_SCAFFOLD_TARGETS = 128;
    private static final int MAX_SCAFFOLD_FETCH_RETRIES = 3;
    private static final BlockState TEMPORARY_BLOCK = Blocks.DIRT.defaultBlockState();
    private BlockPos obstruction;
    private long obstructionSince;
    private boolean nudged;
    private static final Direction[] FACES = {Direction.UP, Direction.NORTH, Direction.SOUTH,
            Direction.WEST, Direction.EAST, Direction.DOWN};

    private static final int SURVEY_LIMIT_TICKS = 110;
    private static final int SURVEY_RADIUS = 8;

    private final ServerLevel level;
    private final BuildSite site;
    private final Set<Block> anchors;
    private final Set<BlockPos> triedStances = new HashSet<>();
    private FakePlayerEntity npc;
    private FakePlayer actor;
    private BlockPos destination;
    private long deadline;
    private Vec3 lastPosition;
    private double walked;
    private BlockPos mining;
    private long miningSince;
    private Map<BlockPos, BlockState> scaffolds = new LinkedHashMap<>();
    private boolean surveyedTerrain;
    private Set<BlockPos> designCells = Set.of();
    private final Set<BlockPos> skippedStock = new HashSet<>();
    private final Set<BlockPos> visitedInThisSweep = new HashSet<>();
    private BlockPos supplyCenter;
    private BlockPos stockTarget;
    private JsonObject pendingMultiChestTransfer = null;
    private int multiChestVisitsInTrip = 0;
    private BlockPos actionTarget;
    private ScaffoldRoute scaffoldRoute;
    private BlockPos scaffoldCleanupAccess;
    private BlockPos cleanupAccessBase;
    private BlockPos jumpBlock;
    private long jumpStarted;
    private boolean recoveringScaffold;
    private boolean cleaningScaffolds;
    private final Map<BlockPos, Set<BlockPos>> blockedScaffoldBases = new LinkedHashMap<>();
    private int scaffoldDirtCollected;
    private BlockPos dirtTarget;
    private final Set<BlockPos> unreachableSoil = new HashSet<>();
    private CraftingAssistant crafting;
    private SupplyCheckpoint workshop;
    private final Map<CraftingAssistant.Station, List<BlockPos>> workshopNearby = new java.util.EnumMap<>(
            CraftingAssistant.Station.class);
    private final Set<BlockPos> skippedStations = new HashSet<>();
    private BlockPos stationScanCenter;
    private long stationScanUntil;
    private BlockPos stationTarget;
    private CraftingAssistant.Plan fabrication;
    private Map<Item, Integer> fabricationPickups;
    private int batchCursor;
    private long cookingUntil;
    private long greetingAfter;
    private long speechAfter;
    private boolean greeted;
    private Vec3 ceremonyLook;
    private long ceremonyMoveUntil;
    private long ceremonyLookUntil;
    private final Map<BlockPos, OpenDoor> openDoors = new LinkedHashMap<>();
    private int doorsOpened;
    private int doorsRestored;

    private record ScaffoldRoute(BlockPos base, int workY, BlockPos boardGoal) {
        ScaffoldRoute(BlockPos base, int workY) {
            this(base, workY, null);
        }
    }
    private record OpenDoor(BlockState lower, BlockState upper) {}
    private record Descent(BlockPos edge, BlockPos landing, long deadline) {}
    private Descent descent;
    private long descentEdgeSince;
    private final Set<BlockPos> triedDescents = new HashSet<>();
    private BlockPos surveyDestination;
    private BlockPos surveyStart;
    private long surveyDeadline;
    private boolean surveyPathStarted;
    private List<BlockPos> voxelWaypoints = List.of();
    private List<VoxelPathfinder.CorridorWaypoint> corridorWaypoints = List.of();
    private long worldMutationEpoch = 1L;
    private long cachedFieldEpoch;
    private BlockPos cachedFieldOrigin;
    private List<AABB> cachedFieldPlayerBoxes = List.of();
    private VoxelPathfinder.LocalDistanceField cachedField;
    private int voxelWaypointIndex;
    private int voxelProgressIndex = -1;
    private long voxelProgressDeadline;
    private double voxelBestDistance;
    private Vec3 navCheckPos;
    private long navCheckTick;
    private long forceManualUntil;
    private Path nativeSprintPath;
    private double nativeSpeed;
    private double voxelSpeed = 1.56;
    private long lastNativeMotionTick = Long.MIN_VALUE;
    private long lastVoxelMotionTick = Long.MIN_VALUE;
    private List<BlockPos> upcomingTargets = List.of();
    private Vec3 centeringGoal;
    private long centeringDeadline;
    private BlockPos priorityScaffoldTarget;
    private ScaffoldRoute pendingScaffoldRoute;
    private boolean fetchingScaffoldDirt;
    private int scaffoldFetchRequired;
    private long scaffoldFetchDeadline;
    private int scaffoldFetchRetries;

    FakePlayersWorker(ServerLevel level, BuildSite site, Set<Block> palette) {
        this.level = level;
        this.site = site;
        anchors = new HashSet<>(palette);
        anchors.addAll(site.worldCopy() ? BuildTerrain.NATURAL_SUPPORTS
                : Set.of(Blocks.GRASS_BLOCK, Blocks.DIRT, Blocks.BEDROCK));
    }

    @Override
    public void prepare(List<BuildPlan.Target> targets, boolean removals) {
        bumpWorldMutationEpoch();
        ceremonyLook = null;
        blockedScaffoldBases.clear();
        if (npc == null || !npc.isAlive()) {
            spawn();
        }
        if (site.survival()) {
            if (!available()) {
                throw Wire.conflict("npc_unavailable", "The survival worker and its inventory must be available");
            }
        } else {
            preparePreset(targets, removals);
        }
        halt();
        walked = 0;
        lastPosition = npc.position();
    }

    private void preparePreset(List<BuildPlan.Target> targets, boolean removals) {
        Map<Item, Integer> totals = new LinkedHashMap<>();
        for (BuildPlan.Target target : targets) {
            if (!target.upper()) {
                totals.merge(target.item(), target.units(), Integer::sum);
            }
            if (target.potPlant() != Items.AIR) {
                totals.merge(target.potPlant(), 1, Integer::sum);
            }
        }
        List<ItemStack> supplied = new ArrayList<>();
        for (Map.Entry<Item, Integer> total : totals.entrySet()) {
            int stackLimit = new ItemStack(total.getKey()).getMaxStackSize();
            for (int left = total.getValue(); left > 0; left -= stackLimit) {
                supplied.add(new ItemStack(total.getKey(), Math.min(left, stackLimit)));
            }
        }
        for (Item tool : List.of(Items.IRON_PICKAXE, Items.IRON_AXE)) {
            int existing = itemSlot(tool);
            if (existing >= 0) {
                supplied.add(npc.getInventory().getItem(existing).copy());
            } else if (removals) {
                supplied.add(new ItemStack(tool));
            }
        }
        if (npc.isVacant() || npc.isUnreconciled() || supplied.size() > npc.getInventory().getContainerSize()) {
            throw Wire.conflict("npc_unavailable", "The worker cannot accept the preset materials");
        }
        npc.getInventory().clearContent();
        for (int slot = 0; slot < supplied.size(); slot++) {
            npc.getInventory().setItem(slot, supplied.get(slot));
        }
    }

    @Override
    public void startSurvey() {
        ceremonyLook = null;
        boolean spawned = npc == null;
        if (spawned) {
            if (!surveyFooting(site.spawn())) {
                throw Wire.conflict("survey_unsafe_footing", "观察出生点没有安全站位。");
            }
            spawn();
        }
        if (!available() || Math.abs(npc.getY() - npc.blockPosition().getY()) > 0.15
                || !surveyFooting(npc.blockPosition())) {
            throw Wire.conflict("survey_unsafe_footing", "NPC 当前没有安全站位。");
        }
        halt();
    }

    @Override
    public void moveForSurvey(BlockPos goal) {
        if (!available() || !npc.blockPosition().closerThan(goal, SURVEY_RADIUS + 0.01)
                || !surveyFooting(goal)) {
            throw Wire.conflict("survey_unsafe_footing", "观察目标失载、过远或没有安全站位。");
        }
        BlockPos start = npc.blockPosition();
        if (start.equals(goal)) {
            throw Wire.conflict("survey_same_stance", "NPC 已站在该位置。");
        }
        surveyStart = start;
        surveyDestination = goal;
        surveyDeadline = level.getGameTime() + SURVEY_LIMIT_TICKS;
        surveyPathStarted = false;
        // A frozen FakePlayer can stand on the floor with its onGround flag unset.
        // Tick its ordinary physics before asking ground navigation for a route.
        npc.setNoAi(false);
    }

    @Override
    public boolean surveyArrived() {
        if (!available() || surveyDestination == null || !surveyFooting(surveyDestination)
                || !site.area().contains(npc.blockPosition().above()) || !level.hasChunkAt(npc.blockPosition())) {
            throw Wire.conflict("survey_route_changed", "观察移动已停止，站位或路线失效。");
        }
        if (npc.onGround() && npc.blockPosition().equals(surveyDestination)
                && surveyFooting(npc.blockPosition())) {
            halt();
            return true;
        }
        if (level.getGameTime() >= surveyDeadline) {
            throw Wire.conflict("survey_navigation_timeout", "观察移动超时，NPC 已停止。");
        }
        if (npc.isInWaterOrBubble() || npc.isInLava() || npc.fallDistance > 1.0f
                || !npc.blockPosition().closerThan(surveyStart, SURVEY_RADIUS + 1.5)) {
            throw Wire.conflict("survey_route_changed", "观察行走超出安全范围。");
        }
        if (!surveyPathStarted) {
            if (npc.onGround()) {
                if (!npc.blockPosition().equals(surveyStart) || !surveyFooting(surveyStart)) {
                    throw Wire.conflict("survey_route_changed", "观察起点已改变。");
                }
                Path path = npc.getNavigation().createPath(surveyDestination, 0);
                if (path == null || !path.canReach() || !surveyPath(path, surveyStart) || !npc.getNavigation().moveTo(path, 1.0)) {
                    throw Wire.conflict("survey_unreachable", "NPC 无法沿安全路径到达站位。");
                }
                surveyPathStarted = true;
            }
            return false;
        }
        Path path = npc.getNavigation().getPath();
        if (path == null || !path.getTarget().equals(surveyDestination) || !surveyPath(path, surveyStart)
                || npc.getNavigation().isDone()) {
            throw Wire.conflict("survey_route_changed", "NPC 无法继续沿安全范围内的观察路线移动。");
        }
        return false;
    }

    @Override
    public void lookForSurvey(BlockPos point) {
        if (!available() || !site.area().contains(point) || !level.hasChunkAt(point) || !surveyFooting(npc.blockPosition())
                || !npc.blockPosition().closerThan(point, 13)) {
            throw Wire.conflict("survey_target_outside_scope", "观察方向超出已加载、获准的近距离范围。");
        }
        Vec3 delta = Vec3.atCenterOf(point).subtract(npc.getEyePosition());
        float yaw = (float) (Mth.atan2(delta.z, delta.x) * Mth.RAD_TO_DEG) - 90;
        float pitch = (float) (-Mth.atan2(delta.y, delta.horizontalDistance()) * Mth.RAD_TO_DEG);
        npc.setYRot(yaw);
        npc.setYHeadRot(yaw);
        npc.setYBodyRot(yaw);
        npc.setXRot(pitch);
    }

    private boolean surveyPath(Path path, BlockPos start) {
        if (path.getNodeCount() > VoxelPathfinder.MAX_STEPS) {
            return false;
        }
        BlockPos previous = start;
        for (int i = 0; i < path.getNodeCount(); i++) {
            BlockPos node = path.getNode(i).asBlockPos();
            if (!surveyFooting(node) || !start.closerThan(node, SURVEY_RADIUS + 1)
                    || Math.abs(previous.getY() - node.getY()) > 1) {
                return false;
            }
            // Vanilla can skip to a diagonal node. Check both corner columns as well.
            if (previous.getX() != node.getX() && previous.getZ() != node.getZ()
                    && (!surveyFooting(new BlockPos(previous.getX(), node.getY(), node.getZ()))
                    || !surveyFooting(new BlockPos(node.getX(), node.getY(), previous.getZ())))) {
                return false;
            }
            previous = node;
        }
        return true;
    }

    private boolean surveyFooting(BlockPos feet) {
        if (!site.area().contains(feet) || !site.area().contains(feet.above())
                || !level.isInWorldBounds(feet.above()) || !level.hasChunkAt(feet)
                || !BuildTerrain.canStand(level, feet)) {
            return false;
        }
        for (BlockPos cell : List.of(feet.below(), feet, feet.above())) {
            if (WorldObservation.hazard(level.getBlockState(cell))) {
                return false;
            }
        }
        AABB bounds = npc == null ? new AABB(feet).expandTowards(0, 0.8, 0)
                : npc.getBoundingBox().move(Vec3.atBottomCenterOf(feet).subtract(npc.position()));
        return level.noCollision(npc, bounds);
    }

    @Override
    public List<Stance> workStances(WorkStep step) {
        if (!available() || !surveyFooting(npc.blockPosition())) {
            return List.of();
        }
        BlockPos start = npc.blockPosition();
        ItemStack stack = new ItemStack(Warehouse.item(step));
        return stances(step.pos(), npc.position()).stream()
                .filter(pos -> !pos.equals(start) && start.closerThan(pos, SURVEY_RADIUS + 0.01) && surveyFooting(pos))
                .limit(24)
                .filter(pos -> !surveyedTerrain || reachableSurveyStance(start, pos))
                .map(pos -> new Stance(pos, chooseAim(step, stack, Vec3.atBottomCenterOf(pos)) != null))
                .sorted(Comparator.comparing(Stance::canWork).reversed())
                .limit(6).toList();
    }

    private boolean reachableSurveyStance(BlockPos start, BlockPos goal) {
        Path path = npc.getNavigation().createPath(goal, 0);
        return path != null && path.canReach() && surveyPath(path, start);
    }

    private void spawn() {
        BlockPos feet = site.spawn();
        if (!canStand(feet)) {
            throw Wire.conflict("spawn_blocked", "The approved NPC spawn has no walkable floor");
        }
        FakePlayerEntity worker = new FakePlayerEntity(level);
        worker.moveTo(feet.getX() + 0.5, feet.getY(), feet.getZ() + 0.5, 0, 0);
        worker.setCustomName(Component.literal("MC Builder"));
        worker.setCustomNameVisible(true);
        worker.setPersistenceRequired();
        worker.setJobPaused(true);
        worker.addTag(ForgeBridge.MOD_ID);
        PossessionReconciler.reconcile(worker, level);
        if (worker.isUnreconciled() || worker.isVacant()) {
            throw Wire.conflict("npc_unavailable", "Fake Players could not initialize the worker inventory");
        }
        if (!level.noCollision(worker) || !level.addFreshEntity(worker)) {
            throw Wire.conflict("spawn_blocked", "Could not spawn players:fake_player at the approved position");
        }
        bind(worker);
    }

    private void bind(FakePlayerEntity worker) {
        npc = worker;
        npc.getNavigation().stop();
        npc.setJobPaused(true);
        npc.setNoAi(false);
        npc.setMaxUpStep(0.6F);
        npc.setCanPickUpLoot(true);
        // Construction owns movement and look heading; idle greeting look-at runs explicitly in tickLife(true).
        npc.removeAllGoals(goal -> !(goal instanceof net.minecraft.world.entity.ai.goal.FloatGoal));
        if (npc.getNavigation() instanceof GroundPathNavigation ground) {
            ground.setCanPassDoors(true);
            ground.setCanOpenDoors(true);
        }
        for (BlockPathTypes hazard : List.of(BlockPathTypes.LAVA, BlockPathTypes.DAMAGE_FIRE,
                BlockPathTypes.DANGER_FIRE, BlockPathTypes.POWDER_SNOW)) {
            npc.setPathfindingMalus(hazard, -1.0F);
        }
        actor = new FakePlayer(level, new GameProfile(npc.getUUID(), "MCBuilder"));
        actor.gameMode.changeGameModeForPlayer(GameType.SURVIVAL);
        lastPosition = npc.position();
    }

    @Override
    public boolean attach(UUID id) {
        if (npc != null && id.equals(npc.getUUID()) && available()) {
            return true;
        }
        if (!(level.getEntity(id) instanceof FakePlayerEntity worker)
                || !worker.getTags().contains(ForgeBridge.MOD_ID) || !worker.isAlive()
                || worker.isVacant() || !withinWorkerTether(worker.blockPosition())) {
            return false;
        }
        PossessionReconciler.reconcile(worker, level);
        if (worker.isUnreconciled()) {
            return false;
        }
        bind(worker);
        return available();
    }

    @Override
    public UUID id() {
        return npc == null ? null : npc.getUUID();
    }

    @Override
    public boolean isActor(Entity entity) {
        return entity != null && (entity == actor || entity == npc);
    }

    private boolean available() {
        return npc != null && npc.isAlive() && !npc.isVacant() && !npc.isUnreconciled()
                && !npc.isPassenger() && withinWorkerTether(npc.blockPosition());
    }

    @Override
    public void profile(BuildPerformance performance) {
        this.performance = performance;
    }

    @Override
    public String activity() {
        if (fabrication != null && fabricationPickups.isEmpty()) {
            return "processing_materials";
        }
        if (destination != null) {
            return "navigating";
        }
        if (obstruction != null) {
            return "waiting_for_space";
        }
        return recoveringScaffold ? "cleaning_scaffolds"
                : (scaffoldRoute != null || fetchingScaffoldDirt) ? "scaffolding"
                : mining != null ? "mining" : "working";
    }

    @Override
    public Vec3 position() {
        return available() ? npc.position() : null;
    }

    BlockPos stanceFeetPos() {
        BlockPos raw = npc.blockPosition();
        var rawShape = level.getBlockState(raw).getCollisionShape(level, raw);
        BlockPos cand = (!rawShape.isEmpty() && rawShape.max(Direction.Axis.Y) <= 0.5625 && npc.getY() >= raw.getY() + 0.35)
                ? raw.above()
                : raw;
        if (canStand(cand)) {
            return cand;
        }
        if (canStand(cand.above()) && npc.getY() >= raw.getY() + 0.35) {
            return cand.above();
        }
        double x = npc.getX();
        double z = npc.getZ();
        for (double ox : new double[]{-0.29, 0.29, 0.0}) {
            for (double oz : new double[]{0.0, -0.29, 0.29}) {
                for (int dy : new int[]{0, 1}) {
                    BlockPos corner = new BlockPos(Mth.floor(x + ox), raw.getY() + dy, Mth.floor(z + oz));
                    if (canStand(corner)) {
                        return corner;
                    }
                }
            }
        }
        return cand;
    }

    boolean hasDirectDeckStance(WorkStep step) {
        return Double.isFinite(directDeckDistance(step, 18.0));
    }

    double directDeckDistance(WorkStep step, double maxCost) {
        if (!available() || !npc.onGround() || step.remove()) {
            return Double.POSITIVE_INFINITY;
        }
        int slot = supplySlot(step);
        if (slot < 0) {
            return Double.POSITIVE_INFINITY;
        }
        ItemStack stack = npc.getInventory().getItem(slot);
        BlockPos here = stanceFeetPos();
        int feetY = here.getY();
        LiveVoxelView view = new LiveVoxelView();
        VoxelPathfinder.LocalDistanceField field = localDistanceField(view, here);
        double bestCost = Double.POSITIVE_INFINITY;
        for (int dx = -3; dx <= 3; dx++) {
            for (int dz = -3; dz <= 3; dz++) {
                if (dx * dx + dz * dz > 13) {
                    continue;
                }
                for (int dy = -1; dy <= 1; dy++) {
                    BlockPos cand = new BlockPos(step.pos().getX() + dx, feetY + dy, step.pos().getZ() + dz);
                    SimPos candidate = toSimPos(cand);
                    if (!site.area().contains(cand)) {
                        continue;
                    }
                    double cost = cand.equals(here) ? 0.0 : field.costTo(candidate);
                    if (!Double.isFinite(cost) || cost > maxCost || cost >= bestCost || !view.canStand(candidate)) {
                        continue;
                    }
                    Vec3 point = standPoint(view, cand);
                    if (geometricAim(step, stack, point) != null && !wouldTrapAtStance(view, step, point, null)) {
                        bestCost = cost;
                        if (bestCost == 0.0) {
                            return 0.0;
                        }
                    }
                }
            }
        }
        return bestCost;
    }

    @Override
    public boolean canPlaceHere(WorkStep step) {
        if (!available() || !npc.onGround() || new AABB(step.pos()).intersects(npc.getBoundingBox())) {
            return false;
        }
        int slot = supplySlot(step);
        return slot >= 0 && chooseAim(step, npc.getInventory().getItem(slot), npc.position()) != null
                && level.isUnobstructed(step.after(), step.pos(), net.minecraft.world.phys.shapes.CollisionContext.of(actor));
    }

    @Override
    public Result act(WorkStep step, String approach) {
        if (tickDescent()) {
            return null;
        }
        if (!available()) {
            return failure("npc_unavailable");
        }
        if (recoveringScaffold) {
            if (!cleanScaffolds()) {
                return null;
            }
            recoveringScaffold = false;
        }
        if (fetchingScaffoldDirt) {
            return tickScaffoldDirtFetch();
        }
        if (!step.pos().equals(actionTarget)) {
            clearScaffoldFetchState();
            haltAction();
            actionTarget = step.pos();
        }
        if (jumpBlock != null) {
            return finishScaffoldJump();
        }
        Vec3 current = trackPosition();
        Item item = Warehouse.item(step);
        int slot = item == Items.AIR ? -1 : supplySlot(step);
        if (item != Items.AIR && slot < 0 && !Warehouse.optionalTool(step)) {
            return failure(step.remove() ? "out_of_tool" : "out_of_material");
        }
        ItemStack stack = slot < 0 ? ItemStack.EMPTY : npc.getInventory().getItem(slot);
        npc.setDisplayItem(stack);
        boolean upper = "upper_stance".equals(approach);
        int platformY = step.pos().getY() - 1;
        boolean intersectsWorker = !step.remove() && new AABB(step.pos()).intersects(npc.getBoundingBox());
        Aim aim = intersectsWorker || upper && current.y < platformY ? null : chooseAim(step, stack, current);
        if (aim != null) {
            if (!step.remove() && !level.isUnobstructed(step.after(), step.pos(),
                    net.minecraft.world.phys.shapes.CollisionContext.of(actor))) {
                return avoidObstruction(step, stack, current, aim);
            }
            obstruction = null;
            stopNavigation();
            Result result = step.remove() ? mine(step, slot, aim) : useItem(step.target(), slot, aim);
            if (result != null && result.status().equals("placed")) {
                blockedScaffoldBases.remove(step.pos());
            }
            return result;
        }
        if (scaffoldRoute != null) {
            return climbScaffold();
        }
        if ("scaffold".equals(approach) && deadline == 0 && npc.onGround() && findScaffold(step, stack)) {
            return null;
        }
        stopMining();
        BlockPos feet = npc.blockPosition();
        String unreachable = step.remove() ? "no_reachable_break_stance" : "no_reachable_placement_stance";
        Predicate<Vec3> canAim = stance -> (!upper || stance.y >= platformY)
                && !(intersectsWorker && stance.equals(current)) && geometricAim(step, stack, stance) != null;
        BiPredicate<VoxelWorldView, Vec3> safeStance = (view, stance) -> !wouldTrapAtStance(view, step, stance, null);
        if (scaffolds.containsKey(feet.below()) && npc.onGround()) {
            int maxExtendY = Math.min(Math.max(step.pos().getY() + 3, feet.getY() + 2), site.area().max().getY() + 1);
            ScaffoldRoute higher = scaffoldRouteAt(step, stack, feet, maxExtendY, false);
            if (higher != null) {
                scaffoldRoute = higher;
                deadline = level.getGameTime() + MOVE_LIMIT_TICKS;
                return climbScaffold();
            }
            // Step across when the finished structure offers a reachable platform at this height.
            if (navigate(step.pos(), current, stance -> stance.y >= feet.getY() - 1
                    && canAim.test(stance), safeStance, unreachable, 3) == null) {
                return null;
            }
            blockedScaffoldBases.computeIfAbsent(step.pos(), ignored -> new HashSet<>()).add(feet.below());
            if (blockedScaffoldBases.size() > MAX_BLOCKED_SCAFFOLD_TARGETS) {
                blockedScaffoldBases.remove(blockedScaffoldBases.keySet().iterator().next());
            }
            recoveringScaffold = true;
            triedStances.clear();
            deadline = 0;
            return null;
        }
        String trouble = navigate(step.pos(), current, canAim, safeStance, unreachable, 3);
        if (trouble == null) {
            return null;
        }
        if (npc.onGround() && findScaffold(step, stack)) {
            return null;
        }
        if (startDescent(step.pos())) {
            return null;
        }
        if (startStepUpEscape(site.spawn())) {
            return null;
        }
        if (!scaffolds.isEmpty()) {
            triedStances.clear();
            deadline = 0;
            recoveringScaffold = true;
            return null;
        }
        return deferred(trouble);
    }

    private Result avoidObstruction(WorkStep step, ItemStack stack, Vec3 current, Aim aim) {
        long now = level.getGameTime();
        if (!step.pos().equals(obstruction)) {
            haltAction();
            obstruction = step.pos();
            obstructionSince = now;
            nudged = false;
            triedStances.add(npc.blockPosition());
            navigate(step.pos(), current, feet -> chooseAim(step, stack, feet) != null, "no_alternate_stance");
        }
        if (now - obstructionSince >= NUDGE_AFTER_TICKS) {
            if (!nudged) {
                lookAndSwing(aim);
                nudged = true;
            }
            AABB dangerBox = new AABB(step.pos()).inflate(0.45);
            for (Mob mob : level.getEntitiesOfClass(Mob.class, dangerBox, e -> e.isAlive() && e != npc)) {
                nudgeObstructingMob(mob, step.pos());
            }
        }
        if (now - obstructionSince >= DEFER_AFTER_TICKS) {
            obstruction = null;
            nudged = false;
            return deferred("waiting_for_space");
        }
        return null;
    }

    private void nudgeObstructingMob(Mob mob, BlockPos blockedPos) {
        BlockPos mobPos = mob.blockPosition();
        BlockPos bestEscape = null;
        double bestScore = Double.MAX_VALUE;
        boolean wideMob = mob.getBbWidth() > 0.9F;
        for (int radius = 2; radius <= 4 && bestEscape == null; radius++) {
            for (int dx = -radius; dx <= radius; dx++) {
                for (int dz = -radius; dz <= radius; dz++) {
                    if (Math.max(Math.abs(dx), Math.abs(dz)) != radius) {
                        continue;
                    }
                    for (int dy : new int[]{0, 1, -1, 2}) {
                        BlockPos cand = blockedPos.offset(dx, dy, dz);
                        if (!site.area().contains(cand) || cand.equals(npc.blockPosition())
                                || !BuildTerrain.canStand(level, cand)) {
                            continue;
                        }
                        if (wideMob) {
                            AABB candBox = mob.getDimensions(mob.getPose())
                                    .makeBoundingBox(cand.getX() + 0.5, cand.getY(), cand.getZ() + 0.5);
                            if (!level.noCollision(mob, candBox) || candBox.intersects(new AABB(blockedPos))) {
                                continue;
                            }
                        }
                        double d = cand.distSqr(mobPos) + Math.abs(cand.getY() - mobPos.getY()) * 1.5;
                        if (d < bestScore) {
                            bestScore = d;
                            bestEscape = cand;
                        }
                    }
                }
            }
        }
        double vx;
        double vz;
        boolean needHop = mob.horizontalCollision || mobPos.getY() <= blockedPos.getY();
        if (bestEscape != null) {
            mob.getNavigation().moveTo(bestEscape.getX() + 0.5, bestEscape.getY(), bestEscape.getZ() + 0.5, 1.35);
            vx = (bestEscape.getX() + 0.5) - mob.getX();
            vz = (bestEscape.getZ() + 0.5) - mob.getZ();
            needHop = needHop || bestEscape.getY() > mob.getBlockY();
        } else {
            vx = mob.getX() - (blockedPos.getX() + 0.5);
            vz = mob.getZ() - (blockedPos.getZ() + 0.5);
            if (Math.abs(vx) < 0.05 && Math.abs(vz) < 0.05) {
                vx = 1.0;
            }
        }
        double norm = Math.hypot(vx, vz);
        if (norm > 1.0E-4) {
            double ux = vx / norm;
            double uz = vz / norm;
            if (needHop && mob.onGround()) {
                mob.getJumpControl().jump();
                mob.push(0.42 * ux, 0.44, 0.42 * uz);
            } else {
                mob.push(0.36 * ux, 0.0, 0.36 * uz);
            }
            mob.hasImpulse = true;
        }
    }

    @Override
    public void useScaffolds(Map<BlockPos, BlockState> blocks, Set<BlockPos> targets, boolean surveyedTerrain) {
        scaffolds = blocks;
        designCells = targets;
        this.surveyedTerrain = surveyedTerrain;
    }

    @Override
    public void useSupplyArea(BlockPos center) {
        if (!java.util.Objects.equals(supplyCenter, center)) {
            skippedStock.clear();
            bumpWorldMutationEpoch();
        }
        supplyCenter = center;
    }

    @Override
    public boolean inspectStock(BlockPos pos) {
        if (!available() || !level.hasChunkAt(pos) || level.getBlockEntity(pos) == null) {
            return true;
        }
        Vec3 current = trackPosition();
        Aim aim = chestAim(pos, current);
        if (aim != null) {
            lookAndSwing(aim);
            haltAction();
            return true;
        }
        return navigate(pos, current, feet -> chestAim(pos, feet) != null, "warehouse_unreachable") != null;
    }

    private boolean canTravelAt(BlockPos pos) {
        var box = site.area();
        boolean inFootprintWithRoofHeadroom = pos.getX() >= box.min().getX() && pos.getX() <= box.max().getX()
                && pos.getZ() >= box.min().getZ() && pos.getZ() <= box.max().getZ()
                && pos.getY() >= box.min().getY() && pos.getY() <= box.max().getY() + 4;
        return inFootprintWithRoofHeadroom || supplyCenter != null && supplyCenter.distSqr(pos) <= 16 * 16;
    }

    private boolean withinWorkerTether(BlockPos pos) {
        if (canTravelAt(pos)) {
            return true;
        }
        var box = site.area();
        boolean nearFootprint = pos.getX() >= box.min().getX() - 3 && pos.getX() <= box.max().getX() + 3
                && pos.getZ() >= box.min().getZ() - 3 && pos.getZ() <= box.max().getZ() + 3
                && pos.getY() >= box.min().getY() - 2 && pos.getY() <= box.max().getY() + 6;
        return nearFootprint || supplyCenter != null && supplyCenter.distSqr(pos) <= 19 * 19;
    }

    private boolean findScaffold(WorkStep step, ItemStack stack) {
        return findScaffold(step, stack, false);
    }

    private boolean findScaffold(WorkStep step, ItemStack stack, boolean cleanup) {
        BlockPos target = step.pos();
        int feetY = stanceFeetPos().getY();
        int refGroundY = Math.min(feetY, site.spawn().getY());
        if (!surveyedTerrain && !cleanup && target.getY() < refGroundY + 2) {
            return false;
        }
        int accessHeight = cleanup ? Math.max(target.getY(), feetY) + 3 : target.getY() + 3;
        int highest = Math.min(accessHeight, site.area().max().getY() + 1);
        int lowest = site.area().min().getY();
        List<ScaffoldRoute> routes = new ArrayList<>();
        Set<BlockPos> blocked = blockedScaffoldBases.getOrDefault(target, Set.of());
        BlockPos center = new BlockPos(target.getX(), 0, target.getZ());
        for (BlockPos horizontal : BlockPos.withinManhattan(center, STANCE_RADIUS, 0, STANCE_RADIUS)) {
            if (horizontal.distSqr(center) > 18) {
                continue;
            }
            for (int y = highest - 1; y >= lowest; y--) {
                BlockPos base = new BlockPos(horizontal.getX(), y, horizontal.getZ());
                if (blocked.contains(base) || !canTravelAt(base) || !canTravelAt(base.above()) || !canStand(base)) {
                    continue;
                }
                ScaffoldRoute route = scaffoldRouteAt(step, stack, base, highest, cleanup);
                if (route != null) {
                    routes.add(route);
                }
            }
        }
        if (!cleanup && !step.remove()) {
            List<SimPos> validWorkStances = new ArrayList<>();
            for (BlockPos st : stances(target, npc.position(), 3)) {
                if (canStand(st) && chooseAim(step, stack, BuildTerrain.standPoint(level, st)) != null) {
                    validWorkStances.add(toSimPos(st));
                }
            }
            if (!validWorkStances.isEmpty()) {
                List<SimConstructionSafety.EaveScaffoldRoute> eaveRoutes =
                        SimConstructionSafety.findEavePlatformScaffoldRoutes(
                                voxelView(),
                                toSimPos(stanceFeetPos()),
                                validWorkStances,
                                toSimPos(target),
                                site.area().min().getY(),
                                site.area().max().getY(),
                                sp -> scaffoldCell(toBlockPos(sp))
                        );
                for (SimConstructionSafety.EaveScaffoldRoute er : eaveRoutes) {
                    BlockPos base = toBlockPos(er.base());
                    if (!blocked.contains(base) && canTravelAt(base) && canTravelAt(base.above()) && canStand(base)) {
                        routes.add(new ScaffoldRoute(base, er.workY(), toBlockPos(er.eaveFeet())));
                    }
                }
            }
        }
        int dirt = count(Items.DIRT);
        int chestDirt = site.survival() && supplyCenter != null && workshop != null
                ? Warehouse.stocked(Warehouse.scan(level, site, new Warehouse.Source(workshop.owner, supplyCenter)))
                        .getOrDefault(Items.DIRT, 0)
                : 0;
        Set<BlockPos> suppliedBases = new HashSet<>();
        for (ScaffoldRoute route : routes) {
            int reserve = route.boardGoal() != null && route.workY() > site.spawn().getY() + maxSafeDrop() ? 2 : 0;
            int shortage = route.workY() - route.base().getY() + reserve - dirt;
            if (!site.survival() || shortage <= 0 || chestDirt >= shortage
                    || (!surveyedTerrain && scaffoldSoil(route.base(), BuildTerrain.standPoint(level, route.base()),
                            shortage).size() >= shortage)) {
                suppliedBases.add(route.base());
            }
        }
        List<BlockPos> airUpcoming = upcomingTargets.isEmpty() ? List.of() : collectAirUpcomingTargets();
        Comparator<ScaffoldRoute> order = Comparator.<ScaffoldRoute, Boolean>comparing(route -> !suppliedBases.contains(route.base()))
                .thenComparingInt(route -> route.workY() - route.base().getY())
                .thenComparingDouble(route -> route.base().distSqr(npc.blockPosition())
                        - (airUpcoming.isEmpty() ? 0.0
                        : 3.5 * countQuickCoReachable(
                                route.boardGoal() != null ? route.boardGoal()
                                        : new BlockPos(route.base().getX(), route.workY(), route.base().getZ()),
                                airUpcoming)));
        routes.sort(order);
        for (ScaffoldRoute route : routes) {
            if (route.base().equals(stanceFeetPos())) {
                stopNavigation();
                scaffoldRoute = route;
                sayOccasionally("屋顶这里够不着，我搭几个垫脚块，上去就好。");
                deadline = level.getGameTime() + MOVE_LIMIT_TICKS;
                return true;
            }
            if (moveAlongNativeOrVoxelPath(route.base(), 1.56)) {
                destination = route.base();
                scaffoldRoute = route;
                sayOccasionally("屋顶这里够不着，我搭几个垫脚块，上去就好。");
                deadline = level.getGameTime() + MOVE_LIMIT_TICKS;
                return true;
            }
        }
        for (ScaffoldRoute route : routes) {
            BlockPos base = route.base();
            if (base.getY() <= feetY - 2 && suppliedBases.contains(base) && startDescent(base)) {
                return true;
            }
        }
        for (ScaffoldRoute route : routes) {
            if (suppliedBases.contains(route.base()) && startStepUpEscape(route.base())) {
                return true;
            }
        }
        return false;
    }

    private ScaffoldRoute scaffoldRouteAt(WorkStep step, ItemStack stack, BlockPos base, int highest, boolean cleanup) {
        if (blockedScaffoldBases.getOrDefault(step.pos(), Set.of()).contains(base)
                || BuildTerrain.standPoint(level, base).y < base.getY() - 0.125) {
            return null;
        }
        for (int workY = base.getY() + 1; workY <= highest; workY++) {
            BlockPos feet = new BlockPos(base.getX(), workY, base.getZ());
            if (!scaffoldCell(feet.below()) || !freeColumn(feet)) {
                break;
            }
            if (chooseAim(step, stack, Vec3.atBottomCenterOf(feet), base) != null
                    || cleanup && scaffoldExit(step, feet)) {
                return new ScaffoldRoute(base, workY);
            }
        }
        return null;
    }

    private boolean scaffoldExit(WorkStep step, BlockPos feet) {
        for (Direction side : Direction.Plane.HORIZONTAL) {
            BlockPos landing = feet;
            for (int distance = 1; distance <= STANCE_RADIUS; distance++) {
                landing = descentLanding(landing.relative(side), maxSafeDrop());
                if (landing == null || !canTravelAt(landing) || !canTravelAt(landing.above())) {
                    break;
                }
                if (chooseAim(step, ItemStack.EMPTY, BuildTerrain.standPoint(level, landing)) != null) {
                    return true;
                }
            }
        }
        return false;
    }

    private boolean replaceableScaffoldCellState(BlockState state) {
        return state.isAir()
                || (state.canBeReplaced()
                && state.getFluidState().isEmpty()
                && state.getCollisionShape(level, BlockPos.ZERO).isEmpty()
                && !Clearance.managed(state)
                && !Clearance.pairedPlant(state));
    }

    private boolean freeColumn(BlockPos feet) {
        return canTravelAt(feet) && canTravelAt(feet.above()) && level.hasChunkAt(feet)
                && level.isInWorldBounds(feet.above())
                && replaceableScaffoldCellState(level.getBlockState(feet))
                && replaceableScaffoldCellState(level.getBlockState(feet.above()));
    }

    private boolean scaffoldCell(BlockPos pos) {
        return site.canWorkAt(level, pos) && replaceableScaffoldCellState(level.getBlockState(pos))
                && (site.area().contains(pos.below()) || !level.getBlockState(pos.below()).is(Blocks.GRASS_BLOCK))
                && new Clearance(level, site).mutationRisk(pos, TEMPORARY_BLOCK, true, Set.of()) == null;
    }

    private Result climbScaffold() {
        npc.setSprinting(false);
        if (deadline > 0 && level.getGameTime() >= deadline) {
            return abandonScaffold("scaffold_route_blocked");
        }
        BlockPos feet = stanceFeetPos();
        BlockPos base = scaffoldRoute.base();
        BlockPos boardGoal = scaffoldRoute.boardGoal();
        if (boardGoal != null && feet.equals(boardGoal)) {
            haltAction();
            return null;
        }
        if (boardGoal != null && feet.getX() == base.getX() && feet.getZ() == base.getZ()
                && feet.getY() >= scaffoldRoute.workY()) {
            if (!canStand(boardGoal)) {
                return abandonScaffold("scaffold_aim_changed");
            }
            if (advanceSegmentedNavigation(1.0) || !npc.getNavigation().isDone()) {
                return null;
            }
            if (moveAlongNativeOrVoxelPath(boardGoal, 0.90)) {
                destination = boardGoal;
                return null;
            }
            Vec3 boardPt = BuildTerrain.standPoint(level, boardGoal);
            npc.getMoveControl().setWantedPosition(boardPt.x, boardPt.y, boardPt.z, 0.90);
            if (npc.onGround() && boardPt.y > npc.getY() + 0.4) {
                npc.getJumpControl().jump();
            }
            return null;
        }
        if (feet.getX() != base.getX() || feet.getZ() != base.getZ() || feet.getY() < base.getY()) {
            if (advanceSegmentedNavigation(1.56)) {
                return null;
            }
            Vec3 approach = BuildTerrain.standPoint(level, base);
            if (npc.position().distanceToSqr(approach) <= 1.5) {
                npc.getMoveControl().setWantedPosition(approach.x, approach.y, approach.z, 0.85);
                return null;
            }
            return npc.getNavigation().isDone() ? abandonScaffold("scaffold_route_blocked") : null;
        }
        if (!npc.onGround()) {
            return null;
        }
        if (feet.getY() >= scaffoldRoute.workY()) {
            return abandonScaffold("scaffold_aim_changed");
        }
        if (!scaffoldCell(feet) || !freeColumn(feet.above())) {
            return abandonScaffold("scaffold_route_blocked");
        }
        int rise = scaffoldRoute.workY() - feet.getY();
        int reserve = scaffoldRoute.boardGoal() != null && scaffoldRoute.workY() > site.spawn().getY() + maxSafeDrop() ? 2 : 0;
        if (count(Items.DIRT) < rise) {
            if (!site.survival()) {
                npc.getInventory().addItem(new ItemStack(Items.DIRT, Math.min(64, Math.max(32, rise + reserve))));
                if (supplySlot(Items.DIRT) < 0) {
                    return failure("scaffold_material");
                }
            } else if (supplyCenter != null && workshop != null
                    && Warehouse.stocked(Warehouse.scan(level, site, new Warehouse.Source(workshop.owner, supplyCenter)))
                            .getOrDefault(Items.DIRT, 0) > 0) {
                return beginScaffoldDirtFetch(rise + reserve);
            } else if (!surveyedTerrain && gatherScaffoldDirt(feet)) {
                return null;
            } else {
                return beginScaffoldDirtFetch(rise + reserve);
            }
        }
        Vec3 center = Vec3.atBottomCenterOf(feet);
        if (center.subtract(npc.position()).horizontalDistanceSqr() > 0.035) {
            npc.getMoveControl().setWantedPosition(center.x, center.y, center.z, 0.9);
            return null;
        }
        stopNavigation();
        npc.setDeltaMovement(0, npc.getDeltaMovement().y, 0);
        jumpBlock = feet.immutable();
        jumpStarted = level.getGameTime();
        npc.getJumpControl().jump();
        return null;
    }

    private List<BlockPos> scaffoldSoil(BlockPos feet, Vec3 stance, int limit) {
        var guard = new Clearance(level, site);
        BlockPos footing = feet.below();
        List<BlockPos> usable = new ArrayList<>();
        for (BlockPos dirt : BlockPos.withinManhattan(footing, 3, 1, 3)) {
            if (dirt.getX() == footing.getX() && dirt.getZ() == footing.getZ()) {
                continue;
            }
            if (scaffoldSoilAt(dirt, guard) && chestAim(dirt, stance) != null) {
                usable.add(dirt.immutable());
                if (usable.size() >= limit) {
                    break;
                }
            }
        }
        return usable;
    }

    private boolean gatherScaffoldDirt(BlockPos feet) {
        for (BlockPos dirt : scaffoldSoil(feet, npc.position(), 16)) {
            BlockState actual = level.getBlockState(dirt);
            Aim hit = chestAim(dirt, npc.position());
            var target = new BuildPlan.Target(dirt, dirt, actual, Items.DIRT);
            ScaffoldRoute route = scaffoldRoute;
            BlockPos cleanupTarget = scaffoldCleanupAccess;
            long scaffoldDeadline = deadline;
            int before = count(Items.DIRT);
            Result result = mine(new WorkStep(target, actual, true, true), optionalToolSlot(actual), hit);
            scaffoldRoute = route;
            scaffoldCleanupAccess = cleanupTarget;
            deadline = scaffoldDeadline;
            if (result == null) {
                return true;
            }
            scaffoldDirtCollected += Math.max(0, count(Items.DIRT) - before);
            if (result.status().equals("removed")) {
                return true;
            }
        }
        return false;
    }

    private Result finishScaffoldJump() {
        BlockPos pos = jumpBlock;
        if (level.getGameTime() - jumpStarted > 20 || !scaffoldCell(pos)) {
            return abandonScaffold("scaffold_jump_blocked");
        }
        if (npc.getBoundingBox().minY < pos.getY() + 1.0) {
            return null;
        }
        int slot = supplySlot(Items.DIRT);
        if (slot < 0) {
            return failure("scaffold_material");
        }
        var target = new BuildPlan.Target(pos, pos, TEMPORARY_BLOCK, Items.DIRT);
        var aim = chooseAim(new WorkStep(target, Blocks.AIR.defaultBlockState(), false),
                npc.getInventory().getItem(slot), npc.position());
        if (aim == null) {
            return null;
        }
        ScaffoldRoute route = scaffoldRoute;
        BlockPos cleanupTarget = scaffoldCleanupAccess;
        long scaffoldDeadline = deadline;
        useItem(target, slot, aim);
        scaffoldRoute = route;
        scaffoldCleanupAccess = cleanupTarget;
        deadline = scaffoldDeadline;
        if (!level.getBlockState(pos).is(Blocks.DIRT)) {
            return abandonScaffold("scaffold_jump_blocked");
        }
        scaffolds.put(pos, TEMPORARY_BLOCK);
        jumpBlock = null;
        performance.event("scaffold_placed");
        sayOccasionally("这边有点高，我先垫几格，做完再收走。");
        return null;
    }

    private Result abandonScaffold(String reason) {
        if (actionTarget != null && scaffoldRoute != null) {
            blockedScaffoldBases.computeIfAbsent(actionTarget, ignored -> new HashSet<>()).add(scaffoldRoute.base());
            if (blockedScaffoldBases.size() > MAX_BLOCKED_SCAFFOLD_TARGETS) {
                blockedScaffoldBases.remove(blockedScaffoldBases.keySet().iterator().next());
            }
        }
        return deferred(reason);
    }

    boolean reclaimScaffoldFor(BlockPos targetPos) {
        priorityScaffoldTarget = targetPos;
        try {
            if (!stillScaffold(targetPos)) {
                return true;
            }
            cleanScaffolds(false);
            return !stillScaffold(targetPos);
        } finally {
            priorityScaffoldTarget = null;
        }
    }

    private boolean priorityScaffoldColumn(BlockPos pos) {
        return priorityScaffoldTarget != null
                && pos.getX() == priorityScaffoldTarget.getX()
                && pos.getZ() == priorityScaffoldTarget.getZ()
                && pos.getY() >= priorityScaffoldTarget.getY();
    }

    boolean reclaimScaffoldBeforeCap(BlockPos topScaffold) {
        if (!stillScaffold(topScaffold)) {
            return true;
        }
        if (available() && npc.onGround()) {
            BlockPos feet = stanceFeetPos();
            if (feet.equals(topScaffold.above())) {
                VoxelWorldView view = SimConstructionSafety.withHypotheticalPlacement(
                        voxelView(), toSimPos(topScaffold), SimBlockState.AIR);
                SimPos spawnSim = toSimPos(site.spawn());
                int maxY = site.area().max().getY();
                Predicate<SimPos> isOtherSc = sp -> !(sp.x() == topScaffold.getX() && sp.z() == topScaffold.getZ())
                        && stillScaffold(toBlockPos(sp));
                for (Direction side : Direction.Plane.HORIZONTAL) {
                    BlockPos rim = feet.relative(side);
                    if (!canTravelAt(rim) || !canTravelAt(rim.above()) || stillScaffold(rim.below()) || !canStand(rim)) {
                        continue;
                    }
                    if (!SimConstructionSafety.canEscapeChamber(view, spawnSim, maxY, isOtherSc, toSimPos(rim), maxSafeDrop())) {
                        continue;
                    }
                    if (moveAlongNativeOrVoxelPath(rim, 0.95)) {
                        destination = rim;
                        return false;
                    }
                }
            }
            priorityScaffoldTarget = topScaffold;
            try {
                cleanScaffolds(false);
                return !stillScaffold(topScaffold);
            } catch (Wire.Problem problem) {
                if (!stillScaffold(topScaffold)) {
                    return true;
                }
                if (destination != null && (!npc.getNavigation().isDone() || !voxelWaypoints.isEmpty())) {
                    return false;
                }
                BlockPos currentFeet = stanceFeetPos();
                boolean seversCurrentEscape = currentFeet.getY() > site.spawn().getY() + maxSafeDrop()
                        && wouldSeverRoofEscape(currentFeet, topScaffold);
                if (!seversCurrentEscape && hasBottomUpGroundApproach(topScaffold)) {
                    return true;
                }
                throw problem;
            } finally {
                priorityScaffoldTarget = null;
            }
        }
        return false;
    }

    private boolean hasBottomUpGroundApproach(BlockPos topScaffold) {
        BlockPos lowest = topScaffold;
        for (BlockPos cand : scaffolds.keySet()) {
            if (cand.getX() == topScaffold.getX() && cand.getZ() == topScaffold.getZ()
                    && cand.getY() < lowest.getY() && stillScaffold(cand)) {
                lowest = cand;
            }
        }
        VoxelWorldView view = voxelView();
        SimPos spawnSim = toSimPos(site.spawn());
        int maxY = site.area().max().getY();
        Predicate<SimPos> isOtherSc = sp -> !(sp.x() == topScaffold.getX() && sp.z() == topScaffold.getZ())
                && stillScaffold(toBlockPos(sp));
        for (Direction side : Direction.Plane.HORIZONTAL) {
            BlockPos adj = lowest.relative(side);
            for (BlockPos approach : new BlockPos[]{adj, adj.below()}) {
                if (!canTravelAt(approach) || !canTravelAt(approach.above())
                        || stillScaffold(approach) || stillScaffold(approach.above())
                        || !canStand(approach)) {
                    continue;
                }
                if (chestAim(lowest, BuildTerrain.standPoint(level, approach)) == null) {
                    continue;
                }
                if (SimConstructionSafety.canEscapeChamber(view, spawnSim, maxY, isOtherSc, toSimPos(approach), maxSafeDrop())) {
                    return true;
                }
            }
        }
        return false;
    }

    @Override
    public ScaffoldCleanup scaffoldCleanup() {
        BlockPos underfoot = npc == null ? null : npc.blockPosition().below();
        Vec3 currentPos = npc == null ? null : npc.position();
        boolean climbingCleanup = scaffoldCleanupAccess != null && (scaffoldRoute != null || fetchingScaffoldDirt);
        List<BlockPos> tips = scaffolds.keySet().stream().filter(this::stillScaffold)
                .filter(pos -> !stillScaffold(pos.above()))
                .sorted(Comparator.comparing((BlockPos pos) -> !(climbingCleanup && pos.equals(scaffoldCleanupAccess)))
                        .thenComparing(pos -> currentPos == null || chestAim(pos, currentPos) == null)
                        .thenComparing(pos -> !priorityScaffoldColumn(pos))
                        .thenComparing(pos -> !pos.equals(scaffoldCleanupAccess))
                        .thenComparing(this::cleanupAccessColumn)
                        .thenComparing(pos -> !pos.equals(underfoot))
                        .thenComparing(pos -> level.hasChunkAt(pos.above()) && !level.getBlockState(pos.above()).isAir())
                        .thenComparingInt(pos -> -pos.getY())
                        .thenComparingDouble(pos -> currentPos == null ? 0.0 : pos.distSqr(npc.blockPosition()))).toList();
        Clearance guard = new Clearance(level, site);
        ScaffoldCleanup firstBlocked = null;
        for (BlockPos tip : tips) {
            BlockPos targetPos = selectCleanupTargetInColumn(tip, underfoot);
            var blocked = guard.scaffoldRemovalRisk(targetPos, scaffolds.get(targetPos));
            if (blocked == null) {
                return new ScaffoldCleanup(targetPos, null);
            }
            if (firstBlocked == null) {
                firstBlocked = new ScaffoldCleanup(targetPos, blocked);
            }
        }
        return firstBlocked;
    }

    private BlockPos selectCleanupTargetInColumn(BlockPos tip, BlockPos underfoot) {
        if (npc == null || tip.equals(underfoot) || tip.equals(scaffoldCleanupAccess)) {
            return tip;
        }
        if (level.hasChunkAt(tip.above()) && level.getBlockState(tip.above()).isAir()) {
            return tip;
        }
        Vec3 cur = npc.position();
        if (chestAim(tip, cur) != null) {
            return tip;
        }
        for (BlockPos st : stances(tip, cur, 2)) {
            if (canStand(st) && chestAim(tip, BuildTerrain.standPoint(level, st)) != null) {
                return tip;
            }
        }
        // Overhung/capped scaffold column: select the lowest remaining scaffold in this (x, z) column
        // so the worker mines bottom-up from the ground and tunnels up legally without touching the roof cap!
        BlockPos lowest = tip;
        for (BlockPos cand : scaffolds.keySet()) {
            if (cand.getX() == tip.getX() && cand.getZ() == tip.getZ()
                    && cand.getY() < lowest.getY() && stillScaffold(cand) && !cand.equals(underfoot)) {
                lowest = cand;
            }
        }
        return lowest;
    }

    private boolean stillScaffold(BlockPos pos) {
        BlockState expected = scaffolds.get(pos);
        return expected != null && (!level.hasChunkAt(pos) || level.getBlockState(pos) == expected);
    }

    @Override
    public boolean cleanScaffolds(boolean descendFirst) {
        if (npc != null) {
            npc.setSprinting(false);
        }
        cleaningScaffolds = !scaffolds.isEmpty();
        if (tickDescent()) {
            return false;
        }
        if (scaffolds.entrySet().removeIf(entry -> level.hasChunkAt(entry.getKey())
                && level.getBlockState(entry.getKey()) != entry.getValue())) {
            bumpWorldMutationEpoch();
        }
        if (scaffolds.isEmpty()) {
            cleaningScaffolds = false;
            return true;
        }
        if (scaffoldCleanupAccess != null && jumpBlock != null) {
            continueScaffoldCleanup(finishScaffoldJump());
            return false;
        }
        if (!recoveringScaffold && fetchingScaffoldDirt) {
            continueScaffoldCleanup(tickScaffoldDirtFetch());
            return false;
        }
        if (!npc.onGround()) {
            return false;
        }
        if (descendFirst && scaffoldCleanupAccess == null && stepOffCleanupAccess()) {
            return false;
        }
        ScaffoldCleanup cleanup = scaffoldCleanup();
        if (cleanup == null) {
            return false;
        }
        BlockPos pos = cleanup.pos();
        BlockState state = scaffolds.get(pos);
        if (cleanup.blocked() != null) {
            throw Wire.conflict("scaffold_cleanup_blocked", "临时方块无法安全移除，请处理现场标出的实际阻碍。");
        }
        Vec3 current = trackPosition();
        BlockPos cleanupFeet = stanceFeetPos();
        boolean seversEscape = !cleanupFeet.equals(pos.above())
                && cleanupFeet.getY() > site.spawn().getY() + maxSafeDrop()
                && wouldSeverRoofEscape(cleanupFeet, pos);
        boolean mustBoardLadder = descendFirst || seversEscape;
        if (mustBoardLadder && !cleanupFeet.equals(pos.above()) && cleanupFeet.getY() >= pos.getY()
                && !stillScaffold(pos.above()) && stillScaffold(pos.below())
                && !triedStances.contains(pos.above())
                && canTravelAt(pos.above()) && canTravelAt(pos.above(2)) && canStand(pos.above())) {
            if (destination != null && destination.equals(pos.above())) {
                if (!npc.getNavigation().isDone() || advanceSegmentedNavigation(0.95)) {
                    return false;
                }
                triedStances.add(pos.above());
                destination = null;
                Vec3 goalPt = BuildTerrain.standPoint(level, pos.above());
                if (npc.position().distanceToSqr(goalPt) <= 0.85) {
                    centeringGoal = goalPt;
                    centeringDeadline = level.getGameTime() + 15;
                    npc.getMoveControl().setWantedPosition(goalPt.x, goalPt.y, goalPt.z, 0.95);
                    return false;
                }
            } else if (startManualVoxelPath(pos.above(), 0.95) || moveAlongNativeOrVoxelPath(pos.above(), 0.95)) {
                destination = pos.above();
                return false;
            } else {
                triedStances.add(pos.above());
            }
        }
        if (mustBoardLadder && !descendFirst && !cleanupFeet.equals(pos.above())
                && startDescent(site.spawn(), false)) {
            return false;
        }
        if (seversEscape) {
            BiPredicate<VoxelWorldView, Vec3> safeCleanupStance = (view, stance) -> {
                if (stance.equals(current)) {
                    return false;
                }
                BlockPos stanceFeet = stanceFeetAt(stance);
                return !wouldSeverRoofEscape(view, stanceFeet, pos);
            };
            if (navigate(pos, current, feet -> chestAim(pos, feet) != null, safeCleanupStance,
                    "scaffold_cleanup_unreachable", 3) == null) {
                return false;
            }
            throw Wire.conflict("scaffold_cleanup_unreachable", "拆除该临时脚手架会切断当前高处退路，需先建立安全下撤通道。");
        }
        Aim aim = chestAim(pos, current);
        if (aim == null) {
            if (pos.equals(scaffoldCleanupAccess) && scaffoldRoute != null) {
                BlockPos feet = npc.blockPosition();
                BlockPos base = scaffoldRoute.base();
                if (feet.getX() != base.getX() || feet.getZ() != base.getZ() || feet.getY() < scaffoldRoute.workY()) {
                    continueScaffoldCleanup(climbScaffold());
                    return false;
                }
                blockedScaffoldBases.computeIfAbsent(pos, ignored -> new HashSet<>()).add(base);
                haltAction();
            }
            if (descendFirst && startDescent(pos, true)) {
                return false;
            }
            BiPredicate<VoxelWorldView, Vec3> safeNavStance = (view, stance) -> {
                BlockPos stanceFeet = stanceFeetAt(stance);
                return stanceFeet.equals(pos.above())
                        || stanceFeet.getY() <= site.spawn().getY() + maxSafeDrop()
                        || !wouldSeverRoofEscape(view, stanceFeet, pos);
            };
            if (navigate(pos, current, feet -> chestAim(pos, feet) != null, safeNavStance,
                    "scaffold_cleanup_unreachable", 3) != null
                    && !startDescent(pos)) {
                if (scaffoldCleanupAccess == null
                        && (descendFirst || !site.survival() || count(Items.DIRT) > 0
                        || (supplyCenter != null && workshop != null))) {
                    var target = new BuildPlan.Target(pos, pos, state, Items.DIRT);
                    var removal = new WorkStep(target, state, true);
                    actionTarget = pos;
                    if (findScaffold(removal, ItemStack.EMPTY, true)) {
                        if (scaffoldRoute != null || fetchingScaffoldDirt) {
                            scaffoldCleanupAccess = pos;
                            cleanupAccessBase = scaffoldRoute != null ? scaffoldRoute.base()
                                    : (pendingScaffoldRoute != null ? pendingScaffoldRoute.base() : null);
                        }
                        return false;
                    }
                }
                throw Wire.conflict("scaffold_cleanup_unreachable", "我需要一条能到达脚手架顶端的通道来拆除临时方块。");
            }
            return false;
        }
        stopNavigation();
        var target = new BuildPlan.Target(pos, pos, state, Items.DIRT);
        Result result = mine(new WorkStep(target, state, true), optionalToolSlot(state), aim);
        if (result != null && level.getBlockState(pos).isAir()) {
            scaffolds.remove(pos);
            scaffoldCleanupAccess = null;
            performance.event("scaffold_removed");
            if (descendFirst) {
                ForgeBridge.LOGGER.info("scaffold_cleanup_verified {} {}", pos, result.evidence().get("method"));
            }
        } else if (result != null) {
            throw Wire.conflict("scaffold_cleanup_denied", "这里的临时方块暂时无法拆除。");
        }
        cleaningScaffolds = !scaffolds.isEmpty();
        return !cleaningScaffolds;
    }

    private void continueScaffoldCleanup(Result result) {
        if (result != null && !"deferred".equals(result.status())) {
            throw Wire.conflict("scaffold_cleanup_unreachable", "临时拆除通道未能到达安全站位。");
        }
    }

    private boolean stepOffCleanupAccess() {
        BlockPos feet = npc.blockPosition();
        if (!cleanupAccessColumn(feet.below()) || !stillScaffold(feet.below())) {
            return false;
        }
        if (destination != null && !npc.getNavigation().isDone()) {
            return true;
        }
        for (Direction side : Direction.Plane.HORIZONTAL) {
            BlockPos landing = feet.relative(side);
            if (!canTravelAt(landing) || !canTravelAt(landing.above()) || stillScaffold(landing.below()) || !canStand(landing)) {
                continue;
            }
            Path path = npc.getNavigation().createPath(landing, 0);
            if (path != null && path.canReach() && insideSite(path) && npc.getNavigation().moveTo(path, 0.9)) {
                destination = landing;
                return true;
            }
        }
        return false;
    }

    private boolean cleanupAccessColumn(BlockPos pos) {
        return cleanupAccessBase != null && cleanupAccessBase.getX() == pos.getX()
                && cleanupAccessBase.getZ() == pos.getZ() && pos.getY() >= cleanupAccessBase.getY();
    }

    private void clearScaffoldFetchState() {
        pendingScaffoldRoute = null;
        fetchingScaffoldDirt = false;
        scaffoldFetchRequired = 0;
        scaffoldFetchDeadline = 0;
        scaffoldFetchRetries = 0;
    }

    private Result beginScaffoldDirtFetch(int requiredDirt) {
        if (supplyCenter == null || workshop == null || workshop.owner == null) {
            return failure("scaffold_material");
        }
        List<Warehouse.Stock> stocks = Warehouse.scan(level, site, new Warehouse.Source(workshop.owner, supplyCenter));
        int stockedDirt = Warehouse.stocked(stocks).getOrDefault(Items.DIRT, 0);
        if (count(Items.DIRT) + stockedDirt < requiredDirt) {
            return failure("scaffold_material");
        }
        pendingScaffoldRoute = scaffoldRoute;
        fetchingScaffoldDirt = true;
        scaffoldFetchRequired = requiredDirt;
        scaffoldFetchRetries = 0;
        scaffoldFetchDeadline = level.getGameTime() + MOVE_LIMIT_TICKS * 2L;
        scaffoldRoute = null;
        deadline = 0;
        return tickScaffoldDirtFetch();
    }

    static int desiredScaffoldDirtTotal(int requiredDirt, int carriedDirt) {
        return SimConstructionSafety.desiredScaffoldDirtTotal(requiredDirt, carriedDirt);
    }

    private Result tickScaffoldDirtFetch() {
        if (pendingScaffoldRoute == null) {
            clearScaffoldFetchState();
            return null;
        }
        if (recoveringScaffold) {
            if (!cleanScaffolds()) {
                return null;
            }
            recoveringScaffold = false;
        }
        if (count(Items.DIRT) >= scaffoldFetchRequired) {
            ScaffoldRoute restored = pendingScaffoldRoute;
            BlockPos base = restored.base();
            if (npc.blockPosition().equals(base)) {
                BlockPos cleanupTarget = scaffoldCleanupAccess;
                clearScaffoldFetchState();
                haltAction();
                scaffoldRoute = restored;
                scaffoldCleanupAccess = cleanupTarget;
                deadline = level.getGameTime() + MOVE_LIMIT_TICKS;
                return climbScaffold();
            }
            if (moveAlongNativeOrVoxelPath(base, 1.56)) {
                clearScaffoldFetchState();
                scaffoldRoute = restored;
                destination = base;
                deadline = level.getGameTime() + MOVE_LIMIT_TICKS;
                return null;
            }
            if (scaffoldFetchRetries < MAX_SCAFFOLD_FETCH_RETRIES && startDescent(base)) {
                scaffoldFetchRetries++;
                return null;
            }
            scaffoldRoute = restored;
            clearScaffoldFetchState();
            return abandonScaffold("scaffold_route_blocked");
        }
        if (scaffoldFetchDeadline > 0 && level.getGameTime() >= scaffoldFetchDeadline) {
            clearScaffoldFetchState();
            return failure("warehouse_unreachable");
        }
        if (supplyCenter == null || workshop == null || workshop.owner == null) {
            clearScaffoldFetchState();
            return failure("scaffold_material");
        }
        List<Warehouse.Stock> stocks = Warehouse.scan(level, site, new Warehouse.Source(workshop.owner, supplyCenter));
        int stockedDirt = Warehouse.stocked(stocks).getOrDefault(Items.DIRT, 0);
        if (count(Items.DIRT) + stockedDirt < scaffoldFetchRequired) {
            clearScaffoldFetchState();
            return failure("scaffold_material");
        }
        List<Warehouse.Stock> dirtStocks = rankedStock(stocks, Set.of(Items.DIRT));
        if (dirtStocks.isEmpty()) {
            clearScaffoldFetchState();
            return failure("scaffold_material");
        }
        try {
            int wanted = desiredScaffoldDirtTotal(scaffoldFetchRequired, count(Items.DIRT));
            BlockPos cleanupTarget = scaffoldCleanupAccess;
            JsonObject transfer = fetchStock(dirtStocks, Map.of(Items.DIRT, wanted));
            scaffoldCleanupAccess = cleanupTarget;
            if (transfer != null) {
                JsonObject moved = transfer.getAsJsonObject("items");
                if (moved != null && moved.has("minecraft:dirt")) {
                    scaffoldDirtCollected += moved.get("minecraft:dirt").getAsInt();
                }
                if (count(Items.DIRT) >= scaffoldFetchRequired) {
                    return tickScaffoldDirtFetch();
                }
            }
            return null;
        } catch (Wire.Problem problem) {
            if ("warehouse_unreachable".equals(problem.code) && ++scaffoldFetchRetries < MAX_SCAFFOLD_FETCH_RETRIES) {
                deadline = 0;
                triedStances.clear();
                return null;
            }
            clearScaffoldFetchState();
            return failure("warehouse_unreachable".equals(problem.code) ? "warehouse_unreachable" : "scaffold_material");
        }
    }

    private boolean fetchScaffoldDirtStep(int amount) {
        if (count(Items.DIRT) >= amount) {
            return true;
        }
        if (supplyCenter == null || workshop == null || workshop.owner == null) {
            return true;
        }
        List<Warehouse.Stock> stocks = Warehouse.scan(level, site, new Warehouse.Source(workshop.owner, supplyCenter));
        int stockedDirt = Warehouse.stocked(stocks).getOrDefault(Items.DIRT, 0);
        if (stockedDirt <= 0) {
            return true;
        }
        List<Warehouse.Stock> dirtStocks = rankedStock(stocks, Set.of(Items.DIRT));
        if (dirtStocks.isEmpty()) {
            return true;
        }
        try {
            int wanted = desiredScaffoldDirtTotal(amount, count(Items.DIRT));
            JsonObject transfer = fetchStock(dirtStocks, Map.of(Items.DIRT, wanted));
            if (transfer == null) {
                return false;
            }
            JsonObject moved = transfer.getAsJsonObject("items");
            if (moved != null && moved.has("minecraft:dirt")) {
                scaffoldDirtCollected += moved.get("minecraft:dirt").getAsInt();
            }
            int remainingStock = Warehouse.stocked(Warehouse.scan(level, site, new Warehouse.Source(workshop.owner, supplyCenter)))
                    .getOrDefault(Items.DIRT, 0);
            return count(Items.DIRT) >= amount || remainingStock <= 0;
        } catch (Wire.Problem ignored) {
            return true;
        }
    }

    @Override
    public boolean gatherScaffoldMaterial(int amount) {
        if (tickDescent()) {
            return false;
        }
        if (recoveringScaffold) {
            if (!cleanScaffolds()) {
                return false;
            }
            recoveringScaffold = false;
        }
        if (count(Items.DIRT) >= amount) {
            dirtTarget = null;
            unreachableSoil.clear();
            haltAction();
            return true;
        }
        if (surveyedTerrain) {
            // Digging site soil is forbidden on surveyed terrain, so fetch scaffold dirt from approved supply chests!
            return fetchScaffoldDirtStep(amount);
        }
        if (!scaffolds.isEmpty() && !cleanScaffolds()) {
            return false;
        }
        var guard = new Clearance(level, site);
        if (dirtTarget == null || !scaffoldSoilAt(dirtTarget, guard)) {
            haltAction();
            dirtTarget = null;
            BlockPos center = npc.blockPosition();
            for (BlockPos pos : BlockPos.withinManhattan(center.below(), 9, 10, 9)) {
                if (scaffoldSoilAt(pos, guard) && !unreachableSoil.contains(pos)) {
                    dirtTarget = pos.immutable();
                    break;
                }
            }
            if (dirtTarget == null) {
                return true;
            }
            sayOccasionally("我再去找点土，把高处剩下的几块搭完。");
        }
        BlockPos pos = dirtTarget;
        Aim aim = chestAim(pos, trackPosition());
        if (aim == null || pos.equals(npc.blockPosition().below())) {
            if (navigate(pos, npc.position(), feet -> !pos.equals(BlockPos.containing(feet).below())
                    && chestAim(pos, feet) != null, "scaffold_soil_unreachable") != null) {
                unreachableSoil.add(pos);
                dirtTarget = null;
            }
            return false;
        }
        stopNavigation();
        int before = count(Items.DIRT);
        var state = level.getBlockState(pos);
        var target = new BuildPlan.Target(pos, pos, state, Items.DIRT);
        var result = mine(new WorkStep(target, state, true, true), optionalToolSlot(state), aim);
        if (result != null) {
            scaffoldDirtCollected += Math.max(0, count(Items.DIRT) - before);
            unreachableSoil.add(pos);
            dirtTarget = null;
        }
        return false;
    }

    private boolean scaffoldSoilAt(BlockPos pos, Clearance guard) {
        if (surveyedTerrain || !site.canWorkAt(level, pos) || designCells.contains(pos) || scaffolds.containsKey(pos)) {
            return false;
        }
        var actual = level.getBlockState(pos);
        return (actual.is(Blocks.DIRT) || actual.is(Blocks.GRASS_BLOCK))
                && level.getBlockState(pos.above()).isAir() && level.getBlockState(pos.below()).isSolid()
                && guard.mutationRisk(pos, actual, true, Set.of()) == null;
    }

    @Override
    public SimpleContainer inventory() {
        return available() ? npc.getInventory() : null;
    }

    @Override
    public boolean hasSupply(WorkStep step) {
        Item item = Warehouse.item(step);
        if (!available()) {
            return false;
        }
        if (!step.remove() && step.target().replica() && !step.target().upper()) {
            return count(item) >= step.target().units()
                    && (step.target().potPlant() == Items.AIR || supplySlot(step.target().potPlant()) >= 0);
        }
        return item == Items.AIR || Warehouse.optionalTool(step) || supplySlot(step) >= 0;
    }

    private int supplySlot(WorkStep step) {
        int exact = supplySlot(Warehouse.item(step));
        Item alternative = site.survival() && exact < 0 ? Warehouse.substitute(step) : null;
        return alternative == null ? exact : supplySlot(alternative);
    }

    private int supplySlot(Item item) {
        return site.survival() ? Warehouse.find(npc.getInventory(), item) : itemSlot(item);
    }

    @Override
    public JsonObject resupply(Supplier<List<Warehouse.Stock>> availableStock, List<WorkStep> steps, int cursor, String choice) {
        if (!available()) {
            throw Wire.conflict("npc_unavailable", "NPC 暂时无法搬运。");
        }
        if (tickDescent()) {
            return null;
        }
        if (jumpBlock != null) {
            finishScaffoldJump();
            return null;
        }
        if (scaffoldRoute != null && scaffoldRoute.boardGoal() != null) {
            climbScaffold();
            return null;
        }
        if (!scaffolds.isEmpty() && !cleanScaffolds()) {
            return null;
        }
        WorkStep step = steps.get(cursor);
        Item item = Warehouse.item(step);
        if (!step.remove() && step.target().potPlant() != Items.AIR && supplySlot(step.target().potPlant()) < 0
                && supplySlot(item) >= 0) {
            item = step.target().potPlant();
        }
        List<Warehouse.Stock> stocks = null;
        if (fabrication == null) {
            stocks = availableStock.get();
            Item substitute = Warehouse.substitute(steps.get(cursor));
            Item primary = item;
            if (hasPendingMultiChestTransfer()
                    || !"craft".equals(choice) && stocks.stream().anyMatch(stock -> stock.has(primary))) {
                Map<Item, Integer> wanted = Warehouse.fetchNeeds(steps, cursor);
                Set<Item> baseKeys = Set.copyOf(wanted.keySet());
                if (!step.remove()) {
                    if (supplySlot(Items.IRON_SHOVEL) < 0 && supplySlot(Items.STONE_SHOVEL) < 0) {
                        if (stocks.stream().anyMatch(stock -> stock.has(Items.IRON_SHOVEL))) {
                            wanted.putIfAbsent(Items.IRON_SHOVEL, Items.IRON_SHOVEL.getMaxDamage());
                        } else if (stocks.stream().anyMatch(stock -> stock.has(Items.STONE_SHOVEL))) {
                            wanted.putIfAbsent(Items.STONE_SHOVEL, Items.STONE_SHOVEL.getMaxDamage());
                        }
                    }
                    if (count(Items.DIRT) < 32 && stocks.stream().anyMatch(stock -> stock.has(Items.DIRT))) {
                        wanted.putIfAbsent(Items.DIRT, 64);
                    }
                }
                var candidates = rankedStock(stocks, step.remove() ? Set.of(primary)
                        : (hasPendingMultiChestTransfer() ? wanted.keySet() : baseKeys));
                if (!step.remove() && (supplySlot(step) < 0 || supplySlot(primary) < 0)) {
                    // A stable sort keeps proximity order within each priority group.
                    candidates = candidates.stream().sorted(Comparator.comparing(stock -> !stock.has(primary))).toList();
                }
                return fetchStock(candidates, wanted, !step.remove());
            }
            if (!"craft".equals(choice) && substitute != null) {
                var direct = rankedStock(stocks, Set.of(substitute));
                if (!direct.isEmpty()) {
                    return fetchStock(direct, Map.of(substitute, 1));
                }
            }
            if ("collect".equals(choice)) {
                throw Wire.conflict("awaiting_materials", "附近获准的容器没有下一步所需的成品。");
            }
            var carried = Warehouse.carried(npc.getInventory());
            fabrication = recipes().next(item, Warehouse.needs(steps, cursor), Warehouse.substitutes(steps, cursor),
                    carried, Warehouse.stocked(stocks), stations(supplyCenter), furnaceHeat());
            if (fabrication == null) {
                throw Wire.conflict("awaiting_materials", "附近箱子里的下一批材料用完了。");
            }
            fabricationPickups = new LinkedHashMap<>();
            fabrication.fetch().forEach((needed, count) ->
                    fabricationPickups.put(needed, carried.getOrDefault(needed, 0) + count));
        }
        var carried = Warehouse.carried(npc.getInventory());
        fabricationPickups.entrySet().removeIf(entry -> carried.getOrDefault(entry.getKey(), 0) >= entry.getValue());
        if (!fabricationPickups.isEmpty()) {
            var candidates = rankedStock(stocks == null ? availableStock.get() : stocks, fabricationPickups.keySet());
            if (candidates.isEmpty()) {
                resetFabrication();
                throw Wire.conflict("awaiting_materials", "做下一批方块的原料刚刚用完了。补齐以后我再继续。");
            }
            return fetchStock(candidates, fabricationPickups);
        }
        return fabricateBatch();
    }

    private List<Warehouse.Stock> rankedStock(List<Warehouse.Stock> stocks, Set<Item> items) {
        Vec3 npcPos = npc.position();
        return stocks.stream().filter(stock -> items.stream().anyMatch(stock::has))
                .sorted(Comparator.comparingDouble(stock -> stock.pos().distToCenterSqr(npcPos))).toList();
    }

    private JsonObject fetchStock(List<Warehouse.Stock> candidates, Map<Item, Integer> wanted) {
        return fetchStock(candidates, wanted, false);
    }

    private JsonObject fetchStock(List<Warehouse.Stock> candidates, Map<Item, Integer> wanted, boolean sweep) {
        if (sweep && hasPendingMultiChestTransfer()) {
            candidates = nearbySweepStock(candidates, wanted);
        }
        Warehouse.Stock stock = null;
        for (Warehouse.Stock candidate : candidates) {
            if (candidate.pos().equals(stockTarget)) {
                stock = candidate;
                break;
            }
            if (stock == null && !skippedStock.contains(candidate.pos())) {
                stock = candidate;
            }
        }
        if (stock == null) {
            if (sweep && hasPendingMultiChestTransfer()) {
                return finishSupplySweep();
            }
            skippedStock.clear();
            throw Wire.conflict("warehouse_unreachable", "我暂时走不到下一批材料所在的容器。");
        }
        if (!stock.pos().equals(stockTarget)) {
            haltAction();
            stockTarget = stock.pos();
        }
        BlockPos chest = stock.pos();
        Vec3 current = trackPosition();
        Aim aim = chestAim(chest, current);
        if (aim == null) {
            String trouble = navigate(chest, current, feet -> chestAim(chest, feet) != null,
                    "warehouse_unreachable");
            if (trouble != null && !startDescent(chest) && !startStepUpEscape(site.spawn())) {
                skipStock(stock);
            }
            return null;
        }
        lookAndSwing(aim);
        var interaction = ForgeHooks.onRightClickBlock(actor, InteractionHand.MAIN_HAND, chest, aim.hit());
        if (!level.mayInteract(actor, chest) || interaction.isCanceled()
                || interaction.getUseBlock() == Event.Result.DENY) {
            skipStock(stock);
            return null;
        }
        JsonObject transfer = Warehouse.transfer(stock, npc.getInventory(), wanted);
        if (transfer.getAsJsonObject("items").entrySet().isEmpty()) {
            if (sweep && hasPendingMultiChestTransfer()) {
                skipStock(stock);
                return nearbySweepStock(candidates, wanted).isEmpty() ? finishSupplySweep() : null;
            }
            throw Wire.conflict("warehouse_inventory_full", "我的背包暂时装不下这批材料。");
        }
        transfer.add("npc_position", Wire.position(npc.blockPosition()));
        transfer.addProperty("reach", aim.distance());
        haltAction();
        if (sweep) {
            if (pendingMultiChestTransfer == null) {
                pendingMultiChestTransfer = transfer;
            } else {
                JsonObject totals = pendingMultiChestTransfer.getAsJsonObject("items");
                for (var item : transfer.getAsJsonObject("items").entrySet()) {
                    int previous = totals.has(item.getKey()) ? totals.get(item.getKey()).getAsInt() : 0;
                    totals.addProperty(item.getKey(), previous + item.getValue().getAsInt());
                }
            }
            visitedInThisSweep.add(chest);
            pendingMultiChestTransfer.addProperty("containers_visited", ++multiChestVisitsInTrip);
            var nearby = nearbySweepStock(candidates, wanted);
            if (!nearby.isEmpty()) {
                stockTarget = nearby.get(0).pos();
                return null;
            }
            return finishSupplySweep();
        }
        skippedStock.clear();
        stockTarget = null;
        return transfer;
    }

    boolean hasPendingMultiChestTransfer() {
        return pendingMultiChestTransfer != null;
    }

    void clearBlockedScaffoldBases(BlockPos target) {
        if (target != null) {
            blockedScaffoldBases.remove(target);
        }
    }

    private List<Warehouse.Stock> nearbySweepStock(List<Warehouse.Stock> candidates, Map<Item, Integer> wanted) {
        if (multiChestVisitsInTrip >= 8) {
            return List.of();
        }
        SimpleContainer cargo = npc.getInventory();
        Map<Item, Integer> carried = Warehouse.carried(cargo);
        Vec3 npcPos = npc.position();
        return candidates.stream().filter(stock -> !visitedInThisSweep.contains(stock.pos())
                && !skippedStock.contains(stock.pos())
                && (stock.pos().equals(stockTarget) || stock.pos().distToCenterSqr(npcPos) <= 256.0)
                && hasRoomForStock(stock, wanted, carried, cargo))
                .sorted(Comparator.comparingDouble(chest -> chest.pos().distToCenterSqr(npcPos)))
                .toList();
    }

    private boolean hasRoomForStock(Warehouse.Stock stock, Map<Item, Integer> wanted, Map<Item, Integer> carried,
                                    SimpleContainer cargo) {
        var items = stock.items();
        for (int slot = 0; slot < items.getSlots(); slot++) {
            ItemStack present = items.getStackInSlot(slot);
            Item item = present.getItem();
            int needed = wanted.getOrDefault(item, 0) - carried.getOrDefault(item, 0);
            if (needed <= 0 || Warehouse.usable(present) <= 0) {
                continue;
            }
            ItemStack available = items.extractItem(slot, Math.min(needed, present.getCount()), true);
            if (Warehouse.usable(available) > 0 && Warehouse.room(cargo, available) >= available.getCount()) {
                return true;
            }
        }
        return false;
    }

    private JsonObject finishSupplySweep() {
        JsonObject receipt = pendingMultiChestTransfer;
        haltAction();
        resetSupplySweep();
        return receipt;
    }

    private void resetSupplySweep() {
        pendingMultiChestTransfer = null;
        visitedInThisSweep.clear();
        multiChestVisitsInTrip = 0;
        skippedStock.clear();
        stockTarget = null;
    }

    @Override
    public CraftingAssistant recipes() {
        if (crafting == null || !crafting.current()) {
            crafting = new CraftingAssistant(level);
        }
        return crafting;
    }

    @Override
    public Set<CraftingAssistant.Station> stations(BlockPos center) {
        if (level.getGameTime() >= stationScanUntil || !java.util.Objects.equals(stationScanCenter, center)) {
            stationScanCenter = center;
            stationScanUntil = level.getGameTime() + 80;
            workshopNearby.clear();
            scanStations(site.spawn());
            if (center != null && !center.equals(site.spawn())) {
                scanStations(center);
            }
        }
        var found = java.util.EnumSet.noneOf(CraftingAssistant.Station.class);
        for (var station : List.of(CraftingAssistant.Station.TABLE, CraftingAssistant.Station.FURNACE)) {
            if (!stationChoices(station).isEmpty()) {
                found.add(station);
            }
        }
        return found;
    }

    private void scanStations(BlockPos center) {
        var corner = center.offset(-16, -5, -16);
        var opposite = center.offset(16, 5, 16);
        for (BlockPos pos : BlockPos.betweenClosed(corner, opposite)) {
            if (pos.distSqr(center) > 16 * 16 || !level.hasChunkAt(pos) || !level.isInWorldBounds(pos)) {
                continue;
            }
            BlockState state = level.getBlockState(pos);
            if (state.is(Blocks.CRAFTING_TABLE)) {
                workshopNearby.computeIfAbsent(CraftingAssistant.Station.TABLE, ignored -> new ArrayList<>()).add(pos.immutable());
            } else if (state.is(Blocks.FURNACE)) {
                workshopNearby.computeIfAbsent(CraftingAssistant.Station.FURNACE, ignored -> new ArrayList<>()).add(pos.immutable());
            }
        }
    }

    private List<BlockPos> stationChoices(CraftingAssistant.Station station) {
        var candidates = new java.util.LinkedHashSet<>(workshopNearby.getOrDefault(station, List.of()));
        if (workshop != null) {
            workshop.temporary.forEach((pos, type) -> {
                if (type == station) {
                    candidates.add(pos);
                }
            });
        }
        var origin = available() ? npc.blockPosition() : site.spawn();
        return candidates.stream().filter(pos -> canTravelAt(pos) && !site.worksite().protectedAt(pos)
                        && !skippedStations.contains(pos) && level.hasChunkAt(pos)
                        && level.getWorldBorder().isWithinBounds(pos)
                        && level.getBlockState(pos).is(station.block())
                        && (actor == null || level.mayInteract(actor, pos)))
                .sorted(Comparator.comparingDouble(origin::distSqr)).toList();
    }

    @Override
    public void useWorkshop(SupplyCheckpoint supply) {
        if (workshop != supply) {
            workshop = supply;
            skippedStations.clear();
            resetFabrication();
        }
    }

    private int furnaceHeat() {
        return workshop.heatedFurnace != null
                && stationChoices(CraftingAssistant.Station.FURNACE).contains(workshop.heatedFurnace) ? workshop.heat : 0;
    }

    private JsonObject fabricateBatch() {
        if (!crafting.current()) {
            resetFabrication();
            return null;
        }
        var batch = fabrication.batches().get(batchCursor);
        var station = batch.formula().station();
        BlockPos pos = null;
        if (station != CraftingAssistant.Station.HAND) {
            if (station == CraftingAssistant.Station.FURNACE && furnaceHeat() != batch.heatBefore()) {
                resetFabrication();
                return null;
            }
            List<BlockPos> known = stationChoices(station);
            if (known.isEmpty()) {
                if (supplySlot(station.block().asItem()) < 0) {
                    resetFabrication();
                    return null;
                }
                placeWorkstation(station);
                return null;
            }
            pos = stationTarget != null && known.contains(stationTarget) ? stationTarget
                    : workshop.heatedFurnace != null && known.contains(workshop.heatedFurnace)
                    ? workshop.heatedFurnace : known.get(0);
            if (!pos.equals(stationTarget)) {
                haltAction();
                stationTarget = pos;
                cookingUntil = 0;
            }
            Aim aim = chestAim(pos, trackPosition());
            if (aim == null) {
                BlockPos next = pos;
                if (navigate(pos, npc.position(), point -> chestAim(next, point) != null, "workstation_unreachable") != null) {
                    skippedStations.add(pos);
                    resetFabrication();
                }
                return null;
            }
            stopNavigation();
            if (cookingUntil == 0) {
                var interaction = ForgeHooks.onRightClickBlock(actor, InteractionHand.MAIN_HAND, pos, aim.hit());
                if (interaction.isCanceled() || interaction.getUseBlock() == Event.Result.DENY) {
                    skippedStations.add(pos);
                    resetFabrication();
                    return null;
                }
                lookAndSwing(aim);
                if (station == CraftingAssistant.Station.FURNACE) {
                    cookingUntil = level.getGameTime() + (long) batch.formula().cookTicks() * batch.times();
                }
            }
            if (level.getGameTime() < cookingUntil) {
                return null;
            }
        } else {
            npc.swing(InteractionHand.MAIN_HAND);
        }
        ItemStack result = batch.output(level);
        if (!Warehouse.fabricate(npc.getInventory(), batch.inputs(), result)) {
            resetFabrication();
            throw Wire.conflict("workshop_inventory", "这批原料或我的背包空间不够，等我重新盘点。");
        }
        if (station == CraftingAssistant.Station.FURNACE) {
            workshop.heat = batch.heatAfter();
            workshop.heatedFurnace = pos;
        }
        var receipt = new JsonObject();
        receipt.addProperty("item", Warehouse.id(result.getItem()));
        receipt.addProperty("count", result.getCount());
        receipt.add("ingredients", Warehouse.jsonTotals(batch.inputs()));
        receipt.addProperty("station", station.name().toLowerCase(java.util.Locale.ROOT));
        if (pos != null) {
            receipt.add("position", Wire.position(pos));
        }
        receipt.addProperty("recipe", batch.formula().recipe().getId().toString());
        receipt.addProperty("crafted", true);
        cookingUntil = 0;
        batchCursor++;
        if (batchCursor == fabrication.batches().size()) {
            resetFabrication();
        }
        return receipt;
    }

    private void placeWorkstation(CraftingAssistant.Station type) {
        Item item = type.block().asItem();
        int slot = supplySlot(item);
        ItemStack stack = npc.getInventory().getItem(slot);
        BlockPos center = npc.blockPosition();
        var choices = new ArrayList<BlockPos>();
        for (BlockPos pos : BlockPos.betweenClosed(center.offset(-3, -2, -3), center.offset(3, 2, 3))) {
            if (site.canWorkAt(level, pos) && !designCells.contains(pos) && !scaffolds.containsKey(pos)
                    && level.getBlockState(pos).isAir() && level.getBlockState(pos.below()).isFaceSturdy(level, pos.below(), Direction.UP)
                    && level.isUnobstructed(type.block().defaultBlockState(), pos,
                    net.minecraft.world.phys.shapes.CollisionContext.of(actor))) {
                choices.add(pos.immutable());
            }
        }
        choices.sort(Comparator.comparingDouble(center::distSqr));
        for (BlockPos pos : choices) {
            var state = type.block().defaultBlockState();
            for (Direction facing : Direction.Plane.HORIZONTAL) {
                BlockState placed = state.hasProperty(BlockStateProperties.HORIZONTAL_FACING)
                        ? state.setValue(BlockStateProperties.HORIZONTAL_FACING, facing) : state;
                var target = new BuildPlan.Target(pos, pos, placed, item);
                Aim aim = chooseAim(new WorkStep(target, Blocks.AIR.defaultBlockState(), false), stack, npc.position());
                if (aim != null && useItem(target, slot, aim).status().equals("placed")) {
                    workshop.temporary.put(pos, type);
                    performance.event("workstation_placed");
                    return;
                }
            }
        }
        resetFabrication();
        throw Wire.conflict("workstation_unreachable", "箱子里有原料，我需要附近一处能站稳并放下工作台或熔炉的空地。");
    }

    @Override
    public boolean cleanWorkshop() {
        if (tickDescent()) {
            return false;
        }
        if (workshop == null || workshop.temporary.isEmpty()) {
            return true;
        }
        var entry = workshop.temporary.entrySet().stream()
                .max(Comparator.comparingInt(value -> value.getValue().ordinal())).orElseThrow();
        BlockPos pos = entry.getKey();
        if (!level.hasChunkAt(pos)) {
            throw Wire.conflict("site_not_loaded", "请回到施工区，我还要收起临时工位。");
        }
        BlockState state = level.getBlockState(pos);
        var blockEntity = level.getBlockEntity(pos);
        if (!state.is(entry.getValue().block()) || !site.canWorkAt(level, pos)
                || blockEntity instanceof net.minecraft.world.Container contents && !contents.isEmpty()
                || state.hasProperty(BlockStateProperties.LIT) && state.getValue(BlockStateProperties.LIT)
                || new Clearance(level, site).mutationRisk(pos, Blocks.AIR.defaultBlockState(), true, Set.of()) != null) {
            workshop.temporary.remove(pos);
            return false;
        }
        if (!pos.equals(stationTarget)) {
            haltAction();
            stationTarget = pos;
        }
        Aim aim = chestAim(pos, trackPosition());
        if (aim == null) {
            if (navigate(pos, npc.position(), feet -> chestAim(pos, feet) != null, "workstation_unreachable") != null
                    && !startDescent(pos)) {
                throw Wire.conflict("workstation_unreachable", "等附近能通行时，我会回来收起这个临时工位。");
            }
            return false;
        }
        stopNavigation();
        int slot = -1;
        if (entry.getValue() == CraftingAssistant.Station.FURNACE) {
            slot = supplySlot(Items.IRON_PICKAXE);
            if (slot < 0) {
                slot = supplySlot(Items.STONE_PICKAXE);
            }
        }
        var target = new BuildPlan.Target(pos, pos, state, state.getBlock().asItem());
        if (entry.getValue() == CraftingAssistant.Station.FURNACE && slot < 0) {
            var source = supplyCenter == null ? null : new Warehouse.Source(workshop.owner, supplyCenter);
            var receipt = resupply(() -> Warehouse.scan(level, site, source),
                    List.of(new WorkStep(target, state, true)), 0, null);
            if (receipt != null) {
                receipt.addProperty("tick", level.getGameTime());
                if (receipt.has("crafted")) {
                    workshop.recipes.add(receipt);
                } else {
                    workshop.trips.add(receipt);
                }
            }
            return false;
        }
        Result result = mine(new WorkStep(target, state, true), slot, aim);
        if (result != null && level.getBlockState(pos).isAir()) {
            workshop.temporary.remove(pos);
            stationTarget = null;
            performance.event("workstation_removed");
        } else if (result != null) {
            throw Wire.conflict("workstation_unreachable", "临时工位暂时无法收起。");
        }
        return workshop.temporary.isEmpty();
    }

    private void resetFabrication() {
        resetSupplySweep();
        fabrication = null;
        fabricationPickups = null;
        batchCursor = 0;
        cookingUntil = 0;
        stationTarget = null;
        haltAction();
    }

    @Override
    public void mentionSupply() {
        sayOccasionally("我去附近的箱子搬这一批材料，等会儿回来。");
    }

    private void sayOccasionally(String text) {
        long now = level.getGameTime();
        if (now >= speechAfter) {
            speechAfter = now + 20 * 45;
            say(text);
        }
    }

    private void say(String text) {
        level.getServer().getPlayerList().broadcastSystemMessage(Component.literal("[Builder] " + text), false);
    }

    @Override
    public void celebrate(BuildSite.Box bounds) {
        if (!available()) {
            return;
        }
        var min = bounds.min();
        var max = bounds.max();
        ceremonyLook = new Vec3((min.getX() + max.getX() + 1) * 0.5, max.getY() + 0.8,
                (min.getZ() + max.getZ() + 1) * 0.5);
        ceremonyMoveUntil = level.getGameTime() + 35;
        ceremonyLookUntil = 0;
        Vec3 away = npc.position().subtract(ceremonyLook).multiply(1, 0, 1);
        if (away.horizontalDistanceSqr() < 0.04) {
            away = npc.getLookAngle().multiply(-1, 0, -1);
        }
        BlockPos step = BlockPos.containing(npc.position().add(away.normalize().scale(2)));
        for (int y : new int[]{0, -1, 1}) {
            BlockPos goal = step.offset(0, y, 0);
            if (!canStand(goal)) {
                continue;
            }
            Path path = npc.getNavigation().createPath(goal, 0);
            if (path != null && path.canReach() && insideSite(path)) {
                npc.getNavigation().moveTo(path, 0.8);
                return;
            }
        }
        ceremonyMoveUntil = level.getGameTime();
    }

    @Override
    public void setUpcomingTargets(List<BlockPos> targets) {
        this.upcomingTargets = targets == null || targets.isEmpty() ? List.of() : List.copyOf(targets);
    }

    @Override
    public void tickMotion() {
        if (!available()) {
            return;
        }
        long now = level.getGameTime();
        if (descent != null || centeringGoal != null) {
            npc.setSprinting(false);
            return;
        }
        if (!sprintFooting()) {
            npc.setSprinting(false);
            if (nativeSprintPath != null && lastNativeMotionTick != now) {
                updateNativeSprint();
            } else if (!voxelWaypoints.isEmpty() && lastVoxelMotionTick != now) {
                advanceSegmentedNavigation(voxelSpeed);
            }
            return;
        }
        if (nativeSprintPath != null) {
            if (lastNativeMotionTick != now) {
                updateNativeSprint();
            }
            return;
        }
        if (!voxelWaypoints.isEmpty()) {
            if (lastVoxelMotionTick != now) {
                advanceSegmentedNavigation(voxelSpeed);
            }
            return;
        }
        npc.setSprinting(false);
    }

    @Override
    public void tickLife(boolean idle) {
        if (!available()) {
            return;
        }
        walkThroughDoors();
        if (!idle && descent != null) {
            tickDescent();
        } else if (!idle && !voxelWaypoints.isEmpty()) {
            advanceSegmentedNavigation(voxelSpeed);
        } else if (!idle && centeringGoal != null) {
            applySprintState(false);
            if (level.getGameTime() >= centeringDeadline || npc.position().distanceToSqr(centeringGoal) <= 0.012) {
                centeringGoal = null;
            } else {
                npc.getMoveControl().setWantedPosition(centeringGoal.x, centeringGoal.y, centeringGoal.z, 0.85);
            }
        } else if (!idle) {
            updateNativeSprint();
        } else {
            applySprintState(false);
        }
        long now = level.getGameTime();
        if (ceremonyLook != null) {
            if (!idle) {
                ceremonyLook = null;
                return;
            }
            if (ceremonyLookUntil == 0) {
                if (now < ceremonyMoveUntil && !npc.getNavigation().isDone()) {
                    return;
                }
                stopNavigation();
                ceremonyLookUntil = now + 40;
            }
            npc.getLookControl().setLookAt(ceremonyLook.x, ceremonyLook.y, ceremonyLook.z, 35, 35);
            if (now >= ceremonyLookUntil) {
                npc.swing(InteractionHand.MAIN_HAND);
                say("完工啦！我刚退后看过了。快来看看我们一起建的作品吧。");
                ceremonyLook = null;
            }
            return;
        }
        if (!idle) {
            return;
        }
        if (surveyDestination == null && site.spawn() != null
                && npc.blockPosition().getY() > site.spawn().getY() + 2
                && !npc.getNavigation().isDone()) {
            npc.getNavigation().stop();
        }
        if (surveyDestination != null || !npc.getNavigation().isDone()) {
            return;
        }
        var player = level.getNearestPlayer(npc.getX(), npc.getY(), npc.getZ(), 4,
                entity -> entity.isAlive() && !entity.isSpectator() && !isActor(entity));
        if (player == null) {
            greeted = false;
        } else {
            npc.getLookControl().setLookAt(player.getX(), player.getEyeY(), player.getZ(), 25, 25);
            if (!greeted && now >= greetingAfter) {
                npc.swing(InteractionHand.MAIN_HAND);
                greeted = true;
                greetingAfter = now + 180;
            }
        }
    }

    private void walkThroughDoors() {
        Path path = npc.getNavigation().getPath();
        boolean nativeWalking = path != null && !path.isDone();
        boolean manualWalking = !voxelWaypoints.isEmpty();
        restoreDoors(!(nativeWalking || manualWalking));
        if (nativeWalking) {
            int next = path.getNextNodeIndex();
            for (int i = Math.max(0, next - 2); i < Math.min(path.getNodeCount(), next + 3); i++) {
                BlockPos node = path.getNode(i).asBlockPos();
                if (openDoor(node) || openDoor(node.above())) {
                    return;
                }
            }
        }
        if (manualWalking) {
            int start = Math.max(0, voxelWaypointIndex - 1);
            int end = Math.min(voxelWaypoints.size(), voxelWaypointIndex + 3);
            for (int i = start; i < end; i++) {
                BlockPos node = voxelWaypoints.get(i);
                if (openDoor(node) || openDoor(node.above())) {
                    return;
                }
            }
        }
    }

    private boolean openDoor(BlockPos node) {
        if (!node.closerToCenterThan(npc.position(), 1.85) || !level.hasChunkAt(node)) {
            return false;
        }
        BlockState state = level.getBlockState(node);
        if (!(state.getBlock() instanceof DoorBlock door) || !door.type().canOpenByHand()
                || state.getValue(DoorBlock.OPEN) || state.getValue(DoorBlock.POWERED)) {
            return false;
        }
        BlockPos pos = state.getValue(DoorBlock.HALF) == DoubleBlockHalf.UPPER ? node.below() : node;
        if (!canUseDoor(pos)) {
            return false;
        }
        BlockState lower = level.getBlockState(pos);
        BlockState upper = level.getBlockState(pos.above());
        if (!lower.is(door) || !upper.is(door) || lower.getValue(DoorBlock.HALF) != DoubleBlockHalf.LOWER
                || upper.getValue(DoorBlock.HALF) != DoubleBlockHalf.UPPER
                || lower.getValue(DoorBlock.OPEN) || upper.getValue(DoorBlock.OPEN)
                || lower.getValue(DoorBlock.POWERED) || upper.getValue(DoorBlock.POWERED)) {
            return false;
        }
        npc.setSprinting(false);
        door.setOpen(npc, level, lower, pos, true);
        bumpWorldMutationEpoch();
        openDoors.put(pos, new OpenDoor(level.getBlockState(pos), level.getBlockState(pos.above())));
        for (Direction side : Direction.Plane.HORIZONTAL) {
            BlockPos sibling = pos.relative(side);
            if (!openDoors.containsKey(sibling) && canUseDoor(sibling)) {
                BlockState sibLower = level.getBlockState(sibling);
                BlockState sibUpper = level.getBlockState(sibling.above());
                if (sibLower.is(door) && sibUpper.is(door)
                        && sibLower.getValue(DoorBlock.HALF) == DoubleBlockHalf.LOWER
                        && sibUpper.getValue(DoorBlock.HALF) == DoubleBlockHalf.UPPER
                        && sibLower.getValue(DoorBlock.OPEN)) {
                    openDoors.put(sibling, new OpenDoor(sibLower, sibUpper));
                }
            }
        }
        doorsOpened++;
        npc.swing(InteractionHand.MAIN_HAND);
        return true;
    }

    private boolean canUseDoor(BlockPos pos) {
        return site.canWorkAt(level, pos) && site.canWorkAt(level, pos.above())
                && level.mayInteract(actor, pos) && level.mayInteract(actor, pos.above());
    }

    private void restoreDoors(boolean finish) {
        var entries = openDoors.entrySet().iterator();
        while (entries.hasNext()) {
            var entry = entries.next();
            BlockPos pos = entry.getKey();
            OpenDoor opened = entry.getValue();
            if (!level.hasChunkAt(pos)) {
                continue;
            }
            if (!canUseDoor(pos) || level.getBlockState(pos) != opened.lower()
                    || level.getBlockState(pos.above()) != opened.upper()) {
                entries.remove();
                continue;
            }
            if (!finish && pos.closerToCenterThan(npc.position(), 2.4)) {
                continue;
            }
            if (level.isUnobstructed(opened.lower().setValue(DoorBlock.OPEN, false), pos, CollisionContext.empty())
                    && level.isUnobstructed(opened.upper().setValue(DoorBlock.OPEN, false), pos.above(), CollisionContext.empty())) {
                ((DoorBlock) opened.lower().getBlock()).setOpen(npc, level, opened.lower(), pos, false);
                bumpWorldMutationEpoch();
                doorsRestored++;
                entries.remove();
            }
        }
    }

    @Override
    public boolean cleanDoors() {
        restoreDoors(true);
        if (openDoors.isEmpty()) {
            return true;
        }
        if (available() && npc.getNavigation().isDone()) {
            for (var entry : openDoors.entrySet()) {
                BlockPos door = entry.getKey();
                if (!new AABB(door).expandTowards(0, 1, 0).intersects(npc.getBoundingBox())) {
                    continue;
                }
                Direction facing = entry.getValue().lower().getValue(DoorBlock.FACING);
                for (Direction side : List.of(facing, facing.getOpposite())) {
                    BlockPos away = door.relative(side, 2);
                    if (!canStand(away)) {
                        continue;
                    }
                    Path path = npc.getNavigation().createPath(away, 0);
                    if (path != null && path.canReach() && insideSite(path) && npc.getNavigation().moveTo(path, 1.0)) {
                        return false;
                    }
                }
            }
        }
        return false;
    }

    private void skipStock(Warehouse.Stock stock) {
        skippedStock.add(stock.pos());
        stockTarget = null;
        haltAction();
    }

    private void restoreActorState() {
        if (actor != null) {
            actor.setShiftKeyDown(false);
            if (npc != null) {
                actor.setPos(npc.getX(), npc.getY(), npc.getZ());
                actor.setYRot(npc.getYRot());
                actor.setYHeadRot(npc.getYHeadRot());
                actor.setYBodyRot(npc.yBodyRot);
                actor.setXRot(npc.getXRot());
                actor.setOnGround(npc.onGround());
            }
        }
    }

    private Aim chestAim(BlockPos pos, Vec3 feet) {
        try {
            actor.setPos(feet.x, feet.y, feet.z);
            actor.setOnGround(npc.onGround());
            actor.setShiftKeyDown(false);
            return breakAim(pos, actor.getEyePosition());
        } finally {
            restoreActorState();
        }
    }

    private Vec3 trackPosition() {
        Vec3 current = npc.position();
        walked += current.distanceTo(lastPosition);
        lastPosition = current;
        return current;
    }

    private String navigate(BlockPos pos, Vec3 current, Predicate<Vec3> canAim, String unreachable) {
        return navigate(pos, current, canAim, unreachable, 1);
    }

    private String navigate(BlockPos pos, Vec3 current, Predicate<Vec3> canAim, String unreachable, int above) {
        return navigate(pos, current, canAim, (view, stance) -> true, unreachable, above);
    }

    private String navigate(BlockPos pos, Vec3 current, Predicate<Vec3> canAim,
                            BiPredicate<VoxelWorldView, Vec3> safeStance, String unreachable, int above) {
        long now = level.getGameTime();
        LiveVoxelView view = null;
        if (npc.onGround() && destination == null && canAim.test(current) && canStand(stanceFeetPos())) {
            view = new LiveVoxelView();
            if (safeStance.test(view, current)) {
                stopNavigation();
                npc.setDeltaMovement(0, npc.getDeltaMovement().y, 0);
                return null;
            }
        }
        if (deadline == 0) {
            deadline = now + MOVE_LIMIT_TICKS;
        }
        if (now >= deadline) {
            return "navigation_timeout";
        }
        if (centeringGoal != null) {
            if (now < centeringDeadline && current.distanceToSqr(centeringGoal) > 0.012) {
                npc.getMoveControl().setWantedPosition(centeringGoal.x, centeringGoal.y, centeringGoal.z, 0.85);
                return null;
            }
            centeringGoal = null;
        }
        if (destination != null) {
            if (advanceSegmentedNavigation(1.56)) {
                return null;
            }
            if (!npc.getNavigation().isDone()) {
                if (checkNativeNavigationStall(now)) {
                    BlockPos retryGoal = destination;
                    npc.getNavigation().stop();
                    forceManualUntil = now + 120;
                    if (startManualVoxelPath(retryGoal, 1.56)) {
                        return null;
                    }
                    destination = null;
                } else {
                    updateNativeSprint();
                    return null;
                }
            } else {
                BlockPos arrived = destination;
                destination = null;
                applySprintState(false);
                boolean aimReady = npc.onGround() && canAim.test(current);
                if (aimReady && canStand(stanceFeetPos())) {
                    view = new LiveVoxelView();
                    if (safeStance.test(view, current)) {
                        stopNavigation();
                        npc.setDeltaMovement(0, npc.getDeltaMovement().y, 0);
                        return null;
                    }
                }
                Vec3 standPt = BuildTerrain.standPoint(level, arrived);
                double distSqr = current.distanceToSqr(standPt);
                if (npc.onGround() && !aimReady && Math.abs(current.y - standPt.y) <= 0.65
                        && distSqr > 0.012 && distSqr <= 0.85
                        && canAim.test(standPt)) {
                    view = view != null ? view : new LiveVoxelView();
                    if (safeStance.test(view, standPt)) {
                        startCentering(standPt, now);
                        return null;
                    }
                }
            }
        }
        // Vanilla ground navigation cannot create a path until the worker finishes a step or fall.
        if (!npc.onGround()) {
            applySprintState(false);
            return null;
        }
        long searchStarted = BuildPerformance.clock();
        List<BlockPos> options = stances(pos, current, above);
        if (options.isEmpty()) {
            performance.span(BuildPerformance.Span.STANCE_SEARCH, searchStarted);
            return unreachable;
        }
        view = view != null ? view : new LiveVoxelView();
        BlockPos hereFeet = stanceFeetPos();
        VoxelPathfinder.LocalDistanceField field = localDistanceField(view, hereFeet);
        List<BlockPos> local = new ArrayList<>();
        List<BlockPos> remaining = new ArrayList<>();
        for (BlockPos candidate : options) {
            if (!triedStances.contains(candidate)) {
                (field.isReachable(toSimPos(candidate)) ? local : remaining).add(candidate);
            }
        }
        if (upcomingTargets.isEmpty()) {
            local.sort(Comparator.comparingDouble(candidate -> field.costTo(toSimPos(candidate))));
        } else {
            List<BlockPos> airUpcoming = collectAirUpcomingTargets();
            if (airUpcoming.isEmpty()) {
                local.sort(Comparator.comparingDouble(candidate -> field.costTo(toSimPos(candidate))));
            } else {
                double minDist = Double.POSITIVE_INFINITY;
                for (BlockPos candidate : local) {
                    double d = field.costTo(toSimPos(candidate));
                    if (d < minDist) {
                        minDist = d;
                    }
                }
                double detourLimit = minDist + 3.0;
                Map<BlockPos, Double> scores = new HashMap<>(local.size() * 2);
                for (BlockPos candidate : local) {
                    double dist = field.costTo(toSimPos(candidate));
                    double bonus = dist <= detourLimit ? 0.75 * countQuickCoReachable(candidate, airUpcoming) : 0.0;
                    scores.put(candidate, dist - bonus);
                }
                local.sort(Comparator.<BlockPos>comparingDouble(scores::get)
                        .thenComparingDouble(candidate -> field.costTo(toSimPos(candidate))));
            }
        }
        performance.span(BuildPerformance.Span.STANCE_SEARCH, searchStarted);
        List<BlockPos> visibleLocal = new ArrayList<>(6);
        for (BlockPos candidate : local) {
            if (hasStanceAim(view, candidate, canAim)) {
                visibleLocal.add(candidate);
                if (visibleLocal.size() == 6) {
                    if (tryLocalStances(view, field, visibleLocal, current, safeStance, now)) {
                        return null;
                    }
                    visibleLocal.clear();
                }
            }
        }
        if (tryLocalStances(view, field, visibleLocal, current, safeStance, now)
                || tryRemainingStances(view, hereFeet, pos, remaining, canAim, safeStance, now)) {
            return null;
        }
        if (site.worldCopy()) {
            ForgeBridge.LOGGER.info("site_navigation_unreachable {} local_stances={} remaining_stances={}",
                    unreachable, local.size(), remaining.size());
        }
        return unreachable;
    }

    private List<BlockPos> collectAirUpcomingTargets() {
        int limit = Math.min(20, upcomingTargets.size());
        List<BlockPos> air = new ArrayList<>(limit);
        for (int i = 0; i < limit; i++) {
            BlockPos target = upcomingTargets.get(i);
            if (level.hasChunkAt(target) && level.getBlockState(target).isAir()) {
                air.add(target);
            }
        }
        return air;
    }

    private int countQuickCoReachable(BlockPos cand, List<BlockPos> airUpcoming) {
        double eyeX = cand.getX() + 0.5;
        double eyeY = cand.getY() + VoxelReach.EYE_HEIGHT;
        double eyeZ = cand.getZ() + 0.5;
        final double maxDistSqr = 4.25 * 4.25;
        int count = 0;
        for (BlockPos target : airUpcoming) {
            if (target.getX() == cand.getX() && target.getZ() == cand.getZ()
                    && (target.getY() == cand.getY() || target.getY() == cand.getY() + 1)) {
                continue;
            }
            double dx = (target.getX() + 0.5) - eyeX;
            double dy = (target.getY() + 0.5) - eyeY;
            double dz = (target.getZ() + 0.5) - eyeZ;
            if (dx * dx + dy * dy + dz * dz <= maxDistSqr) {
                count++;
            }
        }
        return count;
    }

    private boolean hasStanceAim(VoxelWorldView view, BlockPos candidate, Predicate<Vec3> canAim) {
        long started = BuildPerformance.clock();
        try {
            return view.canStand(toSimPos(candidate)) && canAim.test(standPoint(view, candidate));
        } finally {
            performance.span(BuildPerformance.Span.STANCE_SEARCH, started);
        }
    }

    private boolean tryLocalStances(VoxelWorldView view, VoxelPathfinder.LocalDistanceField field,
                                    List<BlockPos> visible, Vec3 current,
                                    BiPredicate<VoxelWorldView, Vec3> safeStance, long now) {
        for (BlockPos candidate : visible) {
            triedStances.add(candidate);
            Vec3 point = standPoint(view, candidate);
            if (!safeStance.test(view, point)) {
                continue;
            }
            SimPos simCandidate = toSimPos(candidate);
            if (simCandidate.equals(field.origin())) {
                if (current.distanceToSqr(point) > 0.012) {
                    startCentering(point, now);
                    return true;
                }
            } else if (startVoxelPath(view, field.pathTo(simCandidate), 1.56)) {
                destination = candidate;
                return true;
            }
        }
        return false;
    }

    private boolean tryRemainingStances(VoxelWorldView view, BlockPos origin, BlockPos target,
                                        List<BlockPos> remaining, Predicate<Vec3> canAim,
                                        BiPredicate<VoxelWorldView, Vec3> safeStance, long now) {
        List<SimPos> goals = new ArrayList<>();
        for (BlockPos candidate : remaining) {
            if (hasStanceAim(view, candidate, canAim)) {
                goals.add(toSimPos(candidate));
            }
        }
        long started = BuildPerformance.clock();
        try {
            while (!goals.isEmpty()) {
                var path = VoxelPathfinder.findPathToAny(view, toSimPos(origin), goals, toSimPos(target),
                        VoxelPathfinder.MAX_STEPS);
                if (!path.reachable() || path.goal() == null) {
                    break;
                }
                goals.remove(path.goal());
                BlockPos chosen = toBlockPos(path.goal());
                triedStances.add(chosen);
                if (safeStance.test(view, standPoint(view, chosen)) && startVoxelPath(view, path.waypoints(), 1.56)) {
                    destination = chosen;
                    return true;
                }
            }
            // Vanilla can still traverse some modded geometry unavailable to the voxel model.
            if (now >= forceManualUntil) {
                for (SimPos goal : goals.subList(0, Math.min(4, goals.size()))) {
                    BlockPos candidate = toBlockPos(goal);
                    Path direct = npc.getNavigation().createPath(candidate, 0);
                    if (direct != null && direct.canReach() && insideSite(direct)
                            && safeStance.test(view, standPoint(view, candidate)) && startNativePath(direct, 1.56)) {
                        triedStances.add(candidate);
                        destination = candidate;
                        return true;
                    }
                }
            }
            return false;
        } finally {
            performance.span(BuildPerformance.Span.PATH_SEARCH, started);
        }
    }

    private void startCentering(Vec3 point, long now) {
        stopNavigation();
        centeringGoal = point;
        centeringDeadline = now + 20;
        npc.getMoveControl().setWantedPosition(point.x, point.y, point.z, 0.85);
    }

    private boolean startStepUpEscape(BlockPos eventualGoal) {
        if (!npc.onGround() || eventualGoal == null) {
            return false;
        }
        int carriedDirt = site.survival() ? count(Items.DIRT) : 16;
        if (carriedDirt <= 0) {
            return false;
        }
        BlockPos here = stanceFeetPos();
        SimPos simGoal = toSimPos(eventualGoal);
        VoxelWorldView view = voxelView();
        if (VoxelPathfinder.findPathToAny(
                view, toSimPos(here), List.of(simGoal), simGoal, VoxelPathfinder.MAX_STEPS
        ).reachable()) {
            return false;
        }
        Set<SimPos> island = VoxelPathfinder.reachableWithinRadius(view, toSimPos(here), 16, 256).keySet();
        if (island.isEmpty() || island.size() >= 240) {
            return false;
        }
        int maxRise = Math.min(5, carriedDirt);
        List<ScaffoldRoute> candidates = new ArrayList<>();
        for (SimPos cell : island) {
            BlockPos base = toBlockPos(cell);
            if (!canTravelAt(base) || !canTravelAt(base.above()) || !canStand(base)
                    || BuildTerrain.standPoint(level, base).y < base.getY() - 0.125) {
                continue;
            }
            for (Direction side : Direction.Plane.HORIZONTAL) {
                int nx = cell.x() + side.getStepX();
                int nz = cell.z() + side.getStepZ();
                for (int rise = 1; rise <= maxRise; rise++) {
                    int workY = cell.y() + rise;
                    int boardY = workY + 1;
                    SimPos simBoard = new SimPos(nx, boardY, nz);
                    if (island.contains(simBoard)) {
                        continue;
                    }
                    BlockPos board = toBlockPos(simBoard);
                    if (!canTravelAt(board) || !canTravelAt(board.above()) || !canStand(board)) {
                        continue;
                    }
                    boolean columnClear = true;
                    for (int y = cell.y(); y < workY; y++) {
                        if (!scaffoldCell(new BlockPos(cell.x(), y, cell.z()))) {
                            columnClear = false;
                            break;
                        }
                    }
                    BlockPos topFeet = new BlockPos(cell.x(), workY, cell.z());
                    if (!columnClear || !freeColumn(topFeet) || !freeTravelColumn(topFeet.above())) {
                        continue;
                    }
                    candidates.add(new ScaffoldRoute(base, workY, board));
                }
            }
        }
        if (candidates.isEmpty()) {
            return false;
        }
        candidates.sort(Comparator.comparingInt((ScaffoldRoute r) -> r.workY() - r.base().getY())
                .thenComparingDouble(r -> r.base().distSqr(here)));
        Map<BlockPos, Boolean> boardEscapes = new LinkedHashMap<>();
        for (ScaffoldRoute cand : candidates) {
            BlockPos board = cand.boardGoal();
            boolean escapes = boardEscapes.computeIfAbsent(board, b ->
                    VoxelPathfinder.findPathToAny(
                            view, toSimPos(b), List.of(simGoal), simGoal, VoxelPathfinder.MAX_STEPS
                    ).reachable());
            if (!escapes) {
                continue;
            }
            if (cand.base().equals(here)) {
                haltAction();
                scaffoldRoute = cand;
                deadline = level.getGameTime() + MOVE_LIMIT_TICKS;
                return true;
            }
            haltAction();
            if (moveAlongNativeOrVoxelPath(cand.base(), 1.0)) {
                destination = cand.base();
                scaffoldRoute = cand;
                deadline = level.getGameTime() + MOVE_LIMIT_TICKS;
                return true;
            }
        }
        return false;
    }

    private BlockPos stanceFeetAt(Vec3 stance) {
        BlockPos raw = BlockPos.containing(stance.x, stance.y + 0.05, stance.z);
        if (level.hasChunkAt(raw)) {
            var rawShape = level.getBlockState(raw).getCollisionShape(level, raw);
            if (!rawShape.isEmpty() && rawShape.max(Direction.Axis.Y) <= 0.5625 && stance.y >= raw.getY() + 0.35) {
                return raw.above();
            }
        }
        return raw;
    }

    private boolean wouldSeverRoofEscape(BlockPos feet, BlockPos removingScaffold) {
        return wouldSeverRoofEscape(voxelView(), feet, removingScaffold);
    }

    private boolean wouldSeverRoofEscape(VoxelWorldView view, BlockPos feet, BlockPos removingScaffold) {
        SimPos removingSim = toSimPos(removingScaffold);
        VoxelWorldView afterRemoval = SimConstructionSafety.withHypotheticalPlacement(
                view, removingSim, SimBlockState.AIR);
        return !SimConstructionSafety.canEscapeChamber(
                afterRemoval,
                toSimPos(site.spawn()),
                site.area().max().getY(),
                sp -> !sp.equals(removingSim) && stillScaffold(toBlockPos(sp)),
                toSimPos(feet),
                maxSafeDrop()
        );
    }

    private boolean startDescent(BlockPos target) {
        return startDescent(target, false);
    }

    private boolean startDescent(BlockPos target, boolean scaffoldCleanup) {
        BlockPos here = stanceFeetPos();
        if (!npc.onGround() || here.getY() < target.getY() + 2) {
            return false;
        }
        // 1. If an active scaffold column tip is reachable along this roof/platform, walk to it and mine down!
        if (!scaffoldCleanup && !scaffolds.isEmpty() && !stillScaffold(here.below())) {
            List<BlockPos> tips = scaffolds.keySet().stream()
                    .filter(this::stillScaffold)
                    .filter(sc -> !stillScaffold(sc.above()) && sc.above().getY() > target.getY() && canStand(sc.above()))
                    .map(BlockPos::above)
                    .sorted(Comparator.comparingDouble(tip -> tip.distSqr(here)))
                    .toList();
            for (BlockPos tip : tips) {
                haltAction();
                if (startManualVoxelPath(tip, 1.0) || moveAlongNativeOrVoxelPath(tip, 1.0)) {
                    destination = tip;
                    deadline = level.getGameTime() + MOVE_LIMIT_TICKS;
                    recoveringScaffold = true;
                    return true;
                }
            }
        }
        // 2. Search reachable roof/platform edges up to radius 16 for safe multi-hop drops (1..maxSafeDrop).
        int maxDrop = maxSafeDrop();
        List<Descent> options = new ArrayList<>();
        Set<BlockPos> candidateEdges = new LinkedHashSet<>();
        for (BlockPos localEdge : BlockPos.withinManhattan(here, 6, 1, 6)) {
            candidateEdges.add(localEdge.immutable());
        }
        VoxelWorldView view = voxelView();
        VoxelPathfinder.reachableWithinRadius(view, toSimPos(here), 32, 900)
                .keySet().forEach(sp -> candidateEdges.add(toBlockPos(sp)));
        for (BlockPos edge : candidateEdges) {
            // An NPC already standing on a roof stair can step off it without a path to its center.
            boolean occupiedEdge = scaffoldCleanup && edge.equals(here);
            if (!canTravelAt(edge) || !canStand(edge) && !occupiedEdge) {
                continue;
            }
            for (Direction side : Direction.Plane.HORIZONTAL) {
                BlockPos air = edge.relative(side);
                if (triedDescents.contains(air)) {
                    continue;
                }
                BlockPos landing = descentLanding(air, maxDrop);
                if (landing != null && edge.getY() - landing.getY() >= 1 && landing.getY() < here.getY()
                        && (!scaffoldCleanup || chestAim(target, BuildTerrain.standPoint(level, landing)) != null)
                        && SimConstructionSafety.canEscapeChamber(
                                view, toSimPos(site.spawn()), site.area().max().getY(),
                                sp -> stillScaffold(toBlockPos(sp)), toSimPos(landing), maxDrop)) {
                    options.add(new Descent(edge.immutable(), landing, level.getGameTime() + MOVE_LIMIT_TICKS));
                }
            }
        }
        options.sort(Comparator.comparingDouble(option -> option.edge().distSqr(here)
                + 0.35 * option.landing().distSqr(target)
                + (option.landing().getY() - target.getY()) * 4.0));
        for (Descent option : options) {
            if (option.edge().equals(here)) {
                haltAction();
                descent = option;
                descentEdgeSince = 0;
                return true;
            }
            haltAction();
            if (startManualVoxelPath(option.edge(), 0.95) || moveAlongNativeOrVoxelPath(option.edge(), 0.95)) {
                destination = option.edge();
                descent = option;
                descentEdgeSince = 0;
                return true;
            }
        }
        return false;
    }

    private int maxSafeDrop() {
        return npc.getHealth() >= 14 ? 5 : 3;
    }

    private BlockPos descentLanding(BlockPos top, int maxDrop) {
        for (int drop = 0; drop <= maxDrop; drop++) {
            BlockPos landing = top.below(drop);
            if (!freeTravelColumn(landing)) {
                return null;
            }
            if (canStand(landing)) {
                return landing;
            }
        }
        return null;
    }

    private boolean freeTravelColumn(BlockPos feet) {
        if (!canTravelAt(feet) || !canTravelAt(feet.above())
                || !level.hasChunkAt(feet) || !level.isInWorldBounds(feet.above())) {
            return false;
        }
        BlockState lower = level.getBlockState(feet);
        BlockState upper = level.getBlockState(feet.above());
        return lower.getFluidState().isEmpty() && !WorldObservation.hazard(lower)
                && lower.getCollisionShape(level, feet).isEmpty()
                && upper.getFluidState().isEmpty() && !WorldObservation.hazard(upper)
                && upper.getCollisionShape(level, feet.above()).isEmpty();
    }

    private boolean tickDescent() {
        if (descent == null) {
            return false;
        }
        npc.setSprinting(false);
        long now = level.getGameTime();
        BlockPos here = stanceFeetPos();
        if (npc.onGround() && here.getY() <= descent.landing().getY()
                || now >= descent.deadline()) {
            if (here.getY() > descent.landing().getY()) {
                triedDescents.add(new BlockPos(descent.landing().getX(), descent.edge().getY(), descent.landing().getZ()));
            }
            descent = null;
            descentEdgeSince = 0;
            haltAction();
            return false;
        }
        if (advanceSegmentedNavigation(0.95) || !npc.getNavigation().isDone()) {
            return true;
        }
        BlockPos shaft = new BlockPos(descent.landing().getX(), descent.edge().getY(), descent.landing().getZ());
        if (here.getY() >= descent.edge().getY()) {
            boolean safe = canStand(descent.landing());
            for (BlockPos pos = shaft; safe && pos.getY() >= descent.landing().getY(); pos = pos.below()) {
                safe = freeTravelColumn(pos);
            }
            if (!safe) {
                triedDescents.add(shaft);
                descent = null;
                descentEdgeSince = 0;
                haltAction();
                return false;
            }
            if (!here.equals(descent.edge()) && !here.equals(shaft)) {
                if (Math.abs(here.getY() - descent.edge().getY()) <= 1 && here.distSqr(descent.edge()) <= 5.0) {
                    if (descentEdgeSince == 0) {
                        descentEdgeSince = now;
                    }
                    if (now - descentEdgeSince <= 35) {
                        Vec3 edgePt = BuildTerrain.standPoint(level, descent.edge());
                        npc.getMoveControl().setWantedPosition(edgePt.x, edgePt.y, edgePt.z, 0.95);
                        return true;
                    }
                }
                triedDescents.add(shaft);
                descent = null;
                descentEdgeSince = 0;
                haltAction();
                return false;
            }
            if (descentEdgeSince == 0) {
                descentEdgeSince = now;
            } else if (now - descentEdgeSince > 45) {
                triedDescents.add(shaft);
                descent = null;
                descentEdgeSince = 0;
                haltAction();
                return false;
            }
        }
        int stepX = Integer.signum(descent.landing().getX() - descent.edge().getX());
        int stepZ = Integer.signum(descent.landing().getZ() - descent.edge().getZ());
        Vec3 landing = BuildTerrain.standPoint(level, descent.landing());
        if (!npc.onGround()) {
            npc.getMoveControl().setWantedPosition(landing.x, landing.y, landing.z, 0.35);
            Vec3 dv = npc.getDeltaMovement();
            double steerX = Mth.clamp((landing.x - npc.getX()) * 0.30, -0.08, 0.08);
            double steerZ = Mth.clamp((landing.z - npc.getZ()) * 0.30, -0.08, 0.08);
            npc.setDeltaMovement(steerX, dv.y, steerZ);
            return true;
        }
        npc.getMoveControl().setWantedPosition(
                landing.x + 0.16 * stepX,
                landing.y,
                landing.z + 0.16 * stepZ,
                0.75
        );
        Vec3 dv = npc.getDeltaMovement();
        if (descentEdgeSince > 0 && now - descentEdgeSince >= 10 && Math.hypot(dv.x, dv.z) < 0.04) {
            npc.push(0.07 * stepX, 0.0, 0.07 * stepZ);
            npc.hasImpulse = true;
        }
        return true;
    }

    private boolean canStand(BlockPos position) {
        return BuildTerrain.canStand(level, position);
    }

    @Override
    public boolean canNavigateTo(BlockPos feet) {
        if (npc == null || !canTravelAt(feet) || !canTravelAt(feet.above()) || !canStand(feet)) return false;
        BlockPos here = stanceFeetPos();
        if (here.equals(feet)) return true;
        Path path = npc.getNavigation().createPath(feet, 0);
        if (path != null && path.canReach() && insideSite(path)) {
            return true;
        }
        SimPos goal = toSimPos(feet);
        return VoxelPathfinder.findPathToAny(
                voxelView(), toSimPos(here), List.of(goal), goal, VoxelPathfinder.MAX_STEPS
        ).reachable();
    }

    static SimPos toSimPos(BlockPos p) {
        return new SimPos(p.getX(), p.getY(), p.getZ());
    }

    static BlockPos toBlockPos(SimPos p) {
        return new BlockPos(p.x(), p.y(), p.z());
    }

    private boolean checkNativeNavigationStall(long now) {
        Vec3 cur = npc.position();
        if (navCheckPos == null || now < navCheckTick) {
            navCheckPos = cur;
            navCheckTick = now + 24;
            return false;
        }
        boolean stalled = cur.distanceToSqr(navCheckPos) < 0.12;
        navCheckPos = cur;
        navCheckTick = now + 24;
        return stalled;
    }

    private boolean reachedVoxelWaypoint(BlockPos wp) {
        return reachedVoxelWaypoint(wp, false);
    }

    private boolean reachedVoxelWaypoint(BlockPos wp, boolean passThrough) {
        Vec3 pt = BuildTerrain.standPoint(level, wp);
        double dx = Math.abs(npc.getX() - pt.x);
        double dz = Math.abs(npc.getZ() - pt.z);
        double dy = Math.abs(npc.getY() - pt.y);
        if (passThrough) {
            double radius = npc.isSprinting() ? 0.56 : 0.42;
            return npc.onGround() && dy <= 0.1 && dx * dx + dz * dz <= radius * radius;
        }
        return dx <= 0.18 && dz <= 0.18 && (npc.onGround() ? dy <= 0.65 : dy <= 0.12);
    }

    private void applySprintState(boolean allowSprint) {
        if (npc != null) {
            npc.setSprinting(allowSprint && sprintFooting());
        }
    }

    private boolean sprintFooting() {
        if (!npc.onGround() || npc.isInWaterOrBubble() || npc.isInLava() || descent != null
                || jumpBlock != null || scaffoldRoute != null || recoveringScaffold
                || cleaningScaffolds && !scaffolds.isEmpty()
                || scaffolds.containsKey(npc.blockPosition().below())) {
            return false;
        }
        return fullSprintFloor(stanceFeetPos().below());
    }

    private boolean fullSprintFloor(BlockPos pos) {
        if (!level.hasChunkAt(pos) || scaffolds.containsKey(pos)) {
            return false;
        }
        BlockState state = level.getBlockState(pos);
        Block block = state.getBlock();
        var shape = state.getCollisionShape(level, pos);
        if (block instanceof StairBlock || block instanceof FenceBlock || block instanceof WallBlock
                || block instanceof TrapDoorBlock || block instanceof FenceGateBlock
                || !state.getFluidState().isEmpty() || WorldObservation.hazard(state) || shape.isEmpty()) {
            return false;
        }
        boolean sturdyTop = shape.max(Direction.Axis.Y) == 1.0 && state.isFaceSturdy(level, pos, Direction.UP);
        boolean nearFullFloor = shape.max(Direction.Axis.Y) >= 0.875 && shape.min(Direction.Axis.Y) <= 0.01;
        return sturdyTop || nearFullFloor;
    }

    private boolean alignedForSprint(Vec3 target) {
        Vec3 delta = target.subtract(npc.position());
        if (delta.horizontalDistanceSqr() < 1.0E-4) {
            return false;
        }
        double targetYaw = Math.toDegrees(Math.atan2(delta.z, delta.x)) - 90.0;
        if (Math.abs(Mth.wrapDegrees(npc.getYRot() - targetYaw)) > 55.0) {
            return false;
        }
        Vec3 motion = npc.getDeltaMovement();
        if (motion.horizontalDistanceSqr() < 0.05 * 0.05) {
            return true;
        }
        double motionYaw = Math.toDegrees(Math.atan2(motion.z, motion.x)) - 90.0;
        return Math.abs(Mth.wrapDegrees(motionYaw - targetYaw)) <= 55.0;
    }

    private boolean isClosedDoorOrGate(BlockPos pos) {
        if (!level.hasChunkAt(pos)) {
            return false;
        }
        BlockState state = level.getBlockState(pos);
        return (state.getBlock() instanceof DoorBlock || state.getBlock() instanceof FenceGateBlock)
                && !state.getValue(BlockStateProperties.OPEN);
    }

    private boolean hasNearbyClosedDoor() {
        BlockPos here = npc.blockPosition();
        Vec3 position = npc.position();
        for (BlockPos pos : BlockPos.betweenClosed(here.offset(-2, -1, -2), here.offset(2, 2, 2))) {
            if (!pos.closerToCenterThan(position, 1.85)) {
                continue;
            }
            if (isClosedDoorOrGate(pos)) {
                return true;
            }
        }
        return false;
    }

    private boolean safeSprintAhead(Vec3 target, double lookAhead) {
        Vec3 origin = npc.position();
        Vec3 horiz = target.subtract(origin).multiply(1, 0, 1);
        if (horiz.lengthSqr() < 1.0E-4 || lookAhead <= 0.05) {
            return false;
        }
        Vec3 direction = horiz.normalize();
        double halfWidth = 0.38;
        AABB body = new AABB(origin.x - halfWidth, origin.y + 0.13, origin.z - halfWidth,
                origin.x + halfWidth, origin.y + VoxelReach.ACTOR_HEIGHT, origin.z + halfWidth);
        if (!level.noCollision(npc, body.expandTowards(direction.scale(lookAhead)))) {
            return false;
        }
        double footHalfWidth = 0.22;
        Set<BlockPos> checked = new HashSet<>();
        for (int step = 0; step <= 5; step++) {
            Vec3 point = origin.add(direction.scale(lookAhead * step / 5));
            BlockPos center = BlockPos.containing(point.x, point.y + 0.1, point.z);
            BlockPos min = BlockPos.containing(point.x - footHalfWidth, center.getY(), point.z - footHalfWidth);
            BlockPos max = BlockPos.containing(point.x + footHalfWidth, center.getY(), point.z + footHalfWidth);
            for (BlockPos feet : BlockPos.betweenClosed(min, max)) {
                if (!checked.add(feet.immutable())) {
                    continue;
                }
                if (!canTravelAt(feet) || !fullSprintFloor(feet.below()) || !guardedSprintCell(feet)) {
                    return false;
                }
            }
        }
        return true;
    }

    private boolean guardedSprintCell(BlockPos feet) {
        for (Direction side : Direction.Plane.HORIZONTAL) {
            BlockPos edge = feet.relative(side);
            if (!level.hasChunkAt(edge)) {
                return false;
            }
            BlockState edgeState = level.getBlockState(edge);
            if (!edgeState.getFluidState().isEmpty() || WorldObservation.hazard(edgeState)) {
                return false;
            }
            var guard = edgeState.getCollisionShape(level, edge);
            if (!guard.isEmpty() && guard.max(Direction.Axis.Y) >= 0.75) {
                continue;
            }
            if (!guard.isEmpty()) {
                continue;
            }
            boolean supportedWithinTwoBlocks = false;
            for (int drop = 1; drop <= 3; drop++) {
                BlockPos check = edge.below(drop);
                if (!level.hasChunkAt(check)) {
                    break;
                }
                BlockState state = level.getBlockState(check);
                if (!state.getFluidState().isEmpty() || WorldObservation.hazard(state)) {
                    break;
                }
                if (!state.getCollisionShape(level, check).isEmpty()) {
                    supportedWithinTwoBlocks = true;
                    break;
                }
            }
            if (!supportedWithinTwoBlocks) {
                return false;
            }
        }
        return true;
    }

    private void updateNativeSprint() {
        lastNativeMotionTick = level.getGameTime();
        Path path = npc.getNavigation().getPath();
        if (path == null || path != nativeSprintPath || path.isDone()) {
            applySprintState(false);
            return;
        }
        Vec3 end = BuildTerrain.standPoint(level, path.getTarget());
        double endDistance = end.subtract(npc.position()).horizontalDistance();
        boolean footing = sprintFooting();
        int next = path.getNextNodeIndex();
        double flatRunRemaining = 0.0;
        Vec3 lookPoint = null;
        if (footing && next >= 0 && next < path.getNodeCount()) {
            BlockPos here = stanceFeetPos();
            int lastFlatIdx = -1;
            for (int i = next; i < path.getNodeCount(); i++) {
                BlockPos node = path.getNode(i).asBlockPos();
                if (node.getY() != here.getY() || scaffolds.containsKey(node.below())
                        || isClosedDoorOrGate(node) || isClosedDoorOrGate(node.above())) {
                    break;
                }
                lastFlatIdx = i;
            }
            if (lastFlatIdx >= next) {
                Vec3 flatEndPoint = BuildTerrain.standPoint(level, path.getNode(lastFlatIdx).asBlockPos());
                flatRunRemaining = flatEndPoint.subtract(npc.position()).horizontalDistance();
                int lookIdx = Math.min(lastFlatIdx, next + 2);
                int maxLookIdx = Math.min(lastFlatIdx, next + 4);
                lookPoint = BuildTerrain.standPoint(level, path.getNode(lookIdx).asBlockPos());
                while (lookIdx < maxLookIdx && lookPoint.subtract(npc.position()).horizontalDistanceSqr() < 2.25 * 2.25) {
                    lookIdx++;
                    lookPoint = BuildTerrain.standPoint(level, path.getNode(lookIdx).asBlockPos());
                }
            }
        }
        boolean cruise = footing && nativeSpeed > 0.95 && flatRunRemaining > 1.75 && lookPoint != null
                && !hasNearbyClosedDoor() && alignedForSprint(lookPoint)
                && safeSprintAhead(lookPoint, Math.min(flatRunRemaining - 0.35, 2.0));
        applySprintState(cruise);
        double speed;
        if (npc.isSprinting()) {
            speed = 1.42;
        } else if (nativeSpeed <= 0.98) {
            speed = Math.min(nativeSpeed, (!footing || endDistance <= 0.55) ? 0.95 : nativeSpeed);
        } else if (!footing || endDistance <= 0.55) {
            speed = 1.12;
        } else {
            speed = Math.min(Math.max(nativeSpeed, 1.54), 1.58);
        }
        npc.getNavigation().setSpeedModifier(speed);
    }

    private void resetVoxelWaypoints() {
        voxelWaypoints = List.of();
        corridorWaypoints = List.of();
        voxelWaypointIndex = 0;
        voxelProgressIndex = -1;
        voxelProgressDeadline = 0;
        voxelBestDistance = Double.POSITIVE_INFINITY;
        navCheckPos = null;
        navCheckTick = 0;
    }

    private boolean startManualVoxelPath(BlockPos goal, double speed) {
        VoxelWorldView view = voxelView();
        SimPos simGoal = toSimPos(goal);
        VoxelPathfinder.MultiGoalResult voxelPath = VoxelPathfinder.findPathToAny(
                view, toSimPos(stanceFeetPos()), List.of(simGoal), simGoal, VoxelPathfinder.MAX_STEPS
        );
        return voxelPath.reachable() && startVoxelPath(view, voxelPath.waypoints(), speed);
    }

    private boolean startVoxelPath(VoxelWorldView view, List<SimPos> rawPath, double speed) {
        if (rawPath.size() < 2) {
            return false;
        }
        applySprintState(false);
        npc.getNavigation().stop();
        nativeSprintPath = null;
        resetVoxelWaypoints();
        corridorWaypoints = VoxelPathfinder.buildSprintCorridor(view, rawPath,
                sp -> scaffolds.containsKey(toBlockPos(sp).below()), sp -> {
                    Block block = level.getBlockState(toBlockPos(sp)).getBlock();
                    return block instanceof DoorBlock || block instanceof FenceGateBlock;
                });
        voxelWaypoints = corridorWaypoints.stream().map(waypoint -> toBlockPos(waypoint.pos())).toList();
        voxelSpeed = speed;
        int initIdx = initialVoxelWaypointIndex(voxelWaypoints);
        voxelWaypointIndex = initIdx;
        voxelProgressIndex = initIdx;
        voxelProgressDeadline = level.getGameTime() + 60;
        return dispatchNextVoxelSegment(speed);
    }

    private int initialVoxelWaypointIndex(List<BlockPos> waypoints) {
        if (waypoints.size() < 2 || npc == null) {
            return 0;
        }
        BlockPos w0 = waypoints.get(0);
        BlockPos w1 = waypoints.get(1);
        Vec3 p0 = BuildTerrain.standPoint(level, w0);
        double offX = npc.getX() - p0.x;
        double offZ = npc.getZ() - p0.z;
        if (Math.abs(offX) <= 0.35 && Math.abs(offZ) <= 0.35 && Math.abs(npc.getY() - p0.y) <= 0.65) {
            return 1;
        }
        int stepX = w1.getX() - w0.getX();
        int stepZ = w1.getZ() - w0.getZ();
        if (Math.abs(npc.getY() - p0.y) <= 0.65
                && Math.abs(stepX) + Math.abs(stepZ) <= 2
                && (stepX == 0 ? Math.abs(offX) <= 0.35 : offX * stepX >= 0)
                && (stepZ == 0 ? Math.abs(offZ) <= 0.35 : offZ * stepZ >= 0)) {
            return 1;
        }
        return 0;
    }

    private boolean moveAlongNativeOrVoxelPath(BlockPos goal, double speed) {
        if (level.getGameTime() >= forceManualUntil) {
            Path direct = npc.getNavigation().createPath(goal, 0);
            if (direct != null && direct.canReach() && insideSite(direct) && startNativePath(direct, speed)) {
                return true;
            }
        }
        return startManualVoxelPath(goal, speed);
    }

    private boolean startNativePath(Path path, double speed) {
        applySprintState(false);
        if (!npc.getNavigation().moveTo(path, speed)) {
            return false;
        }
        resetVoxelWaypoints();
        nativeSprintPath = npc.getNavigation().getPath();
        nativeSpeed = speed;
        lastNativeMotionTick = Long.MIN_VALUE;
        navCheckPos = npc.position();
        navCheckTick = level.getGameTime() + 24;
        updateNativeSprint();
        return true;
    }

    private boolean canPassThroughVoxelWaypoint(int index) {
        if (index >= corridorWaypoints.size() - 1) {
            return false;
        }
        if (corridorWaypoints.get(index).sprintSafe()) {
            return true;
        }
        return npc.isSprinting()
                && voxelWaypoints.get(index).getY() == voxelWaypoints.get(index + 1).getY();
    }

    private double flatVoxelRunRemaining(int startIndex, Vec3 immediatePt) {
        BlockPos base = voxelWaypoints.get(startIndex);
        double total = immediatePt.subtract(npc.position()).horizontalDistance();
        Vec3 prevPt = immediatePt;
        for (int i = startIndex + 1; i < voxelWaypoints.size(); i++) {
            BlockPos wp = voxelWaypoints.get(i);
            if (wp.getY() != base.getY() || scaffolds.containsKey(wp.below())
                    || isClosedDoorOrGate(wp) || isClosedDoorOrGate(wp.above())) {
                break;
            }
            Vec3 nextPt = BuildTerrain.standPoint(level, wp);
            if (Math.abs(nextPt.y - immediatePt.y) > 0.1) {
                break;
            }
            total += nextPt.subtract(prevPt).horizontalDistance();
            prevPt = nextPt;
            if (total > 4.0) {
                break;
            }
        }
        return total;
    }

    private boolean advanceSegmentedNavigation(double speed) {
        if (voxelWaypoints.isEmpty()) {
            return false;
        }
        long now = level.getGameTime();
        lastVoxelMotionTick = now;
        BlockPos finalGoal = voxelWaypoints.get(voxelWaypoints.size() - 1);
        if (reachedVoxelWaypoint(finalGoal)) {
            applySprintState(false);
            npc.getMoveControl().strafe(0, 0);
            resetVoxelWaypoints();
            return false;
        }
        boolean advanced = false;
        while (voxelWaypointIndex < voxelWaypoints.size()
                && reachedVoxelWaypoint(voxelWaypoints.get(voxelWaypointIndex),
                canPassThroughVoxelWaypoint(voxelWaypointIndex))) {
            voxelWaypointIndex++;
            advanced = true;
        }
        if (voxelWaypointIndex >= voxelWaypoints.size()) {
            resetVoxelWaypoints();
            return false;
        }
        double distance = npc.position().distanceTo(BuildTerrain.standPoint(level, voxelWaypoints.get(voxelWaypointIndex)));
        if (advanced || voxelWaypointIndex != voxelProgressIndex || distance + 0.18 < voxelBestDistance) {
            voxelProgressIndex = voxelWaypointIndex;
            voxelProgressDeadline = now + 60;
            voxelBestDistance = distance;
        } else if (now >= voxelProgressDeadline) {
            applySprintState(false);
            npc.getMoveControl().strafe(0, 0);
            resetVoxelWaypoints();
            if (now >= forceManualUntil) {
                Path direct = npc.getNavigation().createPath(finalGoal, 0);
                return direct != null && direct.canReach() && insideSite(direct) && startNativePath(direct, speed);
            }
            return false;
        }
        return dispatchNextVoxelSegment(speed);
    }

    private boolean dispatchNextVoxelSegment(double speed) {
        if (voxelWaypoints.isEmpty() || voxelWaypointIndex >= voxelWaypoints.size()) {
            applySprintState(false);
            resetVoxelWaypoints();
            return false;
        }
        BlockPos immediate = voxelWaypoints.get(voxelWaypointIndex);
        Vec3 pt = BuildTerrain.standPoint(level, immediate);
        BlockState belowState = level.getBlockState(immediate.below());
        boolean alignedStairTread = false;
        if (belowState.getBlock() instanceof StairBlock
                && belowState.hasProperty(BlockStateProperties.HALF)
                && belowState.getValue(BlockStateProperties.HALF) == net.minecraft.world.level.block.state.properties.Half.BOTTOM
                && belowState.hasProperty(BlockStateProperties.HORIZONTAL_FACING)) {
            Direction stairDir = belowState.getValue(BlockStateProperties.HORIZONTAL_FACING);
            BlockPos here = npc.blockPosition();
            alignedStairTread = (immediate.getX() - here.getX()) == stairDir.getStepX()
                    && (immediate.getZ() - here.getZ()) == stairDir.getStepZ();
        }
        double targetY = alignedStairTread ? Math.min(pt.y, npc.getY() + 0.5) : pt.y;
        if (!npc.onGround()) {
            applySprintState(false);
            npc.getMoveControl().setWantedPosition(pt.x, targetY, pt.z, 0.35);
            Vec3 dv = npc.getDeltaMovement();
            double steerX = Mth.clamp((pt.x - npc.getX()) * 0.30, -0.08, 0.08);
            double steerZ = Mth.clamp((pt.z - npc.getZ()) * 0.30, -0.08, 0.08);
            npc.setDeltaMovement(steerX, dv.y, steerZ);
            return true;
        }
        if (pt.y <= npc.getY() - 1.2) {
            applySprintState(false);
            BlockPos fromCell = voxelWaypointIndex > 0 ? voxelWaypoints.get(voxelWaypointIndex - 1) : stanceFeetPos();
            int dropX = Integer.signum(immediate.getX() - fromCell.getX());
            int dropZ = Integer.signum(immediate.getZ() - fromCell.getZ());
            npc.getMoveControl().setWantedPosition(pt.x + 0.16 * dropX, targetY, pt.z + 0.16 * dropZ, Math.min(speed, 0.75));
            double horizDist = Math.hypot(pt.x - npc.getX(), pt.z - npc.getZ());
            Vec3 dv = npc.getDeltaMovement();
            if (npc.onGround() && horizDist < 0.95 && Math.hypot(dv.x, dv.z) < 0.04) {
                double ux = (dropX != 0 || dropZ != 0) ? dropX : (pt.x - npc.getX()) / Math.max(0.1, horizDist);
                double uz = (dropX != 0 || dropZ != 0) ? dropZ : (pt.z - npc.getZ()) / Math.max(0.1, horizDist);
                npc.push(0.07 * ux, 0.0, 0.07 * uz);
                npc.hasImpulse = true;
            }
            return true;
        }
        double remaining = pt.subtract(npc.position()).horizontalDistance();
        boolean flatImmediate = Math.abs(pt.y - npc.getY()) <= 0.1;
        double flatRemaining = flatImmediate ? flatVoxelRunRemaining(voxelWaypointIndex, pt) : 0.0;
        var waypoint = corridorWaypoints.get(voxelWaypointIndex);
        boolean footing = sprintFooting();
        boolean allowSprint = speed > 0.95 && footing && flatImmediate
                && waypoint.sprintSafe()
                && flatRemaining > 1.75
                && alignedForSprint(pt)
                && !hasNearbyClosedDoor()
                && safeSprintAhead(pt, Math.min(flatRemaining - 0.35, 2.0));
        applySprintState(allowSprint);
        double moveSpeed;
        if (npc.isSprinting()) {
            moveSpeed = 1.42;
        } else if (speed <= 0.98) {
            moveSpeed = Math.min(speed, remaining <= 0.60 ? 0.92 : speed);
        } else if (remaining <= 0.60) {
            moveSpeed = 1.12;
        } else {
            moveSpeed = footing ? Math.min(speed, 1.54) : Math.min(speed, 1.15);
        }
        npc.getMoveControl().setWantedPosition(pt.x, targetY, pt.z, moveSpeed);
        return true;
    }

    VoxelWorldView voxelView() {
        return new LiveVoxelView();
    }

    void bumpWorldMutationEpoch() {
        worldMutationEpoch++;
        cachedField = null;
    }

    private VoxelPathfinder.LocalDistanceField localDistanceField(LiveVoxelView view, BlockPos origin) {
        if (cachedField == null || cachedFieldEpoch != worldMutationEpoch || !origin.equals(cachedFieldOrigin)
                || !view.playerBoxes.equals(cachedFieldPlayerBoxes)) {
            cachedField = VoxelPathfinder.computeLocalDistanceField(view, toSimPos(origin), 24);
            cachedFieldEpoch = worldMutationEpoch;
            cachedFieldOrigin = origin.immutable();
            cachedFieldPlayerBoxes = view.playerBoxes;
        }
        return cachedField;
    }

    private static Vec3 standPoint(VoxelWorldView view, BlockPos feet) {
        return new Vec3(feet.getX() + 0.5, view.standY(toSimPos(feet)), feet.getZ() + 0.5);
    }

    private final class LiveVoxelView implements VoxelWorldView {
        private final List<AABB> playerBoxes;
        private final BlockPos workerFeet = npc == null ? null : npc.blockPosition();
        private final Map<Long, SimBlockState> stateCache = new HashMap<>();
        private final Map<BlockState, SimBlockState> convertedStates = new HashMap<>();
        private final Map<Long, Boolean> standCache = new HashMap<>();
        private final Map<Long, Double> standYCache = new HashMap<>();

        private LiveVoxelView() {
            var area = site.area();
            AABB surroundings = new AABB(area.min(), area.max().offset(1, 1, 1)).inflate(16);
            playerBoxes = level.getEntitiesOfClass(Player.class, surroundings,
                    player -> player.isAlive() && !player.isSpectator() && !isActor(player))
                    .stream().map(Player::getBoundingBox).toList();
        }

        @Override
        public boolean inBounds(SimPos pos) {
            BlockPos bp = toBlockPos(pos);
            return level.isInWorldBounds(bp) && level.hasChunkAt(bp);
        }

        @Override
        public boolean canTravelAt(SimPos pos) {
            BlockPos bp = toBlockPos(pos);
            return FakePlayersWorker.this.canTravelAt(bp) && level.isInWorldBounds(bp) && level.hasChunkAt(bp);
        }

        @Override
        public boolean canBuildAt(SimPos pos) {
            return site.canWorkAt(level, toBlockPos(pos));
        }

        @Override
        public SimBlockState getBlock(SimPos pos) {
            return stateCache.computeIfAbsent(pos.asLong(), key -> inBounds(pos)
                    ? convertedStates.computeIfAbsent(level.getBlockState(toBlockPos(pos)), FakePlayersWorker::toSimBlockState)
                    : SimBlockState.AIR);
        }

        @Override
        public boolean isProtectedFacility(SimPos pos) {
            BlockPos bp = toBlockPos(pos);
            return site.worksite().protectedAt(bp)
                    || (level.isInWorldBounds(bp) && level.hasChunkAt(bp)
                    && (Clearance.managed(level.getBlockState(bp)) || level.getBlockEntity(bp) != null));
        }

        @Override
        public boolean canStand(SimPos feet) {
            return standCache.computeIfAbsent(feet.asLong(), key -> canStandUncached(feet));
        }

        private boolean canStandUncached(SimPos feet) {
            BlockPos bp = toBlockPos(feet);
            if (!canTravelAt(feet) || !canTravelAt(feet.above()) || !BuildTerrain.canStand(level, bp)) {
                return false;
            }
            if (!bp.equals(workerFeet) && !playerBoxes.isEmpty()) {
                AABB cellBox = new AABB(bp).expandTowards(0, 1, 0);
                for (AABB player : playerBoxes) {
                    if (player.intersects(cellBox)) {
                        return false;
                    }
                }
            }
            return true;
        }

        @Override
        public double standY(SimPos feet) {
            return standYCache.computeIfAbsent(feet.asLong(), key -> BuildTerrain.standPoint(level, toBlockPos(feet)).y);
        }
    }

    static SimBlockState toSimBlockState(BlockState state) {
        if (state == null || state.isAir()) {
            return SimBlockState.AIR;
        }
        var key = ForgeRegistries.BLOCKS.getKey(state.getBlock());
        String id = key != null ? key.toString() : "minecraft:stone";
        Map<String, String> props = new LinkedHashMap<>();
        if (state.hasProperty(BlockStateProperties.HALF)) {
            props.put("half", state.getValue(BlockStateProperties.HALF).getSerializedName());
        } else if (state.hasProperty(BlockStateProperties.DOUBLE_BLOCK_HALF)) {
            props.put("half", state.getValue(BlockStateProperties.DOUBLE_BLOCK_HALF).getSerializedName());
        }
        if (state.hasProperty(BlockStateProperties.SLAB_TYPE)) {
            props.put("type", state.getValue(BlockStateProperties.SLAB_TYPE).getSerializedName());
        }
        if (state.hasProperty(BlockStateProperties.HORIZONTAL_FACING)) {
            props.put("facing", state.getValue(BlockStateProperties.HORIZONTAL_FACING).getSerializedName());
        } else if (state.hasProperty(BlockStateProperties.FACING)) {
            props.put("facing", state.getValue(BlockStateProperties.FACING).getSerializedName());
        }
        if (state.hasProperty(BlockStateProperties.AXIS)) {
            props.put("axis", state.getValue(BlockStateProperties.AXIS).getSerializedName());
        } else if (state.hasProperty(BlockStateProperties.HORIZONTAL_AXIS)) {
            props.put("axis", state.getValue(BlockStateProperties.HORIZONTAL_AXIS).getSerializedName());
        }
        if (state.hasProperty(BlockStateProperties.DOOR_HINGE)) {
            props.put("hinge", state.getValue(BlockStateProperties.DOOR_HINGE).getSerializedName());
        }
        if (state.hasProperty(BlockStateProperties.ATTACH_FACE)) {
            props.put("face", state.getValue(BlockStateProperties.ATTACH_FACE).getSerializedName());
        }
        if (state.hasProperty(BlockStateProperties.LAYERS)) {
            props.put("layers", Integer.toString(state.getValue(BlockStateProperties.LAYERS)));
        }
        if (state.hasProperty(BlockStateProperties.WATERLOGGED)) {
            props.put("waterlogged", Boolean.toString(state.getValue(BlockStateProperties.WATERLOGGED)));
        }
        if (state.hasProperty(BlockStateProperties.OPEN)) {
            props.put("open", Boolean.toString(state.getValue(BlockStateProperties.OPEN)));
        }
        if (state.hasProperty(BlockStateProperties.POWERED)) {
            props.put("powered", Boolean.toString(state.getValue(BlockStateProperties.POWERED)));
        }
        if (state.hasProperty(BlockStateProperties.HANGING)) {
            props.put("hanging", Boolean.toString(state.getValue(BlockStateProperties.HANGING)));
        }
        return SimBlockState.of(id, props);
    }

    static boolean shouldSneakAgainst(BlockState clickedState, boolean replica) {
        if (replica) {
            return true;
        }
        if (clickedState == null || clickedState.isAir()) {
            return false;
        }
        if (clickedState.hasBlockEntity()) {
            return true;
        }
        return SimSneakRule.shouldSneak(toSimBlockState(clickedState), false);
    }

    private List<BlockPos> stances(BlockPos target, Vec3 current) {
        return stances(target, current, 3);
    }

    private List<BlockPos> stances(BlockPos target, Vec3 current, int above) {
        List<BlockPos> candidates = new ArrayList<>();
        int minY = Math.max(level.getMinBuildHeight(), target.getY() - 6);
        int maxY = Math.min(level.getMaxBuildHeight() - 2, target.getY() + above);
        BlockPos min = new BlockPos(target.getX() - STANCE_RADIUS, minY, target.getZ() - STANCE_RADIUS);
        BlockPos max = new BlockPos(target.getX() + STANCE_RADIUS, maxY, target.getZ() + STANCE_RADIUS);
        for (BlockPos pos : BlockPos.betweenClosed(min, max)) {
            if (canTravelAt(pos) && canTravelAt(pos.above()) && !pos.equals(target) && !pos.above().equals(target)) {
                candidates.add(pos.immutable());
            }
        }
        candidates.sort(Comparator.comparingDouble(pos -> Vec3.atBottomCenterOf(pos).distanceToSqr(current)));
        return candidates;
    }

    private boolean insideSite(Path path) {
        BlockPos prev = null;
        for (int i = 0; i < path.getNodeCount(); i++) {
            BlockPos node = path.getNode(i).asBlockPos();
            if (!canTravelAt(node) || !canTravelAt(node.above())) {
                return false;
            }
            if (prev != null && prev.getY() - node.getY() >= 2) {
                return false;
            }
            if (prev != null && prev.getX() != node.getX() && prev.getZ() != node.getZ()) {
                int topY = Math.max(prev.getY(), node.getY());
                BlockPos c1 = new BlockPos(prev.getX(), topY, node.getZ());
                BlockPos c2 = new BlockPos(node.getX(), topY, prev.getZ());
                if (prev.getY() != node.getY() || !freeCornerColumn(c1) || !freeCornerColumn(c2)) {
                    return false;
                }
            }
            prev = node;
        }
        return true;
    }

    private boolean freeCornerColumn(BlockPos feet) {
        return canTravelAt(feet) && canTravelAt(feet.above()) && level.hasChunkAt(feet)
                && level.getBlockState(feet).getCollisionShape(level, feet).isEmpty()
                && level.getBlockState(feet.above()).getCollisionShape(level, feet.above()).isEmpty();
    }

    private Aim chooseAim(WorkStep step, ItemStack stack, Vec3 feet) {
        return chooseAim(step, stack, feet, null);
    }

    private Aim chooseAim(WorkStep step, ItemStack stack, Vec3 feet, BlockPos hypotheticalScaffoldBase) {
        Aim aim = geometricAim(step, stack, feet);
        if (aim == null || step.remove() || step.pos().equals(jumpBlock)) {
            return aim;
        }
        return wouldTrapAtStance(voxelView(), step, feet, hypotheticalScaffoldBase) ? null : aim;
    }

    private boolean wouldTrapAtStance(VoxelWorldView view, WorkStep step, Vec3 feet, BlockPos hypotheticalScaffoldBase) {
        if (step.remove() || step.pos().equals(jumpBlock)) {
            return false;
        }
        SimPos stance = toSimPos(BlockPos.containing(feet.x, feet.y + 0.05, feet.z));
        SimPos target = toSimPos(step.pos());
        SimBlockState desired = toSimBlockState(step.target().state());
        Predicate<SimPos> activeOrHypotheticalScaffold = sp -> stillScaffold(toBlockPos(sp))
                || (hypotheticalScaffoldBase != null
                && sp.x() == hypotheticalScaffoldBase.getX() && sp.z() == hypotheticalScaffoldBase.getZ()
                && sp.y() >= hypotheticalScaffoldBase.getY() && sp.y() < stance.y());
        return VoxelReach.wouldEntombStance(view, stance, target, desired)
                || SimConstructionSafety.wouldTrapWorkerInChamber(view, toSimPos(site.spawn()),
                site.area().max().getY(), activeOrHypotheticalScaffold, stance, target, desired, maxSafeDrop());
    }

    private Aim geometricAim(WorkStep step, ItemStack stack, Vec3 feet) {
        try {
            actor.setPos(feet.x, feet.y, feet.z);
            actor.setOnGround(npc.onGround());
            actor.setShiftKeyDown(false);
            Vec3 eye = actor.getEyePosition();
            if (step.remove()) {
                return step.clearance() && step.pos().equals(BlockPos.containing(feet).below())
                        ? null : breakAim(step.pos(), eye);
            }
            BuildPlan.Target target = step.target();
            for (Direction face : FACES) {
                BlockPos clicked = target.world().relative(face.getOpposite());
                if (target.light() && !clicked.equals(target.attachment())) {
                    continue;
                }
                BlockState support = level.getBlockState(clicked);
                if (!level.hasChunkAt(clicked) || Clearance.managed(support) || !support.getFluidState().isEmpty()
                        || support.isAir() || !anchors.contains(support.getBlock())
                        && support.getCollisionShape(level, clicked).isEmpty()) {
                    continue;
                }
                boolean sneak = shouldSneakAgainst(support, target.replica());
                double[][] faceOffsets;
                if (face.getAxis().isHorizontal()) {
                    faceOffsets = new double[][]{{0, 0, 0}, {0, -0.25, 0}, {0, 0.25, 0}};
                } else if (face == Direction.UP && target.state().getBlock() instanceof DoorBlock) {
                    faceOffsets = new double[][]{
                            {0, 0, 0}, {-0.25, 0, 0}, {0.25, 0, 0}, {0, 0, -0.25}, {0, 0, 0.25}
                    };
                } else {
                    faceOffsets = new double[][]{{0, 0, 0}};
                }
                BlockState desired = target.replica() ? ProjectBlocks.primaryState(target.state()) : target.state();
                boolean replaceableDirtTarget = target.state().is(Blocks.DIRT)
                        && !level.getBlockState(target.world()).isAir()
                        && replaceableScaffoldCellState(level.getBlockState(target.world()));
                for (double[] off : faceOffsets) {
                    Vec3 facePoint = Vec3.atCenterOf(clicked)
                            .add(face.getStepX() * 0.499 + off[0],
                                    face.getStepY() * 0.499 + off[1],
                                    face.getStepZ() * 0.499 + off[2]);
                    if (eye.distanceToSqr(facePoint) > REACH * REACH) {
                        continue;
                    }
                    if (!replaceableDirtTarget && !BlockPos.containing(eye).equals(clicked)) {
                        double facingDot = (eye.x - facePoint.x) * face.getStepX()
                                + (eye.y - facePoint.y) * face.getStepY()
                                + (eye.z - facePoint.z) * face.getStepZ();
                        if (facingDot < -0.06) {
                            continue;
                        }
                    }
                    actor.setShiftKeyDown(false);
                    BlockHitResult hit = level.clip(new ClipContext(eye, facePoint, ClipContext.Block.OUTLINE, ClipContext.Fluid.NONE, actor));
                    boolean hitReplaceableScaffoldTarget = replaceableDirtTarget
                            && hit.getBlockPos().equals(target.world());
                    if (hit.getType() != HitResult.Type.BLOCK
                            || (!hitReplaceableScaffoldTarget && (!hit.getBlockPos().equals(clicked) || hit.getDirection() != face))) {
                        continue;
                    }
                    Aim baseAim = face(hit, eye);
                    List<Aim> candidateAims = new ArrayList<>(5);
                    candidateAims.add(baseAim);
                    if (target.state().hasProperty(BlockStateProperties.HORIZONTAL_FACING)) {
                        for (Direction cardinal : Direction.Plane.HORIZONTAL) {
                            float cardinalYaw = cardinal.toYRot();
                            float angle = Mth.wrapDegrees(baseAim.yaw() - cardinalYaw);
                            // A player can click a block off the center of the crosshair while keeping a cardinal
                            // heading within field-of-view; validate against actual Block.getStateForPlacement.
                            if (Math.abs(angle) < 72.0f) {
                                float clampedYaw = cardinalYaw + Mth.clamp(angle, -43.0f, 43.0f);
                                candidateAims.add(new Aim(hit, clampedYaw, baseAim.pitch(), baseAim.distance()));
                            }
                        }
                    }
                    for (Aim aim : candidateAims) {
                        actor.setYRot(aim.yaw());
                        actor.setYHeadRot(aim.yaw());
                        actor.setYBodyRot(aim.yaw());
                        actor.setXRot(aim.pitch());
                        actor.setShiftKeyDown(sneak);
                        BlockPlaceContext context = new BlockPlaceContext(actor, InteractionHand.MAIN_HAND, stack, hit);
                        BlockState placed = desired.getBlock().getStateForPlacement(context);
                        if (context.canPlace() && context.getClickedPos().equals(target.world())
                                && placed != null && (target.replica() || target.matches(placed))
                                && desired.canSurvive(level, target.world())) {
                            return aim;
                        }
                    }
                }
            }
            return null;
        } finally {
            restoreActorState();
        }
    }

    private Aim face(BlockHitResult hit, Vec3 eye) {
        Vec3 delta = hit.getLocation().subtract(eye);
        float yaw = (float) Math.toDegrees(Math.atan2(delta.z, delta.x)) - 90;
        float pitch = (float) -Math.toDegrees(Math.atan2(delta.y, delta.horizontalDistance()));
        actor.setYRot(yaw);
        actor.setYHeadRot(yaw);
        actor.setYBodyRot(yaw);
        actor.setXRot(pitch);
        return new Aim(hit, yaw, pitch, delta.length());
    }

    private Aim breakAim(BlockPos pos, Vec3 eye) {
        for (double height : new double[]{0, -0.28, 0.28}) {
            Vec3 endpoint = Vec3.atCenterOf(pos).add(0, height, 0);
            BlockHitResult hit = level.clip(new ClipContext(eye, endpoint, ClipContext.Block.OUTLINE, ClipContext.Fluid.NONE, actor));
            if (hit.getType() == HitResult.Type.BLOCK && hit.getBlockPos().equals(pos)
                    && eye.distanceToSqr(hit.getLocation()) <= REACH * REACH) {
                return face(hit, eye);
            }
        }
        BlockState state = level.getBlockState(pos);
        var shape = state.getShape(level, pos, CollisionContext.of(actor));
        AABB box = shape.isEmpty() ? new AABB(0, 0, 0, 1, 1, 1) : shape.bounds();
        double cx = pos.getX() + 0.5 * (box.minX + box.maxX);
        double cy = pos.getY() + 0.5 * (box.minY + box.maxY);
        double cz = pos.getZ() + 0.5 * (box.minZ + box.maxZ);
        double halfX = (box.maxX - box.minX) * 0.42;
        double halfY = (box.maxY - box.minY) * 0.42;
        double halfZ = (box.maxZ - box.minZ) * 0.42;
        for (Direction dir : FACES) {
            BlockPos adj = pos.relative(dir);
            if (!level.hasChunkAt(adj) || !level.getBlockState(adj).getCollisionShape(level, adj).isEmpty()) {
                continue;
            }
            double fx = dir.getStepX() < 0 ? pos.getX() + box.minX + 0.02
                    : dir.getStepX() > 0 ? pos.getX() + box.maxX - 0.02 : cx;
            double fy = dir.getStepY() < 0 ? pos.getY() + box.minY + 0.02
                    : dir.getStepY() > 0 ? pos.getY() + box.maxY - 0.02 : cy;
            double fz = dir.getStepZ() < 0 ? pos.getZ() + box.minZ + 0.02
                    : dir.getStepZ() > 0 ? pos.getZ() + box.maxZ - 0.02 : cz;
            Vec3[] endpoints = dir.getStepY() == 0
                    ? new Vec3[]{
                            new Vec3(fx, fy, fz),
                            new Vec3(fx, fy + halfY, fz),
                            new Vec3(fx, fy - halfY, fz),
                            new Vec3(fx + (dir.getStepX() == 0 ? halfX : 0.0), fy, fz + (dir.getStepZ() == 0 ? halfZ : 0.0)),
                            new Vec3(fx - (dir.getStepX() == 0 ? halfX : 0.0), fy, fz - (dir.getStepZ() == 0 ? halfZ : 0.0))
                    }
                    : new Vec3[]{
                            new Vec3(fx, fy, fz),
                            new Vec3(fx + halfX, fy, fz),
                            new Vec3(fx - halfX, fy, fz),
                            new Vec3(fx, fy, fz + halfZ),
                            new Vec3(fx, fy, fz - halfZ)
                    };
            for (Vec3 endpoint : endpoints) {
                if (eye.distanceToSqr(endpoint) > (REACH + 0.5) * (REACH + 0.5)) {
                    continue;
                }
                BlockHitResult hit = level.clip(new ClipContext(eye, endpoint, ClipContext.Block.OUTLINE, ClipContext.Fluid.NONE, actor));
                if (hit.getType() == HitResult.Type.BLOCK && hit.getBlockPos().equals(pos)
                        && eye.distanceToSqr(hit.getLocation()) <= REACH * REACH) {
                    return face(hit, eye);
                }
            }
        }
        return null;
    }

    private void lookAndSwing(Aim aim) {
        npc.setSprinting(false);
        stopNavigation();
        if (npc.onGround()) {
            npc.setDeltaMovement(0, npc.getDeltaMovement().y, 0);
        }
        npc.setYRot(aim.yaw());
        npc.setYHeadRot(aim.yaw());
        npc.setYBodyRot(aim.yaw());
        npc.setXRot(aim.pitch());
        npc.swing(InteractionHand.MAIN_HAND);
        if (actor != null) {
            actor.setPos(npc.getX(), npc.getY(), npc.getZ());
            actor.setOnGround(npc.onGround());
            actor.setShiftKeyDown(false);
            actor.setYRot(aim.yaw());
            actor.setYHeadRot(aim.yaw());
            actor.setYBodyRot(aim.yaw());
            actor.setXRot(aim.pitch());
        }
    }

    static Item toolFor(BlockState state) {
        if (state.is(BlockTags.MINEABLE_WITH_SHOVEL)) {
            return Items.IRON_SHOVEL;
        }
        return state.is(BlockTags.MINEABLE_WITH_AXE) ? Items.IRON_AXE : Items.IRON_PICKAXE;
    }

    private int optionalToolSlot(BlockState state) {
        if (state.is(BlockTags.MINEABLE_WITH_SHOVEL)) {
            for (Item shovel : List.of(Items.DIAMOND_SHOVEL, Items.IRON_SHOVEL, Items.STONE_SHOVEL, Items.WOODEN_SHOVEL)) {
                int slot = supplySlot(shovel);
                if (slot >= 0) {
                    return slot;
                }
            }
        }
        return -1;
    }

    private Result mine(WorkStep step, int slot, Aim aim) {
        BlockPos pos = step.pos();
        if (!level.mayInteract(actor, pos) || !ConstructionService.matches(level.getBlockState(pos), step.before())) {
            return failure("interaction_forbidden");
        }
        SimpleContainer inventory = npc.getInventory();
        ItemStack stack = slot < 0 ? ItemStack.EMPTY : inventory.getItem(slot);
        actor.setItemInHand(InteractionHand.MAIN_HAND, stack);
        try {
            if (site.survival() && step.before().requiresCorrectToolForDrops()
                    && !stack.isCorrectToolForDrops(step.before())) {
                return failure("incompatible_tool");
            }
            float progress = step.before().getDestroyProgress(actor, level, pos);
            if (!(progress > 0) || progress * MINING_LIMIT_TICKS < 1) {
                return failure("cannot_mine_with_tool");
            }
            long now = level.getGameTime();
            if (!pos.equals(mining)) {
                mining = pos;
                miningSince = now;
                lookAndSwing(aim);
            }
            float amount = progress * (now - miningSince + 1);
            if (amount < 1) {
                level.destroyBlockProgress(npc.getId(), pos, (int) (amount * 10));
                return null;
            }

            lookAndSwing(aim);
            int damage = stack.getDamageValue();
            int maxDamage = stack.getMaxDamage();
            String tool = ForgeRegistries.ITEMS.getKey(stack.getItem()).toString();
            RemovalEvidence attempt = RemovalEvidence.begin(actor, step);
            BlockState original = level.getBlockState(pos);
            boolean destroyed = false;
            long breakStarted = BuildPerformance.clock();
            try {
                var click = ForgeHooks.onLeftClickBlock(actor, pos, aim.hit().getDirection(),
                        ServerboundPlayerActionPacket.Action.START_DESTROY_BLOCK);
                destroyed = !click.isCanceled() && click.getResult() != Event.Result.DENY
                        && click.getUseItem() != Event.Result.DENY && actor.gameMode.destroyBlock(pos);
            } finally {
                if (destroyed || level.getBlockState(pos) != original) {
                    bumpWorldMutationEpoch();
                }
                performance.span(BuildPerformance.Span.BREAK, breakStarted);
                RemovalEvidence.end();
                if (slot >= 0) {
                    inventory.setItem(slot, actor.getMainHandItem());
                }
            }
            ItemStack remaining = actor.getMainHandItem();
            int after = remaining.isEmpty() ? maxDamage : remaining.getDamageValue();
            JsonObject evidence = new JsonObject();
            evidence.addProperty("method", "ServerPlayerGameMode.destroyBlock");
            evidence.addProperty("left_click_events", attempt.leftClicks);
            evidence.addProperty("break_events", attempt.breakEvents);
            evidence.addProperty("tool_id", tool);
            evidence.addProperty("tool_damage_before", damage);
            evidence.addProperty("tool_damage_after", after);
            evidence.addProperty("tool_count_after", remaining.getCount());
            evidence.addProperty("reach", aim.distance());
            evidence.addProperty("mining_ticks", now - miningSince + 1);
            evidence.addProperty("face", aim.hit().getDirection().getName());
            int recovered = 0;
            for (ItemEntity drop : attempt.drops) {
                if (drop.isAlive() && (site.area().contains(drop.blockPosition()) || canTravelAt(drop.blockPosition()))) {
                    ItemStack stackOnGround = drop.getItem();
                    int beforePickup = stackOnGround.getCount();
                    ItemStack extra = inventory.addItem(stackOnGround);
                    int collected = beforePickup - extra.getCount();
                    if (collected > 0) {
                        npc.take(drop, collected);
                        recovered += collected;
                        if (extra.isEmpty()) {
                            drop.discard();
                        } else {
                            drop.setItem(extra);
                        }
                    }
                }
            }
            evidence.addProperty("recovered_items", recovered);
            String reason = !destroyed || attempt.rejected ? "break_rejected"
                    : !level.getBlockState(pos).isAir() ? "unexpected_block_state" : null;
            haltAction();
            return new Result(reason == null ? "removed" : "failed", reason, evidence);
        } finally {
            actor.setItemInHand(InteractionHand.MAIN_HAND, ItemStack.EMPTY);
        }
    }

    private Result useItem(BuildPlan.Target target, int slot, Aim aim) {
        if (target.potPlant() != Items.AIR) {
            return placePotted(target, slot, aim);
        }
        BlockPos clicked = aim.hit().getBlockPos();
        BlockState existingAtTarget = level.getBlockState(target.world());
        boolean allowScaffoldCoverReplace = target.state().is(Blocks.DIRT) && replaceableScaffoldCellState(existingAtTarget);
        if (!level.mayInteract(actor, clicked) || !level.mayInteract(actor, target.world())
                || (!existingAtTarget.isAir() && !allowScaffoldCoverReplace)
                || target.paired() && (!site.canWorkAt(level, target.world().above())
                || !level.mayInteract(actor, target.world().above()) || !level.getBlockState(target.world().above()).isAir())) {
            return failure("interaction_forbidden");
        }
        lookAndSwing(aim);
        SimpleContainer inventory = npc.getInventory();
        ItemStack stock = inventory.getItem(slot);
        ItemStack stack = target.replica() ? ProjectBlocks.placementStack(stock, target.state()) : stock;
        int before = count(target.item());
        if (before < target.units()) {
            return failure("out_of_material");
        }
        boolean secondaryUse = shouldSneakAgainst(level.getBlockState(clicked), target.replica());
        actor.setItemInHand(InteractionHand.MAIN_HAND, stack);
        actor.setShiftKeyDown(secondaryUse);
        if (!matchesPlacementPrediction(target, stack, aim.hit())) {
            actor.setShiftKeyDown(false);
            actor.setItemInHand(InteractionHand.MAIN_HAND, ItemStack.EMPTY);
            return failure("placement_rejected");
        }
        PlacementEvidence attempt = PlacementEvidence.begin(actor, target);
        InteractionResult result;
        long placementStarted = BuildPerformance.clock();
        try {
            result = actor.gameMode.useItemOn(actor, level, stack, InteractionHand.MAIN_HAND, aim.hit());
        } finally {
            if (level.getBlockState(target.world()) != existingAtTarget) {
                bumpWorldMutationEpoch();
            }
            performance.span(BuildPerformance.Span.PLACE, placementStarted);
            PlacementEvidence.end();
            if (target.replica()) {
                if (!attempt.rejected && actor.getMainHandItem().isEmpty()
                        && ProjectBlocks.nativePlacement(level.getBlockState(target.world()), target)) {
                    inventory.removeItemType(target.item(), target.units());
                }
            } else {
                inventory.setItem(slot, actor.getMainHandItem());
            }
            actor.setShiftKeyDown(false);
            actor.setItemInHand(InteractionHand.MAIN_HAND, ItemStack.EMPTY);
        }
        BlockState nativeState = level.getBlockState(target.world());
        BlockState replica = ProjectBlocks.restoreSourceBlock(nativeState, target);
        if (!attempt.rejected && result.consumesAction() && replica != nativeState
                && level.setBlock(target.world(), replica, Block.UPDATE_CLIENTS | Block.UPDATE_KNOWN_SHAPE)) {
            bumpWorldMutationEpoch();
        }
        int after = count(target.item());
        JsonObject evidence = new JsonObject();
        if (replica != nativeState) {
            evidence.add("native_variant", Wire.state(nativeState));
        }
        evidence.addProperty("method", "ServerPlayerGameMode.useItemOn");
        evidence.addProperty("secondary_use", secondaryUse);
        evidence.addProperty("right_click_events", attempt.rightClicks);
        evidence.addProperty("place_events", attempt.placeEvents);
        evidence.addProperty("interaction", result.name());
        evidence.addProperty("item_before", before);
        evidence.addProperty("item_after", after);
        evidence.addProperty("reach", aim.distance());
        evidence.add("clicked", Wire.position(clicked));
        if (site.survival()) {
            evidence.add("npc_position", Wire.position(npc.blockPosition()));
        }
        evidence.addProperty("face", aim.hit().getDirection().getName());
        String reason = attempt.rejected || !result.consumesAction() ? "placement_rejected"
                : !target.matches(level.getBlockState(target.world())) ? "unexpected_block_state" : null;
        haltAction();
        return new Result(reason == null ? "placed" : "failed", reason, evidence);
    }

    private boolean matchesPlacementPrediction(BuildPlan.Target target, ItemStack stack, BlockHitResult hit) {
        BlockPlaceContext context = new BlockPlaceContext(actor, InteractionHand.MAIN_HAND, stack, hit);
        if (!context.canPlace() || !context.getClickedPos().equals(target.world())) {
            return false;
        }
        BlockState predicted = target.state().getBlock().getStateForPlacement(context);
        if (predicted == null) {
            return false;
        }
        // Replica BlockItems apply BlockStateTag after getStateForPlacement.
        var properties = stack.getTagElement("BlockStateTag");
        if (target.replica() && properties != null) {
            for (var property : predicted.getProperties()) {
                if (properties.contains(property.getName())) {
                    predicted = applyPlacementProperty(predicted, property, properties.getString(property.getName()));
                }
            }
        }
        return ProjectBlocks.nativePlacement(predicted, target);
    }

    private static <T extends Comparable<T>> BlockState applyPlacementProperty(BlockState state, Property<T> property,
                                                                                String value) {
        return property.getValue(value).map(parsed -> state.setValue(property, parsed)).orElse(state);
    }

    private Result placePotted(BuildPlan.Target target, int slot, Aim aim) {
        int plant = supplySlot(target.potPlant());
        if (plant < 0) {
            return failure("out_of_material");
        }
        var pot = new BuildPlan.Target(target.local(), target.world(), Blocks.FLOWER_POT.defaultBlockState(), Items.FLOWER_POT);
        Result first = useItem(pot, slot, aim);
        if (!first.status().equals("placed")) {
            return first;
        }
        Aim fill = chestAim(target.world(), npc.position());
        if (fill == null || !level.mayInteract(actor, target.world())) {
            return failure("interaction_forbidden");
        }
        lookAndSwing(fill);
        var inventory = npc.getInventory();
        int plantBefore = count(target.potPlant());
        ItemStack stack = inventory.getItem(plant);
        actor.setItemInHand(InteractionHand.MAIN_HAND, stack);
        InteractionResult result;
        try {
            result = actor.gameMode.useItemOn(actor, level, stack, InteractionHand.MAIN_HAND, fill.hit());
        } finally {
            if (!level.getBlockState(target.world()).is(Blocks.FLOWER_POT)) {
                bumpWorldMutationEpoch();
            }
            inventory.setItem(plant, actor.getMainHandItem());
            actor.setItemInHand(InteractionHand.MAIN_HAND, ItemStack.EMPTY);
        }
        int plantAfter = count(target.potPlant());
        BlockState worldAfter = level.getBlockState(target.world());
        first.evidence().addProperty("potted_item", Warehouse.id(target.potPlant()));
        first.evidence().addProperty("potted_interaction", result.name());
        first.evidence().addProperty("potted_inventory_before", plantBefore);
        first.evidence().addProperty("potted_inventory_after", plantAfter);
        first.evidence().addProperty("potted_inventory_delta", plantAfter - plantBefore);
        first.evidence().add("potted_world_state", Wire.state(worldAfter));
        return result.consumesAction() && target.matches(worldAfter)
                ? first : new Result("failed", "placement_rejected", first.evidence());
    }

    private int count(Item item) {
        return npc.getInventory().countItem(item);
    }

    private int itemSlot(Item item) {
        SimpleContainer inventory = npc.getInventory();
        for (int slot = 0; slot < inventory.getContainerSize(); slot++) {
            if (inventory.getItem(slot).is(item)) {
                return slot;
            }
        }
        return -1;
    }

    private Result failure(String reason) {
        halt();
        return new Result("failed", reason, null);
    }

    private Result deferred(String reason) {
        JsonObject evidence = routeEvidence(actionTarget);
        clearScaffoldFetchState();
        haltAction();
        return new Result("deferred", reason, evidence);
    }

    @Override
    public JsonObject routeEvidence(BlockPos target) {
        JsonObject result = new JsonObject();
        if (target == null) {
            return result;
        }
        JsonArray stances = new JsonArray();
        triedStances.stream().sorted(Comparator.comparingDouble(target::distSqr)).limit(6)
                .forEach(pos -> stances.add(Wire.position(pos.subtract(target))));
        result.add("tested_stance_offsets", stances);
        if (scaffoldRoute != null && target.equals(actionTarget)) {
            result.add("scaffold_base_offset", Wire.position(scaffoldRoute.base().subtract(target)));
        }
        if (destination != null) {
            result.add("destination_offset", Wire.position(destination.subtract(target)));
        }
        return result;
    }

    private void stopNavigation() {
        if (npc != null) {
            npc.setSprinting(false);
            npc.getNavigation().stop();
            npc.getMoveControl().strafe(0, 0);
        }
        destination = null;
        centeringGoal = null;
        centeringDeadline = 0;
        nativeSprintPath = null;
        resetVoxelWaypoints();
    }

    private void stopMining() {
        if (mining != null && npc != null) {
            level.destroyBlockProgress(npc.getId(), mining, -1);
            mining = null;
        }
    }

    private void haltAction() {
        if (npc != null) {
            npc.setSprinting(false);
        }
        stopMining();
        stopNavigation();
        triedStances.clear();
        deadline = 0;
        scaffoldRoute = null;
        scaffoldCleanupAccess = null;
        jumpBlock = null;
        obstruction = null;
    }

    @Override
    public void halt() {
        bumpWorldMutationEpoch();
        resetFabrication();
        clearScaffoldFetchState();
        descent = null;
        triedDescents.clear();
        dirtTarget = null;
        unreachableSoil.clear();
        surveyDestination = null;
        actionTarget = null;
        scaffoldCleanupAccess = null;
        cleanupAccessBase = null;
        priorityScaffoldTarget = null;
        recoveringScaffold = false;
        cleaningScaffolds = false;
        upcomingTargets = List.of();
        lastNativeMotionTick = Long.MIN_VALUE;
        lastVoxelMotionTick = Long.MIN_VALUE;
        if (npc != null) {
            npc.setSprinting(false);
            npc.setDisplayItem(ItemStack.EMPTY);

        }
    }

    @Override
    public JsonObject status() {
        JsonObject data = new JsonObject();
        data.addProperty("backend", "fake_players_item_interaction");
        data.addProperty("present", npc != null && npc.isAlive());
        if (npc != null) {
            if (site.worldCopy() && npc.getRemovalReason() != null) {
                data.addProperty("removal_reason", npc.getRemovalReason().name());
            }
            data.addProperty("entity_type", ForgeRegistries.ENTITY_TYPES.getKey(npc.getType()).toString());
            data.addProperty("npc_id", npc.getUUID().toString());
            data.addProperty("walked_blocks", walked);
            data.addProperty("moving", destination != null || surveyDestination != null);
            data.addProperty("doors_opened", doorsOpened);
            data.addProperty("doors_restored", doorsRestored);
            data.addProperty("scaffold_dirt_collected", scaffoldDirtCollected);
            if (scaffoldRoute != null) {
                data.add("scaffold_base", Wire.position(scaffoldRoute.base()));
                data.addProperty("scaffold_work_y", scaffoldRoute.workY());
            }
            JsonArray position = new JsonArray();
            position.add(npc.getX());
            position.add(npc.getY());
            position.add(npc.getZ());
            data.add("position", position);
            JsonObject materials = new JsonObject();
            JsonObject tools = new JsonObject();
            SimpleContainer inventory = npc.getInventory();
            for (int i = 0; i < inventory.getContainerSize(); i++) {
                ItemStack stack = inventory.getItem(i);
                if (!stack.isEmpty()) {
                    String key = ForgeRegistries.ITEMS.getKey(stack.getItem()).toString();
                    if (stack.isDamageableItem()) {
                        tools.addProperty(key, stack.getDamageValue());
                    } else {
                        int stored = materials.has(key) ? materials.get(key).getAsInt() : 0;
                        materials.addProperty(key, stored + stack.getCount());
                    }
                }
            }
            data.add("materials", materials);
            data.add("tools", tools);
        }
        return data;
    }

    @Override
    public void close() {
        halt();
        restoreDoors(true);
    }

    private record Aim(BlockHitResult hit, float yaw, float pitch, double distance) {}
}
