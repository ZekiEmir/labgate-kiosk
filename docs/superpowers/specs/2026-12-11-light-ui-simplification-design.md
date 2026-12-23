# LabGate Kısa Tasarım: Ferah Açık Tema ve Sadeleştirilmiş 4 Sekmeli Arayüz

**Tarih:** 2026-12-11  
**Durum:** Kullanıcı onayı (Seçenek A)

## Amaç ve Yaklaşım
- **Seçilen Yaklaşım (A):** Varsayılan yüksek okunabilirlikli **Açık Tema** (`light`, ayarlardan canlı `dark` geçişiyle), bilgi tekrarından arındırılmış **Tek-Odak Kiosk Ekranı** ve öğretim elemanının günlük akışına göre önceliklendirilmiş **4 Sekmeli Yönetici Paneli** (`1. Yoklama`, `2. Öğrenciler ve Yüz`, `3. Geçmiş`, `4. Donanım ve Ayarlar`).
- **Elenen Yaklaşım (B):** Mevcut 5 sekmeyi ve tekrarlayan kartları olduğu gibi bırakmak yalnızca rengi değiştirir, ekran yoğunluğunu çözmez.

## Temel Kararlar
1. `storage.py`: `DEFAULT_CONFIG['theme'] = 'light'` (`'light'` veya `'dark'`).
2. `ui_styles.py`: `LIGHT_STYLE` (zemin `#f4f6fa`, kart `#ffffff`, kenarlık `#dce4f0`, metin `#152033`, birincil mavi `#1d63dc`, zümrüt yeşil / net kırmızı durum rozetleri) ve `DARK_STYLE`; `apply_theme(app, root, theme='light')` ve açık/koyu uyumlu renk yardımcıları (`theme_colors(theme)`).
3. `app.py` — Kiosk Ekranı: İnce üst şerit (logo + aktif ders rozeti + donanım rozeti + `Yönetici`), solda geniş canlı kamera, sağda tekrarlayan uyarı kutusundan arındırılmış tek durum kartı + LED şeridi.
4. `app.py` — 4 Sekmeli Yönetici Paneli:
   - **Yoklama** *(varsayılan açılış sekmesi)*: Ders seçimi, oturum aç/kapat, canlı tablo ve CSV önde; nadir kullanılan ders/liste düzenleme açılır-kapanır kartta.
   - **Öğrenciler ve Yüz**: Tablo + açılır-kapanır öğrenci ekle/güncelle formu + düzenli yüz kaydı/KVKK kartı.
   - **Geçmiş**: Tek satır arama/filtre + tablo + sayfalama + CSV.
   - **Donanım ve Ayarlar**: İç sekmeli (`QTabWidget`) 3 temiz grup (*ESP32 & Sanal Test*, *Doğrulama & Tema*, *KVKK & Anahtar*).
5. Tüm mevcut 72 test ve güvenlik/KVKK kuralları eksiksiz korunur.
