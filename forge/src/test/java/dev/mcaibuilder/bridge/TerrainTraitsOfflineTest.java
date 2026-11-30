package dev.mcaibuilder.bridge;

import org.junit.Test;

import static org.junit.Assert.assertEquals;

public class TerrainTraitsOfflineTest {
    @Test
    public void clearanceClassificationRemainsPureAndDeterministicOffline() {
        assertEquals("vegetation", new TerrainTraits(true, false, true, 0, false, false, false, false, false).removalKind());
        assertEquals("vegetation", new TerrainTraits(false, true, true, .1f, false, false, false, false, false).removalKind());
        assertEquals("unknown", new TerrainTraits(true, true, true, 0, true, false, false, false, false).removalKind());
        assertEquals("unknown", new TerrainTraits(true, true, true, 0, false, true, false, false, false).removalKind());
        assertEquals("unknown", new TerrainTraits(false, false, true, 0, false, false, false, false, false).removalKind());
        assertEquals("unknown", new TerrainTraits(true, true, false, 1, false, false, false, false, false).removalKind());
        assertEquals("soil", new TerrainTraits(false, false, false, .5f, false, false, true, false, false).removalKind());
        assertEquals("soil", new TerrainTraits(false, false, false, .6f, false, false, false, true, false).removalKind());
        assertEquals("stone", new TerrainTraits(false, false, false, 1.5f, false, false, false, false, true).removalKind());
        assertEquals("unknown", new TerrainTraits(false, false, false, 1.5f, false, false, false, false, false).removalKind());
        assertEquals("unknown", new TerrainTraits(false, false, false, -1, false, false, true, false, true).removalKind());
    }
}
