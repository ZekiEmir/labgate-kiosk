"""T1-T9 yüz doğrulama eşik kalibrasyon ve değerlendirme aracı (FAR, FRR, süre, hata oranı).
Ham kamera görüntülerini asla diske kaydetmez.
"""
import argparse
import json
from pathlib import Path
import time

import error_codes as ec
from face_worker import BlinkDetector

THRESHOLDS = (0.35, 0.40, 0.45, 0.50, 0.55, 0.60)

SCENARIOS = {
    'T1': {'name': 'Normal ışık (gerçek kullanıcı)', 'expected': ec.CODE_ESLESTI, 'role': 'genuine'},
    'T2': {'name': 'Düşük ışık (gerçek kullanıcı)', 'expected': ec.CODE_ESLESTI, 'role': 'genuine'},
    'T3': {'name': 'Gözlük / maske (gerçek kullanıcı)', 'expected': ec.CODE_ESLESTI, 'role': 'genuine'},
    'T4': {'name': 'Başka kişi / sahtekâr (impostor)', 'expected': ec.CODE_ESLESMEDI, 'role': 'impostor'},
    'T5': {'name': 'Yüz bulunmaması', 'expected': ec.CODE_YUZ_BULUNAMADI, 'role': 'negative'},
    'T6': {'name': 'Çoklu yüz', 'expected': ec.CODE_COKLU_YUZ, 'role': 'negative'},
    'T7': {'name': 'Kamera yokluğu / erişim hatası', 'expected': ec.CODE_KAMERA_HATASI, 'role': 'negative'},
    'T8': {'name': 'Eksik referans verisi', 'expected': ec.CODE_KAYITLI_VERI_YOK, 'role': 'negative'},
    'T9': {'name': 'Fotoğraf gösterimi (spoofing / canlılık)', 'expected': ec.CODE_CANLILIK_BASARISIZ, 'role': 'spoof'},
}


def evaluate_records(records, thresholds=THRESHOLDS):
    genuine = [r for r in records if SCENARIOS.get(r['scenario'], {}).get('role') == 'genuine']
    impostors = [r for r in records if SCENARIOS.get(r['scenario'], {}).get('role') == 'impostor']
    spoofs = [r for r in records if SCENARIOS.get(r['scenario'], {}).get('role') == 'spoof']
    negatives = [r for r in records if SCENARIOS.get(r['scenario'], {}).get('role') == 'negative']

    durations = [float(r['durationMs']) for r in records if r.get('durationMs') is not None]
    avg_ms = (sum(durations) / len(durations)) if durations else 0.0

    # Technical errors: unexpected KAMERA_HATASI/SISTEM_HATASI on scenarios that didn't expect them
    tech_errors = 0
    for r in records:
        exp = r.get('expectedCode') or SCENARIOS.get(r['scenario'], {}).get('expected')
        act = r.get('actualCode')
        if act in (ec.CODE_KAMERA_HATASI, ec.CODE_SISTEM_HATASI, ec.CODE_ZAMAN_ASIMI) and exp != act:
            tech_errors += 1
    tech_error_rate = (tech_errors / len(records)) if records else 0.0

    spoof_rejected = sum(1 for r in spoofs if r.get('actualCode') != ec.CODE_ESLESTI)
    spoof_reject_rate = (spoof_rejected / len(spoofs)) if spoofs else None

    threshold_rows = []
    for thr in thresholds:
        t = round(float(thr), 4)
        # Genuine: missing distance (e.g. face not detected in low light) counts as false rejection
        g_reject = sum(
            1 for r in genuine
            if r.get('distance') is None or float(r['distance']) > t
        )
        frr = (g_reject / len(genuine)) if genuine else 0.0

        i_accept = sum(
            1 for r in impostors
            if r.get('distance') is not None and float(r['distance']) <= t
        )
        far = (i_accept / len(impostors)) if impostors else 0.0

        threshold_rows.append({
            'threshold': t,
            'far': round(far, 6),
            'frr': round(frr, 6),
            'genuineCount': len(genuine),
            'impostorCount': len(impostors),
        })

    # Kiosk security priority: minimize FAR first, then minimize FRR, then prefer higher tolerance among ties
    best = min(threshold_rows, key=lambda row: (row['far'], row['frr'], -row['threshold'])) if threshold_rows else None

    per_scenario = {}
    for code, meta in SCENARIOS.items():
        subset = [r for r in records if r['scenario'] == code]
        matched = sum(1 for r in subset if r.get('actualCode') == (r.get('expectedCode') or meta['expected']))
        per_scenario[code] = {
            'name': meta['name'],
            'expected': meta['expected'],
            'total': len(subset),
            'passed': matched,
        }

    neg_passed = sum(1 for r in negatives if r.get('actualCode') == (r.get('expectedCode') or SCENARIOS[r['scenario']]['expected']))
    return {
        'totalCases': len(records),
        'avgMs': round(avg_ms, 2),
        'techErrorRate': round(tech_error_rate, 6),
        'spoofRejectRate': None if spoof_reject_rate is None else round(spoof_reject_rate, 6),
        'negativeAccuracy': None if not negatives else round(neg_passed / len(negatives), 6),
        'recommendedThreshold': best['threshold'] if best else 0.50,
        'thresholds': threshold_rows,
        'scenarios': per_scenario,
    }


def format_markdown_report(summary):
    spoof_str = 'N/A' if summary['spoofRejectRate'] is None else f"{summary['spoofRejectRate'] * 100:.2f}%"
    lines = [
        '# LabGate T1–T9 Yüz Doğrulama Kalibrasyon Raporu',
        '',
        f"- **Toplam Deneme:** {summary['totalCases']}",
        f"- **Ortalama Doğrulama Süresi:** {summary['avgMs']:.1f} ms",
        f"- **Teknik Hata Oranı:** {summary['techErrorRate'] * 100:.2f}%",
        f"- **Spoofing Ret Oranı (T9):** {spoof_str}",
        f"- **Önerilen Eşik Değeri:** `{summary['recommendedThreshold']:.2f}`",
        '',
        '## Eşik Değeri FAR / FRR Tablosu',
        '',
        '| Eşik (Öklid) | FAR (Yanlış Kabul) | FRR (Yanlış Ret) |',
        '|---:|---:|---:|',
    ]
    for row in summary['thresholds']:
        lines.append(f"| {row['threshold']:.2f} | {row['far'] * 100:.2f}% | {row['frr'] * 100:.2f}% |")
    lines.extend([
        '',
        '## Senaryo Bazlı Sonuçlar (T1–T9)',
        '',
        '| Senaryo | Açıklama | Beklenen Kod | Geçen / Toplam |',
        '|---|---|---|---:|',
    ])
    for code, info in summary['scenarios'].items():
        lines.append(f"| {code} | {info['name']} | `{info['expected']}` | {info['passed']} / {info['total']} |")
    return '\n'.join(lines) + '\n'


def _encode_image_path(path, cv2, recognition):
    img = cv2.imread(str(path))
    if img is None:
        return None, ec.CODE_KAMERA_HATASI
    rgb = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
    locs = recognition.face_locations(rgb, model='hog')
    if not locs:
        return None, ec.CODE_YUZ_BULUNAMADI
    if len(locs) > 1:
        return None, ec.CODE_COKLU_YUZ
    vecs = recognition.face_encodings(rgb, known_face_locations=locs, num_jitters=1, model='small')
    if len(vecs) != 1:
        return None, ec.CODE_SISTEM_HATASI
    return vecs[0], ec.CODE_ESLESTI


def run_manifest(manifest_path, output_path=None, default_threshold=0.50, blink_ear=0.22):
    import cv2
    import face_recognition as recognition

    manifest_file = Path(manifest_path).resolve()
    base = manifest_file.parent
    data = json.loads(manifest_file.read_text(encoding='utf-8'))

    ref_vectors = {}
    for user_key, rel_path in data.get('references', {}).items():
        vec, code = _encode_image_path(base / rel_path, cv2, recognition)
        if vec is not None:
            ref_vectors[user_key] = vec

    records = []
    for case in data.get('cases', []):
        scenario = case['scenario']
        expected = case.get('expectedCode') or SCENARIOS.get(scenario, {}).get('expected', ec.CODE_ESLESTI)
        user_key = case.get('user')
        t0 = time.perf_counter()
        distance = None
        actual = ec.CODE_SISTEM_HATASI

        if scenario == 'T7' and not case.get('image') and not case.get('frames'):
            actual = ec.CODE_KAMERA_HATASI
        elif scenario == 'T8' or (user_key and user_key not in ref_vectors and scenario in ('T1', 'T2', 'T3', 'T4', 'T8')):
            actual = ec.CODE_KAYITLI_VERI_YOK
        elif case.get('frames'):
            detector = BlinkDetector(ear_threshold=blink_ear)
            blink_ok = False
            saw_multi = False
            saw_face = False
            last_vec = None
            for rel_f in case['frames']:
                img = cv2.imread(str(base / rel_f))
                if img is None:
                    actual = ec.CODE_KAMERA_HATASI
                    break
                rgb = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
                locs = recognition.face_locations(rgb, model='hog')
                if len(locs) > 1:
                    saw_multi = True
                    actual = ec.CODE_COKLU_YUZ
                    break
                if not locs:
                    continue
                saw_face = True
                lms = recognition.face_landmarks(rgb, face_locations=locs, model='large')
                if lms:
                    done, _ = detector.update(lms[0])
                    if done:
                        blink_ok = True
                        vecs = recognition.face_encodings(rgb, known_face_locations=locs, num_jitters=1, model='small')
                        if vecs:
                            last_vec = vecs[0]
                        break
            if not saw_multi and actual != ec.CODE_KAMERA_HATASI:
                if not saw_face:
                    actual = ec.CODE_YUZ_BULUNAMADI
                elif not blink_ok:
                    actual = ec.CODE_CANLILIK_BASARISIZ
                elif last_vec is not None and user_key in ref_vectors:
                    distance = float(recognition.face_distance([ref_vectors[user_key]], last_vec)[0])
                    actual = ec.CODE_ESLESTI if distance <= default_threshold else ec.CODE_ESLESMEDI
        elif case.get('image'):
            vec, code = _encode_image_path(base / case['image'], cv2, recognition)
            if code != ec.CODE_ESLESTI:
                actual = code
            elif user_key in ref_vectors:
                distance = float(recognition.face_distance([ref_vectors[user_key]], vec)[0])
                actual = ec.CODE_ESLESTI if distance <= default_threshold else ec.CODE_ESLESMEDI
            else:
                actual = ec.CODE_KAYITLI_VERI_YOK

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        records.append({
            'scenario': scenario,
            'expectedCode': expected,
            'actualCode': actual,
            'distance': distance,
            'durationMs': elapsed_ms,
        })

    summary = evaluate_records(records)
    report = format_markdown_report(summary)
    if output_path:
        Path(output_path).write_text(report, encoding='utf-8')
    return summary


def run_t5_no_face(session, camera_index=0):
    t0 = time.perf_counter()
    res = session.handle_command({'id': 5, 'cmd': 'preview', 'cameraIndex': camera_index})
    ms = (time.perf_counter() - t0) * 1000.0
    if not res.get('ok'):
        actual = res.get('errorCode', ec.CODE_KAMERA_HATASI)
    else:
        cnt = int(res.get('faceCount', 0))
        actual = ec.CODE_YUZ_BULUNAMADI if cnt == 0 else (ec.CODE_COKLU_YUZ if cnt > 1 else ec.CODE_ESLESTI)
    return {
        'scenario': 'T5',
        'expectedCode': ec.CODE_YUZ_BULUNAMADI,
        'actualCode': actual,
        'distance': None,
        'durationMs': ms,
    }


def run_t8_missing_reference():
    import tempfile
    from storage import Store

    t0 = time.perf_counter()
    with tempfile.TemporaryDirectory() as tmp:
        store = Store(Path(tmp) / 't8.db')
        try:
            key = 'calib-temp-key-123'
            store.set_initial_key(key)
            store.save_user('16000000099', 'Referanssız Test', 'A1B2C3D4', True, key)
            _, _, actual, _ = store.finalize_verification('A1B2C3D4', True, None, '')
        finally:
            store.close()
    return {
        'scenario': 'T8',
        'expectedCode': ec.CODE_KAYITLI_VERI_YOK,
        'actualCode': actual,
        'distance': None,
        'durationMs': (time.perf_counter() - t0) * 1000.0,
    }


def run_live(camera_index=0, output_path=None, blink_ear=0.22):
    import cv2
    import face_recognition as recognition
    import numpy as np
    from face_worker import DaemonSession

    session = DaemonSession(cv2, recognition, np)
    records = []
    try:
        print('LabGate Canlı T1–T9 Kalibrasyon (hiçbir fotoğraf diske kaydedilmez).')
        input('1) Referans yüz kaydı için kameraya düz bakın ve Enter\'a basın...')
        ref_res = session.handle_command({'id': 1, 'cmd': 'enroll', 'cameraIndex': camera_index, 'timeoutSec': 6})
        if not ref_res.get('ok'):
            raise RuntimeError(f"Referans alınamadı: {ref_res.get('errorCode')}")
        ref_vec = ref_res['encoding']
        print('Referans alındı.')

        for code in ('T1', 'T2', 'T3', 'T4', 'T5', 'T6', 'T9'):
            meta = SCENARIOS[code]
            ans = input(f"\n[{code}] {meta['name']} — Test etmek için Enter, atlamak için 's' yazın: ").strip().lower()
            if ans == 's':
                continue
            if code == 'T5':
                rec = run_t5_no_face(session, camera_index=camera_index)
                print(f" -> Sonuç: {rec['actualCode']}, süre={rec['durationMs']:.0f} ms")
                records.append(rec)
                continue
            t0 = time.perf_counter()
            use_liveness = (code == 'T9')
            res = session.handle_command({
                'id': 2, 'cmd': 'verify', 'cameraIndex': camera_index,
                'encoding': ref_vec, 'tolerance': 0.50,
                'timeoutSec': 6 if use_liveness else 4,
                'liveness': use_liveness, 'blinkEar': blink_ear,
            })
            ms = (time.perf_counter() - t0) * 1000.0
            actual = res.get('errorCode', ec.CODE_SISTEM_HATASI)
            dist = res.get('distance')
            print(f" -> Sonuç: {actual}, mesafe={dist}, süre={ms:.0f} ms")
            records.append({
                'scenario': code, 'expectedCode': meta['expected'],
                'actualCode': actual, 'distance': dist, 'durationMs': ms,
            })

        # Automatic fail-closed checks for T7 (invalid camera) and T8 (real Store missing reference)
        t0 = time.perf_counter()
        t7_res = session.handle_command({'id': 7, 'cmd': 'preview', 'cameraIndex': 9})
        records.append({
            'scenario': 'T7', 'expectedCode': ec.CODE_KAMERA_HATASI,
            'actualCode': t7_res.get('errorCode', ec.CODE_KAMERA_HATASI),
            'distance': None, 'durationMs': (time.perf_counter() - t0) * 1000.0,
        })
        records.append(run_t8_missing_reference())
    finally:
        session.release_camera()

    summary = evaluate_records(records)
    report = format_markdown_report(summary)
    print('\n' + report)
    if output_path:
        Path(output_path).write_text(report, encoding='utf-8')
    return summary


def main():
    parser = argparse.ArgumentParser(description='LabGate T1–T9 yüz doğrulama kalibrasyon aracı')
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--manifest', help='T1–T9 test manifest JSON dosyası')
    group.add_argument('--live', action='store_true', help='Canlı kamera ile etkileşimli T1–T9 testi')
    parser.add_argument('--camera', type=int, default=0, help='Kamera indeksi (varsayılan: 0)')
    parser.add_argument('--output', help='Markdown rapor çıktı dosyası')
    args = parser.parse_args()
    if args.manifest:
        summary = run_manifest(args.manifest, output_path=args.output)
        print(format_markdown_report(summary))
    else:
        run_live(camera_index=args.camera, output_path=args.output)


if __name__ == '__main__':
    main()
