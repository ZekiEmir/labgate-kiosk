"""Shared PyQt6 themes (Light default + Dark), widget builders, icon tinting, camera rendering, and KVKK notice."""
import base64
import os
from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QFont, QFontDatabase, QIcon, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import (
    QHeaderView,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
)

KVKK_VERSION = 'KVKK-v1'

KVKK_NOTICE_TEXT = (
    '6698 SAYILI KİŞİSEL VERİLERİN KORUNMASI KANUNU (KVKK) MADDE 6 AYDINLATMA METNİ\n\n'
    '1. İşlenen Biyometrik Veri: Laboratuvar giriş güvenliği ve ders yoklama doğrulaması amacıyla '
    'kameradan alınan anlık görüntüden yalnızca 128 boyutlu matematiksel yüz referans vektörü çıkarılır. '
    'Ham kamera fotoğrafınız diske veya buluta kaydedilmez.\n\n'
    '2. Saklama ve Güvenlik: Yüz referans vektörünüz yalnızca bu yerel kiosk bilgisayarında Windows DPAPI '
    '(Data Protection API) ile şifrelenerek saklanır; yurt dışına veya üçüncü taraflara aktarılmaz.\n\n'
    '3. Saklama Süresi ve İmha Hakkı: Biyometrik veriniz tanımlı saklama süresi (varsayılan 180 gün) sonunda '
    'geçersiz sayılır ve yönetici tarafından güvenli silme (PRAGMA secure_delete + VACUUM) ile kalıcı olarak imha edilir. '
    'İstediğiniz zaman laboratuvar sorumlusuna başvurarak yüz kaydınızın silinmesini talep edebilirsiniz.\n\n'
    '4. Açık Rıza: Aşağıdaki onay kutusunu işaretleyerek yukarıdaki koşullar çerçevesinde yüz referans '
    'vektörünüzün işlenmesine açık rıza vermiş olursunuz.'
)

THEME_COLORS = {
    'light': {
        'ok': '#15803d',
        'error': '#b91c1c',
        'info': '#1d4ed8',
        'idle': '#1e293b',
        'muted': '#64748b',
        'icon': '#2563eb',
    },
    'dark': {
        'ok': '#91e5ae',
        'error': '#ffb7c3',
        'info': '#99bcf8',
        'idle': '#c7dbfa',
        'muted': '#9fb1cc',
        'icon': '#bed7ff',
    },
}

LIGHT_STYLE = '''
QWidget{background:#f4f6fa;color:#142033;font-family:Segoe UI;font-size:13px;}
QLabel{background:transparent;}
QCheckBox{background:transparent;spacing:10px;padding:4px;color:#1e293b;}
QFrame#sidebar{background:#ffffff;border-right:1px solid #e2e8f0;}
QFrame#kioskTop{background:#ffffff;border-bottom:1px solid #e2e8f0;}
QFrame#card{background:#ffffff;border:1px solid #dce4f0;border-radius:14px;}
QFrame#card QLineEdit,QFrame#card QSpinBox,QFrame#card QDoubleSpinBox,QFrame#card QComboBox{background:#f8fafc;}
QLabel#brand{font-size:24px;font-weight:700;color:#1d63dc;padding:6px 8px;}
QLabel#title{font-size:22px;font-weight:700;color:#0f172a;}
QLabel#subtitle{color:#5b6b82;font-size:12px;}
QLabel#cardTitle{font-size:16px;font-weight:650;color:#142033;padding:2px 0 6px;}
QLabel#kioskIcon{font-size:40px;font-weight:700;color:#1d63dc;}
QLabel#notice{background:#eff6ff;color:#1e40af;border:1px solid #bfdbfe;border-radius:10px;padding:10px 14px;font-size:12px;}
QLabel#warnBanner{background:#fef3c7;color:#92400e;border:1px solid #fcd34d;border-radius:10px;padding:10px 14px;font-size:12px;font-weight:600;}
QLabel#result{background:#ffffff;border:1px solid #dce4f0;border-radius:10px;padding:10px 14px;font-size:12px;}
QLabel#camera{background:#eef3f9;color:#5b6b82;border:1px solid #cbd5e1;border-radius:12px;}
QLabel#kioskPill{background:#e8f1ff;color:#1d4ed8;border:1px solid #bfdbfe;border-radius:9px;padding:6px 12px;font-weight:600;}
QLabel#kioskPillWarn{background:#fef3c7;color:#92400e;border:1px solid #f59e0b;border-radius:9px;padding:6px 12px;font-weight:650;}
QLabel#hwConnected{background:#dcfce7;color:#166534;border:1px solid #86efac;border-radius:9px;padding:6px 12px;font-weight:600;}
QLabel#hwDisconnected{background:#fee2e2;color:#991b1b;border:1px solid #fca5a5;border-radius:9px;padding:6px 12px;font-weight:600;}
QLabel#hwVirtual{background:#fef3c7;color:#92400e;border:1px solid #fcd34d;border-radius:9px;padding:6px 12px;font-weight:600;}
QLabel#decision{font-size:28px;font-weight:700;color:#142033;padding:4px 0;}
QLabel#studentName{font-size:17px;font-weight:600;color:#1e293b;}
QLabel#ledIdle{background:#f1f5f9;color:#475569;border:1px solid #cbd5e1;border-radius:10px;padding:12px;font-size:14px;font-weight:700;}
QLabel#ledGreen{background:#dcfce7;color:#15803d;border:2px solid #22c55e;border-radius:10px;padding:12px;font-size:15px;font-weight:700;}
QLabel#ledRed{background:#fee2e2;color:#b91c1c;border:2px solid #ef4444;border-radius:10px;padding:12px;font-size:15px;font-weight:700;}
QLabel#ledBusy{background:#dbeafe;color:#1d4ed8;border:2px solid #60a5fa;border-radius:10px;padding:12px;font-size:14px;font-weight:700;}
QListWidget{border:0;background:#ffffff;outline:0;}
QListWidget::item{padding:12px 12px;margin:3px 6px;border-radius:9px;color:#334155;font-weight:500;}
QListWidget::item:hover{background:#f1f5f9;}
QListWidget::item:selected{background:#e8f1ff;color:#1d4ed8;font-weight:650;}
QListWidget#members{background:#f8fafc;border:1px solid #dce4f0;border-radius:8px;}
QListWidget#members::item{padding:7px;margin:1px;color:#1e293b;}
QListWidget::indicator{width:20px;height:20px;border:2px solid #94a3b8;background:#ffffff;border-radius:4px;}
QListWidget::indicator:checked{image:url(__ASSETS__/tick.svg);background:#1d63dc;border-color:#1d63dc;}
QLineEdit,QSpinBox,QDoubleSpinBox{background:#ffffff;color:#0f172a;border:1px solid #cbd5e1;border-radius:8px;padding:7px 10px;min-height:20px;}
QLineEdit:focus,QSpinBox:focus,QDoubleSpinBox:focus{border:1px solid #1d63dc;background:#ffffff;}
QComboBox{background:#ffffff;color:#0f172a;border:1px solid #cbd5e1;border-radius:8px;padding:7px 10px;min-height:20px;}
QComboBox QAbstractItemView{background:#ffffff;color:#0f172a;selection-background-color:#dbeafe;selection-color:#1e40af;border:1px solid #cbd5e1;}
QPushButton{background:#1d63dc;color:#ffffff;border:0;border-radius:8px;padding:9px 15px;font-weight:600;min-height:18px;}
QPushButton:hover{background:#1652ba;}
QPushButton:disabled{background:#cbd5e1;color:#64748b;}
QPushButton#secondary{background:#e8eef7;color:#1e293b;border:1px solid #cfdbea;}
QPushButton#secondary:hover{background:#dce6f4;}
QPushButton#danger{background:#fee2e2;color:#b91c1c;border:1px solid #fca5a5;}
QPushButton#danger:hover{background:#fecaca;}
QPushButton#success{background:#15803d;color:#ffffff;}
QPushButton#success:hover{background:#166534;}
QTableWidget{border:1px solid #dce4f0;gridline-color:#eef2f7;background:#ffffff;alternate-background-color:#f8fafc;color:#142033;selection-background-color:#dbeafe;selection-color:#1e3a8a;border-radius:8px;}
QTableWidget::item{padding:6px 8px;}
QHeaderView::section{background:#f1f5f9;color:#334155;padding:9px;border:0;border-bottom:1px solid #dce4f0;font-weight:650;}
QCheckBox::indicator{width:20px;height:20px;border:2px solid #94a3b8;border-radius:5px;background:#ffffff;}
QCheckBox::indicator:hover{border-color:#1d63dc;}
QCheckBox::indicator:checked{image:url(__ASSETS__/tick.svg);background:#1d63dc;border:2px solid #1d63dc;}
QCheckBox::indicator:disabled{border-color:#cbd5e1;background:#f1f5f9;}
QTabWidget::pane{border:1px solid #dce4f0;border-radius:12px;background:#ffffff;padding:6px;}
QTabWidget QWidget#tabBody{background:#ffffff;}
QTabBar::tab{background:#e8eef7;color:#334155;border:1px solid #d4dfee;border-bottom:0;border-top-left-radius:8px;border-top-right-radius:8px;padding:9px 16px;margin-right:4px;font-weight:600;}
QTabBar::tab:selected{background:#ffffff;color:#1d63dc;border-color:#dce4f0;}
QScrollArea{border:0;background:transparent;}
'''

DARK_STYLE = '''
QWidget{background:#0c1424;color:#e6edf8;font-family:Segoe UI;font-size:13px;}
QLabel{background:transparent;}
QCheckBox{background:transparent;spacing:10px;padding:4px;color:#e8f0fc;}
QFrame#sidebar{background:#111e33;border-right:1px solid #293b53;}
QFrame#kioskTop{background:#111e33;border-bottom:1px solid #293b53;}
QFrame#card{background:#172438;border:1px solid #32445c;border-radius:14px;}
QFrame#card QLineEdit,QFrame#card QSpinBox,QFrame#card QDoubleSpinBox,QFrame#card QComboBox{background:#1b2c43;}
QLabel#brand{font-size:24px;font-weight:700;color:#91baff;padding:6px 8px;}
QLabel#title{font-size:22px;font-weight:700;}
QLabel#subtitle{color:#9fb1cc;font-size:12px;}
QLabel#cardTitle{font-size:16px;font-weight:650;padding:2px 0 6px;}
QLabel#kioskIcon{font-size:40px;font-weight:700;color:#91baff;}
QLabel#notice{background:#23324b;color:#cde1ff;border:1px solid #3b5677;border-radius:10px;padding:10px 14px;font-size:12px;}
QLabel#warnBanner{background:#3a2d1d;color:#f7d58b;border:1px solid #755b33;border-radius:10px;padding:10px 14px;font-size:12px;font-weight:600;}
QLabel#result{background:#1b2d47;border:1px solid #3b5677;border-radius:10px;padding:10px 14px;font-size:12px;}
QLabel#camera{background:#080e1b;color:#9fb1cc;border:1px solid #334963;border-radius:12px;}
QLabel#kioskPill{background:#1c314f;color:#c9e0ff;border:1px solid #3c5c88;border-radius:9px;padding:6px 12px;font-weight:600;}
QLabel#kioskPillWarn{background:#3a2d1d;color:#f7d58b;border:1px solid #a17a2e;border-radius:9px;padding:6px 12px;font-weight:650;}
QLabel#hwConnected{background:#17392b;color:#95f0ba;border:1px solid #2b6f50;border-radius:9px;padding:6px 12px;font-weight:600;}
QLabel#hwDisconnected{background:#3b272c;color:#ffc1cc;border:1px solid #73404c;border-radius:9px;padding:6px 12px;font-weight:600;}
QLabel#hwVirtual{background:#342f1c;color:#f5d68a;border:1px solid #6c5f32;border-radius:9px;padding:6px 12px;font-weight:600;}
QLabel#decision{font-size:28px;font-weight:700;color:#c7dbfa;padding:4px 0;}
QLabel#studentName{font-size:17px;font-weight:600;color:#e6edf8;}
QLabel#ledIdle{background:#1c2b40;color:#a5b8d4;border:1px solid #354c6b;border-radius:10px;padding:12px;font-size:14px;font-weight:700;}
QLabel#ledGreen{background:#14432c;color:#9df7c1;border:2px solid #2fb873;border-radius:10px;padding:12px;font-size:15px;font-weight:700;}
QLabel#ledRed{background:#4d1e29;color:#ffc4ce;border:2px solid #d94c67;border-radius:10px;padding:12px;font-size:15px;font-weight:700;}
QLabel#ledBusy{background:#1b365c;color:#a8d0ff;border:2px solid #4a90ff;border-radius:10px;padding:12px;font-size:14px;font-weight:700;}
QListWidget{border:0;background:#111e33;outline:0;}
QListWidget::item{padding:12px 12px;margin:3px 6px;border-radius:9px;}
QListWidget::item:selected{background:#294569;color:#d5e6ff;font-weight:650;}
QListWidget#members{background:#15243a;border:1px solid #354960;border-radius:8px;}
QListWidget#members::item{padding:7px;margin:1px;}
QListWidget::indicator{width:20px;height:20px;border:2px solid #afc6e5;background:#14243a;border-radius:4px;}
QListWidget::indicator:checked{image:url(__ASSETS__/tick.svg);background:#2477fa;}
QLineEdit,QSpinBox,QDoubleSpinBox{background:#111e33;color:#e6edf8;border:1px solid #3a506d;border-radius:8px;padding:7px 10px;min-height:20px;}
QLineEdit:focus,QSpinBox:focus,QDoubleSpinBox:focus{border:1px solid #9cbfff;}
QComboBox{background:#1b2c43;color:#e6edf8;border:1px solid #415978;border-radius:8px;padding:7px 10px;min-height:20px;}
QComboBox QAbstractItemView{background:#172a43;selection-background-color:#295fa7;}
QPushButton{background:#2679fa;color:white;border:0;border-radius:8px;padding:9px 15px;font-weight:600;min-height:18px;}
QPushButton:hover{background:#4790ff;}
QPushButton:disabled{background:#32445f;color:#9eafc6;}
QPushButton#secondary{background:#344a69;color:#e3eeff;}
QPushButton#secondary:hover{background:#435e85;}
QPushButton#danger{background:#5c2837;color:#ffd0da;}
QPushButton#danger:hover{background:#783347;}
QPushButton#success{background:#1e7a4c;color:#eafff3;}
QPushButton#success:hover{background:#27945d;}
QTableWidget{border:1px solid #283d57;gridline-color:#293b53;background:#111e33;selection-background-color:#294569;border-radius:8px;}
QTableWidget::item{padding:6px 8px;}
QHeaderView::section{background:#1d304a;color:#afc9ef;padding:9px;border:0;font-weight:650;}
QCheckBox::indicator{width:20px;height:20px;border:2px solid #b1c7e4;border-radius:5px;background:#14243a;}
QCheckBox::indicator:hover{border-color:white;}
QCheckBox::indicator:checked{image:url(__ASSETS__/tick.svg);background:#2477fa;border:2px solid #599aff;}
QTabWidget::pane{border:1px solid #32445c;border-radius:12px;background:#172438;padding:6px;}
QTabWidget QWidget#tabBody{background:#172438;}
QTabBar::tab{background:#111e33;color:#afc9ef;border:1px solid #293b53;border-bottom:0;border-top-left-radius:8px;border-top-right-radius:8px;padding:9px 16px;margin-right:4px;font-weight:600;}
QTabBar::tab:selected{background:#172438;color:#91baff;border-color:#32445c;}
QScrollArea{border:0;background:transparent;}
'''


def theme_colors(theme='light'):
    return THEME_COLORS.get(theme, THEME_COLORS['light'])


def tinted_svg_icon(svg_path, color_hex):
    p = Path(svg_path)
    if not p.exists():
        return QIcon()
    try:
        xml = p.read_text(encoding='utf-8').replace('#bed7ff', color_hex)
        pix = QPixmap()
        if pix.loadFromData(xml.encode('utf-8'), 'SVG'):
            return QIcon(pix)
    except Exception:
        pass
    return QIcon(str(p))


def apply_theme(app, root, theme='light'):
    font_path = Path(os.environ.get('WINDIR', 'C:/Windows')) / 'Fonts' / 'segoeui.ttf'
    if font_path.exists():
        QFontDatabase.addApplicationFont(str(font_path))
    symbol_path = font_path.with_name('seguisym.ttf')
    if symbol_path.exists():
        QFontDatabase.addApplicationFont(str(symbol_path))
    app.setFont(QFont('Segoe UI', 10))
    app.setStyle('Fusion')
    raw = DARK_STYLE if theme == 'dark' else LIGHT_STYLE
    app.setStyleSheet(raw.replace('__ASSETS__', (Path(root) / 'assets').as_posix()))


def field(placeholder='', password=False):
    w = QLineEdit()
    w.setPlaceholderText(placeholder)
    if password:
        w.setEchoMode(QLineEdit.EchoMode.Password)
    return w


def button(text, callback, kind=''):
    w = QPushButton(text)
    w.clicked.connect(callback)
    if kind:
        w.setObjectName(kind)
    return w


def table(headers):
    w = QTableWidget(0, len(headers))
    w.setHorizontalHeaderLabels(headers)
    w.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
    w.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    w.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
    w.setAlternatingRowColors(True)
    w.setWordWrap(True)
    w.verticalHeader().hide()
    return w


def fill(w, rows):
    w.setRowCount(len(rows))
    for i, row in enumerate(rows):
        for j, value in enumerate(row):
            w.setItem(i, j, QTableWidgetItem(str(value)))
    w.resizeRowsToContents()


def render_camera_pixmap(b64_image, target_size, box=None, box_color='#1d63dc'):
    if not b64_image or not isinstance(b64_image, str):
        return None
    try:
        raw = base64.b64decode(b64_image, validate=True)
    except Exception:
        return None
    pix = QPixmap()
    if not pix.loadFromData(raw):
        return None
    if box and len(box) == 4:
        top, right, bottom, left = [int(v) for v in box]
        painter = QPainter(pix)
        pen = QPen(QColor(box_color), 3)
        painter.setPen(pen)
        painter.drawRoundedRect(left, top, max(1, right - left), max(1, bottom - top), 8, 8)
        painter.end()
    if target_size.width() > 20 and target_size.height() > 20:
        return pix.scaled(target_size, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
    return pix
