package dev.mcaibuilder.bridge.contracts;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonNull;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import org.junit.Test;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.Map;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNotNull;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;
import static org.junit.Assert.fail;

public class Stage0ContractsAndFixturesTest {
    private static final Path FIXTURES = Path.of("tests", "fixtures", "m11_manor");

    private static JsonObject readFixture(String relative) throws IOException {
        Path path = FIXTURES.resolve(relative);
        assertTrue("Missing M11 fixture: " + path.toAbsolutePath(), Files.isRegularFile(path));
        String content = Files.readString(path, StandardCharsets.UTF_8);
        return JsonParser.parseString(content).getAsJsonObject();
    }

    @Test
    public void planContractSupportsV1DefaultsAndV2MetadataWithoutChangingModelHash() {
        JsonObject v1 = new JsonObject();
        v1.addProperty("schema_version", 1);
        v1.addProperty("minecraft_version", "1.20.1");
        v1.addProperty("data_version", 3465);

        JsonArray v1Actions = new JsonArray();
        JsonObject stair = new JsonObject();
        JsonArray stairPos = new JsonArray();
        stairPos.add(0);
        stairPos.add(0);
        stairPos.add(0);
        stair.add("local", stairPos);
        stair.addProperty("id", "minecraft:stone_brick_stairs");
        JsonObject stairProps = new JsonObject();
        stairProps.addProperty("facing", "south");
        stairProps.addProperty("half", "bottom");
        stair.add("properties", stairProps);
        stair.addProperty("item_id", "minecraft:stone_brick_stairs");
        v1Actions.add(stair);

        JsonObject shelf = new JsonObject();
        JsonArray shelfPos = new JsonArray();
        shelfPos.add(2);
        shelfPos.add(1);
        shelfPos.add(3);
        shelf.add("local", shelfPos);
        shelf.addProperty("id", "quark:spruce_bookshelf");
        shelf.add("properties", new JsonObject());
        shelf.add("item_id", JsonNull.INSTANCE);
        v1Actions.add(shelf);

        String v1Hash = PlanContract.canonicalModelSha256(v1Actions);
        v1.addProperty("model_sha256", v1Hash);
        v1.add("actions", v1Actions);

        Map<List<Integer>, StepContract> parsedV1 = PlanContract.parseStepContracts(v1);
        assertEquals(StepContract.DEFAULT, parsedV1.get(List.of(0, 0, 0)));
        assertEquals(StepContract.DEFAULT, parsedV1.get(List.of(2, 1, 3)));

        JsonObject v2 = v1.deepCopy();
        v2.addProperty("schema_version", 2);
        JsonArray v2Actions = v2.getAsJsonArray("actions");
        new StepContract(BuildPhase.FOUNDATION_STAIRS, "north_entry", false)
                .writeTo(v2Actions.get(0).getAsJsonObject(), true);
        new StepContract(BuildPhase.FURNISHING, "study_shelves", true)
                .writeTo(v2Actions.get(1).getAsJsonObject(), true);

        String v2Hash = PlanContract.canonicalModelSha256(v2Actions);
        assertEquals("Scheduling metadata must not alter geometric model_sha256", v1Hash, v2Hash);

        Map<List<Integer>, StepContract> parsedV2 = PlanContract.parseStepContracts(v2);
        StepContract stairContract = parsedV2.get(List.of(0, 0, 0));
        assertEquals(BuildPhase.FOUNDATION_STAIRS, stairContract.phase());
        assertEquals("north_entry", stairContract.clusterId());
        assertFalse(stairContract.deferOnShortage());

        StepContract shelfContract = parsedV2.get(List.of(2, 1, 3));
        assertEquals(BuildPhase.FURNISHING, shelfContract.phase());
        assertEquals("study_shelves", shelfContract.clusterId());
        assertTrue(shelfContract.deferOnShortage());
    }

    @Test
    public void m11ManorBlueprintAndTerrainFixturesMatchCanonicalHashesAndDimensions() throws IOException {
        JsonObject terrain = readFixture("terrain_snapshot.json");
        JsonObject site = terrain.getAsJsonObject("site");
        JsonArray areaSize = site.getAsJsonArray("area_size");
        assertEquals(33, areaSize.get(0).getAsInt());
        assertEquals(30, areaSize.get(1).getAsInt());
        assertEquals(33, areaSize.get(2).getAsInt());
        assertEquals(33, terrain.getAsJsonArray("surface_y").size());
        assertEquals(11, terrain.get("relief").getAsInt());
        assertTrue(terrain.getAsJsonArray("existing_blocks").size() > 50);

        JsonObject blueprint = readFixture("manor_blueprint.json");
        assertEquals("折岚庄园", blueprint.get("name").getAsString());
        JsonArray rawBlocks = blueprint.getAsJsonArray("blocks");
        assertEquals(5973, rawBlocks.size());
        assertTrue(blueprint.getAsJsonArray("sections").size() > 0);
        assertTrue(blueprint.getAsJsonArray("landings").size() >= 3);

        JsonArray actions = new JsonArray();
        for (JsonElement element : rawBlocks) {
            JsonObject row = element.getAsJsonObject();
            JsonObject action = new JsonObject();
            JsonArray local = new JsonArray(3);
            local.add(row.get("x").getAsInt());
            local.add(row.get("y").getAsInt());
            local.add(row.get("z").getAsInt());
            action.add("local", local);
            action.add("id", row.get("id"));
            action.add("properties", row.get("properties"));
            action.add("item_id", JsonNull.INSTANCE);
            actions.add(action);
        }
        String computedHash = PlanContract.canonicalModelSha256(actions);
        assertEquals(blueprint.get("model_sha256").getAsString(), computedHash);
    }

    @Test
    public void worldDigestRoundTripsM11ShortagesAndDeferredProgress() throws IOException {
        JsonObject terrain = readFixture("terrain_snapshot.json");
        JsonObject inventory = readFixture("inventory_snapshot.json");
        JsonObject reproContext = readFixture("revision_repros/round_tower_revision_context.json");

        WorldDigest.ElevationDigest elevation = new WorldDigest.ElevationDigest(
                List.of(33, 30, 33),
                terrain.get("min_surface_y").getAsInt(),
                terrain.get("max_surface_y").getAsInt(),
                terrain.get("relief").getAsInt(),
                0.8421,
                terrain.get("unknown_columns").getAsInt(),
                ContractWire.readIntMap(terrain.get("feature_counts"), "feature_counts")
        );

        Map<String, Integer> stocked = ContractWire.readIntMap(inventory.get("warehouse_items"), "warehouse_items");
        Map<String, Integer> shortages = ContractWire.readIntMap(inventory.get("shortages"), "shortages");
        assertEquals(Map.of("quark:spruce_bookshelf", 112, "quark:dark_oak_bookshelf", 30), shortages);
        assertTrue(stocked.get("quark:limestone_bricks") >= 1081);
        assertTrue(stocked.get("quark:blue_shingles") >= 930);

        WorldDigest.CursorProgress progress = new WorldDigest.CursorProgress(
                reproContext.get("original_plan").getAsString(),
                "paused",
                reproContext.get("processed_at_revision").getAsInt(),
                reproContext.get("target_count").getAsInt(),
                reproContext.get("placed_at_revision").getAsInt(),
                49,
                142,
                BuildPhase.FURNISHING,
                "study_bookshelves"
        );

        WorldDigest.InventoryDigest invDigest = new WorldDigest.InventoryDigest(
                inventory.get("scan_radius").getAsInt(),
                inventory.get("containers_count").getAsInt(),
                inventory.get("warehouse_approved").getAsBoolean(),
                stocked,
                shortages,
                List.of("quark:spruce_bookshelf", "quark:dark_oak_bookshelf")
        );

        WorldDigest original = new WorldDigest(elevation, progress, invDigest);
        JsonObject encoded = JsonParser.parseString(original.toJson().toString()).getAsJsonObject();
        WorldDigest decoded = WorldDigest.fromJson(encoded);
        assertEquals(original, decoded);
        assertEquals(142, decoded.progress().deferredShortageCount());
        assertEquals(16, decoded.inventoryDigest().scanRadius());
    }

    @Test
    public void chatActionEnvelopeValidatesButtonsAndMapsSafeArchitectCommands() {
        String planId = "430d949b-6eec-5e9d-8335-c2fc6aef3cc7";
        List<ChatActionButton> buttons = List.of(
                new ChatActionButton(ChatActionKind.APPROVE_SITE, "批准施工区", "permit-01", Map.of(), "primary", "确认 33x30x33 选区"),
                new ChatActionButton(ChatActionKind.APPROVE_BUILD, "批准开工", planId, Map.of(), "primary", null),
                new ChatActionButton(ChatActionKind.APPROVE_MATERIAL_SWAP, "批准局部换料", planId,
                        Map.of("from", "minecraft:light_blue_stained_glass", "to", "minecraft:blue_stained_glass"),
                        "secondary", "圆塔西/南窗改蓝色玻璃"),
                new ChatActionButton(ChatActionKind.SKIP_SHORTAGE_FURNISHING, "跳过缺料软装继续施工", planId,
                        Map.of(), "secondary", "后置缺料的云杉/深色橡木书架")
        );
        ChatActionEnvelope envelope = new ChatActionEnvelope(
                "附近供料箱缺少 19 个模组书架，可先跳过软装继续主体与屋顶施工。",
                buttons,
                List.of("用料 1/1  spruce_bookshelf ×14（还差 14）、dark_oak_bookshelf ×5（还差 5）")
        );

        JsonObject wire = JsonParser.parseString(envelope.toJson().toString()).getAsJsonObject();
        ChatActionEnvelope restored = ChatActionEnvelope.fromJson(wire);
        assertEquals(envelope, restored);
        assertEquals("/architect site confirm permit-01", restored.buttons().get(0).toArchitectCommand());
        assertEquals("/architect approve " + planId, restored.buttons().get(1).toArchitectCommand());
        assertEquals(
                "/architect swap_material " + planId + " minecraft:light_blue_stained_glass minecraft:blue_stained_glass",
                restored.buttons().get(2).toArchitectCommand()
        );
        assertEquals("/architect skip_shortage " + planId, restored.buttons().get(3).toArchitectCommand());
        assertNull(restored.buttons().get(1).hoverText());
        assertNotNull(restored.buttons().get(3).hoverText());

        try {
            new ChatActionButton(ChatActionKind.APPROVE_BUILD, "注入测试", "bad; /op player", Map.of(), "primary", null);
            fail("Expected command injection token to be rejected");
        } catch (IllegalArgumentException expected) {
            assertTrue(expected.getMessage().contains("target_id"));
        }
    }
}
