package dev.mcaibuilder.bridge.contracts;

import com.google.gson.JsonElement;
import com.google.gson.JsonObject;

import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.Objects;
import java.util.Set;
import java.util.TreeMap;

/** Single clickable chat button specification inside a ChatActionEnvelope. */
public record ChatActionButton(
        ChatActionKind kind,
        String label,
        String targetId,
        Map<String, String> payload,
        String style,
        String hoverText
) {
    public static final Set<String> STYLES = Set.of("primary", "secondary", "danger", "muted");

    public ChatActionButton {
        Objects.requireNonNull(kind, "kind");
        if (label == null || label.strip().isEmpty() || label.strip().length() > 64
                || label.chars().anyMatch(ch -> ch < 32 || ch == 127)) {
            throw ContractWire.invalid("Invalid button label");
        }
        label = label.strip();
        if (targetId != null) {
            ContractWire.requireSafeToken(targetId, "target_id");
        }
        if ((kind == ChatActionKind.APPROVE_SITE || kind == ChatActionKind.APPROVE_MATERIAL_SWAP) && targetId == null) {
            throw ContractWire.invalid(kind.name() + " requires a target_id");
        }
        Map<String, String> sortedPayload = new TreeMap<>();
        if (payload != null) {
            for (var entry : payload.entrySet()) {
                String k = ContractWire.requireSafeToken(entry.getKey(), "payload key");
                String v = ContractWire.requireSafeToken(entry.getValue(), "payload[" + k + "]");
                sortedPayload.put(k, v);
            }
        }
        payload = Collections.unmodifiableMap(new LinkedHashMap<>(sortedPayload));
        style = style == null ? "primary" : style;
        if (!STYLES.contains(style)) {
            throw ContractWire.invalid("Unsupported button style: " + style);
        }
        if (hoverText != null) {
            hoverText = hoverText.strip();
            if (hoverText.isEmpty() || hoverText.length() > 160
                    || hoverText.chars().anyMatch(ch -> ch < 32 || ch == 127)) {
                throw ContractWire.invalid("Invalid hover_text");
            }
        }
    }

    /** Deterministic mapping to a whitelisted /architect subcommand (without leading '/architect '). */
    public String toArchitectSubcommand() {
        String suffix = targetId == null ? "" : " " + targetId;
        return switch (kind) {
            case APPROVE_SITE -> "site confirm " + targetId;
            case APPROVE_BUILD, APPROVE_REVISION -> "approve" + suffix;
            case REJECT_DRAFT -> "reject" + suffix;
            case APPROVE_MATERIAL_SWAP -> {
                String from = payload.get("from");
                String to = payload.get("to");
                String extra = from != null && to != null ? " " + from + " " + to : "";
                yield "swap_material " + targetId + extra;
            }
            case SKIP_SHORTAGE_FURNISHING -> "skip_shortage" + suffix;
            case RESUME_JOB -> "resume" + suffix;
            case PAUSE_JOB -> "pause" + suffix;
            case CANCEL_JOB -> "cancel" + suffix;
            case RESCAN_SUPPLY -> "supply";
        };
    }

    public String toArchitectCommand() {
        return "/architect " + toArchitectSubcommand();
    }

    public JsonObject toJson() {
        JsonObject out = new JsonObject();
        out.addProperty("kind", kind.name());
        out.addProperty("label", label);
        ContractWire.addNullableString(out, "target_id", targetId);
        JsonObject payloadJson = new JsonObject();
        payload.forEach(payloadJson::addProperty);
        out.add("payload", payloadJson);
        out.addProperty("style", style);
        ContractWire.addNullableString(out, "hover_text", hoverText);
        return out;
    }

    public static ChatActionButton fromJson(JsonObject data) {
        ChatActionKind kind = ChatActionKind.parse(ContractWire.requireString(data.get("kind"), "kind", 48));
        String label = ContractWire.requireString(data.get("label"), "label", 64);
        String targetId = ContractWire.optionalSafeToken(data, "target_id");
        Map<String, String> payload = new TreeMap<>();
        JsonElement payloadEl = data.get("payload");
        if (payloadEl != null && !payloadEl.isJsonNull()) {
            JsonObject rawPayload = ContractWire.requireObject(payloadEl, "payload");
            for (var entry : rawPayload.entrySet()) {
                payload.put(
                        ContractWire.requireSafeToken(entry.getKey(), "payload key"),
                        ContractWire.requireSafeToken(
                                ContractWire.requireString(entry.getValue(), "payload value", 64), "payload value")
                );
            }
        }
        String style = ContractWire.optionalString(data, "style", 16);
        String hover = ContractWire.optionalString(data, "hover_text", 160);
        return new ChatActionButton(kind, label, targetId, payload, style == null ? "primary" : style, hover);
    }
}
