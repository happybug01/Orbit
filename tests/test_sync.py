"""Tests de l'alignement son / image (module `orbit.sync`).

Le son et l'image d'un partage viennent du même appareil : leurs estampilles
sont sur l'horloge de l'hôte. Le spectateur apprend le décalage en regardant les
trames, puis pose chaque morceau de son sur l'image correspondante.
"""

from __future__ import annotations

import unittest

from orbit import sync


class ClockTest(unittest.TestCase):
    def test_learning_maps_media_to_local(self):
        clock = sync.Clock()
        for index in range(12):
            clock.observe(100.0 + index, 500.0 + index + 0.02)  # 20 ms de latence
        self.assertTrue(clock.known)
        self.assertAlmostEqual(clock.offset, 400.02, places=2)
        self.assertAlmostEqual(clock.to_local(105.0), 505.02, places=2)
        self.assertAlmostEqual(clock.media_now(505.02), 105.0, places=2)
        self.assertEqual(clock.samples, 12)

    def test_outlier_is_smoothed(self):
        clock = sync.Clock()
        for index in range(10):
            clock.observe(10.0 + index, 20.0 + index + 0.02)
        before = clock.offset
        clock.observe(40.0, 55.0)  # 5 s de retard : mesure aberrante
        self.assertLess(abs(clock.offset - before), 0.6)

    def test_unknown_clock_plays_immediately(self):
        self.assertFalse(sync.Clock().known)
        self.assertEqual(sync.plan(5.0, sync.Clock(), 1.0), ("play", 0.0))


class PlanTest(unittest.TestCase):
    def _clock(self) -> sync.Clock:
        clock = sync.Clock()
        for index in range(8):
            clock.observe(10.0 + index, 20.0 + index)  # offset exact de 10 s
        return clock

    def test_chunk_plays_when_it_falls_due(self):
        clock = self._clock()
        action, delay = sync.plan(10.5, clock, 20.4)  # dû à 20.5 → dans 100 ms
        self.assertEqual(action, "play")
        self.assertAlmostEqual(delay, 0.1, places=3)

    def test_late_chunk_is_dropped(self):
        clock = self._clock()
        action, delay = sync.plan(9.0, clock, 20.4)  # dû à 19.0 → 1,4 s de retard
        self.assertEqual(action, "drop")
        self.assertEqual(delay, 0.0)

    def test_early_chunk_waits(self):
        clock = self._clock()
        action, delay = sync.plan(12.0, clock, 20.0)  # dû à 22.0 → 2 s d'avance
        self.assertEqual(action, "wait")
        self.assertAlmostEqual(delay, sync.MAX_WAIT)

    def test_slightly_late_plays_now(self):
        clock = self._clock()
        action, delay = sync.plan(10.0, clock, 20.2)  # 200 ms de retard toléré
        self.assertEqual(action, "play")
        self.assertEqual(delay, 0.0)

    def test_offset_is_reported_in_milliseconds(self):
        clock = self._clock()
        self.assertAlmostEqual(sync.offset_ms(clock), 10000.0, places=1)
        self.assertEqual(sync.offset_ms(sync.Clock()), 0.0)
