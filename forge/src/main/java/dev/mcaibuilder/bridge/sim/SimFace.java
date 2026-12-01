package dev.mcaibuilder.bridge.sim;

import java.util.List;

/**
 * Pure cardinal block face enum with zero Minecraft/JOML dependency.
 */
public enum SimFace {
    DOWN(0, -1, 0, "down"),
    UP(0, 1, 0, "up"),
    NORTH(0, 0, -1, "north"),
    SOUTH(0, 0, 1, "south"),
    WEST(-1, 0, 0, "west"),
    EAST(1, 0, 0, "east");

    public static final List<SimFace> HORIZONTAL = List.of(NORTH, SOUTH, WEST, EAST);

    private final int stepX;
    private final int stepY;
    private final int stepZ;
    private final String wireName;

    SimFace(int stepX, int stepY, int stepZ, String wireName) {
        this.stepX = stepX;
        this.stepY = stepY;
        this.stepZ = stepZ;
        this.wireName = wireName;
    }

    public int stepX() {
        return stepX;
    }

    public int stepY() {
        return stepY;
    }

    public int stepZ() {
        return stepZ;
    }

    public String wireName() {
        return wireName;
    }

    public boolean isHorizontal() {
        return stepY == 0;
    }

    public boolean isVertical() {
        return stepY != 0;
    }

    public SimFace opposite() {
        return switch (this) {
            case DOWN -> UP;
            case UP -> DOWN;
            case NORTH -> SOUTH;
            case SOUTH -> NORTH;
            case WEST -> EAST;
            case EAST -> WEST;
        };
    }

    public static SimFace byName(String raw) {
        if (raw == null) {
            return null;
        }
        return switch (raw) {
            case "down" -> DOWN;
            case "up" -> UP;
            case "north" -> NORTH;
            case "south" -> SOUTH;
            case "west" -> WEST;
            case "east" -> EAST;
            default -> null;
        };
    }
}
