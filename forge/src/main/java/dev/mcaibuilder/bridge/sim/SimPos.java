package dev.mcaibuilder.bridge.sim;

/**
 * Pure registry-free, zero-fastutil 3D integer block coordinate for offline CPU construction simulation.
 */
public record SimPos(int x, int y, int z) {
    public static final SimPos ZERO = new SimPos(0, 0, 0);

    public static SimPos of(int x, int y, int z) {
        return new SimPos(x, y, z);
    }

    public SimPos immutable() {
        return this;
    }

    public SimPos offset(int dx, int dy, int dz) {
        return (dx == 0 && dy == 0 && dz == 0) ? this : new SimPos(x + dx, y + dy, z + dz);
    }

    public SimPos above() {
        return new SimPos(x, y + 1, z);
    }

    public SimPos above(int n) {
        return n == 0 ? this : new SimPos(x, y + n, z);
    }

    public SimPos below() {
        return new SimPos(x, y - 1, z);
    }

    public SimPos below(int n) {
        return n == 0 ? this : new SimPos(x, y - n, z);
    }

    public SimPos relative(SimFace face) {
        return new SimPos(x + face.stepX(), y + face.stepY(), z + face.stepZ());
    }

    /** Rotate clockwise around Y axis by 0, 90, 180, or 270 degrees, matching Minecraft BlockPos.rotate. */
    public SimPos rotate(int clockwiseDegrees) {
        int norm = ((clockwiseDegrees % 360) + 360) % 360;
        return switch (norm) {
            case 0 -> this;
            case 90 -> new SimPos(-z, y, x);
            case 180 -> new SimPos(-x, y, -z);
            case 270 -> new SimPos(z, y, -x);
            default -> throw new IllegalArgumentException("Unsupported rotation: " + clockwiseDegrees);
        };
    }

    public double distSqr(SimPos other) {
        double dx = (double) this.x - other.x;
        double dy = (double) this.y - other.y;
        double dz = (double) this.z - other.z;
        return dx * dx + dy * dy + dz * dz;
    }

    public int distManhattan(SimPos other) {
        return Math.abs(this.x - other.x) + Math.abs(this.y - other.y) + Math.abs(this.z - other.z);
    }

    /** Packs 26-bit X, 26-bit Z, and 12-bit Y into a single 64-bit primitive key. */
    public static long asLong(int x, int y, int z) {
        return (((long) x & 0x3FFFFFFL) << 38) | (((long) z & 0x3FFFFFFL) << 12) | ((long) y & 0xFFFL);
    }

    public long asLong() {
        return asLong(x, y, z);
    }

    @Override
    public String toString() {
        return "[" + x + ", " + y + ", " + z + "]";
    }
}
