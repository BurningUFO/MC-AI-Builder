package dev.mcaibuilder.bridge;

import com.google.gson.JsonObject;
import dev.mcaibuilder.bridge.contracts.BuildPhase;
import net.minecraft.core.BlockPos;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.world.Container;
import net.minecraft.world.SimpleContainer;
import net.minecraft.world.item.Item;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.item.Items;
import net.minecraft.world.level.block.entity.BarrelBlockEntity;
import net.minecraft.world.level.block.entity.BlockEntity;
import net.minecraft.world.level.block.entity.ChestBlockEntity;
import net.minecraftforge.common.capabilities.ForgeCapabilities;
import net.minecraftforge.items.IItemHandler;
import net.minecraftforge.items.ItemHandlerHelper;
import net.minecraftforge.items.wrapper.InvWrapper;
import net.minecraftforge.registries.ForgeRegistries;

import java.util.ArrayList;
import java.util.Comparator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;

final class Warehouse {
    private static final int RADIUS = 16;
    private static final int TRIP_ITEMS = 1792;
    private static final int FETCH_LOOKAHEAD_STEPS = 1400;
    private static final int MAX_ITEM_PER_TRIP = 640;
    private static final int NEXT_PHASE_ITEMS = 192;
    private static final int RESERVED_UTILITY_SLOTS = 4;

    private static final class Tools {
        private static final Set<Item> ALL = Set.of(Items.IRON_AXE, Items.IRON_PICKAXE, Items.IRON_SHOVEL, Items.SHEARS,
                Items.STONE_AXE, Items.STONE_PICKAXE, Items.STONE_SHOVEL);
    }

    private static Set<Item> tools() {
        return Tools.ALL;
    }

    private Warehouse() {}

    record Source(UUID owner, BlockPos pos) {
        JsonObject json() {
            JsonObject out = new JsonObject();
            out.addProperty("owner", owner.toString());
            out.add("position", Wire.position(pos));
            return out;
        }

        static Source read(JsonObject value, BuildSite site) {
            UUID owner = BuildPlan.id(value, "owner");
            BlockPos pos = Wire.position(value.get("position"), "warehouse.position");
            if (site.architect() == null || !site.architect().players().contains(owner)) {
                throw Wire.invalid("Supply area belongs to an unauthorized player");
            }
            return new Source(owner, pos);
        }
    }

    record Stock(BlockPos pos, IItemHandler items) {
        boolean has(Item item) {
            for (int slot = 0; slot < items.getSlots(); slot++) {
                if (items.getStackInSlot(slot).is(item) && usable(items.extractItem(slot, 1, true)) > 0) {
                    return true;
                }
            }
            return false;
        }
    }

    static List<Stock> scan(ServerLevel level, BuildSite site, Source source) {
        return scan(level, site, source, true);
    }

    static List<Stock> scan(ServerLevel level, BuildSite site, Source source, boolean includeSiteArea) {
        ServerPlayer owner = source == null ? null : level.getServer().getPlayerList().getPlayer(source.owner());
        if (owner == null || owner.serverLevel() != level) {
            return List.of();
        }
        BlockPos center = source.pos();
        int view = level.getServer().getPlayerList().getViewDistance() + 2;
        int playerX = owner.blockPosition().getX() >> 4;
        int playerZ = owner.blockPosition().getZ() >> 4;
        int boundMinX = includeSiteArea ? Math.min(center.getX() - RADIUS, site.area().min().getX()) : center.getX() - RADIUS;
        int boundMaxX = includeSiteArea ? Math.max(center.getX() + RADIUS, site.area().max().getX()) : center.getX() + RADIUS;
        int boundMinZ = includeSiteArea ? Math.min(center.getZ() - RADIUS, site.area().min().getZ()) : center.getZ() - RADIUS;
        int boundMaxZ = includeSiteArea ? Math.max(center.getZ() + RADIUS, site.area().max().getZ()) : center.getZ() + RADIUS;
        int minX = Math.max(playerX - view, boundMinX >> 4);
        int maxX = Math.min(playerX + view, boundMaxX >> 4);
        int minZ = Math.max(playerZ - view, boundMinZ >> 4);
        int maxZ = Math.min(playerZ + view, boundMaxZ >> 4);
        List<Stock> stocks = new ArrayList<>();
        for (int x = minX; x <= maxX; x++) {
            for (int z = minZ; z <= maxZ; z++) {
                var chunk = level.getChunkSource().getChunkNow(x, z);
                if (chunk == null) {
                    continue;
                }
                for (BlockEntity block : chunk.getBlockEntities().values()) {
                    BlockPos pos = block.getBlockPos();
                    if (!withinScanScope(pos, center, site.area(), includeSiteArea)
                            || site.worksite().protectedAt(pos) || !level.mayInteract(owner, pos)
                            || !level.getWorldBorder().isWithinBounds(pos)) {
                        continue;
                    }
                    Stock stock = open(block);
                    if (stock != null) {
                        stocks.add(stock);
                    }
                }
            }
        }
        stocks.sort(Comparator.comparingDouble(stock -> center.distSqr(stock.pos())));
        return stocks;
    }

    static boolean withinScanScope(BlockPos pos, BlockPos center, BuildSite.Box siteArea, boolean includeSiteArea) {
        if (pos == null || center == null) {
            return false;
        }
        if (siteArea == null) {
            return ArchitectService.withinScanScopeCoords(
                    pos.getX(), pos.getY(), pos.getZ(),
                    center.getX(), center.getY(), center.getZ(),
                    0, 0, 0, -1, -1, -1, false
            );
        }
        return ArchitectService.withinScanScopeCoords(
                pos.getX(), pos.getY(), pos.getZ(),
                center.getX(), center.getY(), center.getZ(),
                siteArea.min().getX(), siteArea.min().getY(), siteArea.min().getZ(),
                siteArea.max().getX(), siteArea.max().getY(), siteArea.max().getZ(),
                includeSiteArea
        );
    }

    private static Stock open(BlockEntity block) {
        if (block.isRemoved()) {
            return null;
        }
        // Access each vanilla chest half once. The Forge chest capability can expose both halves.
        if (block instanceof ChestBlockEntity || block instanceof BarrelBlockEntity) {
            if (block.saveWithoutMetadata().contains("LootTable")) {
                return null;
            }
            return new Stock(block.getBlockPos(), new InvWrapper((Container) block));
        }
        var id = ForgeRegistries.BLOCKS.getKey(block.getBlockState().getBlock());
        if (id == null) {
            return null;
        }
        String name = id.getPath();
        if (!(block.getBlockState().is(net.minecraftforge.common.Tags.Blocks.CHESTS)
                || name.contains("barrel") || name.contains("chest") || name.contains("drawer") || name.endsWith("crate"))
                || name.contains("ender") || block.saveWithoutMetadata().contains("LootTable")) {
            return null;
        }
        return block.getCapability(ForgeCapabilities.ITEM_HANDLER, null)
                .map(items -> new Stock(block.getBlockPos(), items))
                .orElseGet(() -> block instanceof Container container
                        ? new Stock(block.getBlockPos(), new InvWrapper(container)) : null);
    }

    static Item item(WorkStep step) {
        if (step.clearance()) {
            return switch (Clearance.kind(step.before())) {
                case "vegetation", "hand", "leaves", "soil" -> Items.AIR;
                case "logs", "wood" -> Items.IRON_AXE;
                default -> Items.IRON_PICKAXE;
            };
        }
        return step.remove() ? FakePlayersWorker.toolFor(step.before())
                : step.target().upper() ? Items.AIR : step.target().item();
    }

    static boolean tool(Item item) {
        return tools().contains(item);
    }

    static Item substitute(WorkStep step) {
        Item item = item(step);
        Item candidate = item == Items.IRON_PICKAXE ? Items.STONE_PICKAXE
                : item == Items.IRON_AXE ? Items.STONE_AXE
                : item == Items.IRON_SHOVEL ? Items.STONE_SHOVEL : null;
        return candidate != null && (!step.before().requiresCorrectToolForDrops()
                || new ItemStack(candidate).isCorrectToolForDrops(step.before())) ? candidate : null;
    }

    static Map<Item, Item> substitutes(List<WorkStep> steps, int cursor) {
        Map<Item, Item> values = new LinkedHashMap<>();
        Set<Item> incompatible = new java.util.HashSet<>();
        for (WorkStep step : steps.subList(cursor, steps.size())) {
            if (!step.remove() || optionalTool(step)) {
                continue;
            }
            Item alternative = substitute(step);
            if (alternative == null) {
                incompatible.add(item(step));
            } else {
                values.put(item(step), alternative);
            }
        }
        incompatible.forEach(values::remove);
        return values;
    }

    static boolean optionalTool(WorkStep step) {
        return step.remove() && !step.before().requiresCorrectToolForDrops();
    }

    static int usable(ItemStack stack) {
        if (stack.isEmpty()) {
            return 0;
        }
        if (tools().contains(stack.getItem())) {
            return stack.getMaxDamage() - stack.getDamageValue();
        }
        return stack.isDamageableItem()
                || stack.hasTag() && !ItemStack.isSameItemSameTags(stack, stack.getItem().getDefaultInstance())
                ? 0 : stack.getCount();
    }

    static String id(Item item) {
        return ForgeRegistries.ITEMS.getKey(item).toString();
    }

    static Map<Item, Integer> fetchNeeds(List<WorkStep> steps, int cursor) {
        Map<Item, Integer> required = new LinkedHashMap<>();
        if (cursor >= steps.size()) {
            return required;
        }
        BuildPhase phase = steps.get(cursor).stepContract().phase();
        int preloadRemaining = NEXT_PHASE_ITEMS;
        boolean preloading = false;
        int end = Math.min(steps.size(), cursor + FETCH_LOOKAHEAD_STEPS);
        for (int index = cursor; index < end; index++) {
            WorkStep step = steps.get(index);
            if (step.stepContract().phase() != phase) {
                if (preloading || required.size() >= 18) {
                    break;
                }
                phase = step.stepContract().phase();
                preloading = true;
            }
            Item item = item(step);
            if (step.before() != step.after() && item != Items.AIR && !optionalTool(step)) {
                int prior = required.getOrDefault(item, 0);
                int amount = step.remove() ? 1 : step.target().units();
                if (!tools().contains(item)) {
                    amount = Math.min(amount, MAX_ITEM_PER_TRIP - prior);
                }
                if (preloading) {
                    amount = Math.min(amount, preloadRemaining);
                    preloadRemaining -= amount;
                }
                if (amount > 0) {
                    required.put(item, prior + amount);
                }
                if (!step.remove() && step.target().potPlant() != Items.AIR) {
                    Item plant = step.target().potPlant();
                    int plants = required.getOrDefault(plant, 0);
                    if (plants < 64 && (!preloading || preloadRemaining > 0)) {
                        required.put(plant, plants + 1);
                        if (preloading) {
                            preloadRemaining--;
                        }
                    }
                }
            }
            if (preloadRemaining == 0) {
                break;
            }
        }
        return required;
    }

    static Map<Item, Integer> needs(List<WorkStep> steps, int cursor) {
        Map<Item, Integer> required = new LinkedHashMap<>();
        for (int index = cursor; index < steps.size(); index++) {
            WorkStep step = steps.get(index);
            Item item = item(step);
            if (step.before() != step.after() && item != Items.AIR && !optionalTool(step)) {
                required.merge(item, step.remove() ? 1 : step.target().units(), Integer::sum);
                if (!step.remove() && step.target().potPlant() != Items.AIR) {
                    required.merge(step.target().potPlant(), 1, Integer::sum);
                }
            }
        }
        return required;
    }

    static Map<Item, Integer> carried(Container inventory) {
        Map<Item, Integer> totals = new LinkedHashMap<>();
        if (inventory != null) {
            for (int slot = 0; slot < inventory.getContainerSize(); slot++) {
                add(totals, inventory.getItem(slot));
            }
        }
        return totals;
    }

    private static void add(Map<Item, Integer> totals, ItemStack stack) {
        int count = usable(stack);
        if (count > 0) {
            totals.merge(stack.getItem(), count, (a, b) -> (int) Math.min(Integer.MAX_VALUE, (long) a + b));
        }
    }

    static JsonObject items(Container inventory) {
        Map<Item, Integer> counts = new LinkedHashMap<>();
        for (int slot = 0; slot < inventory.getContainerSize(); slot++) {
            ItemStack stack = inventory.getItem(slot);
            if (!stack.isEmpty()) {
                counts.merge(stack.getItem(), stack.getCount(), Integer::sum);
            }
        }
        return jsonTotals(counts);
    }

    static JsonObject jsonTotals(Map<Item, Integer> totals) {
        JsonObject json = new JsonObject();
        totals.forEach((item, count) -> json.addProperty(id(item), count));
        return json;
    }

    static Map<Item, Integer> stocked(List<Stock> stocks) {
        Map<Item, Integer> stocked = new LinkedHashMap<>();
        for (Stock stock : stocks) {
            for (int slot = 0; slot < stock.items().getSlots(); slot++) {
                ItemStack visible = stock.items().getStackInSlot(slot);
                if (!visible.isEmpty() && !stock.items().extractItem(slot, 1, true).isEmpty()) {
                    add(stocked, stock.items().extractItem(slot, visible.getCount(), true));
                }
            }
        }
        return stocked;
    }

    static JsonObject summary(List<WorkStep> steps, int cursor, Container inventory, List<Stock> stocks,
                              CraftingAssistant recipes, Set<CraftingAssistant.Station> stations, int heat) {
        Map<Item, Integer> cargo = carried(inventory);
        Map<Item, Integer> stocked = stocked(stocks);
        var needs = needs(steps, cursor);
        var substitutes = substitutes(steps, cursor);
        var estimate = recipes.estimate(needs, substitutes, cargo, stocked, stations, heat);
        JsonObject rows = new JsonObject();
        needs.forEach((item, need) -> {
            int owned = cargo.getOrDefault(item, 0);
            int supplied = stocked.getOrDefault(item, 0);
            JsonObject row = new JsonObject();
            row.addProperty("unit", tools().contains(item) ? "durability" : "items");
            row.addProperty("required", need);
            row.addProperty("npc", owned);
            row.addProperty("warehouse", supplied);
            if (substitutes.containsKey(item)) {
                Item substitute = substitutes.get(item);
                row.addProperty("equivalent", id(substitute));
                row.addProperty("alternate_owned", (long) cargo.getOrDefault(substitute, 0) + stocked.getOrDefault(substitute, 0));
            }
            row.addProperty("craftable", estimate.crafted().getOrDefault(item, 0));
            row.addProperty("missing", estimate.missing().getOrDefault(item, 0));
            rows.add(id(item), row);
        });
        JsonObject result = new JsonObject();
        result.add("requirements", rows);
        result.add("recipe_inputs", jsonTotals(estimate.fetched()));
        result.add("warehouse_items", jsonTotals(stocked));
        result.add("npc_items", jsonTotals(cargo));
        result.addProperty("containers", stocks.size());
        return result;
    }

    static boolean missing(JsonObject summary) {
        return summary.getAsJsonObject("requirements").entrySet().stream()
                .anyMatch(entry -> entry.getValue().getAsJsonObject().get("missing").getAsInt() > 0);
    }

    static String shortages(JsonObject summary) {
        List<String> missing = new ArrayList<>();
        summary.getAsJsonObject("requirements").entrySet().forEach(entry -> {
            var row = entry.getValue().getAsJsonObject();
            if (row.get("missing").getAsInt() > 0) {
                missing.add(entry.getKey().replace("minecraft:", "") + " ×" + row.get("missing").getAsInt()
                        + (row.get("unit").getAsString().equals("durability") ? " 耐久" : ""));
            }
        });
        return missing.isEmpty() ? "附近材料够用。" : "还差 " + String.join("、", missing) + "。补到附近箱子后告诉我一声。";
    }

    static JsonObject transfer(Stock stock, SimpleContainer cargo, List<WorkStep> steps, int cursor) {
        return transfer(stock, cargo, fetchNeeds(steps, cursor));
    }

    static JsonObject transfer(Stock stock, SimpleContainer cargo, Map<Item, Integer> wanted) {
        evictToChestForSpace(stock, cargo, wanted);
        Map<Item, Integer> inventory = carried(cargo);
        Map<Item, Integer> moved = new LinkedHashMap<>();
        int remaining = TRIP_ITEMS;
        Item primary = wanted.isEmpty() ? null : wanted.keySet().iterator().next();
        int movedPrimary = 0;
        for (var entry : wanted.entrySet()) {
            Item item = entry.getKey();
            int needed = entry.getValue() - inventory.getOrDefault(item, 0);
            for (int slot = 0; slot < stock.items().getSlots() && needed > 0 && remaining > 0; slot++) {
                ItemStack present = stock.items().getStackInSlot(slot);
                if (!present.is(item) || usable(present) <= 0) {
                    continue;
                }
                boolean urgentPrimary = item == primary && inventory.getOrDefault(item, 0) + movedPrimary <= 0;
                ItemStack test = stock.items().extractItem(slot, tools().contains(item) ? 1 : Math.min(needed, remaining), true);
                int count = Math.min(test.getCount(), room(cargo, test, urgentPrimary));
                if (count == 0) {
                    continue;
                }
                ItemStack taken = stock.items().extractItem(slot, count, false);
                if (taken.isEmpty()) {
                    continue;
                }
                int extracted = taken.getCount();
                ItemStack extra = cargo.addItem(taken);
                if (!extra.isEmpty()) {
                    ItemHandlerHelper.insertItemStacked(stock.items(), extra, false);
                }
                int added = extracted - extra.getCount();
                if (added > 0) {
                    moved.merge(item, added, Integer::sum);
                    if (item == primary) {
                        movedPrimary += added;
                    }
                    needed -= tools().contains(item) ? usable(taken) : added;
                    remaining -= added;
                }
            }
        }
        JsonObject result = new JsonObject();
        result.add("items", jsonTotals(moved));
        result.add("warehouse_position", Wire.position(stock.pos()));
        return result;
    }

    private static void evictToChestForSpace(Stock stock, SimpleContainer cargo, Map<Item, Integer> wanted) {
        if (wanted.isEmpty() || (wanted.size() == 1 && wanted.containsKey(Items.DIRT))) {
            return;
        }
        // Pass 1: Return non-utility items that are not needed in the current phase window (forage drops, future-phase items)
        for (int slot = 0; slot < cargo.getContainerSize(); slot++) {
            ItemStack present = cargo.getItem(slot);
            if (present.isEmpty() || present.is(Items.DIRT) || tools().contains(present.getItem())
                    || wanted.containsKey(present.getItem())) {
                continue;
            }
            ItemStack leftover = ItemHandlerHelper.insertItemStacked(stock.items(), present.copy(), false);
            cargo.setItem(slot, leftover);
        }
        // Keep wanted stacks between chests unless the missing primary item needs a slot.
        Item primary = wanted.keySet().iterator().next();
        ItemStack primaryStack = primary.getDefaultInstance();
        if (room(cargo, primaryStack, true) > 0 || !stock.has(primary)
                || carried(cargo).getOrDefault(primary, 0) >= wanted.get(primary)) {
            return;
        }
        // Pass 2: Evict duplicate stacks (> 1 stack) of non-primary wanted items.
        Map<Item, Integer> seenCounts = new LinkedHashMap<>();
        for (int slot = 0; slot < cargo.getContainerSize(); slot++) {
            ItemStack present = cargo.getItem(slot);
            if (present.isEmpty() || present.is(Items.DIRT) || tools().contains(present.getItem())
                    || present.is(primary)) {
                continue;
            }
            int prior = seenCounts.getOrDefault(present.getItem(), 0);
            if (prior >= present.getMaxStackSize()) {
                ItemStack leftover = ItemHandlerHelper.insertItemStacked(stock.items(), present.copy(), false);
                cargo.setItem(slot, leftover);
                if (leftover.isEmpty() && room(cargo, primaryStack, true) > 0) {
                    return;
                }
            } else {
                seenCounts.put(present.getItem(), prior + present.getCount());
            }
        }
        if (room(cargo, primaryStack, true) > 0) {
            return;
        }
        // Pass 3: Evict farthest-out lookahead wanted items in reverse order when every slot holds <= 1 stack.
        List<Item> wantedOrder = new ArrayList<>(wanted.keySet());
        for (int i = wantedOrder.size() - 1; i >= 0; i--) {
            Item evictItem = wantedOrder.get(i);
            if (evictItem == primary || evictItem == Items.DIRT || tools().contains(evictItem)) {
                continue;
            }
            for (int slot = 0; slot < cargo.getContainerSize(); slot++) {
                ItemStack present = cargo.getItem(slot);
                if (present.isEmpty() || !present.is(evictItem)) {
                    continue;
                }
                ItemStack leftover = ItemHandlerHelper.insertItemStacked(stock.items(), present.copy(), false);
                cargo.setItem(slot, leftover);
                if (leftover.isEmpty() && room(cargo, primaryStack, true) > 0) {
                    return;
                }
            }
        }
    }

    static int usableEmptySlots(int emptySlots, int utilitySlotsMask, boolean urgentPrimary) {
        if (emptySlots <= 0) {
            return 0;
        }
        int reserved = Math.max(0, RESERVED_UTILITY_SLOTS - Integer.bitCount(utilitySlotsMask & 0xF));
        int normalUsable = Math.max(0, emptySlots - reserved);
        return urgentPrimary ? Math.max(1, normalUsable) : normalUsable;
    }

    static int room(SimpleContainer cargo, ItemStack stack) {
        return room(cargo, stack, false);
    }

    static int room(SimpleContainer cargo, ItemStack stack, boolean urgentPrimary) {
        int capacity = 0;
        int emptySlots = 0;
        // An incoming utility item can use its own reservation. Urgency guarantees at least one physically empty slot.
        int utilitySlots = utilitySlot(stack.getItem());
        int limit = Math.min(cargo.getMaxStackSize(), stack.getMaxStackSize());
        for (int slot = 0; slot < cargo.getContainerSize(); slot++) {
            ItemStack present = cargo.getItem(slot);
            if (present.isEmpty()) {
                emptySlots++;
            } else {
                utilitySlots |= utilitySlot(present.getItem());
                if (ItemStack.isSameItemSameTags(present, stack)) {
                    capacity += Math.max(0, limit - present.getCount());
                }
            }
        }
        int usableEmpty = usableEmptySlots(emptySlots, utilitySlots, urgentPrimary);
        return capacity + usableEmpty * limit;
    }

    private static int utilitySlot(Item item) {
        if (item == Items.DIRT) {
            return 1;
        }
        if (item == Items.IRON_PICKAXE || item == Items.STONE_PICKAXE) {
            return 2;
        }
        if (item == Items.IRON_AXE || item == Items.STONE_AXE) {
            return 4;
        }
        if (item == Items.IRON_SHOVEL || item == Items.STONE_SHOVEL || item == Items.SHEARS) {
            return 8;
        }
        return 0;
    }

    static boolean fabricate(SimpleContainer cargo, Map<Item, Integer> inputs, ItemStack result) {
        if (result.isEmpty()) {
            return false;
        }
        var remaining = new LinkedHashMap<>(inputs);
        var updated = new SimpleContainer(cargo.getContainerSize());
        for (int slot = 0; slot < cargo.getContainerSize(); slot++) {
            ItemStack stack = cargo.getItem(slot).copy();
            Item item = stack.getItem();
            int consume = stack.hasTag() ? 0 : Math.min(stack.getCount(), remaining.getOrDefault(item, 0));
            stack.shrink(consume);
            if (consume > 0) {
                remaining.put(item, remaining.get(item) - consume);
            }
            updated.setItem(slot, stack);
        }
        if (remaining.values().stream().anyMatch(amount -> amount != 0) || !updated.addItem(result).isEmpty()) {
            return false;
        }
        for (int slot = 0; slot < cargo.getContainerSize(); slot++) {
            cargo.setItem(slot, updated.getItem(slot));
        }
        return true;
    }

    static int find(Container inventory, Item item) {
        for (int slot = 0; slot < inventory.getContainerSize(); slot++) {
            ItemStack stack = inventory.getItem(slot);
            if (stack.is(item) && usable(stack) > 0) {
                return slot;
            }
        }
        return -1;
    }
}
