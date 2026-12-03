from dataclasses import replace
from datetime import datetime, timezone
import unittest

from exam_lens import Contract, MarketQuote, OfficialOutcome, decide


def date(day):
    return datetime(2026, 9, day, tzinfo=timezone.utc)


CONTRACT = Contract("contest:3", "verified-rules", date(30))
AS_OF = date(27)
QUOTE = MarketQuote(CONTRACT, "Kalshi", "123", date(26), .82)
RESULT = OfficialOutcome(CONTRACT, "https://official.example/results/3", date(27), True)


class ExamLensTests(unittest.TestCase):
    def test_off_preserves_original(self):
        result = decide(CONTRACT, AS_OF, .74, market_quotes=(QUOTE,), official_outcomes=(RESULT,))
        self.assertEqual((result.route, result.probability), ("model", .74))

    def test_no_market_keeps_case_specific_judgment(self):
        result = decide(CONTRACT, AS_OF, .91, enabled=True)
        self.assertEqual((result.route, result.probability), ("model", .91))

    def test_same_contract_market_is_a_forecast(self):
        result = decide(CONTRACT, AS_OF, .74, market_quotes=(QUOTE,), enabled=True)
        self.assertEqual((result.route, result.probability), ("market", .82))

    def test_criteria_deadline_or_identity_mismatch(self):
        wrong = (replace(CONTRACT, criteria_fingerprint="other"),
                 replace(CONTRACT, deadline=date(29)),
                 replace(CONTRACT, question_id="contest:4"))
        for contract in wrong:
            with self.subTest(contract=contract):
                result = decide(CONTRACT, AS_OF, .74, market_quotes=(replace(QUOTE, contract=contract),),
                                enabled=True)
                self.assertEqual((result.route, result.probability), ("model", .74))

    def test_future_market_price_is_ineligible(self):
        result = decide(CONTRACT, AS_OF, .74, market_quotes=(replace(QUOTE, observed_at=date(28)),),
                        enabled=True)
        self.assertEqual(result.route, "model")

    def test_metaculus_crowd_is_ineligible(self):
        result = decide(CONTRACT, AS_OF, .74, market_quotes=(replace(QUOTE, platform="Metaculus"),),
                        enabled=True)
        self.assertEqual(result.route, "model")

    def test_duplicate_quote_does_not_create_second_source(self):
        result = decide(CONTRACT, AS_OF, .74, market_quotes=(QUOTE, QUOTE), enabled=True)
        self.assertEqual(result.sources, ("Kalshi:123",))

    def test_use_latest_price_from_same_source(self):
        older = replace(QUOTE, observed_at=date(24), yes_probability=.52)
        result = decide(CONTRACT, AS_OF, .74, market_quotes=(QUOTE, older, QUOTE), enabled=True)
        self.assertEqual((result.route, result.probability), ("market", .82))

    def test_conflicting_current_prices_stay_visible(self):
        other = replace(QUOTE, platform="Polymarket", original_id="abc", yes_probability=.60)
        result = decide(CONTRACT, AS_OF, .74, market_quotes=(QUOTE, other), enabled=True)
        self.assertEqual((result.route, result.probability, result.tension), ("model", .74, True))
        self.assertEqual(len(result.sources), 2)

    def test_elapsed_deadline_does_not_prove_outcome(self):
        result = decide(CONTRACT, datetime(2026, 10, 1, tzinfo=timezone.utc), .74, enabled=True)
        self.assertEqual((result.route, result.probability), ("model", .74))

    def test_validated_official_outcome_takes_priority(self):
        result = decide(CONTRACT, AS_OF, .74, market_quotes=(QUOTE,), official_outcomes=(RESULT,),
                        enabled=True)
        self.assertEqual((result.route, result.probability), ("official_outcome", 1.0))

    def test_future_or_mismatched_record_cannot_settle(self):
        for wrong in (replace(RESULT, available_at=date(28)),
                      replace(RESULT, contract=replace(CONTRACT, deadline=date(29)))):
            with self.subTest(record=wrong):
                result = decide(CONTRACT, AS_OF, .74, market_quotes=(QUOTE,), official_outcomes=(wrong,),
                                enabled=True)
                self.assertEqual((result.route, result.probability), ("market", .82))

    def test_conflicting_official_records_are_visible(self):
        other = replace(RESULT, record_url="https://official.example/other", yes=False)
        result = decide(CONTRACT, AS_OF, .74, official_outcomes=(RESULT, other), enabled=True)
        self.assertEqual((result.route, result.probability, result.tension), ("model", .74, True))

    def test_missing_model_answer_stays_missing(self):
        result = decide(CONTRACT, AS_OF, None, enabled=True)
        self.assertIsNone(result.probability)


class AnchorTests(unittest.TestCase):
    def test_no_base_rate_keeps_old_behaviour(self):
        self.assertEqual(decide(CONTRACT, AS_OF, .91, enabled=True).probability, .91)

    def test_hypothesis_moves_half_way_in_log_odds(self):
        r = decide(CONTRACT, AS_OF, .95, enabled=True, base_rate=.30)
        self.assertEqual(r.route, "anchored_model")
        self.assertTrue(.30 < r.probability < .95)
        self.assertAlmostEqual(r.probability, 0.7405, places=3)

    def test_unknown_stays_on_anchor(self):
        r = decide(CONTRACT, AS_OF, .95, enabled=True, base_rate=.30, qualification="unknown")
        self.assertAlmostEqual(r.probability, .30)

    def test_market_still_wins_over_anchor(self):
        r = decide(CONTRACT, AS_OF, .10, market_quotes=(QUOTE,), enabled=True, base_rate=.30)
        self.assertEqual((r.route, r.probability), ("market", .82))

    def test_missing_model_falls_back_to_anchor(self):
        self.assertAlmostEqual(decide(CONTRACT, AS_OF, None, enabled=True, base_rate=.48).probability, .48)

    def test_off_ignores_anchor(self):
        self.assertEqual(decide(CONTRACT, AS_OF, .95, base_rate=.30).probability, .95)

    def test_bad_qualification_rejected(self):
        with self.assertRaises(ValueError):
            decide(CONTRACT, AS_OF, .5, enabled=True, base_rate=.3, qualification="sure")

if __name__ == "__main__":
    unittest.main()
