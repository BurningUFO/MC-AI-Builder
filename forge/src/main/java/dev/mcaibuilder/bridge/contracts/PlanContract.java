package dev.mcaibuilder.bridge.contracts;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;

import java.util.Comparator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;

/** Offline-safe validator and canonical model hasher for Construction Plan Contracts v1 and v2. */
public final class PlanContract {
    public static final int SCHEMA_V1 = 1;
    public static final int SCHEMA_V2 = 2;
    public static final Set<Integer> SUPPORTED_SCHEMAS = Set.of(SCHEMA_V1, SCHEMA_V2);
    public static final Set<String> NON_MODEL_ACTION_KEYS = Set.of(
            "item_id", "phase", "cluster_id", "defer_on_shortage"
    );

    private static final Comparator<List<Integer>> BUILD_ORDER = Comparator
            .<List<Integer>>comparingInt(pos -> pos.get(1))
            .thenComparingInt(pos -> pos.get(2))
            .thenComparingInt(pos -> pos.get(0));

    private PlanContract() {}

    public static int requireSupportedSchema(JsonObject plan) {
        int schema = ContractWire.requireInt(plan.get("schema_version"), "schema_version");
        if (!SUPPORTED_SCHEMAS.contains(schema)) {
            throw ContractWire.invalid("Expected plan schema 1 or 2, got " + schema);
        }
        return schema;
    }

    public static StepContract readStepContract(JsonObject action, int schemaVersion) {
        if (!SUPPORTED_SCHEMAS.contains(schemaVersion)) {
            throw ContractWire.invalid("Unsupported schema version: " + schemaVersion);
        }
        return schemaVersion >= SCHEMA_V2 ? StepContract.fromJson(action) : StepContract.DEFAULT;
    }

    public static List<Integer> readLocalPosition(JsonElement element, String name) {
        JsonArray arr = ContractWire.requireArray(element, name);
        if (arr.size() != 3) {
            throw ContractWire.invalid(name + " must have 3 integer coordinates");
        }
        int x = ContractWire.requireInt(arr.get(0), name + "[0]");
        int y = ContractWire.requireInt(arr.get(1), name + "[1]");
        int z = ContractWire.requireInt(arr.get(2), name + "[2]");
        return List.of(x, y, z);
    }

    /** Compute pure geometric/state SHA-256 matching Wire.sha256 and Python canonical_model_sha256. */
    public static String canonicalModelSha256(JsonArray actions) {
        Map<List<Integer>, JsonObject> ordered = new TreeMap<>(BUILD_ORDER);
        for (JsonElement item : actions) {
            JsonObject action = ContractWire.requireObject(item, "action");
            List<Integer> local = readLocalPosition(action.get("local"), "action.local");
            if (ordered.containsKey(local)) {
                throw ContractWire.invalid("Duplicate local coordinate in actions: " + local);
            }
            JsonObject stripped = new JsonObject();
            for (var entry : action.entrySet()) {
                if (!NON_MODEL_ACTION_KEYS.contains(entry.getKey())) {
                    stripped.add(entry.getKey(), entry.getValue());
                }
            }
            ordered.put(local, stripped);
        }
        JsonArray model = new JsonArray();
        ordered.values().forEach(model::add);
        return ContractWire.sha256(model);
    }

    /** Validate a full v1 or v2 plan JSON offline and extract per-position StepContracts. */
    public static Map<List<Integer>, StepContract> parseStepContracts(JsonObject plan) {
        int schema = requireSupportedSchema(plan);
        if (!"1.20.1".equals(ContractWire.requireString(plan.get("minecraft_version"), "minecraft_version", 16))
                || ContractWire.requireInt(plan.get("data_version"), "data_version") != 3465) {
            throw ContractWire.invalid("Expected Minecraft 1.20.1 data (3465)");
        }
        JsonArray actions = ContractWire.requireArray(plan.get("actions"), "actions");
        if (actions.isEmpty()) {
            throw ContractWire.invalid("Expected at least one action");
        }
        Map<List<Integer>, StepContract> resolved = new LinkedHashMap<>();
        for (JsonElement element : actions) {
            JsonObject action = ContractWire.requireObject(element, "action");
            List<Integer> local = readLocalPosition(action.get("local"), "action.local");
            if (resolved.containsKey(local)) {
                throw ContractWire.invalid("Duplicate target: " + local);
            }
            resolved.put(local, readStepContract(action, schema));
        }
        if (plan.has("model_sha256")) {
            String expected = ContractWire.requireString(plan.get("model_sha256"), "model_sha256", 64);
            String actual = canonicalModelSha256(actions);
            if (!expected.equals(actual)) {
                throw ContractWire.invalid("Model content hash does not match the supplied blocks");
            }
        }
        return Map.copyOf(resolved);
    }
}
