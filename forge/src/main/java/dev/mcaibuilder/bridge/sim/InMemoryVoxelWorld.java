package dev.mcaibuilder.bridge.sim;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;

import java.util.Collections;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.Set;

/**
 * Fast pure-CPU in-memory voxel world backed by primitive {@code SimPos.asLong()} keys.
 * Supports loading M11 terrain + inventory snapshots with zero Minecraft/fastutil/Bootstrap dependency.
 */
public final class InMemoryVoxelWorld implements VoxelWorldView {
    private final SimPos min;
    private final SimPos max;
    private final int minX;
    private final int minY;
    private final int minZ;
    private final int spanX;
    private final int spanZ;
    private final int strideY;
    private final SimBlockState[] denseGrid;
    private final boolean[] denseProtected;
    private final SimPos origin;
    private final SimPos spawn;
    private final SimPos supplyCenter;
    private final Map<Long, SimBlockState> overflowBlocks = new HashMap<>(64);
    private final Set<Long> overflowProtected = new HashSet<>();
    private final Map<SimPos, Map<String, Integer>> containers = new LinkedHashMap<>();

    private SimPos areaBoundsMin;
    private SimPos areaBoundsMax;

    public InMemoryVoxelWorld(SimPos min, SimPos max, SimPos origin, SimPos spawn, SimPos supplyCenter) {
        this.min = min;
        this.max = max;
        this.minX = min.x();
        this.minY = min.y();
        this.minZ = min.z();
        int sx = Math.max(1, max.x() - min.x() + 1);
        int sy = Math.max(1, max.y() - min.y() + 1);
        int sz = Math.max(1, max.z() - min.z() + 1);
        long vol = (long) sx * sy * sz;
        if (vol > 0 && vol <= 2_000_000L) {
            this.spanX = sx;
            this.spanZ = sz;
            this.strideY = sx * sz;
            this.denseGrid = new SimBlockState[(int) vol];
            java.util.Arrays.fill(this.denseGrid, SimBlockState.AIR);
            this.denseProtected = new boolean[(int) vol];
        } else {
            this.spanX = 0;
            this.spanZ = 0;
            this.strideY = 0;
            this.denseGrid = null;
            this.denseProtected = null;
        }
        this.origin = origin;
        this.spawn = spawn;
        this.supplyCenter = supplyCenter;
    }

    public static InMemoryVoxelWorld fromTerrainAndInventory(JsonObject terrainSnapshot, JsonObject inventorySnapshot) {
        JsonObject site = terrainSnapshot.getAsJsonObject("site");
        SimPos origin = readPos(site.getAsJsonArray("origin"));
        SimPos spawn = readPos(site.getAsJsonArray("spawn"));
        JsonObject area = site.getAsJsonObject("area");
        SimPos areaMin = readPos(area.getAsJsonArray("min"));
        SimPos areaMax = readPos(area.getAsJsonArray("max"));
        SimPos worldMin = new SimPos(areaMin.x() - 2, areaMin.y() - 6, areaMin.z() - 2);
        SimPos worldMax = new SimPos(areaMax.x() + 2, areaMax.y() + 6, areaMax.z() + 2);

        SimPos supplyCenter = inventorySnapshot != null && inventorySnapshot.has("scan_center")
                ? readPos(inventorySnapshot.getAsJsonArray("scan_center"))
                : spawn;

        InMemoryVoxelWorld world = new InMemoryVoxelWorld(worldMin, worldMax, origin, spawn, supplyCenter);
        world.areaBoundsMin = areaMin;
        world.areaBoundsMax = areaMax;

        SimPos relMin = readPos(terrainSnapshot.getAsJsonArray("min"));
        JsonArray surfaceY = terrainSnapshot.getAsJsonArray("surface_y");
        JsonArray surfaceBlock = terrainSnapshot.getAsJsonArray("surface_block");
        JsonArray solidDepth = terrainSnapshot.getAsJsonArray("solid_depth_capped_at_5");

        for (int rz = 0; rz < surfaceY.size(); rz++) {
            JsonArray yRow = surfaceY.get(rz).getAsJsonArray();
            JsonArray bRow = surfaceBlock.get(rz).getAsJsonArray();
            JsonArray dRow = solidDepth.get(rz).getAsJsonArray();
            int wz = origin.z() + relMin.z() + rz;
            for (int rx = 0; rx < yRow.size(); rx++) {
                JsonElement yElem = yRow.get(rx);
                if (yElem.isJsonNull()) {
                    continue;
                }
                int wx = origin.x() + relMin.x() + rx;
                int wy = origin.y() + yElem.getAsInt();
                String topId = bRow.get(rx).isJsonNull() ? "minecraft:grass_block" : bRow.get(rx).getAsString();
                int depth = Math.max(dRow.get(rx).getAsInt(), 6);
                world.setBlock(new SimPos(wx, wy, wz), SimBlockState.of(topId));
                SimBlockState sub = "minecraft:stone".equals(topId) ? SimBlockState.STONE : SimBlockState.DIRT;
                for (int d = 1; d <= depth; d++) {
                    SimPos below = new SimPos(wx, wy - d, wz);
                    if (below.y() >= worldMin.y()) {
                        world.setBlock(below, d >= 3 ? SimBlockState.STONE : sub);
                    }
                }
            }
        }

        if (terrainSnapshot.has("features")) {
            for (JsonElement elem : terrainSnapshot.getAsJsonArray("features")) {
                JsonArray f = elem.getAsJsonArray();
                int lx = f.get(0).getAsInt();
                int lz = f.get(1).getAsInt();
                int lyFrom = f.get(2).getAsInt();
                int lyTo = f.get(3).getAsInt();
                String blockId = f.get(5).getAsString();
                for (int ly = lyFrom; ly <= lyTo; ly++) {
                    SimPos pos = origin.offset(lx, ly, lz);
                    Map<String, String> props = new LinkedHashMap<>();
                    if (("minecraft:tall_grass".equals(blockId) || "minecraft:large_fern".equals(blockId)
                            || "biomesoplenty:goldenrod".equals(blockId)) && lyTo > lyFrom) {
                        props.put("half", ly == lyFrom ? "lower" : "upper");
                    }
                    world.setBlock(pos, SimBlockState.of(blockId, props));
                }
            }
        }

        if (terrainSnapshot.has("existing_blocks")) {
            for (JsonElement elem : terrainSnapshot.getAsJsonArray("existing_blocks")) {
                JsonObject row = elem.getAsJsonObject();
                SimPos pos = readPos(row.getAsJsonArray("world"));
                SimBlockState state = SimBlockState.fromJson(row.getAsJsonObject("state"));
                world.setBlock(pos, state);
            }
        }

        if (inventorySnapshot != null && inventorySnapshot.has("containers")) {
            for (JsonElement elem : inventorySnapshot.getAsJsonArray("containers")) {
                JsonObject c = elem.getAsJsonObject();
                SimPos cPos = readPos(c.getAsJsonArray("position"));
                Map<String, Integer> stock = new LinkedHashMap<>();
                JsonObject items = c.getAsJsonObject("items");
                for (Map.Entry<String, JsonElement> entry : items.entrySet()) {
                    stock.put(entry.getKey(), entry.getValue().getAsInt());
                }
                world.addSupplyContainer(cPos, stock);
            }
        }

        if (world.getBlock(spawn.below()).isAir()) {
            world.setBlock(spawn.below(), SimBlockState.GRASS_BLOCK);
        }
        if (world.getBlock(spawn).isReplaceableGroundCover()) {
            world.setBlock(spawn, SimBlockState.AIR);
        }
        if (world.getBlock(spawn.above()).isReplaceableGroundCover()) {
            world.setBlock(spawn.above(), SimBlockState.AIR);
        }
        return world;
    }

    public static SimPos readPos(JsonArray arr) {
        return new SimPos(arr.get(0).getAsInt(), arr.get(1).getAsInt(), arr.get(2).getAsInt());
    }

    public SimPos origin() {
        return origin;
    }

    public SimPos spawn() {
        return spawn;
    }

    public SimPos supplyCenter() {
        return supplyCenter;
    }

    public SimPos areaMin() {
        return areaBoundsMin != null ? areaBoundsMin : min;
    }

    public SimPos areaMax() {
        return areaBoundsMax != null ? areaBoundsMax : max;
    }

    public void addSupplyContainer(SimPos pos, Map<String, Integer> initialItems) {
        containers.put(pos, new LinkedHashMap<>(initialItems));
        markProtected(pos);
        setBlock(pos, SimBlockState.of("minecraft:chest", Map.of("facing", "north", "type", "single")));
        if (getBlock(pos.below()).isAir()) {
            setBlock(pos.below(), SimBlockState.GRASS_BLOCK);
        }
    }

    public Map<SimPos, Map<String, Integer>> containers() {
        return Collections.unmodifiableMap(containers);
    }

    public void restockContainer(SimPos pos, Map<String, Integer> additions) {
        Map<String, Integer> bag = containers.computeIfAbsent(pos, p -> {
            markProtected(p);
            setBlock(p, SimBlockState.of("minecraft:chest"));
            return new LinkedHashMap<>();
        });
        for (Map.Entry<String, Integer> entry : additions.entrySet()) {
            bag.merge(entry.getKey(), entry.getValue(), Integer::sum);
        }
    }

    public int totalStocked(String itemId) {
        int sum = 0;
        for (Map<String, Integer> bag : containers.values()) {
            sum += bag.getOrDefault(itemId, 0);
        }
        return sum;
    }

    public int withdrawFromContainer(SimPos pos, String itemId, int maxAmount) {
        Map<String, Integer> bag = containers.get(pos);
        if (bag == null || maxAmount <= 0) {
            return 0;
        }
        int present = bag.getOrDefault(itemId, 0);
        int taken = Math.min(present, maxAmount);
        if (taken > 0) {
            if (present - taken == 0) {
                bag.remove(itemId);
            } else {
                bag.put(itemId, present - taken);
            }
        }
        return taken;
    }

    private int gridIndex(int x, int y, int z) {
        return (y - minY) * strideY + (z - minZ) * spanX + (x - minX);
    }

    public void markProtected(SimPos pos) {
        if (denseProtected != null && inBounds(pos.x(), pos.y(), pos.z())) {
            denseProtected[gridIndex(pos.x(), pos.y(), pos.z())] = true;
        } else {
            overflowProtected.add(pos.asLong());
        }
    }

    public void setBlock(SimPos pos, SimBlockState state) {
        SimBlockState clean = state == null ? SimBlockState.AIR : state;
        if (denseGrid != null && inBounds(pos.x(), pos.y(), pos.z())) {
            denseGrid[gridIndex(pos.x(), pos.y(), pos.z())] = clean;
            return;
        }
        long key = pos.asLong();
        if (clean.isAir()) {
            overflowBlocks.remove(key);
        } else {
            overflowBlocks.put(key, clean);
        }
    }

    @Override
    public SimBlockState getBlock(SimPos pos) {
        return getBlock(pos.x(), pos.y(), pos.z());
    }

    @Override
    public SimBlockState getBlock(int x, int y, int z) {
        if (denseGrid != null && inBounds(x, y, z)) {
            return denseGrid[gridIndex(x, y, z)];
        }
        return overflowBlocks.getOrDefault(SimPos.asLong(x, y, z), SimBlockState.AIR);
    }

    @Override
    public boolean inBounds(SimPos pos) {
        return inBounds(pos.x(), pos.y(), pos.z());
    }

    @Override
    public boolean inBounds(int x, int y, int z) {
        return x >= minX && x <= max.x()
                && y >= minY && y <= max.y()
                && z >= minZ && z <= max.z();
    }

    @Override
    public boolean canTravelAt(SimPos pos) {
        SimPos aMin = areaMin();
        SimPos aMax = areaMax();
        int topStandingHeadY = (areaBoundsMax != null) ? Math.min(max.y(), aMax.y() + 2) : aMax.y();
        boolean inArea = pos.x() >= aMin.x() && pos.x() <= aMax.x()
                && pos.y() >= aMin.y() && pos.y() <= topStandingHeadY
                && pos.z() >= aMin.z() && pos.z() <= aMax.z();
        if (inArea) {
            return true;
        }
        return supplyCenter != null && inBounds(pos) && supplyCenter.distSqr(pos) <= 16 * 16;
    }

    @Override
    public boolean canBuildAt(SimPos pos) {
        SimPos aMin = areaMin();
        SimPos aMax = areaMax();
        boolean inArea = pos.x() >= aMin.x() && pos.x() <= aMax.x()
                && pos.y() >= aMin.y() && pos.y() <= aMax.y()
                && pos.z() >= aMin.z() && pos.z() <= aMax.z();
        return inArea && !pos.equals(spawn) && !pos.equals(spawn.above()) && !isProtectedFacility(pos);
    }

    @Override
    public boolean isProtectedFacility(SimPos pos) {
        if (denseProtected != null && inBounds(pos.x(), pos.y(), pos.z())) {
            return denseProtected[gridIndex(pos.x(), pos.y(), pos.z())];
        }
        return overflowProtected.contains(pos.asLong());
    }
}
