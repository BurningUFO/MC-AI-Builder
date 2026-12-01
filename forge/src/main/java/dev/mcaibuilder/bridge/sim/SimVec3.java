package dev.mcaibuilder.bridge.sim;

/**
 * Pure 3D double vector with zero Minecraft/JOML dependency.
 */
public record SimVec3(double x, double y, double z) {
    public SimVec3 add(double dx, double dy, double dz) {
        return new SimVec3(x + dx, y + dy, z + dz);
    }

    public double distanceToSqr(SimVec3 other) {
        double dx = this.x - other.x;
        double dy = this.y - other.y;
        double dz = this.z - other.z;
        return dx * dx + dy * dy + dz * dz;
    }

    public double distanceTo(SimVec3 other) {
        return Math.sqrt(distanceToSqr(other));
    }
}
