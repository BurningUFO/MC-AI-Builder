package dev.mcaibuilder.bridge.sim;

import java.util.ArrayList;
import java.util.List;
import java.util.Locale;

/**
 * Pure stance enumeration, 3D ray-outline line-of-sight clipping, and directional/stateful support-face
 * selection matching {@code FakePlayersWorker} reach (4.5 blocks) and fixed standing dimensions (0.6 x 1.8, eye 1.62).
 */
public final class VoxelReach {
    public static final double REACH = 4.5;
    public static final double REACH_SQR = REACH * REACH;
    public static final int STANCE_RADIUS = 4;
    public static final double EYE_HEIGHT = 1.62;
    public static final double ACTOR_HALF_WIDTH = 0.3;
    public static final double ACTOR_HEIGHT = 1.8;
    private static final double TARGET_CENTER_REACH_SQR = (REACH + 0.90) * (REACH + 0.90);

    private static final SimFace[] FACES = {
            SimFace.UP, SimFace.NORTH, SimFace.SOUTH, SimFace.WEST, SimFace.EAST, SimFace.DOWN
    };
    private static final double[] HORIZONTAL_OFFSETS = {0.0, -0.25, 0.25};
    private static final double[] SINGLE_OFFSET = {0.0};
    private static final double[][] UP_DOOR_OFFSETS = {
            {0.0, 0.0}, {-0.25, 0.0}, {0.25, 0.0}, {0.0, -0.25}, {0.0, 0.25}
    };
    private static final double[][] DEFAULT_VERTICAL_OFFSETS = {{0.0, 0.0}};
    private static final double[] BREAK_OFFSETS = {0.0, -0.28, 0.28};

    private VoxelReach() {}

    public record AimHit(SimPos stance, SimPos clicked, SimFace face, SimVec3 hitLocation,
                         double distance, boolean secondaryUse) {}

    public static List<SimPos> candidateStances(VoxelWorldView world, SimPos targetPos, SimVec3 currentPos, int above) {
        List<SimPos> list = new ArrayList<>(128);
        int minX = targetPos.x() - STANCE_RADIUS;
        int maxX = targetPos.x() + STANCE_RADIUS;
        int minY = targetPos.y() - 4;
        int maxY = targetPos.y() + above;
        int minZ = targetPos.z() - STANCE_RADIUS;
        int maxZ = targetPos.z() + STANCE_RADIUS;

        for (int y = minY; y <= maxY; y++) {
            for (int z = minZ; z <= maxZ; z++) {
                for (int x = minX; x <= maxX; x++) {
                    SimPos pos = new SimPos(x, y, z);
                    if (!pos.equals(targetPos) && !pos.above().equals(targetPos) && world.canStand(pos)) {
                        list.add(pos);
                    }
                }
            }
        }
        if (currentPos != null && list.size() > 1) {
            double cx = currentPos.x();
            double cy = currentPos.y();
            double cz = currentPos.z();
            list.sort((a, b) -> {
                double dax = (a.x() + 0.5) - cx;
                double day = a.y() - cy;
                double daz = (a.z() + 0.5) - cz;
                double dbx = (b.x() + 0.5) - cx;
                double dby = b.y() - cy;
                double dbz = (b.z() + 0.5) - cz;
                return Double.compare(dax * dax + day * day + daz * daz, dbx * dbx + dby * dby + dbz * dbz);
            });
        }
        return list;
    }

    public static boolean intersectsActorAt(VoxelWorldView world, SimPos stanceFeet, SimPos blockPos) {
        double sx = stanceFeet.x() + 0.5;
        double sy = world.standY(stanceFeet);
        double sz = stanceFeet.z() + 0.5;
        double minAx = sx - ACTOR_HALF_WIDTH + 1e-4;
        double maxAx = sx + ACTOR_HALF_WIDTH - 1e-4;
        double minAy = sy + 1e-4;
        double maxAy = sy + ACTOR_HEIGHT - 1e-4;
        double minAz = sz - ACTOR_HALF_WIDTH + 1e-4;
        double maxAz = sz + ACTOR_HALF_WIDTH - 1e-4;

        return maxAx > blockPos.x() && minAx < blockPos.x() + 1.0
                && maxAy > blockPos.y() && minAy < blockPos.y() + 1.0
                && maxAz > blockPos.z() && minAz < blockPos.z() + 1.0;
    }

    private static String lowerAscii(String s) {
        for (int i = 0, len = s.length(); i < len; i++) {
            char c = s.charAt(i);
            if (c >= 'A' && c <= 'Z') {
                return s.toLowerCase(Locale.ROOT);
            }
        }
        return s;
    }

    public static SimPos requiredLightAttachment(SimPos targetPos, SimBlockState state) {
        String p = lowerAscii(state.path());
        if ("wall_torch".equals(p) || "soul_wall_torch".equals(p) || "redstone_wall_torch".equals(p)) {
            String facing = state.properties().getOrDefault("facing", "north");
            SimFace dir = SimFace.byName(facing);
            return dir != null ? targetPos.relative(dir.opposite()) : targetPos.below();
        }
        if ("true".equals(state.properties().get("hanging"))) {
            return targetPos.above();
        }
        return targetPos.below();
    }

    public static boolean canSurviveAt(VoxelWorldView world, SimPos targetPos, SimBlockState desired) {
        String p = lowerAscii(desired.path());
        if (desired.isPairedLower()) {
            SimPos below = targetPos.below();
            if (!world.inBounds(below) || !world.getBlock(below).isFaceSturdy(SimFace.UP)) {
                return false;
            }
            return world.canBuildAt(targetPos.above()) && world.getBlock(targetPos.above()).isAir();
        }
        if (desired.isLight()) {
            if ("wall_torch".equals(p) || "soul_wall_torch".equals(p) || "redstone_wall_torch".equals(p)) {
                SimFace dir = SimFace.byName(desired.properties().get("facing"));
                if (dir == null || !dir.isHorizontal()) {
                    return false;
                }
                SimPos back = targetPos.relative(dir.opposite());
                return world.inBounds(back) && world.getBlock(back).isFaceSturdy(dir);
            }
            if (desired.isLantern() && "true".equals(desired.properties().get("hanging"))) {
                SimPos above = targetPos.above();
                return world.inBounds(above) && world.getBlock(above).canSupportCenter(SimFace.DOWN);
            }
            SimPos below = targetPos.below();
            return world.inBounds(below) && world.getBlock(below).canSupportCenter(SimFace.UP);
        }
        if (desired.isFlowerPotOrPotted()) {
            SimPos below = targetPos.below();
            return world.inBounds(below) && world.getBlock(below).canSupportCenter(SimFace.UP);
        }
        if (desired.isCarpet()) {
            SimPos below = targetPos.below();
            if (!world.inBounds(below)) {
                return false;
            }
            SimBlockState floor = world.getBlock(below);
            return !floor.isAir() && !floor.isLiquid() && !floor.isPassable();
        }
        if (p.endsWith("_wall_sign") || p.endsWith("_wall_banner") || "ladder".equals(p) || p.endsWith("_ladder")
                || (("button".equals(p) || p.endsWith("_button") || "lever".equals(p))
                        && "wall".equals(desired.properties().get("face")))) {
            SimFace dir = SimFace.byName(desired.properties().get("facing"));
            if (dir == null || !dir.isHorizontal()) {
                return false;
            }
            SimPos back = targetPos.relative(dir.opposite());
            return world.inBounds(back) && world.getBlock(back).isFaceSturdy(dir);
        }
        if ((p.endsWith("_hanging_sign") && !p.endsWith("_wall_hanging_sign"))
                || (("button".equals(p) || p.endsWith("_button") || "lever".equals(p))
                        && "ceiling".equals(desired.properties().get("face")))) {
            SimPos above = targetPos.above();
            return world.inBounds(above) && world.getBlock(above).canSupportCenter(SimFace.DOWN);
        }
        if ("sign".equals(p) || p.endsWith("_sign")
                || "banner".equals(p) || p.endsWith("_banner")
                || p.endsWith("_pressure_plate")
                || "bed".equals(p) || p.endsWith("_bed") || p.endsWith("_fancy_bed")
                || (("button".equals(p) || p.endsWith("_button") || "lever".equals(p))
                        && "floor".equals(desired.properties().get("face")))) {
            SimPos below = targetPos.below();
            return world.inBounds(below) && world.getBlock(below).isFaceSturdy(SimFace.UP);
        }
        return true;
    }

    public static AimHit choosePlacementAim(VoxelWorldView world, SimPos targetPos, SimBlockState desired,
                                            boolean replica, SimPos stanceFeet) {
        if (stanceFeet.equals(targetPos) || stanceFeet.above().equals(targetPos)) {
            return null;
        }
        double dx = (double) stanceFeet.x() - targetPos.x();
        double dz = (double) stanceFeet.z() - targetPos.z();
        double horizontalSqr = dx * dx + dz * dz;
        if (horizontalSqr > TARGET_CENTER_REACH_SQR || !world.inBounds(stanceFeet.below())) {
            return null;
        }
        double standY = world.standY(stanceFeet);
        double eyeY = standY + EYE_HEIGHT;
        double dy = eyeY - (targetPos.y() + 0.5);
        if (horizontalSqr + dy * dy > TARGET_CENTER_REACH_SQR || !world.canStand(stanceFeet)) {
            return null;
        }
        double eyeX = stanceFeet.x() + 0.5;
        double eyeZ = stanceFeet.z() + 0.5;
        // Inline AABB actor intersection check before any neighbor lookups.
        int tx = targetPos.x();
        int ty = targetPos.y();
        int tz = targetPos.z();
        double minAx = eyeX - ACTOR_HALF_WIDTH + 1e-4;
        double maxAx = eyeX + ACTOR_HALF_WIDTH - 1e-4;
        double minAy = standY + 1e-4;
        double maxAy = standY + ACTOR_HEIGHT - 1e-4;
        double minAz = eyeZ - ACTOR_HALF_WIDTH + 1e-4;
        double maxAz = eyeZ + ACTOR_HALF_WIDTH - 1e-4;
        if (maxAx > tx && minAx < tx + 1.0 && maxAz > tz && minAz < tz + 1.0) {
            if (maxAy > ty && minAy < ty + 1.0) {
                return null;
            }
            if (desired.isPairedLower() && maxAy > ty + 1 && minAy < ty + 2.0) {
                return null;
            }
        }

        boolean light = desired.isLight();
        SimPos attachment = requiredSupportBlock(targetPos, desired);
        int eyeCellX = (int) Math.floor(eyeX);
        int eyeCellY = (int) Math.floor(eyeY);
        int eyeCellZ = (int) Math.floor(eyeZ);

        // Build front-facing clickable support mask in FACES priority order (UP, NORTH, SOUTH, WEST, EAST, DOWN)
        // with analytical back-face culling before reading block state.
        int frontFaceBits = 0;
        for (int idx = 0; idx < FACES.length; idx++) {
            SimFace face = FACES[idx];
            int cx = tx - face.stepX();
            int cy = ty - face.stepY();
            int cz = tz - face.stepZ();
            if (attachment != null && (cx != attachment.x() || cy != attachment.y() || cz != attachment.z())) {
                continue;
            }
            if (isCoarseBackFaceCulled(eyeX, eyeY, eyeZ, eyeCellX, eyeCellY, eyeCellZ, cx, cy, cz, face)) {
                continue;
            }
            if (!world.inBounds(cx, cy, cz)) {
                continue;
            }
            SimBlockState support = world.getBlock(cx, cy, cz);
            if (!support.canClickForSupport()
                    || (light && !support.canSupportCenter(face) && !support.isFaceSturdy(face))) {
                continue;
            }
            if (world.isProtectedFacility(new SimPos(cx, cy, cz))) {
                continue;
            }
            frontFaceBits |= 1 << idx;
        }
        if (frontFaceBits == 0 || !canSurviveAt(world, targetPos, desired)
                || wouldEntombStance(world, stanceFeet, targetPos, desired)) {
            return null;
        }

        SimVec3 eye = new SimVec3(eyeX, eyeY, eyeZ);
        while (frontFaceBits != 0) {
            int idx = Integer.numberOfTrailingZeros(frontFaceBits);
            frontFaceBits &= frontFaceBits - 1;
            SimFace face = FACES[idx];
            SimPos clicked = targetPos.relative(face.opposite());
            AimHit hit = tracePlacementFace(world, targetPos, desired, replica, stanceFeet,
                    eye, clicked, world.getBlock(clicked), face);
            if (hit != null) {
                return hit;
            }
        }
        return null;
    }

    private static boolean isCoarseBackFaceCulled(double eyeX, double eyeY, double eyeZ,
                                                  int eyeCellX, int eyeCellY, int eyeCellZ,
                                                  int cx, int cy, int cz, SimFace face) {
        if (eyeCellX == cx && eyeCellY == cy && eyeCellZ == cz) {
            return false;
        }
        if (face.isHorizontal()) {
            double hitX = cx + 0.5 + face.stepX() * 0.499;
            double hitZ = cz + 0.5 + face.stepZ() * 0.499;
            return (eyeX - hitX) * face.stepX() + (eyeZ - hitZ) * face.stepZ() < -0.05;
        }
        // Conservative unit-cube vertical plane bound before reading clicked block's OutlineBox.
        return face == SimFace.UP ? eyeY < cy - 0.05 : eyeY > cy + 1.05;
    }

    private static boolean isBackFaceCulled(SimVec3 eye, SimPos clicked, SimFace face,
                                            double hitX, double hitY, double hitZ) {
        if ((int) Math.floor(eye.x()) == clicked.x()
                && (int) Math.floor(eye.y()) == clicked.y()
                && (int) Math.floor(eye.z()) == clicked.z()) {
            return false;
        }
        double dot = (eye.x() - hitX) * face.stepX()
                + (eye.y() - hitY) * face.stepY()
                + (eye.z() - hitZ) * face.stepZ();
        return dot < -0.05;
    }

    /**
     * Rapidly counts how many of the first {@code min(maxScan, upcomingTargets.size())} air target
     * positions lie within the 4.5m eye-reach sphere of {@code stanceFeet} (without intersecting the
     * worker's 0.6 x 1.8 AABB) and have at least one solid adjacent click support face facing the eye.
     */
    public static int countCoReachableTargets(VoxelWorldView view, SimPos stanceFeet,
                                              List<SimPos> upcomingTargets, int maxScan) {
        if (view == null || stanceFeet == null || upcomingTargets == null || upcomingTargets.isEmpty() || maxScan <= 0) {
            return 0;
        }
        if (!view.inBounds(stanceFeet.below())) {
            return 0;
        }
        int limit = Math.min(maxScan, upcomingTargets.size());
        double sx = stanceFeet.x() + 0.5;
        double standY = view.standY(stanceFeet);
        double eyeY = standY + EYE_HEIGHT;
        double sz = stanceFeet.z() + 0.5;
        double minAx = sx - ACTOR_HALF_WIDTH + 1e-4;
        double maxAx = sx + ACTOR_HALF_WIDTH - 1e-4;
        double minAy = standY + 1e-4;
        double maxAy = standY + ACTOR_HEIGHT - 1e-4;
        double minAz = sz - ACTOR_HALF_WIDTH + 1e-4;
        double maxAz = sz + ACTOR_HALF_WIDTH - 1e-4;

        int count = 0;
        for (int i = 0; i < limit; i++) {
            SimPos target = upcomingTargets.get(i);
            if (target == null) {
                continue;
            }
            int tx = target.x();
            int ty = target.y();
            int tz = target.z();
            double dx = sx - (tx + 0.5);
            double dy = eyeY - (ty + 0.5);
            double dz = sz - (tz + 0.5);
            if (dx * dx + dy * dy + dz * dz > REACH_SQR) {
                continue;
            }
            if (maxAx > tx && minAx < tx + 1.0
                    && maxAy > ty && minAy < ty + 1.0
                    && maxAz > tz && minAz < tz + 1.0) {
                continue;
            }
            if (!view.inBounds(tx, ty, tz) || !view.getBlock(tx, ty, tz).isAir()) {
                continue;
            }
            if (hasFrontFacingSupport(view, sx, eyeY, sz, tx, ty, tz)) {
                count++;
            }
        }
        return count;
    }

    private static boolean hasFrontFacingSupport(VoxelWorldView view, double eyeX, double eyeY, double eyeZ,
                                                 int tx, int ty, int tz) {
        for (SimFace face : FACES) {
            int stepX = face.stepX();
            int stepY = face.stepY();
            int stepZ = face.stepZ();
            int cx = tx - stepX;
            int cy = ty - stepY;
            int cz = tz - stepZ;
            double faceX = cx + 0.5 + stepX * 0.5;
            double faceY = cy + 0.5 + stepY * 0.5;
            double faceZ = cz + 0.5 + stepZ * 0.5;
            double dot = (eyeX - faceX) * stepX + (eyeY - faceY) * stepY + (eyeZ - faceZ) * stepZ;
            if (dot <= 0.0) {
                continue;
            }
            if (!view.inBounds(cx, cy, cz)) {
                continue;
            }
            SimBlockState support = view.getBlock(cx, cy, cz);
            if (support.canClickForSupport() && !view.isProtectedFacility(new SimPos(cx, cy, cz))) {
                return true;
            }
        }
        return false;
    }

    static AimHit tracePlacementFace(VoxelWorldView world, SimPos targetPos, SimBlockState desired,
                                     boolean replica, SimPos stanceFeet, SimVec3 eye, SimPos clicked,
                                     SimBlockState support, SimFace face) {
        if (face.isHorizontal()) {
            double hitX = clicked.x() + 0.5 + face.stepX() * 0.499;
            double hitZ = clicked.z() + 0.5 + face.stepZ() * 0.499;
            if (isBackFaceCulled(eye, clicked, face, hitX, clicked.y() + 0.5, hitZ)) {
                return null;
            }
            for (double h : HORIZONTAL_OFFSETS) {
                SimVec3 facePoint = new SimVec3(hitX, clicked.y() + 0.5 + h, hitZ);
                if (eye.distanceToSqr(facePoint) > REACH_SQR) {
                    continue;
                }
                SimVec3 hitPoint = clipToBlockFace(world, eye, facePoint, clicked, face);
                if (hitPoint != null && matchesPlacementPhysics(
                        world, targetPos, desired, replica, clicked, support, face, eye, hitPoint)) {
                    boolean sneak = SimSneakRule.shouldSneak(support, replica);
                    return new AimHit(stanceFeet, clicked, face, hitPoint, eye.distanceTo(hitPoint), sneak);
                }
            }
        } else {
            double faceY = supportFaceY(clicked, support, face);
            if (isBackFaceCulled(eye, clicked, face, clicked.x() + 0.5, faceY, clicked.z() + 0.5)) {
                return null;
            }
            double[][] xzOffsets = (face == SimFace.UP && desired.isDoor()) ? UP_DOOR_OFFSETS : DEFAULT_VERTICAL_OFFSETS;
            for (double[] xz : xzOffsets) {
                SimVec3 facePoint = new SimVec3(
                        clicked.x() + 0.5 + xz[0],
                        faceY,
                        clicked.z() + 0.5 + xz[1]
                );
                if (eye.distanceToSqr(facePoint) > REACH_SQR) {
                    continue;
                }
                SimVec3 hitPoint = clipToBlockFace(world, eye, facePoint, clicked, face);
                if (hitPoint != null && matchesPlacementPhysics(
                        world, targetPos, desired, replica, clicked, support, face, eye, hitPoint)) {
                    boolean sneak = SimSneakRule.shouldSneak(support, replica);
                    return new AimHit(stanceFeet, clicked, face, hitPoint, eye.distanceTo(hitPoint), sneak);
                }
            }
        }
        return null;
    }

    /**
     * Returns one bit per clickable support face, indexed by {@link SimFace#ordinal()}.
     * An attachment, when supplied, limits the mask to that neighbor.
     */
    public static int supportFaceMask(VoxelWorldView world, SimPos target,
                                      boolean lightOnlyAttachment, SimPos attachment) {
        int mask = 0;
        for (SimFace face : FACES) {
            SimPos clicked = target.relative(face.opposite());
            if ((attachment != null && !attachment.equals(clicked))
                    || !world.inBounds(clicked) || world.isProtectedFacility(clicked)) {
                continue;
            }
            SimBlockState support = world.getBlock(clicked);
            if (support.canClickForSupport()
                    && (!lightOnlyAttachment || support.canSupportCenter(face) || support.isFaceSturdy(face))) {
                mask |= 1 << face.ordinal();
            }
        }
        return mask;
    }

    private static double supportFaceY(SimPos clicked, SimBlockState support, SimFace verticalFace) {
        OutlineBox box = outlineBox(support);
        return verticalFace == SimFace.UP
                ? clicked.y() + box.maxY - 0.001
                : clicked.y() + box.minY + 0.001;
    }

    public static SimPos requiredSupportBlock(SimPos targetPos, SimBlockState desired) {
        if (desired.isLight()) {
            return requiredLightAttachment(targetPos, desired);
        }
        String p = lowerAscii(desired.path());
        if (desired.isPairedLower() || desired.isFlowerPotOrPotted() || desired.isCarpet()
                || p.endsWith("_pressure_plate")
                || ("sign".equals(p) || (p.endsWith("_sign") && !p.endsWith("_wall_sign") && !p.endsWith("_hanging_sign")))
                || ("banner".equals(p) || (p.endsWith("_banner") && !p.endsWith("_wall_banner")))
                || (("button".equals(p) || p.endsWith("_button") || "lever".equals(p))
                        && "floor".equals(desired.properties().get("face")))) {
            return targetPos.below();
        }
        if ((p.endsWith("_hanging_sign") && !p.endsWith("_wall_hanging_sign"))
                || (("button".equals(p) || p.endsWith("_button") || "lever".equals(p))
                        && "ceiling".equals(desired.properties().get("face")))) {
            return targetPos.above();
        }
        if (p.endsWith("_wall_sign") || p.endsWith("_wall_banner") || "ladder".equals(p) || p.endsWith("_ladder")
                || (("button".equals(p) || p.endsWith("_button") || "lever".equals(p))
                        && "wall".equals(desired.properties().get("face")))) {
            SimFace dir = SimFace.byName(desired.properties().get("facing"));
            return dir != null ? targetPos.relative(dir.opposite()) : null;
        }
        return null;
    }

    private static boolean matchesPlacementPhysics(VoxelWorldView world,
                                                   SimPos targetPos,
                                                   SimBlockState desired,
                                                   boolean replica,
                                                   SimPos clicked,
                                                   SimBlockState support,
                                                   SimFace face,
                                                   SimVec3 eye,
                                                   SimVec3 hitPoint) {
        // 1. Prevent unintended double-slab merge into clicked slab when placing single slab of same block!
        if (desired.isSlab() && !desired.isDoubleSlab()
                && support.id().equals(desired.id()) && !support.isDoubleSlab()) {
            double supportRelY = hitPoint.y() - clicked.y();
            if (support.isBottomSlab() && (face == SimFace.UP || (face.isHorizontal() && supportRelY > 0.5))) {
                return false;
            }
            if (support.isTopSlab() && (face == SimFace.DOWN || (face.isHorizontal() && supportRelY <= 0.5))) {
                return false;
            }
        }

        // 1b. Potted plants require 2-step placement: place flower_pot first, then right-click the placed flower_pot!
        if (desired.isPottedPlant()) {
            VoxelWorldView withPot = SimConstructionSafety.withHypotheticalPlacement(
                    world, targetPos, SimBlockState.of("minecraft:flower_pot")
            );
            SimPos stanceGuess = new SimPos(
                    (int) Math.floor(eye.x()),
                    (int) Math.round(eye.y() - EYE_HEIGHT),
                    (int) Math.floor(eye.z())
            );
            if (world.canStand(stanceGuess) && chooseBreakAim(withPot, targetPos, stanceGuess, true) == null) {
                return false;
            }
        }

        String p = lowerAscii(desired.path());
        double targetRelY = hitPoint.y() - targetPos.y();

        // 2. Logs / Pillars / Beams (axis = x | y | z)
        String axis = desired.properties().get("axis");
        if (axis != null) {
            String placedAxis = switch (face) {
                case UP, DOWN -> "y";
                case NORTH, SOUTH -> "z";
                case EAST, WEST -> "x";
            };
            if (!axis.equals(placedAxis)) {
                return false;
            }
        }

        // 3. Slabs (type = bottom | top)
        if (desired.isSlab() && !desired.isDoubleSlab()) {
            boolean placesTop = face == SimFace.DOWN || (face.isHorizontal() && targetRelY > 0.5);
            if (desired.isTopSlab() != placesTop) {
                return false;
            }
        }

        // 4. Stairs (facing + half)
        if (desired.isStair()) {
            String half = desired.properties().getOrDefault("half", "bottom");
            boolean placesTop = face == SimFace.DOWN || (face != SimFace.UP && targetRelY > 0.5);
            if ("top".equals(half) != placesTop) {
                return false;
            }
            SimFace facing = SimFace.byName(desired.properties().get("facing"));
            if (facing == null || !facing.isHorizontal() || !yawMatchesDirection(eye, hitPoint, facing, 72.0)) {
                return false;
            }
            return true;
        }

        // 5. Trapdoors (facing + half + open=false)
        if (desired.isTrapdoor()) {
            if ("true".equals(desired.properties().get("open"))) {
                return false;
            }
            String half = desired.properties().getOrDefault("half", "bottom");
            boolean placesTop = face == SimFace.DOWN || (face != SimFace.UP && targetRelY > 0.5);
            if ("top".equals(half) != placesTop) {
                return false;
            }
            SimFace facing = SimFace.byName(desired.properties().get("facing"));
            if (facing != null && facing.isHorizontal()) {
                if (face.isHorizontal()) {
                    return face == facing;
                }
                return yawMatchesDirection(eye, hitPoint, facing.opposite(), 72.0);
            }
            return true;
        }

        // 6. Doors (UP face, open=false, facing away from player, hinge matching DoorBlock.getHinge)
        if (desired.isDoor()) {
            if (face != SimFace.UP || "true".equals(desired.properties().get("open"))) {
                return false;
            }
            SimFace facing = SimFace.byName(desired.properties().get("facing"));
            if (facing == null || !facing.isHorizontal() || !yawMatchesDirection(eye, hitPoint, facing, 72.0)) {
                return false;
            }
            String hinge = desired.properties().get("hinge");
            if (hinge != null && !doorHingeMatches(world, targetPos, desired.id(), facing, hinge, hitPoint)) {
                return false;
            }
            return true;
        }

        // 7. Wall-mounted blocks where clicked face directly sets facing
        if ("wall_torch".equals(p) || "soul_wall_torch".equals(p) || "redstone_wall_torch".equals(p)
                || p.endsWith("_wall_sign") || p.endsWith("_wall_banner")
                || "ladder".equals(p) || p.endsWith("_ladder")
                || (("button".equals(p) || p.endsWith("_button") || "lever".equals(p))
                        && "wall".equals(desired.properties().get("face")))) {
            SimFace facing = SimFace.byName(desired.properties().get("facing"));
            return facing != null && face == facing;
        }

        // 8. Remaining horizontal-facing blocks (chairs, benches, desks, cabinets, chests, furnaces, gates, beds, anvils)
        String facingStr = desired.properties().get("facing");
        if (facingStr != null) {
            SimFace facing = SimFace.byName(facingStr);
            if (facing != null && facing.isHorizontal()) {
                SimFace requiredLookDir;
                if ("fence_gate".equals(p) || p.endsWith("_fence_gate")
                        || "bed".equals(p) || p.endsWith("_bed") || p.endsWith("_fancy_bed")) {
                    requiredLookDir = facing;
                } else if ("anvil".equals(p) || "chipped_anvil".equals(p) || "damaged_anvil".equals(p)) {
                    requiredLookDir = rotateCounterClockwise(facing);
                } else {
                    requiredLookDir = facing.opposite();
                }
                if (!yawMatchesDirection(eye, hitPoint, requiredLookDir, 72.0)) {
                    return false;
                }
            }
        }
        return true;
    }

    private static boolean yawMatchesDirection(SimVec3 eye, SimVec3 hitPoint, SimFace lookDir, double maxAngleDeg) {
        double dx = hitPoint.x() - eye.x();
        double dz = hitPoint.z() - eye.z();
        if (dx * dx + dz * dz < 1e-6) {
            return true;
        }
        double rayYaw = Math.toDegrees(Math.atan2(dz, dx)) - 90.0;
        double targetYaw = switch (lookDir) {
            case SOUTH -> 0.0;
            case WEST -> 90.0;
            case NORTH -> 180.0;
            case EAST -> -90.0;
            default -> 0.0;
        };
        double diff = ((rayYaw - targetYaw) % 360.0 + 540.0) % 360.0 - 180.0;
        return Math.abs(diff) < maxAngleDeg;
    }

    private static boolean doorHingeMatches(VoxelWorldView world, SimPos targetPos, String doorId,
                                            SimFace facing, String wantedHinge, SimVec3 hitPoint) {
        SimFace leftDir = rotateCounterClockwise(facing);
        SimFace rightDir = rotateClockwise(facing);
        SimPos leftLower = targetPos.relative(leftDir);
        SimPos rightLower = targetPos.relative(rightDir);
        boolean doorLeft = world.inBounds(leftLower) && doorId.equals(world.getBlock(leftLower).id());
        boolean doorRight = world.inBounds(rightLower) && doorId.equals(world.getBlock(rightLower).id());
        if (doorLeft && !doorRight) {
            return "right".equals(wantedHinge);
        }
        if (doorRight && !doorLeft) {
            return "left".equals(wantedHinge);
        }
        int solidBias = (isSolidForDoorHinge(world, leftLower) ? 1 : 0)
                + (isSolidForDoorHinge(world, leftLower.above()) ? 1 : 0)
                - (isSolidForDoorHinge(world, rightLower) ? 1 : 0)
                - (isSolidForDoorHinge(world, rightLower.above()) ? 1 : 0);
        if (solidBias > 0) {
            return "left".equals(wantedHinge);
        }
        if (solidBias < 0) {
            return "right".equals(wantedHinge);
        }
        double lx = hitPoint.x() - targetPos.x();
        double lz = hitPoint.z() - targetPos.z();
        boolean placesRight = (facing == SimFace.WEST && lz < 0.5)
                || (facing == SimFace.EAST && lz > 0.5)
                || (facing == SimFace.NORTH && lx > 0.5)
                || (facing == SimFace.SOUTH && lx < 0.5);
        return placesRight ? "right".equals(wantedHinge) : "left".equals(wantedHinge);
    }

    private static boolean isSolidForDoorHinge(VoxelWorldView world, SimPos pos) {
        if (!world.inBounds(pos)) {
            return false;
        }
        SimBlockState s = world.getBlock(pos);
        return !s.isPassable() && s.collisionMaxY() >= 1.0 && !s.isDoor();
    }

    private static SimFace rotateClockwise(SimFace dir) {
        return switch (dir) {
            case NORTH -> SimFace.EAST;
            case EAST -> SimFace.SOUTH;
            case SOUTH -> SimFace.WEST;
            case WEST -> SimFace.NORTH;
            default -> dir;
        };
    }

    private static SimFace rotateCounterClockwise(SimFace dir) {
        return switch (dir) {
            case NORTH -> SimFace.WEST;
            case WEST -> SimFace.SOUTH;
            case SOUTH -> SimFace.EAST;
            case EAST -> SimFace.NORTH;
            default -> dir;
        };
    }

    public static boolean wouldEntombStance(VoxelWorldView world,
                                            SimPos stanceFeet,
                                            SimPos targetPos,
                                            SimBlockState desired) {
        if (desired.isPassable() || desired.isHandOpenableDoor()) {
            return false;
        }
        int manhattanXZ = Math.abs(targetPos.x() - stanceFeet.x()) + Math.abs(targetPos.z() - stanceFeet.z());
        if (manhattanXZ != 1 || targetPos.y() < stanceFeet.y() || targetPos.y() > stanceFeet.y() + 2) {
            return false;
        }
        int exitsBefore = countHorizontalExits(world, stanceFeet, null, null);
        if (exitsBefore == 0) {
            // Isolated 1x1 vertical scaffold top: worker exits vertically by digging scaffold underfoot.
            return false;
        }
        int exitsAfter = countHorizontalExits(world, stanceFeet, targetPos, desired);
        return exitsAfter == 0;
    }

    private static int countHorizontalExits(VoxelWorldView world,
                                            SimPos from,
                                            SimPos placedPos,
                                            SimBlockState placedState) {
        int count = 0;
        double fromStandY = standYWith(world, from, placedPos, placedState);
        boolean jumpHeadClear = isTraversableWith(world, from.above(2), placedPos, placedState);
        for (SimFace dir : SimFace.HORIZONTAL) {
            int nx = from.x() + dir.stepX();
            int nz = from.z() + dir.stepZ();
            int fy = from.y();

            SimPos flat = new SimPos(nx, fy, nz);
            if (canTraverseWith(world, flat, placedPos, placedState)) {
                double rise = standYWith(world, flat, placedPos, placedState) - fromStandY;
                if (rise <= 1.001 && rise >= -1.001 && (rise <= 0.501 || jumpHeadClear)) {
                    count++;
                    continue;
                }
            }
            SimPos up = new SimPos(nx, fy + 1, nz);
            if (jumpHeadClear && canTraverseWith(world, up, placedPos, placedState)) {
                double rise = standYWith(world, up, placedPos, placedState) - fromStandY;
                if (rise <= 1.001 && rise >= -0.5) {
                    count++;
                    continue;
                }
            }
            if (isTraversableWith(world, flat, placedPos, placedState)
                    && isTraversableWith(world, flat.above(), placedPos, placedState)) {
                for (int drop = 1; drop <= 6; drop++) {
                    SimPos cand = new SimPos(nx, fy - drop, nz);
                    if (!world.inBounds(cand)) {
                        break;
                    }
                    if (canTraverseWith(world, cand, placedPos, placedState)) {
                        count++;
                        break;
                    }
                    if (!isTraversableWith(world, cand, placedPos, placedState)) {
                        break;
                    }
                }
            }
        }
        return count;
    }

    private static SimBlockState blockWith(VoxelWorldView world, SimPos pos, SimPos placedPos, SimBlockState placedState) {
        if (placedPos != null) {
            if (pos.equals(placedPos)) {
                return placedState;
            }
            if (placedState.isPairedLower() && pos.equals(placedPos.above())) {
                return placedState;
            }
        }
        return world.getBlock(pos);
    }

    private static boolean isTraversableWith(VoxelWorldView world, SimPos pos, SimPos placedPos, SimBlockState placedState) {
        if (!world.inBounds(pos)) {
            return false;
        }
        SimBlockState s = blockWith(world, pos, placedPos, placedState);
        return !s.isLiquid() && !s.isHazard() && (s.isPassable() || s.isHandOpenableDoor());
    }

    private static boolean canTraverseWith(VoxelWorldView world, SimPos feet, SimPos placedPos, SimBlockState placedState) {
        if (!world.canTravelAt(feet) || !world.canTravelAt(feet.above()) || !world.inBounds(feet.below())) {
            return false;
        }
        SimBlockState ground = blockWith(world, feet.below(), placedPos, placedState);
        if (!world.hasWalkableFloor(ground)) {
            return false;
        }
        return isTraversableWith(world, feet, placedPos, placedState)
                && isTraversableWith(world, feet.above(), placedPos, placedState);
    }

    private static double standYWith(VoxelWorldView world, SimPos feet, SimPos placedPos, SimBlockState placedState) {
        SimBlockState ground = blockWith(world, feet.below(), placedPos, placedState);
        double maxY = ground.collisionMaxY();
        return feet.y() + (maxY <= 0.0 ? 0.0 : (maxY - 1.0));
    }

    public static AimHit chooseBreakAim(VoxelWorldView world, SimPos targetPos, SimPos stanceFeet,
                                        boolean forbidUnderfoot) {
        if (!world.canStand(stanceFeet)) {
            return null;
        }
        if (forbidUnderfoot && targetPos.equals(stanceFeet.below())) {
            return null;
        }
        SimVec3 eye = world.standPoint(stanceFeet).add(0.0, EYE_HEIGHT, 0.0);
        SimBlockState targetState = world.inBounds(targetPos) ? world.getBlock(targetPos) : SimBlockState.AIR;
        OutlineBox tBox = outlineBox(targetState);
        double cx = targetPos.x() + 0.5 * (tBox.minX + tBox.maxX);
        double cy = targetPos.y() + 0.5 * (tBox.minY + tBox.maxY);
        double cz = targetPos.z() + 0.5 * (tBox.minZ + tBox.maxZ);
        double spanY = Math.max(0.04, (tBox.maxY - tBox.minY) * 0.28);

        for (double offset : new double[]{0.0, -spanY, spanY}) {
            SimVec3 endpoint = new SimVec3(cx, cy + offset, cz);
            if (eye.distanceToSqr(endpoint) > REACH_SQR + 1.0) {
                continue;
            }
            RayHit hit = raycastFirstBlock(world, eye, endpoint, targetPos);
            if (hit != null && hit.pos.equals(targetPos) && eye.distanceToSqr(hit.point) <= REACH_SQR) {
                return new AimHit(stanceFeet, targetPos, hit.face, hit.point, eye.distanceTo(hit.point), false);
            }
        }
        // Fallback: aim at exposed faces + corners of the target's outline box when center is diagonally occluded.
        for (SimFace face : SimFace.values()) {
            if (!world.isPassable(targetPos.relative(face))) {
                continue;
            }
            double fx = face.stepX() < 0 ? targetPos.x() + tBox.minX + 0.02
                    : face.stepX() > 0 ? targetPos.x() + tBox.maxX - 0.02 : cx;
            double fy = face.stepY() < 0 ? targetPos.y() + tBox.minY + 0.02
                    : face.stepY() > 0 ? targetPos.y() + tBox.maxY - 0.02 : cy;
            double fz = face.stepZ() < 0 ? targetPos.z() + tBox.minZ + 0.02
                    : face.stepZ() > 0 ? targetPos.z() + tBox.maxZ - 0.02 : cz;
            double halfX = (tBox.maxX - tBox.minX) * 0.42;
            double halfY = (tBox.maxY - tBox.minY) * 0.42;
            double halfZ = (tBox.maxZ - tBox.minZ) * 0.42;
            SimVec3[] endpoints = face.stepY() == 0
                    ? new SimVec3[]{
                            new SimVec3(fx, fy, fz),
                            new SimVec3(fx, fy + halfY, fz),
                            new SimVec3(fx, fy - halfY, fz),
                            new SimVec3(fx + (face.stepX() == 0 ? halfX : 0.0), fy, fz + (face.stepZ() == 0 ? halfZ : 0.0)),
                            new SimVec3(fx - (face.stepX() == 0 ? halfX : 0.0), fy, fz - (face.stepZ() == 0 ? halfZ : 0.0))
                    }
                    : new SimVec3[]{
                            new SimVec3(fx, fy, fz),
                            new SimVec3(fx + halfX, fy, fz),
                            new SimVec3(fx - halfX, fy, fz),
                            new SimVec3(fx, fy, fz + halfZ),
                            new SimVec3(fx, fy, fz - halfZ)
                    };
            for (SimVec3 endpoint : endpoints) {
                if (eye.distanceToSqr(endpoint) > REACH_SQR + 1.0) {
                    continue;
                }
                RayHit hit = raycastFirstBlock(world, eye, endpoint, targetPos);
                if (hit != null && hit.pos.equals(targetPos) && eye.distanceToSqr(hit.point) <= REACH_SQR) {
                    return new AimHit(stanceFeet, targetPos, hit.face, hit.point, eye.distanceTo(hit.point), false);
                }
            }
        }
        return null;
    }

    private record OutlineBox(double minX, double minY, double minZ, double maxX, double maxY, double maxZ) {
        static final OutlineBox FULL = new OutlineBox(0.0, 0.0, 0.0, 1.0, 1.0, 1.0);
        static final OutlineBox BOTTOM_SLAB = new OutlineBox(0.0, 0.0, 0.0, 1.0, 0.5, 1.0);
        static final OutlineBox TOP_SLAB = new OutlineBox(0.0, 0.5, 0.0, 1.0, 1.0, 1.0);
        static final OutlineBox CARPET = new OutlineBox(0.0, 0.0, 0.0, 1.0, 0.0625, 1.0);
        static final OutlineBox TORCH = new OutlineBox(0.375, 0.0, 0.375, 0.625, 0.625, 0.625);
        static final OutlineBox LANTERN_FLOOR = new OutlineBox(0.3125, 0.0, 0.3125, 0.6875, 0.5625, 0.6875);
        static final OutlineBox LANTERN_HANGING = new OutlineBox(0.3125, 0.0625, 0.3125, 0.6875, 0.625, 0.6875);
        static final OutlineBox FLOWER_POT = new OutlineBox(0.3125, 0.0, 0.3125, 0.6875, 0.375, 0.6875);
        static final OutlineBox SMALL_CENTER = new OutlineBox(0.3125, 0.25, 0.3125, 0.6875, 0.75, 0.6875);
    }

    private static final OutlineBox[][] STAIR_OUTLINES = buildStairOutlines();

    private static OutlineBox[][] buildStairOutlines() {
        OutlineBox[][] table = new OutlineBox[2 * 4 * 5][];
        for (int half = 0; half < 2; half++) {
            boolean top = half == 1;
            OutlineBox base = top ? OutlineBox.TOP_SLAB : OutlineBox.BOTTOM_SLAB;
            double y0 = top ? 0.0 : 0.5;
            double y1 = top ? 0.5 : 1.0;

            OutlineBox nw = new OutlineBox(0.0, y0, 0.0, 0.5, y1, 0.5);
            OutlineBox ne = new OutlineBox(0.5, y0, 0.0, 1.0, y1, 0.5);
            OutlineBox sw = new OutlineBox(0.0, y0, 0.5, 0.5, y1, 1.0);
            OutlineBox se = new OutlineBox(0.5, y0, 0.5, 1.0, y1, 1.0);

            OutlineBox northHalf = new OutlineBox(0.0, y0, 0.0, 1.0, y1, 0.5);
            OutlineBox southHalf = new OutlineBox(0.0, y0, 0.5, 1.0, y1, 1.0);
            OutlineBox westHalf  = new OutlineBox(0.0, y0, 0.0, 0.5, y1, 1.0);
            OutlineBox eastHalf  = new OutlineBox(0.5, y0, 0.0, 1.0, y1, 1.0);

            int hOff = half * 20;
            // NORTH (facingIdx = 0)
            table[hOff + 0] = new OutlineBox[]{base, northHalf};
            table[hOff + 1] = new OutlineBox[]{base, nw};
            table[hOff + 2] = new OutlineBox[]{base, ne};
            table[hOff + 3] = new OutlineBox[]{base, northHalf, sw};
            table[hOff + 4] = new OutlineBox[]{base, northHalf, se};
            // SOUTH (facingIdx = 1)
            table[hOff + 5] = new OutlineBox[]{base, southHalf};
            table[hOff + 6] = new OutlineBox[]{base, se};
            table[hOff + 7] = new OutlineBox[]{base, sw};
            table[hOff + 8] = new OutlineBox[]{base, southHalf, ne};
            table[hOff + 9] = new OutlineBox[]{base, southHalf, nw};
            // WEST (facingIdx = 2)
            table[hOff + 10] = new OutlineBox[]{base, westHalf};
            table[hOff + 11] = new OutlineBox[]{base, sw};
            table[hOff + 12] = new OutlineBox[]{base, nw};
            table[hOff + 13] = new OutlineBox[]{base, westHalf, se};
            table[hOff + 14] = new OutlineBox[]{base, westHalf, ne};
            // EAST (facingIdx = 3)
            table[hOff + 15] = new OutlineBox[]{base, eastHalf};
            table[hOff + 16] = new OutlineBox[]{base, ne};
            table[hOff + 17] = new OutlineBox[]{base, se};
            table[hOff + 18] = new OutlineBox[]{base, eastHalf, nw};
            table[hOff + 19] = new OutlineBox[]{base, eastHalf, sw};
        }
        return table;
    }

    private static OutlineBox[] stairOutlineBoxes(SimBlockState state) {
        int halfIdx = "top".equals(state.properties().get("half")) ? 1 : 0;
        String facing = state.properties().getOrDefault("facing", "north");
        int facingIdx = switch (facing) {
            case "south" -> 1;
            case "west" -> 2;
            case "east" -> 3;
            default -> 0;
        };
        String shape = state.properties().getOrDefault("shape", "straight");
        int shapeIdx = switch (shape) {
            case "outer_left" -> 1;
            case "outer_right" -> 2;
            case "inner_left" -> 3;
            case "inner_right" -> 4;
            default -> 0;
        };
        return STAIR_OUTLINES[halfIdx * 20 + facingIdx * 5 + shapeIdx];
    }

    private static OutlineBox outlineBox(SimBlockState state) {
        if (state == null || state.isAir()) {
            return OutlineBox.FULL;
        }
        if (state.isBottomSlab()) {
            return OutlineBox.BOTTOM_SLAB;
        }
        if (state.isTopSlab()) {
            return OutlineBox.TOP_SLAB;
        }
        String p = lowerAscii(state.path());
        if (state.isCarpet() || p.endsWith("_pressure_plate")) {
            return OutlineBox.CARPET;
        }
        if ("torch".equals(p) || "soul_torch".equals(p) || "redstone_torch".equals(p)) {
            return OutlineBox.TORCH;
        }
        if (state.isLantern()) {
            return "true".equals(state.properties().get("hanging"))
                    ? OutlineBox.LANTERN_HANGING : OutlineBox.LANTERN_FLOOR;
        }
        if (state.isFlowerPotOrPotted()) {
            return OutlineBox.FLOWER_POT;
        }
        if (state.isDoor()) {
            SimFace facing = SimFace.byName(state.properties().getOrDefault("facing", "north"));
            boolean open = "true".equals(state.properties().get("open"));
            boolean rightHinge = "right".equals(state.properties().get("hinge"));
            SimFace occupiedEdge;
            if (facing == null || !facing.isHorizontal()) {
                occupiedEdge = SimFace.SOUTH;
            } else if (!open) {
                occupiedEdge = facing.opposite();
            } else {
                occupiedEdge = rightHinge ? rotateClockwise(facing) : rotateCounterClockwise(facing);
            }
            return switch (occupiedEdge) {
                case NORTH -> new OutlineBox(0.0, 0.0, 0.0, 1.0, 1.0, 0.1875);
                case SOUTH -> new OutlineBox(0.0, 0.0, 0.8125, 1.0, 1.0, 1.0);
                case WEST -> new OutlineBox(0.0, 0.0, 0.0, 0.1875, 1.0, 1.0);
                case EAST -> new OutlineBox(0.8125, 0.0, 0.0, 1.0, 1.0, 1.0);
                default -> OutlineBox.FULL;
            };
        }
        if (state.isTrapdoor()) {
            if ("true".equals(state.properties().get("open"))) {
                SimFace facing = SimFace.byName(state.properties().getOrDefault("facing", "north"));
                if (facing != null && facing.isHorizontal()) {
                    return switch (facing.opposite()) {
                        case NORTH -> new OutlineBox(0.0, 0.0, 0.0, 1.0, 1.0, 0.1875);
                        case SOUTH -> new OutlineBox(0.0, 0.0, 0.8125, 1.0, 1.0, 1.0);
                        case WEST -> new OutlineBox(0.0, 0.0, 0.0, 0.1875, 1.0, 1.0);
                        case EAST -> new OutlineBox(0.8125, 0.0, 0.0, 1.0, 1.0, 1.0);
                        default -> OutlineBox.FULL;
                    };
                }
            }
            return "top".equals(state.properties().get("half"))
                    ? new OutlineBox(0.0, 0.8125, 0.0, 1.0, 1.0, 1.0)
                    : new OutlineBox(0.0, 0.0, 0.0, 1.0, 0.1875, 1.0);
        }
        if (state.isPassable()) {
            return OutlineBox.SMALL_CENTER;
        }
        double colMax = state.collisionMaxY();
        if (colMax > 0.0 && colMax < 1.0) {
            return new OutlineBox(0.0, state.collisionMinY(), 0.0, 1.0, colMax, 1.0);
        }
        return OutlineBox.FULL;
    }

    private record RayHit(SimPos pos, SimFace face, SimVec3 point, double t) {}

    private static SimVec3 clipToBlockFace(VoxelWorldView world, SimVec3 eye, SimVec3 targetPoint,
                                           SimPos expectedPos, SimFace expectedFace) {
        RayHit hit = raycastFirstBlock(world, eye, targetPoint, null);
        if (hit != null && hit.pos.equals(expectedPos) && hit.face == expectedFace
                && eye.distanceToSqr(hit.point) <= REACH_SQR) {
            return hit.point;
        }
        return null;
    }

    private static RayHit raycastFirstBlock(VoxelWorldView world, SimVec3 start, SimVec3 end, SimPos breakTarget) {
        double sx = start.x();
        double sy = start.y();
        double sz = start.z();
        double dx = end.x() - sx;
        double dy = end.y() - sy;
        double dz = end.z() - sz;

        int vx = (int) Math.floor(sx);
        int vy = (int) Math.floor(sy);
        int vz = (int) Math.floor(sz);
        int endX = (int) Math.floor(end.x());
        int endY = (int) Math.floor(end.y());
        int endZ = (int) Math.floor(end.z());

        int minX = Math.min(vx, endX);
        int maxX = Math.max(vx, endX);
        int minY = Math.min(vy, endY);
        int maxY = Math.max(vy, endY);
        int minZ = Math.min(vz, endZ);
        int maxZ = Math.max(vz, endZ);

        int stepX = dx > 0.0 ? 1 : (dx < 0.0 ? -1 : 0);
        int stepY = dy > 0.0 ? 1 : (dy < 0.0 ? -1 : 0);
        int stepZ = dz > 0.0 ? 1 : (dz < 0.0 ? -1 : 0);
        double invDx = stepX != 0 ? 1.0 / dx : 0.0;
        double invDy = stepY != 0 ? 1.0 / dy : 0.0;
        double invDz = stepZ != 0 ? 1.0 / dz : 0.0;
        double tDeltaX = stepX != 0 ? Math.abs(invDx) : Double.POSITIVE_INFINITY;
        double tDeltaY = stepY != 0 ? Math.abs(invDy) : Double.POSITIVE_INFINITY;
        double tDeltaZ = stepZ != 0 ? Math.abs(invDz) : Double.POSITIVE_INFINITY;
        double tMaxX = stepX > 0 ? ((vx + 1.0) - sx) * invDx : (stepX < 0 ? (vx - sx) * invDx : Double.POSITIVE_INFINITY);
        double tMaxY = stepY > 0 ? ((vy + 1.0) - sy) * invDy : (stepY < 0 ? (vy - sy) * invDy : Double.POSITIVE_INFINITY);
        double tMaxZ = stepZ > 0 ? ((vz + 1.0) - sz) * invDz : (stepZ < 0 ? (vz - sz) * invDz : Double.POSITIVE_INFINITY);

        RayHit best = null;
        int maxSteps = (maxX - minX) + (maxY - minY) + (maxZ - minZ) + 2;
        for (int iter = 0; iter < maxSteps; iter++) {
            best = testRaycastVoxel(world, vx, vy, vz, start, dx, dy, dz, breakTarget, best);

            double tNext = Math.min(tMaxX, Math.min(tMaxY, tMaxZ));
            if (tNext > 1.0 + 1e-9 || (best != null && tNext > best.t + 1e-9)) {
                break;
            }

            boolean advX = stepX != 0 && tMaxX <= tNext + 1e-9;
            boolean advY = stepY != 0 && tMaxY <= tNext + 1e-9;
            boolean advZ = stepZ != 0 && tMaxZ <= tNext + 1e-9;
            int tied = (advX ? 1 : 0) + (advY ? 1 : 0) + (advZ ? 1 : 0);
            if (tied == 1) {
                if (advX) {
                    vx += stepX;
                    tMaxX += tDeltaX;
                } else if (advY) {
                    vy += stepY;
                    tMaxY += tDeltaY;
                } else {
                    vz += stepZ;
                    tMaxZ += tDeltaZ;
                }
            } else {
                // Exact voxel-edge / corner tie: test all intermediate edge-adjacent voxels within segment bounds.
                int nx = advX ? vx + stepX : vx;
                int ny = advY ? vy + stepY : vy;
                int nz = advZ ? vz + stepZ : vz;
                if (advX && nx >= minX && nx <= maxX) {
                    best = testRaycastVoxel(world, nx, vy, vz, start, dx, dy, dz, breakTarget, best);
                }
                if (advY && ny >= minY && ny <= maxY) {
                    best = testRaycastVoxel(world, vx, ny, vz, start, dx, dy, dz, breakTarget, best);
                }
                if (advZ && nz >= minZ && nz <= maxZ) {
                    best = testRaycastVoxel(world, vx, vy, nz, start, dx, dy, dz, breakTarget, best);
                }
                if (tied == 3) {
                    if (nx >= minX && nx <= maxX && ny >= minY && ny <= maxY) {
                        best = testRaycastVoxel(world, nx, ny, vz, start, dx, dy, dz, breakTarget, best);
                    }
                    if (nx >= minX && nx <= maxX && nz >= minZ && nz <= maxZ) {
                        best = testRaycastVoxel(world, nx, vy, nz, start, dx, dy, dz, breakTarget, best);
                    }
                    if (ny >= minY && ny <= maxY && nz >= minZ && nz <= maxZ) {
                        best = testRaycastVoxel(world, vx, ny, nz, start, dx, dy, dz, breakTarget, best);
                    }
                }
                if (advX) {
                    vx = nx;
                    tMaxX += tDeltaX;
                }
                if (advY) {
                    vy = ny;
                    tMaxY += tDeltaY;
                }
                if (advZ) {
                    vz = nz;
                    tMaxZ += tDeltaZ;
                }
            }

            if (vx < minX || vx > maxX || vy < minY || vy > maxY || vz < minZ || vz > maxZ) {
                break;
            }
        }
        return best;
    }

    private static RayHit testRaycastVoxel(VoxelWorldView world, int x, int y, int z,
                                           SimVec3 start, double dx, double dy, double dz,
                                           SimPos breakTarget, RayHit best) {
        if (!world.inBounds(x, y, z)) {
            return best;
        }
        SimBlockState state = world.getBlock(x, y, z);
        if (state.isAir() || state.isLiquid()) {
            return best;
        }
        boolean isBreakTarget = breakTarget != null
                && breakTarget.x() == x && breakTarget.y() == y && breakTarget.z() == z;
        if (state.isReplaceableGroundCover() && !isBreakTarget) {
            return best;
        }
        if (state.isStair()) {
            OutlineBox[] boxes = stairOutlineBoxes(state);
            for (OutlineBox box : boxes) {
                best = intersectSegmentAabb(x, y, z, start, dx, dy, dz,
                        x + box.minX, y + box.minY, z + box.minZ,
                        x + box.maxX, y + box.maxY, z + box.maxZ, best);
            }
            return best;
        }
        OutlineBox box = state.isReplaceableGroundCover() ? OutlineBox.FULL : outlineBox(state);
        return intersectSegmentAabb(x, y, z, start, dx, dy, dz,
                x + box.minX, y + box.minY, z + box.minZ,
                x + box.maxX, y + box.maxY, z + box.maxZ, best);
    }

    private static boolean comesBeforeInVoxelOrder(int x, int y, int z, SimPos other) {
        if (y != other.y()) {
            return y < other.y();
        }
        if (z != other.z()) {
            return z < other.z();
        }
        return x < other.x();
    }

    private static RayHit intersectSegmentAabb(int x, int y, int z, SimVec3 start, double dx, double dy, double dz,
                                               double minX, double minY, double minZ,
                                               double maxX, double maxY, double maxZ, RayHit best) {
        double tMin = 0.0;
        double tMax = 1.0;
        SimFace hitFace = SimFace.UP;

        if (Math.abs(dx) < 1e-9) {
            if (start.x() < minX || start.x() > maxX) {
                return best;
            }
        } else {
            double inv = 1.0 / dx;
            double t1 = (minX - start.x()) * inv;
            double t2 = (maxX - start.x()) * inv;
            SimFace f1 = SimFace.WEST;
            SimFace f2 = SimFace.EAST;
            if (t1 > t2) {
                double tmp = t1;
                t1 = t2;
                t2 = tmp;
                f1 = f2;
            }
            if (t1 > tMin) {
                tMin = t1;
                hitFace = f1;
            }
            tMax = Math.min(tMax, t2);
            if (tMin > tMax) {
                return best;
            }
        }

        if (Math.abs(dy) < 1e-9) {
            if (start.y() < minY || start.y() > maxY) {
                return best;
            }
        } else {
            double inv = 1.0 / dy;
            double t1 = (minY - start.y()) * inv;
            double t2 = (maxY - start.y()) * inv;
            SimFace f1 = SimFace.DOWN;
            SimFace f2 = SimFace.UP;
            if (t1 > t2) {
                double tmp = t1;
                t1 = t2;
                t2 = tmp;
                f1 = f2;
            }
            if (t1 > tMin) {
                tMin = t1;
                hitFace = f1;
            }
            tMax = Math.min(tMax, t2);
            if (tMin > tMax) {
                return best;
            }
        }

        if (Math.abs(dz) < 1e-9) {
            if (start.z() < minZ || start.z() > maxZ) {
                return best;
            }
        } else {
            double inv = 1.0 / dz;
            double t1 = (minZ - start.z()) * inv;
            double t2 = (maxZ - start.z()) * inv;
            SimFace f1 = SimFace.NORTH;
            SimFace f2 = SimFace.SOUTH;
            if (t1 > t2) {
                double tmp = t1;
                t1 = t2;
                t2 = tmp;
                f1 = f2;
            }
            if (t1 > tMin) {
                tMin = t1;
                hitFace = f1;
            }
            tMax = Math.min(tMax, t2);
            if (tMin > tMax) {
                return best;
            }
        }

        if (tMin <= 1e-7) {
            if (start.x() >= minX && start.x() <= maxX
                    && start.y() >= minY && start.y() <= maxY
                    && start.z() >= minZ && start.z() <= maxZ) {
                if (best != null && (0.0 > best.t + 1e-12
                        || (Math.abs(best.t) <= 1e-12 && !comesBeforeInVoxelOrder(x, y, z, best.pos)))) {
                    return best;
                }
                return new RayHit(new SimPos(x, y, z), SimFace.UP, start, 0.0);
            }
            return best;
        }
        if (best != null && (tMin > best.t + 1e-12
                || (Math.abs(tMin - best.t) <= 1e-12 && !comesBeforeInVoxelOrder(x, y, z, best.pos)))) {
            return best;
        }
        SimVec3 hitPoint = new SimVec3(start.x() + dx * tMin, start.y() + dy * tMin, start.z() + dz * tMin);
        return new RayHit(new SimPos(x, y, z), hitFace, hitPoint, tMin);
    }
}
