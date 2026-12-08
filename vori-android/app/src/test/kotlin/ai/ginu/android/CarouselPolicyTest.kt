package ai.ginu.android

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class CarouselPolicyTest {
    @Test fun nextWrapsAtTheEnd() {
        assertEquals(1, CarouselPolicy.next(0, 4))
        assertEquals(0, CarouselPolicy.next(3, 4))
    }

    @Test fun previousWrapsAtTheStart() {
        assertEquals(3, CarouselPolicy.previous(0, 4))
        assertEquals(1, CarouselPolicy.previous(2, 4))
    }

    @Test fun emptyCarouselStaysAtZero() {
        assertEquals(0, CarouselPolicy.next(0, 0))
        assertEquals(0, CarouselPolicy.previous(0, 0))
    }

    @Test fun removeAnimationsStopsTheAutoAdvance() {
        assertTrue(CarouselPolicy.autoAdvances(1f, touchExploration = false))
        assertFalse(CarouselPolicy.autoAdvances(0f, touchExploration = false))
    }

    @Test fun screenReaderKeepsThePace() {
        assertFalse(CarouselPolicy.autoAdvances(1f, touchExploration = true))
    }

    @Test fun fadeIsInstantWithoutAnimations() {
        assertEquals(0L, CarouselPolicy.fadeMillis(CarouselPolicy.AUTO_FADE_MS, 0f))
        assertEquals(CarouselPolicy.AUTO_FADE_MS, CarouselPolicy.fadeMillis(CarouselPolicy.AUTO_FADE_MS, 1f))
        assertEquals(CarouselPolicy.AUTO_FADE_MS, CarouselPolicy.fadeMillis(CarouselPolicy.AUTO_FADE_MS, 0.5f))
    }

    @Test fun swipeNeedsDistanceAndHorizontalDominance() {
        assertTrue(CarouselPolicy.isSwipe(-120f, 20f, 100f))
        assertFalse(CarouselPolicy.isSwipe(-60f, 5f, 100f))
        assertFalse(CarouselPolicy.isSwipe(120f, 200f, 100f))
    }
}
