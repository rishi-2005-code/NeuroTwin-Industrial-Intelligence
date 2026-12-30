import unittest

from tools.recovery_drill import drill


class RecoveryDrill(unittest.TestCase):
    def test_offline_replay_and_restore(self):
        result = drill()
        self.assertTrue(result["synthetic"] and result["report_preserved"])
        self.assertEqual(result["disabled_devices"], 1)
        self.assertEqual(result["recovered_samples"], 59)
        self.assertEqual(result["seconds"]["valid"], 58 * 60)
        self.assertEqual(sum(result["seconds"].values()), 3600)
        self.assertCountEqual(result["issues"], ["Coverage", "Delivery lag"])
