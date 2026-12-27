"""Offline unit tests: python3 -m unittest test_bot -v"""

import time
import unittest

import bot


def cand(**kw):
    base = dict(symbol="SOME_EVENT_NO.POLYMARKET", slug="some-event",
                question="Some event?", bid=0.93, ask=0.94, vol24=80_000,
                liquidity=120_000, ends_at=time.time() + 5 * 86400,
                event_id="evt_1", price_increment=0.001, min_qty=5)
    base.update(kw)
    return bot.Candidate(**base)


class Filters(unittest.TestCase):
    def test_favourite_passes(self):
        self.assertTrue(bot.passes_filters(cand(), time.time()))

    def test_lottery_rejected(self):
        self.assertFalse(bot.passes_filters(cand(bid=0.03, ask=0.04), time.time()))

    def test_near_certain_rejected(self):
        self.assertFalse(bot.passes_filters(cand(bid=0.995, ask=0.997), time.time()))

    def test_wide_spread_rejected(self):
        self.assertFalse(bot.passes_filters(cand(bid=0.88, ask=0.94), time.time()))

    def test_bitcoin_ladder_rejected(self):
        c = cand(symbol="BITCOIN_REACH_60000_NO.POLYMARKET")
        self.assertFalse(bot.passes_filters(c, time.time()))

    def test_illiquid_rejected(self):
        self.assertFalse(bot.passes_filters(cand(vol24=500), time.time()))


class Scoring(unittest.TestCase):
    def test_sooner_resolution_scores_higher(self):
        now = time.time()
        soon = cand(ends_at=now + 86400)
        far = cand(ends_at=now + 300 * 86400)
        self.assertGreater(bot.score_candidate(soon, now),
                           bot.score_candidate(far, now))

    def test_tighter_spread_scores_higher(self):
        now = time.time()
        tight = cand(bid=0.938, ask=0.94)
        wide = cand(bid=0.928, ask=0.94)
        self.assertGreater(bot.score_candidate(tight, now),
                           bot.score_candidate(wide, now))


class Symbols(unittest.TestCase):
    def test_short_slug(self):
        self.assertEqual(bot.contract_symbol("will-it-rain", "YES", "123"),
                         "WILL_IT_RAIN_YES.POLYMARKET")

    def test_long_slug_hashed_within_64(self):
        sym = bot.contract_symbol("a-very-long-market-slug-" * 6, "NO", "999")
        self.assertLessEqual(len(sym), 64)
        self.assertTrue(sym.endswith("_NO.POLYMARKET"))

    def test_clusters(self):
        self.assertEqual(bot.cluster_of("CUBAN_REGIME_FALLS_NO.POLYMARKET"), "cuba")
        self.assertEqual(bot.cluster_of("FED_INCREASE_RATES_YES.POLYMARKET"), "fed")


if __name__ == "__main__":
    unittest.main()
