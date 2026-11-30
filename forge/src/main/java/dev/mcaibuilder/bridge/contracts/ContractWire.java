package dev.mcaibuilder.bridge.contracts;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonNull;
import com.google.gson.JsonObject;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.Collections;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.TreeMap;
import java.util.regex.Pattern;

/** Pure JSON validation and canonical hashing utilities with zero Minecraft registry dependencies. */
public final class ContractWire {
    public static final Pattern SAFE_TOKEN = Pattern.compile("[A-Za-z0-9_.:-]{1,64}");

    private ContractWire() {}

    public static IllegalArgumentException invalid(String message) {
        return new IllegalArgumentException(message);
    }

    public static JsonObject requireObject(JsonElement value, String name) {
        if (value == null || !value.isJsonObject()) {
            throw invalid(name + " must be a JSON object");
        }
        return value.getAsJsonObject();
    }

    public static JsonArray requireArray(JsonElement value, String name) {
        if (value == null || !value.isJsonArray()) {
            throw invalid(name + " must be a JSON array");
        }
        return value.getAsJsonArray();
    }

    public static String requireString(JsonElement value, String name, int maxLen) {
        if (value == null || !value.isJsonPrimitive() || !value.getAsJsonPrimitive().isString()) {
            throw invalid(name + " must be a string");
        }
        String cleaned = value.getAsString().strip();
        if (cleaned.isEmpty() || cleaned.length() > maxLen) {
            throw invalid(name + " must be 1.." + maxLen + " characters");
        }
        if (cleaned.chars().anyMatch(ch -> ch < 32 || ch == 127)) {
            throw invalid(name + " must not contain control characters");
        }
        return cleaned;
    }

    public static String optionalString(JsonObject obj, String key, int maxLen) {
        JsonElement el = obj.get(key);
        if (el == null || el.isJsonNull()) {
            return null;
        }
        return requireString(el, key, maxLen);
    }

    public static String requireSafeToken(String value, String name) {
        if (value == null || !SAFE_TOKEN.matcher(value).matches()) {
            throw invalid(name + " must match " + SAFE_TOKEN.pattern() + ": " + value);
        }
        return value;
    }

    public static String optionalSafeToken(JsonObject obj, String key) {
        JsonElement el = obj.get(key);
        if (el == null || el.isJsonNull()) {
            return null;
        }
        if (!el.isJsonPrimitive() || !el.getAsJsonPrimitive().isString()) {
            throw invalid(key + " must be a string");
        }
        return requireSafeToken(el.getAsString(), key);
    }

    public static int requireInt(JsonElement value, String name) {
        if (value == null || !value.isJsonPrimitive() || !value.getAsJsonPrimitive().isNumber()
                || !value.getAsString().matches("-?(0|[1-9][0-9]{0,9})")) {
            throw invalid(name + " must be a 32-bit integer");
        }
        try {
            return Integer.parseInt(value.getAsString());
        } catch (NumberFormatException ex) {
            throw invalid(name + " is out of range");
        }
    }

    public static int optionalInt(JsonObject obj, String key, int defaultValue) {
        JsonElement el = obj.get(key);
        return el == null || el.isJsonNull() ? defaultValue : requireInt(el, key);
    }

    public static boolean optionalBoolean(JsonObject obj, String key, boolean defaultValue) {
        JsonElement el = obj.get(key);
        if (el == null || el.isJsonNull()) {
            return defaultValue;
        }
        if (!el.isJsonPrimitive() || !el.getAsJsonPrimitive().isBoolean()) {
            throw invalid(key + " must be a boolean");
        }
        return el.getAsBoolean();
    }

    public static Map<String, Integer> readIntMap(JsonElement element, String name) {
        if (element == null || element.isJsonNull()) {
            return Map.of();
        }
        JsonObject raw = requireObject(element, name);
        Map<String, Integer> sorted = new TreeMap<>();
        for (var entry : raw.entrySet()) {
            String token = requireSafeToken(entry.getKey(), name + " key");
            int count = requireInt(entry.getValue(), name + "[" + token + "]");
            if (count < 0) {
                throw invalid(name + "[" + token + "] must be >= 0");
            }
            sorted.put(token, count);
        }
        return Collections.unmodifiableMap(new LinkedHashMap<>(sorted));
    }

    public static JsonObject writeIntMap(Map<String, Integer> values) {
        JsonObject out = new JsonObject();
        new TreeMap<>(values).forEach(out::addProperty);
        return out;
    }

    public static void addNullableString(JsonObject target, String key, String value) {
        if (value == null) {
            target.add(key, JsonNull.INSTANCE);
        } else {
            target.addProperty(key, value);
        }
    }

    public static String sha256(JsonElement value) {
        try {
            byte[] digest = MessageDigest.getInstance("SHA-256")
                    .digest(canonical(value).toString().getBytes(StandardCharsets.UTF_8));
            return HexFormat.of().formatHex(digest);
        } catch (NoSuchAlgorithmException error) {
            throw new IllegalStateException(error);
        }
    }

    public static JsonElement canonical(JsonElement value) {
        if (value.isJsonObject()) {
            JsonObject result = new JsonObject();
            new TreeMap<>(value.getAsJsonObject().asMap())
                    .forEach((key, item) -> result.add(key, canonical(item)));
            return result;
        }
        if (value.isJsonArray()) {
            JsonArray result = new JsonArray();
            value.getAsJsonArray().forEach(item -> result.add(canonical(item)));
            return result;
        }
        return value;
    }
}
