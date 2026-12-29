import json, math, random, unittest
from datetime import datetime
from pathlib import Path
from abacus import *

def world(skill, n, rng):
    """假天氣：skill=0 預報亂講，skill 越高越準"""
    past = [rng.gauss(0, 1) for _ in range(450)]
    rows = []
    for _ in range(n):
        truth = rng.gauss(0, 1); fc = skill * truth + math.sqrt(1 - skill ** 2) * rng.gauss(0, 1)
        cut = rng.choice((-.5, .3, .9))
        rows.append((base_rate(sum(x >= cut for x in past), 450), signal(fc, past), truth >= cut))
    return rows
score = lambda rows, b: sum(100 * (math.log(predict(p, s, b) if y else 1 - predict(p, s, b)) - math.log(p if y else 1 - p)) for p, s, y in rows) / len(rows)

class T(unittest.TestCase):
    def test_no_peeking(self):
        for q in json.loads(Path(__file__).with_name("questions.json").read_text()):
            run, asof = usable_run(q["as_of"]), datetime.fromisoformat(q["as_of"])
            self.assertGreaterEqual(asof - run, LAG)
            self.assertLess((asof - run).total_seconds(), 21 * 3600 + 1)
            self.assertFalse({"answer", "resolution", "y"} & set(q))
            self.assertTrue(all(d > q["as_of"][:10] for d in q["days"]))
    def test_useless_forecast_is_ignored(self):
        rng = random.Random(1); b = fit(world(0, 400, rng)); self.assertLess(b, .2)
        self.assertGreater(score(world(0, 4000, rng), b), -2)
    def test_wrong_way_forecast_never_negative(self):
        self.assertEqual(fit([(p, -s, y) for p, s, y in world(.8, 400, random.Random(2))]), 0)
    def test_better_forecast_scores_more(self):
        rng = random.Random(3); got = []
        for skill in (.2, .4, .6, .8):
            b = fit(world(skill, 300, rng)); got.append(score(world(skill, 6000, rng), b))
        self.assertEqual(got, sorted(got)); self.assertGreater(got[1], 2)
        print("\n預報準度 0.2／0.4／0.6／0.8，比只看歷史每題多：", [round(x, 1) for x in got])
    def test_bounds(self):
        self.assertTrue(0 < base_rate(0, 450) < base_rate(450, 450) < 1)
        self.assertTrue(max(.1, .2) <= any_of([.1, .2]) <= .28)
unittest.main()
