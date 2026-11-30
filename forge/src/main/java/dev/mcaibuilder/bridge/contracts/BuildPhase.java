package dev.mcaibuilder.bridge.contracts;

/** Ordered high-level construction phase for Plan Contract v2. */
public enum BuildPhase {
    FOUNDATION_STAIRS,
    STRUCTURE,
    ROOF,
    FURNISHING;

    public static BuildPhase parse(String raw) {
        if (raw == null) {
            throw ContractWire.invalid("phase must not be null");
        }
        try {
            return BuildPhase.valueOf(raw);
        } catch (IllegalArgumentException ex) {
            throw ContractWire.invalid("Unsupported BuildPhase: " + raw);
        }
    }
}
