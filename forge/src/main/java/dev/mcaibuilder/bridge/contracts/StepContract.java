package dev.mcaibuilder.bridge.contracts;

import com.google.gson.JsonElement;
import com.google.gson.JsonObject;

import java.util.Objects;

/** Step-level execution metadata introduced in Construction Plan Contract v2. */
public record StepContract(BuildPhase phase, String clusterId, boolean deferOnShortage) {
    public static final StepContract DEFAULT = new StepContract(BuildPhase.STRUCTURE, null, false);

    public StepContract {
        Objects.requireNonNull(phase, "phase");
        if (clusterId != null) {
            ContractWire.requireSafeToken(clusterId, "cluster_id");
        }
    }

    public boolean isDefault() {
        return phase == BuildPhase.STRUCTURE && clusterId == null && !deferOnShortage;
    }

    public void writeTo(JsonObject target, boolean omitDefaults) {
        if (omitDefaults && isDefault()) {
            return;
        }
        target.addProperty("phase", phase.name());
        if (clusterId != null) {
            target.addProperty("cluster_id", clusterId);
        } else if (!omitDefaults) {
            ContractWire.addNullableString(target, "cluster_id", null);
        }
        if (deferOnShortage || !omitDefaults) {
            target.addProperty("defer_on_shortage", deferOnShortage);
        }
    }

    public JsonObject toJson(boolean omitDefaults) {
        JsonObject out = new JsonObject();
        writeTo(out, omitDefaults);
        return out;
    }

    public static StepContract fromJson(JsonObject actionOrStep) {
        if (actionOrStep == null) {
            return DEFAULT;
        }
        JsonElement rawPhase = actionOrStep.get("phase");
        BuildPhase phase = rawPhase == null || rawPhase.isJsonNull()
                ? BuildPhase.STRUCTURE
                : BuildPhase.parse(ContractWire.requireString(rawPhase, "phase", 32));
        String clusterId = ContractWire.optionalSafeToken(actionOrStep, "cluster_id");
        boolean defer = ContractWire.optionalBoolean(actionOrStep, "defer_on_shortage", false);
        StepContract parsed = new StepContract(phase, clusterId, defer);
        return parsed.equals(DEFAULT) ? DEFAULT : parsed;
    }
}
