"""Standardized LabGate status/error codes and Turkish user-facing messages."""

CODE_ESLESTI = 'ESLESTI'
CODE_ESLESMEDI = 'ESLESMEDI'
CODE_KAMERA_HATASI = 'KAMERA_HATASI'
CODE_YUZ_BULUNAMADI = 'YUZ_BULUNAMADI'
CODE_COKLU_YUZ = 'COKLU_YUZ'
CODE_KAYITLI_VERI_YOK = 'KAYITLI_VERI_YOK'
CODE_ZAMAN_ASIMI = 'ZAMAN_ASIMI'
CODE_CANLILIK_BASARISIZ = 'CANLILIK_BASARISIZ'
CODE_KART_KAYITLI_DEGIL = 'KART_KAYITLI_DEGIL'
CODE_YETKI_YOK = 'YETKI_YOK'
CODE_DENEME_LIMITI = 'DENEME_LIMITI'
CODE_SIMULASYON = 'SIMULASYON'
CODE_SISTEM_HATASI = 'SISTEM_HATASI'

ALL_CODES = (
    CODE_ESLESTI,
    CODE_ESLESMEDI,
    CODE_KAMERA_HATASI,
    CODE_YUZ_BULUNAMADI,
    CODE_COKLU_YUZ,
    CODE_KAYITLI_VERI_YOK,
    CODE_ZAMAN_ASIMI,
    CODE_CANLILIK_BASARISIZ,
    CODE_KART_KAYITLI_DEGIL,
    CODE_YETKI_YOK,
    CODE_DENEME_LIMITI,
    CODE_SIMULASYON,
    CODE_SISTEM_HATASI,
)

LEGACY_ERROR_MAP = {
    'no_face': CODE_YUZ_BULUNAMADI,
    'multiple_faces': CODE_COKLU_YUZ,
    'camera_unavailable': CODE_KAMERA_HATASI,
    'capture_failed': CODE_KAMERA_HATASI,
    'timeout': CODE_ZAMAN_ASIMI,
    'liveness_failed': CODE_CANLILIK_BASARISIZ,
    'no_reference': CODE_KAYITLI_VERI_YOK,
    'invalid_encoding': CODE_SISTEM_HATASI,
    'invalid_distance': CODE_SISTEM_HATASI,
    'invalid_request': CODE_SISTEM_HATASI,
    'dependencies_missing': CODE_SISTEM_HATASI,
    'worker_failed': CODE_KAMERA_HATASI,
    'quality_failed': CODE_YUZ_BULUNAMADI,
}

ERROR_MESSAGES = {
    CODE_ESLESTI: 'Yüz doğrulaması başarılı.',
    CODE_ESLESMEDI: 'Yüz eşleşmedi. Erişim reddedildi.',
    CODE_KAMERA_HATASI: 'Kamera aygıtına erişilemedi veya görüntü alınamadı.',
    CODE_YUZ_BULUNAMADI: 'Kamerada yüz tespit edilemedi.',
    CODE_COKLU_YUZ: 'Kamerada birden fazla yüz tespit edildi; güvenlik gereği reddedildi.',
    CODE_KAYITLI_VERI_YOK: 'Kullanıcıya ait geçerli referans yüz kaydı bulunamadı.',
    CODE_ZAMAN_ASIMI: 'Doğrulama süresi doldu; erişim reddedildi.',
    CODE_CANLILIK_BASARISIZ: 'Canlılık kontrolü başarısız (göz kırpma algılanamadı).',
    CODE_KART_KAYITLI_DEGIL: 'Kart sistemde kayıtlı değil.',
    CODE_YETKI_YOK: 'Kullanıcının laboratuvar giriş yetkisi kapalı.',
    CODE_DENEME_LIMITI: 'Çok fazla başarısız deneme; kart geçici olarak kilitlendi.',
    CODE_SIMULASYON: 'Sanal simülasyon kaydı (fiziksel erişim ve yoklama kapalı).',
    CODE_SISTEM_HATASI: 'Sistem hatası nedeniyle erişim reddedildi.',
}


def map_error_code(raw):
    if not raw:
        return CODE_SISTEM_HATASI
    if raw in ERROR_MESSAGES:
        return raw
    return LEGACY_ERROR_MAP.get(str(raw), CODE_SISTEM_HATASI)


def describe_code(code):
    return ERROR_MESSAGES.get(map_error_code(code), ERROR_MESSAGES[CODE_SISTEM_HATASI])
