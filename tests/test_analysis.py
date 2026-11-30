import unittest
from analysis.analyze import analyze, ranks, spearman


class AnalysisTests(unittest.TestCase):
    def test_average_ranks_with_ties(self):
        self.assertEqual(ranks([10, 20, 20, 40]), [1, 2.5, 2.5, 4])
        rho, _ = spearman([(1, 2), (2, 3), (3, 3), (4, 5)])
        self.assertAlmostEqual(rho, 0.9486832980505138)

    def test_constant_and_small_samples_have_no_coefficient(self):
        self.assertIsNone(spearman([(1, 1), (2, 1), (3, 1)])[0])
        self.assertIsNone(spearman([(1, 1), (2, 2)])[0])

    def test_legacy_missing_invalid_and_duplicate_records(self):
        row = dict(event_id="one", temperature=25, humidity=50, light=200, sensory=4)
        bad = dict(temperature="nan", humidity=50, light=0, comfort=3, thermal=0, brightness=2.5)
        report = analyze([row, row, bad])
        self.assertEqual(report["duplicate_event_ids_removed"], 1)
        self.assertEqual(report["analyzed_rows"], 2)
        self.assertEqual(report["missing_or_invalid"]["thermal"], 2)
        self.assertEqual(report["missing_or_invalid"]["temperature"], 1)
        self.assertEqual(report["correlations"][0]["n"], 1)
        self.assertEqual(len(report["grouped"]), 45)

    def test_empty_and_unrecognized_input(self):
        self.assertEqual(analyze([])["analyzed_rows"], 0)
        with self.assertRaises(ValueError):
            analyze([{"wrong_column": 1}])


if __name__ == "__main__":
    unittest.main()
