package dev.mcaibuilder.bridge.contracts;

/** Whitelisted clickable chat actions allowed across the Python-Forge boundary. */
public enum ChatActionKind {
    APPROVE_SITE,
    APPROVE_BUILD,
    REJECT_DRAFT,
    APPROVE_REVISION,
    APPROVE_MATERIAL_SWAP,
    SKIP_SHORTAGE_FURNISHING,
    RESUME_JOB,
    PAUSE_JOB,
    CANCEL_JOB,
    RESCAN_SUPPLY;

    public static ChatActionKind parse(String raw) {
        if (raw == null) {
            throw ContractWire.invalid("ChatActionKind must not be null");
        }
        try {
            return ChatActionKind.valueOf(raw);
        } catch (IllegalArgumentException ex) {
            throw ContractWire.invalid("Unsupported ChatActionKind: " + raw);
        }
    }
}
