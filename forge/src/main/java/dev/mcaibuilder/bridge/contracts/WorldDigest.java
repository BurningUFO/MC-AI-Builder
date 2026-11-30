package dev.mcaibuilder.bridge.contracts;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonNull;
import com.google.gson.JsonObject;

import java.util.List;
import java.util.Map;
import java.util.TreeSet;

/** Compact world situational summary shared between Forge Bridge and Python Brain. */
public record WorldDigest(
        ElevationDigest elevation,
        CursorProgress progress,
        InventoryDigest inventoryDigest,
        int schemaVersion
) {
    public static final int SCHEMA_VERSION = 1;

    public WorldDigest {
        if (schemaVersion != SCHEMA_VERSION) {
            throw ContractWire.invalid("Unsupported WorldDigest schema_version: " + schemaVersion);
        }
    }

    public WorldDigest(ElevationDigest elevation, CursorProgress progress, InventoryDigest inventoryDigest) {
        this(elevation, progress, inventoryDigest, SCHEMA_VERSION);
    }

    public record ElevationDigest(
            List<Integer> areaSize,
            int minSurfaceY,
            int maxSurfaceY,
            int relief,
            double standableRatio,
            int unknownColumns,
            Map<String, Integer> featureCounts
    ) {
        public ElevationDigest {
            if (areaSize == null || areaSize.size() != 3 || areaSize.stream().anyMatch(axis -> axis == null || axis < 1)) {
                throw ContractWire.invalid("area_size must contain 3 positive integers");
            }
            areaSize = List.copyOf(areaSize);
            if (relief < 0 || maxSurfaceY < minSurfaceY || maxSurfaceY - minSurfaceY != relief) {
                throw ContractWire.invalid("relief must equal max_surface_y - min_surface_y");
            }
            if (Double.isNaN(standableRatio) || standableRatio < 0.0 || standableRatio > 1.0) {
                throw ContractWire.invalid("standable_ratio must be in [0.0, 1.0]");
            }
            standableRatio = Math.round(standableRatio * 10_000.0) / 10_000.0;
            if (unknownColumns < 0) {
                throw ContractWire.invalid("unknown_columns must be >= 0");
            }
            featureCounts = featureCounts == null ? Map.of() : Map.copyOf(featureCounts);
        }

        public JsonObject toJson() {
            JsonObject out = new JsonObject();
            JsonArray size = new JsonArray(3);
            areaSize.forEach(size::add);
            out.add("area_size", size);
            out.addProperty("min_surface_y", minSurfaceY);
            out.addProperty("max_surface_y", maxSurfaceY);
            out.addProperty("relief", relief);
            out.addProperty("standable_ratio", standableRatio);
            out.addProperty("unknown_columns", unknownColumns);
            out.add("feature_counts", ContractWire.writeIntMap(featureCounts));
            return out;
        }

        public static ElevationDigest fromJson(JsonObject data) {
            JsonArray size = ContractWire.requireArray(data.get("area_size"), "area_size");
            if (size.size() != 3) {
                throw ContractWire.invalid("area_size must have 3 elements");
            }
            List<Integer> dims = List.of(
                    ContractWire.requireInt(size.get(0), "area_size[0]"),
                    ContractWire.requireInt(size.get(1), "area_size[1]"),
                    ContractWire.requireInt(size.get(2), "area_size[2]")
            );
            int minY = ContractWire.requireInt(data.get("min_surface_y"), "min_surface_y");
            int maxY = ContractWire.requireInt(data.get("max_surface_y"), "max_surface_y");
            int relief = ContractWire.requireInt(data.get("relief"), "relief");
            double ratio = data.has("standable_ratio") && !data.get("standable_ratio").isJsonNull()
                    ? data.get("standable_ratio").getAsDouble() : 0.0;
            int unknown = ContractWire.optionalInt(data, "unknown_columns", 0);
            Map<String, Integer> features = ContractWire.readIntMap(data.get("feature_counts"), "feature_counts");
            return new ElevationDigest(dims, minY, maxY, relief, ratio, unknown, features);
        }
    }

    public record CursorProgress(
            String jobId,
            String state,
            int processed,
            int total,
            int placed,
            int removed,
            int deferredShortageCount,
            BuildPhase currentPhase,
            String currentClusterId
    ) {
        public CursorProgress {
            if (jobId != null) {
                ContractWire.requireSafeToken(jobId, "job_id");
            }
            ContractWire.requireSafeToken(state, "state");
            if (processed < 0 || total < 0 || processed > total || placed < 0 || removed < 0 || deferredShortageCount < 0) {
                throw ContractWire.invalid("Invalid cursor progress counters");
            }
            if (currentClusterId != null) {
                ContractWire.requireSafeToken(currentClusterId, "current_cluster_id");
            }
        }

        public JsonObject toJson() {
            JsonObject out = new JsonObject();
            ContractWire.addNullableString(out, "job_id", jobId);
            out.addProperty("state", state);
            out.addProperty("processed", processed);
            out.addProperty("total", total);
            out.addProperty("placed", placed);
            out.addProperty("removed", removed);
            out.addProperty("deferred_shortage_count", deferredShortageCount);
            ContractWire.addNullableString(out, "current_phase", currentPhase == null ? null : currentPhase.name());
            ContractWire.addNullableString(out, "current_cluster_id", currentClusterId);
            return out;
        }

        public static CursorProgress fromJson(JsonObject data) {
            String jobId = ContractWire.optionalSafeToken(data, "job_id");
            String state = ContractWire.requireSafeToken(
                    ContractWire.requireString(data.get("state"), "state", 32), "state");
            int processed = ContractWire.requireInt(data.get("processed"), "processed");
            int total = ContractWire.requireInt(data.get("total"), "total");
            int placed = ContractWire.requireInt(data.get("placed"), "placed");
            int removed = ContractWire.optionalInt(data, "removed", 0);
            int deferred = data.has("deferred_shortage_count")
                    ? ContractWire.optionalInt(data, "deferred_shortage_count", 0)
                    : ContractWire.optionalInt(data, "deferred", 0);
            String phaseRaw = ContractWire.optionalSafeToken(data, "current_phase");
            BuildPhase phase = phaseRaw == null ? null : BuildPhase.parse(phaseRaw);
            String cluster = ContractWire.optionalSafeToken(data, "current_cluster_id");
            return new CursorProgress(jobId, state, processed, total, placed, removed, deferred, phase, cluster);
        }
    }

    public record InventoryDigest(
            int scanRadius,
            int containers,
            boolean warehouseApproved,
            Map<String, Integer> stockedTotals,
            Map<String, Integer> missingTotals,
            List<String> deferrableShortages
    ) {
        public InventoryDigest {
            if (scanRadius < 1 || containers < 0) {
                throw ContractWire.invalid("Invalid scan_radius or containers count");
            }
            stockedTotals = stockedTotals == null ? Map.of() : Map.copyOf(stockedTotals);
            missingTotals = missingTotals == null ? Map.of() : Map.copyOf(missingTotals);
            TreeSet<String> sorted = new TreeSet<>();
            if (deferrableShortages != null) {
                for (String item : deferrableShortages) {
                    sorted.add(ContractWire.requireSafeToken(item, "deferrable_shortages item"));
                }
            }
            deferrableShortages = List.copyOf(sorted);
        }

        public JsonObject toJson() {
            JsonObject out = new JsonObject();
            out.addProperty("scan_radius", scanRadius);
            out.addProperty("containers", containers);
            out.addProperty("warehouse_approved", warehouseApproved);
            out.add("stocked_totals", ContractWire.writeIntMap(stockedTotals));
            out.add("missing_totals", ContractWire.writeIntMap(missingTotals));
            JsonArray deferrable = new JsonArray();
            deferrableShortages.forEach(deferrable::add);
            out.add("deferrable_shortages", deferrable);
            return out;
        }

        public static InventoryDigest fromJson(JsonObject data) {
            int radius = ContractWire.optionalInt(data, "scan_radius", 16);
            int containers = ContractWire.optionalInt(data, "containers", 0);
            boolean approved = ContractWire.optionalBoolean(data, "warehouse_approved", false);
            Map<String, Integer> stocked = ContractWire.readIntMap(data.get("stocked_totals"), "stocked_totals");
            Map<String, Integer> missing = ContractWire.readIntMap(data.get("missing_totals"), "missing_totals");
            TreeSet<String> deferrable = new TreeSet<>();
            JsonElement listEl = data.get("deferrable_shortages");
            if (listEl != null && !listEl.isJsonNull()) {
                for (JsonElement item : ContractWire.requireArray(listEl, "deferrable_shortages")) {
                    deferrable.add(ContractWire.requireSafeToken(
                            ContractWire.requireString(item, "deferrable_shortage", 64), "deferrable_shortage"));
                }
            }
            return new InventoryDigest(radius, containers, approved, stocked, missing, List.copyOf(deferrable));
        }
    }

    public JsonObject toJson() {
        JsonObject out = new JsonObject();
        out.addProperty("schema_version", schemaVersion);
        out.add("elevation", elevation == null ? JsonNull.INSTANCE : elevation.toJson());
        out.add("progress", progress == null ? JsonNull.INSTANCE : progress.toJson());
        out.add("inventory_digest", inventoryDigest == null ? JsonNull.INSTANCE : inventoryDigest.toJson());
        return out;
    }

    public static WorldDigest fromJson(JsonObject data) {
        int schema = ContractWire.optionalInt(data, "schema_version", SCHEMA_VERSION);
        JsonElement elevEl = data.get("elevation");
        JsonElement progEl = data.get("progress");
        JsonElement invEl = data.get("inventory_digest");
        return new WorldDigest(
                elevEl == null || elevEl.isJsonNull() ? null : ElevationDigest.fromJson(ContractWire.requireObject(elevEl, "elevation")),
                progEl == null || progEl.isJsonNull() ? null : CursorProgress.fromJson(ContractWire.requireObject(progEl, "progress")),
                invEl == null || invEl.isJsonNull() ? null : InventoryDigest.fromJson(ContractWire.requireObject(invEl, "inventory_digest")),
                schema
        );
    }
}
