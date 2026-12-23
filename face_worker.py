"""Isolated face worker supporting both one-shot CLI and persistent JSON-Lines daemon mode.
Captures only local webcam frames; never writes raw camera photos to disk.
"""
import base64
import contextlib
import json
import math
import sys
import time

import error_codes as ec


def valid_encoding(values):
    return (
        isinstance(values, list)
        and len(values) == 128
        and all(type(v) in (int, float) and math.isfinite(v) and abs(v) <= 10 for v in values)
    )


def _dist(p1, p2):
    return math.hypot(float(p1[0]) - float(p2[0]), float(p1[1]) - float(p2[1]))


def eye_aspect_ratio(eye_points):
    if not eye_points or len(eye_points) != 6:
        return 0.0
    horiz = _dist(eye_points[0], eye_points[3])
    if horiz <= 1e-6:
        return 0.0
    v1 = _dist(eye_points[1], eye_points[5])
    v2 = _dist(eye_points[2], eye_points[4])
    return (v1 + v2) / (2.0 * horiz)


class BlinkDetector:
    """Adaptive EAR-based single-blink state machine: WAIT_OPEN -> WAIT_CLOSE -> WAIT_REOPEN -> DONE."""

    def __init__(self, ear_threshold=0.22):
        self.ear_threshold = float(ear_threshold)
        self.state = 'WAIT_OPEN'
        self.last_ear = 0.0
        self.baseline_ear = 0.0

    def _close_threshold(self):
        if self.baseline_ear > 0.0:
            # Drop of >=22% from user's own open baseline (works well with glasses glare)
            return min(self.baseline_ear * 0.78, max(self.ear_threshold, self.baseline_ear * 0.78))
        return self.ear_threshold

    def _reopen_threshold(self):
        if self.baseline_ear > 0.0:
            return max(self._close_threshold() + 0.02, self.baseline_ear * 0.88)
        return self.ear_threshold + 0.02

    def update(self, landmarks):
        if not isinstance(landmarks, dict):
            return False, self.last_ear
        left = landmarks.get('left_eye')
        right = landmarks.get('right_eye')
        if not left or not right:
            return False, self.last_ear
        ear = (eye_aspect_ratio(left) + eye_aspect_ratio(right)) / 2.0
        self.last_ear = ear
        if ear <= 1e-6:
            return self.state == 'DONE', ear

        if self.state == 'WAIT_OPEN':
            # Accept any clearly open eye (>= 0.17) to accommodate glasses/narrow eyes
            if ear >= max(0.17, self.ear_threshold * 0.75):
                self.baseline_ear = max(self.baseline_ear, ear)
                self.state = 'WAIT_CLOSE'
        elif self.state == 'WAIT_CLOSE':
            if ear > self.baseline_ear:
                self.baseline_ear = ear
            elif ear < self._close_threshold():
                self.state = 'WAIT_REOPEN'
        elif self.state == 'WAIT_REOPEN':
            if ear >= self._reopen_threshold():
                self.state = 'DONE'
                return True, ear
        return self.state == 'DONE', ear


def assess_frame_quality(frame, location, landmarks=None, cv2=None):
    top, right, bottom, left = location
    face_w = abs(int(right) - int(left))
    face_h = abs(int(bottom) - int(top))
    face_size = min(face_w, face_h)

    if cv2 is not None:
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    else:
        gray = frame.mean(axis=2) if getattr(frame, 'ndim', 2) == 3 else frame

    h, w = gray.shape[:2]
    y1, y2 = max(0, min(int(top), int(bottom))), min(h, max(int(top), int(bottom)))
    x1, x2 = max(0, min(int(left), int(right))), min(w, max(int(left), int(right)))
    roi = gray[y1:y2, x1:x2] if (y2 - y1 >= 4 and x2 - x1 >= 4) else gray

    brightness = float(roi.mean())
    if cv2 is not None:
        sharpness = float(cv2.Laplacian(roi, cv2.CV_64F).var())
    else:
        sharpness = float(roi.var())

    frontal = True
    if isinstance(landmarks, dict) and landmarks.get('left_eye') and landmarks.get('right_eye') and landmarks.get('nose_tip'):
        lx = sum(p[0] for p in landmarks['left_eye']) / len(landmarks['left_eye'])
        rx = sum(p[0] for p in landmarks['right_eye']) / len(landmarks['right_eye'])
        nx = sum(p[0] for p in landmarks['nose_tip']) / len(landmarks['nose_tip'])
        span = abs(rx - lx)
        if span > 1.0:
            ratio = (nx - min(lx, rx)) / span
            frontal = 0.22 <= ratio <= 0.78

    reason = ''
    ok = True
    if face_size < 80:
        ok = False
        reason = 'Yüz kameraya çok uzak; biraz yaklaşın.'
    elif brightness < 45.0:
        ok = False
        reason = 'Ortam çok karanlık; aydınlatmayı artırın.'
    elif brightness > 220.0:
        ok = False
        reason = 'Görüntü aşırı parlak; ışık açısını düzenleyin.'
    elif sharpness < 35.0:
        ok = False
        reason = 'Görüntü bulanık; kameraya sabit bakın.'
    elif not frontal:
        ok = False
        reason = 'Lütfen kameraya doğrudan karşıdan bakın.'

    return {
        'ok': ok,
        'brightness': round(brightness, 1),
        'sharpness': round(sharpness, 1),
        'faceSize': face_size,
        'frontal': frontal,
        'reason': reason,
    }


def _encode_jpeg(frame, cv2, quality=78):
    ok, buf = cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        return None
    return base64.b64encode(buf.tobytes()).decode('ascii')


def _resize_frame(frame, cv2, max_width=640):
    height, width = frame.shape[:2]
    if width > max_width:
        return cv2.resize(frame, (max_width, max(1, round(height * max_width / width))))
    return frame


def _fail(error_key, error_code=None, **extra):
    code = error_code or ec.map_error_code(error_key)
    out = {'ok': False, 'error': error_key, 'errorCode': code}
    out.update(extra)
    return out


def run(operation, request, cv2, recognition, np):
    """Backward-compatible one-shot operation entrypoint."""
    if operation not in ('snapshot', 'enroll', 'verify'):
        return _fail('invalid_request')
    camera_index = request.get('cameraIndex', 0)
    tolerance = request.get('tolerance', 0.5)
    if (
        type(camera_index) is not int
        or not 0 <= camera_index <= 10
        or type(tolerance) not in (float, int)
        or not math.isfinite(tolerance)
        or not 0 < tolerance <= 0.6
    ):
        return _fail('invalid_request')
    if operation == 'verify' and not valid_encoding(request.get('encoding')):
        return _fail('invalid_encoding')

    backend = cv2.CAP_DSHOW if sys.platform == 'win32' else cv2.CAP_ANY
    camera = cv2.VideoCapture(camera_index, backend)
    try:
        if not camera.isOpened():
            return _fail('camera_unavailable', ec.CODE_KAMERA_HATASI)
        camera.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
        camera.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
        frame = None
        for _ in range(6):
            ok, image = camera.read()
            if ok and image is not None:
                frame = image
        if frame is None:
            return _fail('capture_failed', ec.CODE_KAMERA_HATASI)
    finally:
        camera.release()

    frame = _resize_frame(frame, cv2)
    if operation == 'snapshot':
        image = _encode_jpeg(frame, cv2, quality=80)
        if not image:
            return _fail('capture_failed', ec.CODE_KAMERA_HATASI)
        return {'ok': True, 'image': image}

    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
    locations = recognition.face_locations(rgb, model='hog')
    if not locations:
        return _fail('no_face', ec.CODE_YUZ_BULUNAMADI)
    if len(locations) != 1:
        return _fail('multiple_faces', ec.CODE_COKLU_YUZ)
    vectors = recognition.face_encodings(rgb, known_face_locations=locations, num_jitters=1, model='small')
    if len(vectors) != 1 or not valid_encoding(vectors[0].tolist()):
        return _fail('invalid_encoding')
    image = _encode_jpeg(frame, cv2, quality=80)
    if not image:
        return _fail('capture_failed', ec.CODE_KAMERA_HATASI)
    if operation == 'enroll':
        return {'ok': True, 'encoding': vectors[0].tolist(), 'image': image, 'errorCode': ec.CODE_ESLESTI}
    reference = np.asarray(request['encoding'], dtype=np.float64)
    distance = float(recognition.face_distance([reference], vectors[0])[0])
    if not math.isfinite(distance) or distance < 0:
        return _fail('invalid_distance')
    matched = distance <= tolerance
    return {
        'ok': True,
        'match': matched,
        'distance': distance,
        'errorCode': ec.CODE_ESLESTI if matched else ec.CODE_ESLESMEDI,
        'image': image,
    }


class DaemonSession:
    """Long-lived isolated worker session keeping camera and models warm."""

    def __init__(self, cv2, recognition, np, emit=None, clock=time.monotonic):
        self.cv2 = cv2
        self.recognition = recognition
        self.np = np
        self.emit = emit or (lambda _obj: None)
        self.clock = clock
        self._camera = None
        self._camera_index = None

    def release_camera(self):
        if self._camera is not None:
            try:
                self._camera.release()
            except Exception:
                pass
            self._camera = None
            self._camera_index = None

    def _ensure_camera(self, camera_index):
        if type(camera_index) is not int or not 0 <= camera_index <= 10:
            return None
        if self._camera is not None and self._camera_index == camera_index and self._camera.isOpened():
            return self._camera
        self.release_camera()
        backend = self.cv2.CAP_DSHOW if sys.platform == 'win32' else self.cv2.CAP_ANY
        cam = self.cv2.VideoCapture(camera_index, backend)
        if not cam.isOpened():
            try:
                cam.release()
            except Exception:
                pass
            return None
        cam.set(self.cv2.CAP_PROP_FRAME_WIDTH, 640)
        cam.set(self.cv2.CAP_PROP_FRAME_HEIGHT, 480)
        for _ in range(3):
            cam.read()
        self._camera = cam
        self._camera_index = camera_index
        return cam

    def _grab_frame(self, camera_index):
        cam = self._ensure_camera(camera_index)
        if cam is None:
            return None, _fail('camera_unavailable', ec.CODE_KAMERA_HATASI)
        ok, frame = cam.read()
        if not ok or frame is None:
            self.release_camera()
            return None, _fail('capture_failed', ec.CODE_KAMERA_HATASI)
        return _resize_frame(frame, self.cv2), None

    def handle_command(self, req):
        req_id = req.get('id')
        cmd = req.get('cmd')
        if cmd == 'ping':
            return {'id': req_id, 'ok': True, 'event': 'pong'}
        if cmd == 'shutdown':
            self.release_camera()
            return {'id': req_id, 'ok': True, 'event': 'shutdown'}
        if cmd == 'preview':
            res = self._handle_preview(req)
        elif cmd == 'enroll':
            res = self._handle_enroll(req)
        elif cmd == 'verify':
            res = self._handle_verify(req)
        else:
            res = _fail('invalid_request')
        res['id'] = req_id
        return res

    def _handle_preview(self, req):
        cam_idx = req.get('cameraIndex', 0)
        frame, err = self._grab_frame(cam_idx)
        if err:
            return err
        rgb = self.cv2.cvtColor(frame, self.cv2.COLOR_BGR2RGB)
        # Detect on half-resolution frame when real cv2 is present for responsive preview
        h, w = rgb.shape[:2]
        small = self.cv2.resize(rgb, (max(1, w // 2), max(1, h // 2))) if w >= 320 else rgb
        scale_x = w / float(small.shape[1]) if small.shape[1] else 1.0
        scale_y = h / float(small.shape[0]) if small.shape[0] else 1.0
        raw_locs = self.recognition.face_locations(small, model='hog')
        locations = [
            (int(t * scale_y), int(r * scale_x), int(b * scale_y), int(l * scale_x))
            for (t, r, b, l) in raw_locs
        ]
        quality = assess_frame_quality(frame, locations[0], None, cv2=self.cv2) if len(locations) == 1 else None
        image = _encode_jpeg(frame, self.cv2, quality=72)
        if not image:
            return _fail('capture_failed', ec.CODE_KAMERA_HATASI)
        return {
            'ok': True,
            'image': image,
            'faceCount': len(locations),
            'box': list(locations[0]) if len(locations) == 1 else None,
            'quality': quality,
        }

    def _handle_enroll(self, req):
        cam_idx = req.get('cameraIndex', 0)
        deadline = self.clock() + min(10.0, max(1.0, float(req.get('timeoutSec', 4))))
        target_samples = 3
        samples = []
        last_image = None
        last_quality = None
        last_reason = ''
        saw_multi = False
        saw_face = False
        while self.clock() <= deadline:
            frame, err = self._grab_frame(cam_idx)
            if err:
                return err
            rgb = self.cv2.cvtColor(frame, self.cv2.COLOR_BGR2RGB)
            locations = self.recognition.face_locations(rgb, model='hog')
            if len(locations) > 1:
                saw_multi = True
                return _fail('multiple_faces', ec.CODE_COKLU_YUZ, image=_encode_jpeg(frame, self.cv2))
            if not locations:
                continue
            saw_face = True
            lms = self.recognition.face_landmarks(rgb, face_locations=locations, model='large')
            lm = lms[0] if lms else None
            quality = assess_frame_quality(frame, locations[0], lm, cv2=self.cv2)
            if not quality['ok']:
                last_reason = quality['reason']
                continue
            vectors = self.recognition.face_encodings(rgb, known_face_locations=locations, num_jitters=2, model='large')
            if len(vectors) != 1 or not valid_encoding(vectors[0].tolist()):
                return _fail('invalid_encoding')
            image = _encode_jpeg(frame, self.cv2, quality=80)
            if not image:
                return _fail('capture_failed', ec.CODE_KAMERA_HATASI)
            samples.append(self.np.asarray(vectors[0], dtype=self.np.float64))
            last_image = image
            last_quality = quality
            if len(samples) >= target_samples:
                break
        if samples:
            mean_vec = self.np.mean(self.np.stack(samples, axis=0), axis=0).tolist()
            if not valid_encoding(mean_vec):
                return _fail('invalid_encoding')
            return {
                'ok': True,
                'encoding': mean_vec,
                'sampleCount': len(samples),
                'image': last_image,
                'quality': last_quality,
                'errorCode': ec.CODE_ESLESTI,
            }
        if saw_multi:
            return _fail('multiple_faces', ec.CODE_COKLU_YUZ)
        if saw_face and last_reason:
            return _fail('quality_failed', ec.CODE_YUZ_BULUNAMADI, message=last_reason)
        return _fail('no_face', ec.CODE_YUZ_BULUNAMADI)

    def _handle_verify(self, req):
        req_id = req.get('id')
        cam_idx = req.get('cameraIndex', 0)
        tolerance = req.get('tolerance', 0.5)
        timeout_sec = req.get('timeoutSec', 15)
        liveness = bool(req.get('liveness', True))
        blink_ear = req.get('blinkEar', 0.22)
        if (
            type(cam_idx) is not int
            or not 0 <= cam_idx <= 10
            or type(tolerance) not in (int, float)
            or not math.isfinite(tolerance)
            or not 0 < tolerance <= 0.6
            or type(timeout_sec) not in (int, float)
            or not 0.5 <= timeout_sec <= 30
            or type(blink_ear) not in (int, float)
            or not 0.12 <= blink_ear <= 0.35
        ):
            return _fail('invalid_request')
        if not valid_encoding(req.get('encoding')):
            return _fail('invalid_encoding')

        detector = BlinkDetector(ear_threshold=blink_ear) if liveness else None
        deadline = self.clock() + float(timeout_sec)
        saw_face = False
        last_image = None
        last_progress_at = -1.0

        while self.clock() <= deadline:
            frame, err = self._grab_frame(cam_idx)
            if err:
                return err
            rgb = self.cv2.cvtColor(frame, self.cv2.COLOR_BGR2RGB)
            locations = self.recognition.face_locations(rgb, model='hog')
            if len(locations) > 1:
                return _fail(
                    'multiple_faces',
                    ec.CODE_COKLU_YUZ,
                    livenessPassed=False if liveness else None,
                    image=_encode_jpeg(frame, self.cv2),
                )
            if not locations:
                now = self.clock()
                rem_sec = max(1, int(math.ceil(deadline - now)))
                if now - last_progress_at >= 0.25:
                    last_progress_at = now
                    self.emit({
                        'id': req_id,
                        'event': 'progress',
                        'stage': 'detect',
                        'message': f'Kameraya bakın (yüz bekleniyor · {rem_sec} sn)…',
                        'image': _encode_jpeg(frame, self.cv2, quality=70),
                        'box': None,
                    })
                continue

            saw_face = True
            last_image = _encode_jpeg(frame, self.cv2, quality=78)
            if liveness:
                lms = self.recognition.face_landmarks(rgb, face_locations=locations, model='large')
                lm = lms[0] if lms else None
                blink_ok, ear = detector.update(lm)
                now = self.clock()
                rem_sec = max(1, int(math.ceil(deadline - now)))
                if not blink_ok:
                    if now - last_progress_at >= 0.15:
                        last_progress_at = now
                        stage_msg = (
                            f'Yüz bulundu ✓ · Bir kez göz kırpın ({rem_sec} sn)'
                            if detector.state == 'WAIT_CLOSE'
                            else f'Gözünüzü tekrar açın ({rem_sec} sn)'
                            if detector.state == 'WAIT_REOPEN'
                            else f'Yüz bulundu ✓ · Kameraya düz bakın ({rem_sec} sn)'
                        )
                        self.emit({
                            'id': req_id,
                            'event': 'progress',
                            'stage': 'liveness',
                            'message': stage_msg,
                            'ear': round(ear, 3),
                            'image': last_image,
                            'box': list(locations[0]),
                        })
                    continue

            vectors = self.recognition.face_encodings(rgb, known_face_locations=locations, num_jitters=1, model='small')
            if len(vectors) != 1 or not valid_encoding(vectors[0].tolist()):
                return _fail('invalid_encoding')
            reference = self.np.asarray(req['encoding'], dtype=self.np.float64)
            distance = float(self.recognition.face_distance([reference], vectors[0])[0])
            if not math.isfinite(distance) or distance < 0:
                return _fail('invalid_distance')
            matched = distance <= float(tolerance)
            return {
                'ok': True,
                'match': matched,
                'distance': distance,
                'errorCode': ec.CODE_ESLESTI if matched else ec.CODE_ESLESMEDI,
                'livenessPassed': True if liveness else None,
                'image': last_image,
                'box': list(locations[0]),
            }

        if saw_face and liveness:
            return _fail('liveness_failed', ec.CODE_CANLILIK_BASARISIZ, livenessPassed=False, image=last_image)
        return _fail('timeout', ec.CODE_ZAMAN_ASIMI, livenessPassed=False if liveness else None, image=last_image)


def _write_json_to(stream, obj):
    stream.write(json.dumps(obj, allow_nan=False) + '\n')
    stream.flush()


def run_daemon_loop(cv2, recognition, np):
    """Run JSON-Lines daemon loop keeping protocol output isolated from redirected stdout."""
    protocol_out = sys.stdout
    emit = lambda obj: _write_json_to(protocol_out, obj)
    session = DaemonSession(cv2, recognition, np, emit=emit)
    emit({'event': 'ready'})
    try:
        for raw_line in sys.stdin:
            line = raw_line.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
                if not isinstance(req, dict):
                    raise ValueError('dict expected')
            except (ValueError, TypeError):
                emit(_fail('invalid_request'))
                continue
            try:
                with contextlib.redirect_stdout(sys.stderr):
                    response = session.handle_command(req)
            except Exception:
                session.release_camera()
                response = _fail('worker_failed', ec.CODE_KAMERA_HATASI, id=req.get('id'))
            emit(response)
            if req.get('cmd') == 'shutdown':
                break
    finally:
        session.release_camera()
    return 0


def run_daemon():
    protocol_out = sys.stdout
    try:
        with contextlib.redirect_stdout(sys.stderr):
            import cv2
            import face_recognition as recognition
            import numpy as np
    except ImportError:
        _write_json_to(protocol_out, {'event': 'fatal', 'error': 'dependencies_missing', 'errorCode': ec.CODE_SISTEM_HATASI})
        return 1
    return run_daemon_loop(cv2, recognition, np)


def main():
    operation = sys.argv[1] if len(sys.argv) == 2 else 'invalid'
    if operation == 'daemon':
        sys.exit(run_daemon())
    try:
        request = json.loads(sys.stdin.read(20_000))
        if not isinstance(request, dict):
            raise ValueError('Object expected')
    except (ValueError, TypeError):
        return _fail('invalid_request')
    try:
        with contextlib.redirect_stdout(sys.stderr):
            import cv2
            if operation == 'snapshot':
                recognition = None
                np = None
            else:
                import face_recognition as recognition
                import numpy as np
            return run(operation, request, cv2, recognition, np)
    except ImportError:
        return _fail('dependencies_missing', ec.CODE_SISTEM_HATASI)
    except Exception:
        return _fail('worker_failed', ec.CODE_KAMERA_HATASI)


if __name__ == '__main__':
    if len(sys.argv) == 2 and sys.argv[1] == 'daemon':
        sys.exit(run_daemon())
    print(json.dumps(main(), allow_nan=False))
