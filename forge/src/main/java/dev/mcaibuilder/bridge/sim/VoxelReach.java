package dev.mcaibuilder.bridge.sim;

import java.util.ArrayList;
import java.util.Comparator;
import java.util.List;

/**
 * Pure stance enumeration, 3D ray-outline line-of-sight clipping, and support-face selection
 * matching {@code FakePlayersWorker} reach (4.5 blocks) and eye height (1.62 blocks).
 */
public final class VoxelReach {
    public static final double REACH = 4.5;
    public static final double REACH_SQR = REACH * REACH;
    public static final int STANCE_RADIUS = 4;
    public static final double EYE_HEIGHT = 1.62;
    public static final double CRAWL_EYE_HEIGHT = 0.40;
    public static final double ACTOR_HALF_WIDTH = 0.3;
    public static final double ACTOR_HEIGHT = 1.8;
    public static final double CRAWL_ACTOR_HEIGHT = 0.6;

    private static final SimFace[] FACES = {
            SimFace.UP, SimFace.NORTH, SimFace.SOUTH, SimFace.WEST, SimFace.EAST, SimFace.DOWN
    };
    private static final double[] HORIZONTAL_OFFSETS = {0.0, -0.25, 0.25};
    private static final double[] SINGLE_OFFSET = {0.0};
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

    public static List<SimPos> candidateCrawlStances(VoxelWorldView world, SimPos targetPos,
                                                     SimVec3 currentPos, int above) {
        List<SimPos> list = new ArrayList<>(128);
        int minX = targetPos.x() - STANCE_RADIUS;
        int maxX = targetPos.x() + STANCE_RADIUS;
        int minY = targetPos.y() - 2;
        int maxY = targetPos.y() + above;
        int minZ = targetPos.z() - STANCE_RADIUS;
        int maxZ = targetPos.z() + STANCE_RADIUS;

        for (int y = minY; y <= maxY; y++) {
            for (int z = minZ; z <= maxZ; z++) {
                for (int x = minX; x <= maxX; x++) {
                    SimPos pos = new SimPos(x, y, z);
                    if (pos.equals(targetPos) || !world.canOccupy(pos)) {
                        continue;
                    }
                    if (world.canStand(pos) && pos.above().equals(targetPos)) {
                        continue;
                    }
                    list.add(pos);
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
        return intersectsActorAtHeight(world, stanceFeet, blockPos, ACTOR_HEIGHT);
    }

    private static boolean intersectsActorAtHeight(VoxelWorldView world, SimPos stanceFeet,
                                                   SimPos blockPos, double actorHeight) {
        double sx = stanceFeet.x() + 0.5;
        double sy = world.standY(stanceFeet);
        double sz = stanceFeet.z() + 0.5;
        double minAx = sx - ACTOR_HALF_WIDTH + 1e-4;
        double maxAx = sx + ACTOR_HALF_WIDTH - 1e-4;
        double minAy = sy + 1e-4;
        double maxAy = sy + actorHeight - 1e-4;
        double minAz = sz - ACTOR_HALF_WIDTH + 1e-4;
        double maxAz = sz + ACTOR_HALF_WIDTH - 1e-4;

        return maxAx > blockPos.x() && minAx < blockPos.x() + 1.0
                && maxAy > blockPos.y() && minAy < blockPos.y() + 1.0
                && maxAz > blockPos.z() && minAz < blockPos.z() + 1.0;
    }

    public static SimPos requiredLightAttachment(SimPos targetPos, SimBlockState state) {
        String p = state.path();
        if ("wall_torch".equals(p) || "soul_wall_torch".equals(p)) {
            String facing = state.properties().getOrDefault("facing", "north");
            SimFace dir = SimFace.byName(facing);
            return dir != null ? targetPos.relative(dir.opposite()) : targetPos.below();
        }
        if ("true".equals(state.properties().get("hanging"))) {
            return targetPos.above();
        }
        return targetPos.below();
    }

    public static AimHit choosePlacementAim(VoxelWorldView world, SimPos targetPos, SimBlockState desired,
                                            boolean replica, SimPos stanceFeet) {
        if (intersectsActorAt(world, stanceFeet, targetPos)) {
            return null;
        }
        if (desired.isPairedLower() && intersectsActorAt(world, stanceFeet, targetPos.above())) {
            return null;
        }
        if (desired.isPairedLower()) {
            SimPos below = targetPos.below();
            if (!world.inBounds(below) || !world.getBlock(below).isFaceSturdy(SimFace.UP)) {
                return null;
            }
            if (!world.canBuildAt(targetPos.above()) || !world.getBlock(targetPos.above()).isAir()) {
                return null;
            }
        }
        if (wouldEntombStance(world, stanceFeet, targetPos, desired)) {
            return null;
        }

        SimVec3 eye = world.standPoint(stanceFeet).add(0.0, EYE_HEIGHT, 0.0);
        double cdx = eye.x() - (targetPos.x() + 0.5);
        double cdy = eye.y() - (targetPos.y() + 0.5);
        double cdz = eye.z() - (targetPos.z() + 0.5);
        if (cdx * cdx + cdy * cdy + cdz * cdz > 38.0) {
            return null;
        }
        SimPos lightAnchor = desired.isLight() ? requiredLightAttachment(targetPos, desired) : null;

        for (SimFace face : FACES) {
            SimPos clicked = targetPos.relative(face.opposite());
            if (lightAnchor != null && !clicked.equals(lightAnchor)) {
                continue;
            }
            if (!world.inBounds(clicked) || world.isProtectedFacility(clicked)) {
                continue;
            }
            SimBlockState support = world.getBlock(clicked);
            if (!support.canClickForSupport()) {
                continue;
            }
            if (desired.isLight() && !support.isFaceSturdy(face) && !"lantern".equals(desired.path())) {
                continue;
            }

            double[] heights = face.isHorizontal() ? HORIZONTAL_OFFSETS : SINGLE_OFFSET;
            for (double h : heights) {
                SimVec3 facePoint = new SimVec3(
                        clicked.x() + 0.5 + face.stepX() * 0.499,
                        clicked.y() + 0.5 + face.stepY() * 0.499 + h,
                        clicked.z() + 0.5 + face.stepZ() * 0.499
                );
                double distSqr = eye.distanceToSqr(facePoint);
                if (distSqr > REACH_SQR) {
                    continue;
                }
                SimVec3 hitPoint = clipToBlockFace(world, eye, facePoint, clicked, face);
                if (hitPoint != null) {
                    boolean sneak = SimSneakRule.shouldSneak(support, replica);
                    return new AimHit(stanceFeet, clicked, face, hitPoint, eye.distanceTo(hitPoint), sneak);
                }
            }
        }
        return null;
    }

    public static AimHit chooseCrawlPlacementAim(VoxelWorldView world, SimPos targetPos, SimBlockState desired,
                                                 boolean replica, SimPos stanceFeet) {
        double height = world.actorHeightAt(stanceFeet);
        if (intersectsActorAtHeight(world, stanceFeet, targetPos, height)) {
            return null;
        }
        if (desired.isPairedLower() && intersectsActorAtHeight(world, stanceFeet, targetPos.above(), height)) {
            return null;
        }
        if (desired.isPairedLower()) {
            SimPos below = targetPos.below();
            if (!world.inBounds(below) || !world.getBlock(below).isFaceSturdy(SimFace.UP)) {
                return null;
            }
            if (!world.canBuildAt(targetPos.above()) || !world.getBlock(targetPos.above()).isAir()) {
                return null;
            }
        }
        if (!desired.isPassable() && !desired.isHandOpenableDoor()
                && countCrawlHorizontalExits(world, stanceFeet, null, null) > 0
                && countCrawlHorizontalExits(world, stanceFeet, targetPos, desired) == 0) {
            return null;
        }

        SimVec3 eye = world.standPoint(stanceFeet).add(0.0, world.eyeHeightAt(stanceFeet), 0.0);
        double cdx = eye.x() - (targetPos.x() + 0.5);
        double cdy = eye.y() - (targetPos.y() + 0.5);
        double cdz = eye.z() - (targetPos.z() + 0.5);
        if (cdx * cdx + cdy * cdy + cdz * cdz > 38.0) {
            return null;
        }
        SimPos lightAnchor = desired.isLight() ? requiredLightAttachment(targetPos, desired) : null;

        for (SimFace face : FACES) {
            SimPos clicked = targetPos.relative(face.opposite());
            if (lightAnchor != null && !clicked.equals(lightAnchor)) {
                continue;
            }
            if (!world.inBounds(clicked) || world.isProtectedFacility(clicked)) {
                continue;
            }
            SimBlockState support = world.getBlock(clicked);
            if (!support.canClickForSupport()) {
                continue;
            }
            if (desired.isLight() && !support.isFaceSturdy(face) && !"lantern".equals(desired.path())) {
                continue;
            }
            double[] heights = face.isHorizontal() ? HORIZONTAL_OFFSETS : SINGLE_OFFSET;
            for (double h : heights) {
                SimVec3 facePoint = new SimVec3(
                        clicked.x() + 0.5 + face.stepX() * 0.499,
                        clicked.y() + 0.5 + face.stepY() * 0.499 + h,
                        clicked.z() + 0.5 + face.stepZ() * 0.499
                );
                if (eye.distanceToSqr(facePoint) > REACH_SQR) {
                    continue;
                }
                SimVec3 hitPoint = clipToBlockFace(world, eye, facePoint, clicked, face);
                if (hitPoint != null) {
                    boolean sneak = SimSneakRule.shouldSneak(support, replica);
                    return new AimHit(stanceFeet, clicked, face, hitPoint, eye.distanceTo(hitPoint), sneak);
                }
            }
        }
        return null;
    }

    private static int countCrawlHorizontalExits(VoxelWorldView world, SimPos from,
                                                 SimPos placedPos, SimBlockState placedState) {
        int count = 0;
        double fromStandY = standYWith(world, from, placedPos, placedState);
        for (SimFace dir : SimFace.HORIZONTAL) {
            SimPos flat = new SimPos(from.x() + dir.stepX(), from.y(), from.z() + dir.stepZ());
            if (world.canTravelAt(flat) && world.inBounds(flat.below())
                    && world.hasWalkableFloor(blockWith(world, flat.below(), placedPos, placedState))
                    && isTraversableWith(world, flat, placedPos, placedState)) {
                double rise = standYWith(world, flat, placedPos, placedState) - fromStandY;
                if (rise <= 0.501 && rise >= -1.001) {
                    count++;
                }
            }
        }
        return count;
    }

    private static boolean wouldEntombStance(VoxelWorldView world,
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
        if (forbidUnderfoot && targetPos.equals(stanceFeet.below())) {
            return null;
        }
        SimVec3 eye = world.standPoint(stanceFeet).add(0.0, EYE_HEIGHT, 0.0);
        for (double offset : BREAK_OFFSETS) {
            SimVec3 endpoint = new SimVec3(targetPos.x() + 0.5, targetPos.y() + 0.5 + offset, targetPos.z() + 0.5);
            if (eye.distanceToSqr(endpoint) > REACH_SQR + 1.0) {
                continue;
            }
            // Pass targetPos as breakTarget so replaceable ground cover (grass, tall_grass, snow) has its outline hit!
            RayHit hit = raycastFirstBlock(world, eye, endpoint, targetPos);
            if (hit != null && hit.pos.equals(targetPos) && eye.distanceToSqr(hit.point) <= REACH_SQR) {
                return new AimHit(stanceFeet, targetPos, hit.face, hit.point, eye.distanceTo(hit.point), false);
            }
        }
        // Fallback: aim at exposed faces + corners when the voxel center is diagonally occluded by a corner post.
        for (SimFace face : SimFace.values()) {
            if (!world.isPassable(targetPos.relative(face))) {
                continue;
            }
            double fx = targetPos.x() + 0.5 + face.stepX() * 0.48;
            double fy = targetPos.y() + 0.5 + face.stepY() * 0.48;
            double fz = targetPos.z() + 0.5 + face.stepZ() * 0.48;
            SimVec3[] endpoints = face.stepY() == 0
                    ? new SimVec3[]{
                            new SimVec3(fx, fy, fz),
                            new SimVec3(fx, fy + 0.42, fz),
                            new SimVec3(fx, fy - 0.42, fz),
                            new SimVec3(fx + (face.stepX() == 0 ? 0.42 : 0.0), fy, fz + (face.stepZ() == 0 ? 0.42 : 0.0)),
                            new SimVec3(fx - (face.stepX() == 0 ? 0.42 : 0.0), fy, fz - (face.stepZ() == 0 ? 0.42 : 0.0))
                    }
                    : new SimVec3[]{
                            new SimVec3(fx, fy, fz),
                            new SimVec3(fx + 0.44, fy, fz),
                            new SimVec3(fx - 0.44, fy, fz),
                            new SimVec3(fx, fy, fz + 0.44),
                            new SimVec3(fx, fy, fz - 0.44)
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
        int minX = (int) Math.floor(Math.min(start.x(), end.x()));
        int maxX = (int) Math.floor(Math.max(start.x(), end.x()));
        int minY = (int) Math.floor(Math.min(start.y(), end.y()));
        int maxY = (int) Math.floor(Math.max(start.y(), end.y()));
        int minZ = (int) Math.floor(Math.min(start.z(), end.z()));
        int maxZ = (int) Math.floor(Math.max(start.z(), end.z()));

        double dx = end.x() - start.x();
        double dy = end.y() - start.y();
        double dz = end.z() - start.z();

        RayHit best = null;

        for (int y = minY; y <= maxY; y++) {
            for (int z = minZ; z <= maxZ; z++) {
                for (int x = minX; x <= maxX; x++) {
                    if (!world.inBounds(x, y, z)) {
                        continue;
                    }
                    SimBlockState state = world.getBlock(x, y, z);
                    if (state.isAir() || state.isLiquid()) {
                        continue;
                    }
                    boolean isBreakTarget = breakTarget != null
                            && breakTarget.x() == x && breakTarget.y() == y && breakTarget.z() == z;
                    if (state.isReplaceableGroundCover() && !isBreakTarget) {
                        continue;
                    }
                    SimPos pos = new SimPos(x, y, z);
                    double boxMinY = y + outlineMinY(state);
                    double boxMaxY = y + outlineMaxY(state);
                    RayHit hit = intersectSegmentAabb(pos, start, dx, dy, dz,
                            x, boxMinY, z, x + 1.0, boxMaxY, z + 1.0);
                    if (hit != null && (best == null || hit.t < best.t)) {
                        best = hit;
                    }
                }
            }
        }
        return best;
    }

    private static double outlineMinY(SimBlockState state) {
        return state.isTopSlab() ? 0.5 : 0.0;
    }

    private static double outlineMaxY(SimBlockState state) {
        if (state.isBottomSlab()) {
            return 0.5;
        }
        double col = state.collisionMaxY();
        return col > 0.0 ? Math.min(1.0, col) : 1.0;
    }

    private static RayHit intersectSegmentAabb(SimPos pos, SimVec3 start, double dx, double dy, double dz,
                                               double minX, double minY, double minZ,
                                               double maxX, double maxY, double maxZ) {
        double tMin = 0.0;
        double tMax = 1.0;
        SimFace hitFace = SimFace.UP;

        if (Math.abs(dx) < 1e-9) {
            if (start.x() < minX || start.x() > maxX) {
                return null;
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
                return null;
            }
        }

        if (Math.abs(dy) < 1e-9) {
            if (start.y() < minY || start.y() > maxY) {
                return null;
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
                return null;
            }
        }

        if (Math.abs(dz) < 1e-9) {
            if (start.z() < minZ || start.z() > maxZ) {
                return null;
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
                return null;
            }
        }

        if (tMin <= 1e-7) {
            // If eye is right inside a non-solid grass block being broken, allow hitting it directly!
            if (start.x() >= minX && start.x() <= maxX
                    && start.y() >= minY && start.y() <= maxY
                    && start.z() >= minZ && start.z() <= maxZ) {
                return new RayHit(pos, SimFace.UP, start, 0.0);
            }
            return null;
        }
        SimVec3 hitPoint = new SimVec3(start.x() + dx * tMin, start.y() + dy * tMin, start.z() + dz * tMin);
        return new RayHit(pos, hitFace, hitPoint, tMin);
    }
}
