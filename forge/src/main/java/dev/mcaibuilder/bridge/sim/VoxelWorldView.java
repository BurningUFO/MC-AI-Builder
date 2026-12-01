package dev.mcaibuilder.bridge.sim;

/**
 * Pure registry-free 3D grid interface decoupling stance search, raycast support-face selection,
 * 3D voxel A* pathfinding, sneak judgment, and scaffold placement/removal from {@code ServerLevel}.
 */
public interface VoxelWorldView {
    boolean inBounds(SimPos pos);

    default boolean inBounds(int x, int y, int z) {
        return inBounds(new SimPos(x, y, z));
    }

    boolean canTravelAt(SimPos pos);

    boolean canBuildAt(SimPos pos);

    SimBlockState getBlock(SimPos pos);

    default SimBlockState getBlock(int x, int y, int z) {
        return getBlock(new SimPos(x, y, z));
    }

    boolean isProtectedFacility(SimPos pos);

    default boolean isPassable(SimPos pos) {
        if (!inBounds(pos)) {
            return false;
        }
        SimBlockState state = getBlock(pos);
        return !state.isLiquid() && !state.isHazard() && state.isPassable();
    }

    default boolean isTraversableFoot(SimPos pos) {
        if (!inBounds(pos)) {
            return false;
        }
        SimBlockState state = getBlock(pos);
        if (state.isLiquid() || state.isHazard()) {
            return false;
        }
        return state.isPassable() || state.isHandOpenableDoor();
    }

    default boolean hasWalkableFloor(SimBlockState ground) {
        if (ground == null || ground.isAir() || ground.isLiquid() || ground.isHazard() || ground.isPassable()) {
            return false;
        }
        double maxY = ground.collisionMaxY();
        return ground.isFaceSturdy(SimFace.UP)
                || ground.hasStepTread()
                || maxY == 0.5
                || (maxY >= 0.875 && maxY <= 1.0);
    }

    default boolean canStand(SimPos feet) {
        if (!canTravelAt(feet) || !canTravelAt(feet.above()) || !inBounds(feet.below())) {
            return false;
        }
        SimBlockState ground = getBlock(feet.below());
        if (!hasWalkableFloor(ground)) {
            return false;
        }
        return isPassable(feet) && isPassable(feet.above());
    }

    default boolean canTraverse(SimPos feet) {
        if (!canTravelAt(feet) || !canTravelAt(feet.above()) || !inBounds(feet.below())) {
            return false;
        }
        SimBlockState ground = getBlock(feet.below());
        if (!hasWalkableFloor(ground)) {
            return false;
        }
        return isTraversableFoot(feet) && isTraversableFoot(feet.above());
    }

    default boolean canCrawl(SimPos feet) {
        if (!canTravelAt(feet) || !inBounds(feet.below()) || !inBounds(feet.above())) {
            return false;
        }
        if (!hasWalkableFloor(getBlock(feet.below())) || !isPassable(feet)) {
            return false;
        }
        return !isPassable(feet.above());
    }

    default boolean canTraverseCrawl(SimPos feet) {
        if (!canTravelAt(feet) || !inBounds(feet.below())) {
            return false;
        }
        return hasWalkableFloor(getBlock(feet.below())) && isTraversableFoot(feet);
    }

    default boolean canOccupy(SimPos feet) {
        return canStand(feet) || canCrawl(feet);
    }

    default double eyeHeightAt(SimPos feet) {
        return canStand(feet) ? 1.62 : 0.40;
    }

    default double actorHeightAt(SimPos feet) {
        return canStand(feet) ? 1.80 : 0.60;
    }

    default double standY(SimPos feet) {
        SimBlockState ground = getBlock(feet.below());
        double maxY = ground.collisionMaxY();
        double offset = maxY <= 0.0 ? 0.0 : (maxY - 1.0);
        return feet.y() + offset;
    }

    default SimVec3 standPoint(SimPos feet) {
        return new SimVec3(feet.x() + 0.5, standY(feet), feet.z() + 0.5);
    }
}
