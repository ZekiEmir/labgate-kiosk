import math
import unittest
from unittest.mock import Mock
import numpy as np

import error_codes as ec
from face_worker import (
    BlinkDetector,
    DaemonSession,
    assess_frame_quality,
    eye_aspect_ratio,
    run,
    valid_encoding,
)


def make_eye(open_height=6.0, width=20.0, cx=50.0, cy=50.0):
    hw = width / 2.0
    hh = open_height / 2.0
    return [
        (cx - hw, cy),
        (cx - hw * 0.4, cy - hh),
        (cx + hw * 0.4, cy - hh),
        (cx + hw, cy),
        (cx + hw * 0.4, cy + hh),
        (cx - hw * 0.4, cy + hh),
    ]


def make_landmarks(open_height=6.0):
    return {
        'left_eye': make_eye(open_height=open_height, cx=130.0, cy=120.0),
        'right_eye': make_eye(open_height=open_height, cx=190.0, cy=120.0),
        'nose_tip': [(160.0, 150.0)],
    }


def make_textured_frame(mean=128):
    # Deterministic high-contrast checkerboard-like pattern -> good brightness and high Laplacian sharpness
    y, x = np.indices((480, 640))
    pattern = (((x // 8) + (y // 8)) % 2) * 40 + (mean - 20)
    frame = np.clip(pattern, 0, 255).astype(np.uint8)
    return np.stack([frame, frame, frame], axis=-1)


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.cv = Mock()
        self.camera = self.cv.VideoCapture.return_value
        self.camera.isOpened.return_value = True
        self.frame = make_textured_frame(128)
        self.camera.read.return_value = (True, self.frame)
        self.cv.imencode.return_value = (True, np.array([1, 2, 3], dtype=np.uint8))
        self.cv.cvtColor.side_effect = lambda img, code: img if img.ndim == 2 else img.mean(axis=2).astype(np.uint8) if code == self.cv.COLOR_BGR2GRAY else img
        self.cv.COLOR_BGR2GRAY = 6
        self.cv.COLOR_BGR2RGB = 4
        self.cv.CV_64F = 6
        self.cv.Laplacian.side_effect = lambda gray, _d: (
            np.diff(gray.astype(np.float64), n=2, axis=0) if gray.shape[0] > 2 else np.zeros((1, 1))
        )
        self.cv.resize.side_effect = lambda img, dsize: img[:dsize[1], :dsize[0]] if img.shape[0] >= dsize[1] and img.shape[1] >= dsize[0] else img
        self.recognition = Mock()
        self.recognition.face_locations.return_value = [(80, 220, 220, 80)]
        self.recognition.face_encodings.return_value = [np.zeros(128)]
        self.recognition.face_landmarks.return_value = [make_landmarks(6.0)]
        self.recognition.face_distance.side_effect = lambda refs, vector: [np.linalg.norm(refs[0] - vector)]

    def execute(self, operation='verify', **values):
        request = {'cameraIndex': 0, 'encoding': [0.0] * 128, 'tolerance': 0.5, **values}
        return run(operation, request, self.cv, self.recognition, np)

    def test_reference_vector(self):
        result = self.execute('enroll')
        self.assertTrue(result['ok'])
        self.assertEqual(len(result['encoding']), 128)
        self.assertTrue(result['image'])
        self.camera.release.assert_called_once()

    def test_match(self):
        res = self.execute()
        self.assertTrue(res['match'])
        self.assertEqual(res['errorCode'], ec.CODE_ESLESTI)

    def test_mismatch(self):
        res = self.execute(encoding=[0.1] * 128)
        self.assertFalse(res['match'])
        self.assertEqual(res['errorCode'], ec.CODE_ESLESMEDI)

    def test_threshold_boundary(self):
        self.assertTrue(self.execute(encoding=[0.5] + [0.0] * 127)['match'])
        self.assertFalse(self.execute(encoding=[0.5001] + [0.0] * 127)['match'])

    def test_no_face(self):
        self.recognition.face_locations.return_value = []
        res = self.execute()
        self.assertEqual(res['error'], 'no_face')
        self.assertEqual(res['errorCode'], ec.CODE_YUZ_BULUNAMADI)

    def test_multiple_faces(self):
        self.recognition.face_locations.return_value = [(0, 100, 100, 0)] * 2
        res = self.execute()
        self.assertEqual(res['error'], 'multiple_faces')
        self.assertEqual(res['errorCode'], ec.CODE_COKLU_YUZ)

    def test_camera_unavailable(self):
        self.camera.isOpened.return_value = False
        res = self.execute()
        self.assertEqual(res['error'], 'camera_unavailable')
        self.assertEqual(res['errorCode'], ec.CODE_KAMERA_HATASI)
        self.camera.release.assert_called_once()

    def test_capture_failed(self):
        self.camera.read.return_value = (False, None)
        res = self.execute()
        self.assertEqual(res['error'], 'capture_failed')
        self.assertEqual(res['errorCode'], ec.CODE_KAMERA_HATASI)
        self.camera.release.assert_called_once()

    def test_capture_exception_releases(self):
        self.camera.read.side_effect = OSError('unplugged')
        with self.assertRaises(OSError):
            self.execute()
        self.camera.release.assert_called_once()

    def test_invalid_reference(self):
        for value in ([0] * 127, [math.nan] * 128, [math.inf] * 128, [True] * 128):
            self.assertFalse(valid_encoding(value))
            self.assertEqual(self.execute(encoding=value)['error'], 'invalid_encoding')
        self.cv.VideoCapture.assert_not_called()

    def test_bad_config(self):
        self.assertEqual(self.execute(tolerance=0.9)['error'], 'invalid_request')
        self.assertEqual(self.execute(cameraIndex=-1)['error'], 'invalid_request')
        self.cv.VideoCapture.assert_not_called()

    def test_invalid_distance(self):
        self.recognition.face_distance.side_effect = None
        self.recognition.face_distance.return_value = [math.nan]
        self.assertEqual(self.execute()['error'], 'invalid_distance')

    def test_ear_and_blink_detector_live_vs_photo(self):
        open_ear = eye_aspect_ratio(make_eye(open_height=6.5))
        closed_ear = eye_aspect_ratio(make_eye(open_height=2.0))
        self.assertGreater(open_ear, 0.28)
        self.assertLess(closed_ear, 0.15)

        # Live person: open -> closed -> open
        detector = BlinkDetector(ear_threshold=0.22)
        self.assertFalse(detector.update(make_landmarks(6.5))[0])
        self.assertFalse(detector.update(make_landmarks(2.0))[0])
        done, _ = detector.update(make_landmarks(6.5))
        self.assertTrue(done)

        # Printed/phone photo spoof: always open
        spoof = BlinkDetector(ear_threshold=0.22)
        for _ in range(15):
            done, _ = spoof.update(make_landmarks(6.5))
            self.assertFalse(done)

    def test_quality_checks_reject_dark_blurry_small(self):
        good = assess_frame_quality(self.frame, (80, 220, 220, 80), make_landmarks(6.0), cv2=self.cv)
        self.assertTrue(good['ok'])

        dark = assess_frame_quality(np.full((480, 640, 3), 15, dtype=np.uint8), (80, 220, 220, 80), None, cv2=self.cv)
        self.assertFalse(dark['ok'])

        blurry = assess_frame_quality(np.full((480, 640, 3), 120, dtype=np.uint8), (80, 220, 220, 80), None, cv2=self.cv)
        self.assertFalse(blurry['ok'])

        small = assess_frame_quality(self.frame, (100, 150, 150, 100), None, cv2=self.cv)
        self.assertFalse(small['ok'])

    def test_daemon_verify_liveness_pass_spoof_multiface_and_timeout(self):
        now = [0.0]
        events = []

        def fake_clock():
            now[0] += 0.1
            return now[0]

        session = DaemonSession(self.cv, self.recognition, np, emit=events.append, clock=fake_clock)

        # 1) Live blink sequence passes -> ESLESTI
        self.recognition.face_landmarks.side_effect = [
            [make_landmarks(6.5)],
            [make_landmarks(2.0)],
            [make_landmarks(6.5)],
            [make_landmarks(6.5)],
        ]
        res = session.handle_command({
            'id': 1, 'cmd': 'verify', 'cameraIndex': 0,
            'encoding': [0.0] * 128, 'tolerance': 0.5,
            'timeoutSec': 2, 'liveness': True, 'blinkEar': 0.22,
        })
        self.assertTrue(res['ok'])
        self.assertTrue(res['match'])
        self.assertEqual(res['errorCode'], ec.CODE_ESLESTI)
        self.assertTrue(res['livenessPassed'])
        self.assertTrue(any(e.get('event') == 'progress' for e in events))

        # 2) Static open photo spoof -> CANLILIK_BASARISIZ
        self.recognition.face_landmarks.side_effect = None
        self.recognition.face_landmarks.return_value = [make_landmarks(6.5)]
        res_spoof = session.handle_command({
            'id': 2, 'cmd': 'verify', 'cameraIndex': 0,
            'encoding': [0.0] * 128, 'tolerance': 0.5,
            'timeoutSec': 1, 'liveness': True, 'blinkEar': 0.22,
        })
        self.assertFalse(res_spoof['ok'])
        self.assertEqual(res_spoof['errorCode'], ec.CODE_CANLILIK_BASARISIZ)
        self.assertFalse(res_spoof['livenessPassed'])

        # 3) Multi-face frame -> immediate COKLU_YUZ
        self.recognition.face_locations.return_value = [(80, 200, 200, 80), (80, 400, 200, 280)]
        res_multi = session.handle_command({
            'id': 3, 'cmd': 'verify', 'cameraIndex': 0,
            'encoding': [0.0] * 128, 'tolerance': 0.5,
            'timeoutSec': 2, 'liveness': True, 'blinkEar': 0.22,
        })
        self.assertFalse(res_multi['ok'])
        self.assertEqual(res_multi['errorCode'], ec.CODE_COKLU_YUZ)

        # 4) No face until timeout -> ZAMAN_ASIMI
        self.recognition.face_locations.return_value = []
        res_timeout = session.handle_command({
            'id': 4, 'cmd': 'verify', 'cameraIndex': 0,
            'encoding': [0.0] * 128, 'tolerance': 0.5,
            'timeoutSec': 1, 'liveness': True, 'blinkEar': 0.22,
        })
        self.assertFalse(res_timeout['ok'])
        self.assertEqual(res_timeout['errorCode'], ec.CODE_ZAMAN_ASIMI)

        # 5) Preview & shutdown
        self.recognition.face_locations.return_value = [(80, 220, 220, 80)]
        prev = session.handle_command({'id': 5, 'cmd': 'preview', 'cameraIndex': 0})
        self.assertTrue(prev['ok'])
        self.assertEqual(prev['faceCount'], 1)
        self.assertTrue(prev['image'])
        shut = session.handle_command({'id': 6, 'cmd': 'shutdown'})
        self.assertTrue(shut['ok'])
        self.camera.release.assert_called()

    def test_run_daemon_emits_progress_to_protocol_stdout(self):
        import io
        import json
        from unittest.mock import patch
        import face_worker as fw

        self.recognition.face_landmarks.side_effect = [
            [make_landmarks(6.5)],
            [make_landmarks(2.0)],
            [make_landmarks(6.5)],
        ]

        # Simulate noisy third-party library printing to sys.stdout inside handle_command
        orig_locs = self.recognition.face_locations
        def noisy_locs(*a, **kw):
            print('NOISY_DLIB_BANNER')
            return orig_locs(*a, **kw)
        self.recognition.face_locations = noisy_locs

        in_lines = (
            json.dumps({
                'id': 1, 'cmd': 'verify', 'cameraIndex': 0,
                'encoding': [0.0] * 128, 'tolerance': 0.5,
                'timeoutSec': 2, 'liveness': True, 'blinkEar': 0.22,
            }) + '\n'
            + json.dumps({'id': 2, 'cmd': 'shutdown'}) + '\n'
        )
        fake_in = io.StringIO(in_lines)
        fake_out = io.StringIO()
        fake_err = io.StringIO()

        with patch.object(fw.sys, 'stdin', fake_in), \
             patch.object(fw.sys, 'stdout', fake_out), \
             patch.object(fw.sys, 'stderr', fake_err):
            rc = fw.run_daemon_loop(self.cv, self.recognition, np)

        self.assertEqual(rc, 0)
        lines = [json.loads(line) for line in fake_out.getvalue().splitlines() if line.strip()]
        self.assertEqual(lines[0], {'event': 'ready'})
        self.assertTrue(any(item.get('event') == 'progress' for item in lines))
        self.assertTrue(any(item.get('id') == 1 and item.get('ok') is True for item in lines))
        self.assertIn('NOISY_DLIB_BANNER', fake_err.getvalue())
        self.assertNotIn('NOISY_DLIB_BANNER', fake_out.getvalue())

    def test_adaptive_blink_detector_glasses_glare(self):
        # Glasses glare: open eye EAR ~0.23, closed ~0.16, reopen ~0.23
        detector = BlinkDetector(ear_threshold=0.22)
        self.assertFalse(detector.update(make_landmarks(4.6))[0])
        self.assertEqual(detector.state, 'WAIT_CLOSE')
        self.assertFalse(detector.update(make_landmarks(3.2))[0])
        self.assertEqual(detector.state, 'WAIT_REOPEN')
        done, _ = detector.update(make_landmarks(4.6))
        self.assertTrue(done)

    def test_daemon_enroll_averages_three_frames(self):
        now = [0.0]
        def fake_clock():
            now[0] += 0.1
            return now[0]
        session = DaemonSession(self.cv, self.recognition, np, clock=fake_clock)
        self.recognition.face_encodings.side_effect = [
            [np.full(128, 0.0)],
            [np.full(128, 0.3)],
            [np.full(128, 0.6)],
        ]
        res = session.handle_command({'id': 1, 'cmd': 'enroll', 'cameraIndex': 0, 'timeoutSec': 3})
        self.assertTrue(res['ok'])
        self.assertEqual(res['sampleCount'], 3)
        self.assertAlmostEqual(res['encoding'][0], 0.3, places=5)


if __name__ == '__main__':
    unittest.main()
