package dev.mcaibuilder.bridge.contracts;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;

import java.util.ArrayList;
import java.util.List;

/** Structured chat response envelope carrying natural language reply and clickable action buttons. */
public record ChatActionEnvelope(
        String replyText,
        List<ChatActionButton> buttons,
        List<String> materialLines,
        int schemaVersion
) {
    public static final int SCHEMA_VERSION = 1;

    public ChatActionEnvelope {
        if (schemaVersion != SCHEMA_VERSION) {
            throw ContractWire.invalid("Unsupported ChatActionEnvelope schema_version: " + schemaVersion);
        }
        if (replyText == null || replyText.strip().isEmpty() || replyText.strip().length() > 600
                || replyText.chars().anyMatch(ch -> ch < 32 || ch == 127)) {
            throw ContractWire.invalid("reply_text must be 1..600 printable characters");
        }
        replyText = replyText.strip();
        buttons = buttons == null ? List.of() : List.copyOf(buttons);
        if (buttons.size() > 8) {
            throw ContractWire.invalid("Too many chat action buttons (max 8)");
        }
        List<String> cleanedLines = new ArrayList<>();
        if (materialLines != null) {
            if (materialLines.size() > 16) {
                throw ContractWire.invalid("Too many material_lines (max 16)");
            }
            for (String line : materialLines) {
                if (line == null || line.strip().isEmpty() || line.strip().length() > 300
                        || line.chars().anyMatch(ch -> ch < 32 || ch == 127)) {
                    throw ContractWire.invalid("Invalid material_line");
                }
                cleanedLines.add(line.strip());
            }
        }
        materialLines = List.copyOf(cleanedLines);
    }

    public ChatActionEnvelope(String replyText, List<ChatActionButton> buttons, List<String> materialLines) {
        this(replyText, buttons, materialLines, SCHEMA_VERSION);
    }

    public JsonObject toJson() {
        JsonObject out = new JsonObject();
        out.addProperty("schema_version", schemaVersion);
        out.addProperty("reply_text", replyText);
        JsonArray buttonArray = new JsonArray();
        buttons.forEach(btn -> buttonArray.add(btn.toJson()));
        out.add("buttons", buttonArray);
        JsonArray linesArray = new JsonArray();
        materialLines.forEach(linesArray::add);
        out.add("material_lines", linesArray);
        return out;
    }

    public static ChatActionEnvelope fromJson(JsonObject data) {
        int schema = ContractWire.optionalInt(data, "schema_version", SCHEMA_VERSION);
        String reply = ContractWire.requireString(data.get("reply_text"), "reply_text", 600);
        List<ChatActionButton> buttons = new ArrayList<>();
        JsonElement btnEl = data.get("buttons");
        if (btnEl != null && !btnEl.isJsonNull()) {
            for (JsonElement row : ContractWire.requireArray(btnEl, "buttons")) {
                buttons.add(ChatActionButton.fromJson(ContractWire.requireObject(row, "button")));
            }
        }
        List<String> lines = new ArrayList<>();
        JsonElement linesEl = data.get("material_lines");
        if (linesEl != null && !linesEl.isJsonNull()) {
            for (JsonElement row : ContractWire.requireArray(linesEl, "material_lines")) {
                lines.add(ContractWire.requireString(row, "material_line", 300));
            }
        }
        return new ChatActionEnvelope(reply, buttons, lines, schema);
    }
}
