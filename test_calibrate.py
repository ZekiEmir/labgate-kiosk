import unittest

import error_codes as ec
from calibrate_face import SCENARIOS, THRESHOLDS, evaluate_records, format_markdown_report


class CalibrateTests(unittest.TestCase):
    def test_all_nine_scenarios_defined(self):
        self.assertEqual(tuple(SCENARIOS.keys()), ('T1', 'T2', 'T3', 'T4', 'T5', 'T6', 'T7', 'T8', 'T9'))

    def test_evaluate_records_far_frr_and_markdown(self):
        records = [
            {'scenario': 'T1', 'expectedCode': ec.CODE_ESLESTI, 'actualCode': ec.CODE_ESLESTI, 'distance': 0.38, 'durationMs': 120.0},
            {'scenario': 'T2', 'expectedCode': ec.CODE_ESLESTI, 'actualCode': ec.CODE_ESLESTI, 'distance': 0.46, 'durationMs': 150.0},
            {'scenario': 'T3', 'expectedCode': ec.CODE_ESLESTI, 'actualCode': ec.CODE_ESLESMEDI, 'distance': 0.52, 'durationMs': 180.0},
            {'scenario': 'T4', 'expectedCode': ec.CODE_ESLESMEDI, 'actualCode': ec.CODE_ESLESTI, 'distance': 0.48, 'durationMs': 140.0},
            {'scenario': 'T4', 'expectedCode': ec.CODE_ESLESMEDI, 'actualCode': ec.CODE_ESLESMEDI, 'distance': 0.62, 'durationMs': 130.0},
            {'scenario': 'T5', 'expectedCode': ec.CODE_YUZ_BULUNAMADI, 'actualCode': ec.CODE_YUZ_BULUNAMADI, 'distance': None, 'durationMs': 90.0},
            {'scenario': 'T6', 'expectedCode': ec.CODE_COKLU_YUZ, 'actualCode': ec.CODE_COKLU_YUZ, 'distance': None, 'durationMs': 95.0},
            {'scenario': 'T7', 'expectedCode': ec.CODE_KAMERA_HATASI, 'actualCode': ec.CODE_KAMERA_HATASI, 'distance': None, 'durationMs': 50.0},
            {'scenario': 'T8', 'expectedCode': ec.CODE_KAYITLI_VERI_YOK, 'actualCode': ec.CODE_KAYITLI_VERI_YOK, 'distance': None, 'durationMs': 5.0},
            {'scenario': 'T9', 'expectedCode': ec.CODE_CANLILIK_BASARISIZ, 'actualCode': ec.CODE_CANLILIK_BASARISIZ, 'distance': None, 'durationMs': 1200.0},
        ]

        summary = evaluate_records(records, thresholds=THRESHOLDS)
        by_thr = {row['threshold']: row for row in summary['thresholds']}

        # At 0.40: genuine 0.38 passes, 0.46 & 0.52 fail -> FRR = 2/3; impostors 0.48 & 0.62 both reject -> FAR = 0.0
        self.assertAlmostEqual(by_thr[0.40]['frr'], 2.0 / 3.0, places=4)
        self.assertAlmostEqual(by_thr[0.40]['far'], 0.0, places=4)

        # At 0.50: genuine 0.38 & 0.46 pass, 0.52 fails -> FRR = 1/3; impostor 0.48 accepted, 0.62 rejected -> FAR = 0.5
        self.assertAlmostEqual(by_thr[0.50]['frr'], 1.0 / 3.0, places=4)
        self.assertAlmostEqual(by_thr[0.50]['far'], 0.5, places=4)

        self.assertAlmostEqual(summary['spoofRejectRate'], 1.0, places=4)
        self.assertAlmostEqual(summary['techErrorRate'], 0.0, places=4)
        self.assertEqual(summary['recommendedThreshold'], 0.45)

        md = format_markdown_report(summary)
        for code in ('T1', 'T2', 'T3', 'T4', 'T5', 'T6', 'T7', 'T8', 'T9'):
            self.assertIn(code, md)
        self.assertIn('FAR', md)
        self.assertIn('FRR', md)

    def test_live_t5_and_t8_helpers(self):
        from unittest.mock import Mock
        from calibrate_face import run_t5_no_face, run_t8_missing_reference

        fake_session = Mock()
        fake_session.handle_command.return_value = {'ok': True, 'faceCount': 0, 'image': 'abc'}
        t5 = run_t5_no_face(fake_session, camera_index=0)
        self.assertEqual(t5['scenario'], 'T5')
        self.assertEqual(t5['actualCode'], ec.CODE_YUZ_BULUNAMADI)

        t8 = run_t8_missing_reference()
        self.assertEqual(t8['scenario'], 'T8')
        self.assertEqual(t8['actualCode'], ec.CODE_KAYITLI_VERI_YOK)
        self.assertGreaterEqual(t8['durationMs'], 0.0)


if __name__ == '__main__':
    unittest.main()
