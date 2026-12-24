# -*- coding: utf-8 -*-
"""디자인 기준값(색·글꼴·강조 규칙)과 전체 스타일시트. 색과 글꼴은 **이 파일에서만** 정한다.

다른 파일은 색 글자(#rrggbb)를 직접 쓰지 않고 `theme.c("이름")` 으로 가져온다.
라이트/다크는 같은 이름표에 다른 값을 둔 두 벌이다.

강조 규칙(조화를 위해 이 세 가지만 쓴다)
  1. 제목(패널 제목·탭): 굵게 + 포인트색 밑줄.
  2. 링크·클릭할 수 있는 글자: 포인트색 + 밑줄.
  3. 경고·오류·성공: 글자색만 바꾸지 않고 색 띠(배경)와 글자를 함께 쓴다.
"""
from __future__ import annotations

from functools import lru_cache

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import QApplication, QStyleFactory

PALETTES = {
    "light": {
        "bg": "#f3f5f8",          # 창 바탕
        "surface": "#ffffff",     # 목록·입력칸·카드 바탕
        "surface_alt": "#eef1f5", # 줄무늬·마우스 올림·머리글
        "border": "#d5dae1",
        "border_strong": "#b3bbc6",
        "text": "#1c2430",
        "text_muted": "#667085",
        "accent": "#1f6feb",      # 포인트(파랑)
        "accent_hover": "#0f5bd0",
        "accent_soft": "#dbe9ff", # 선택 배경
        "on_accent": "#ffffff",
        "success": "#1a7f37", "success_soft": "#dcf5e3",
        "warning": "#9a6700", "warning_soft": "#fff4c7",
        "danger": "#cf222e", "danger_soft": "#ffe1e3",
        "purple": "#8250df",
        # diff·그래프 배지
        "diff_add_bg": "#e6ffed", "diff_add_fg": "#1a7f37",
        "diff_del_bg": "#ffeef0", "diff_del_fg": "#b31d28",
        "diff_add_strong_bg": "#8ae69a", "diff_add_strong_fg": "#0b4a1e",
        "diff_del_strong_bg": "#ffb3bd", "diff_del_strong_fg": "#6e0a16",
        "diff_hunk_bg": "#eaf3ff", "diff_hunk_fg": "#0b5cd5",
        "diff_meta": "#6a737d", "diff_filler": "#e9edf2", "diff_nav": "#e65100",
        "gutter_bg": "#eef1f5", "gutter_fg": "#8a94a3",
        "badge_head": "#ffccbc", "badge_head_bd": "#bf360c",   # Material Deep Orange 100 / 900
        "badge_local": "#d5f0dc", "badge_remote": "#d6e6ff", "badge_tag": "#ecdcff",
        "badge_other": "#eceff1", "badge_bd": "#9aa5b4", "badge_text": "#1c2430",
        # 합친 배지(원격+로컬)용 진한 색 — 구간이 한눈에 갈리도록 흰 글자와 함께 쓴다
        "badge_head_strong": "#e64a19",   # Material Deep Orange 700
        "badge_strong_text": "#ffffff",
        "current_bg": "#e3f5e8", "current_bd": "#2da44e",
        # 브랜치 목록에서 고른 브랜치의 줄기 강조
        "hl_line": "#ff0a8a", "hl_bg": "#ffe0f0", "hl_bg_strong": "#ffb8dc",
    },
    "dark": {
        "bg": "#14181f",
        "surface": "#0f1319",
        "surface_alt": "#1a2029",
        "border": "#2c343f",
        "border_strong": "#424c5a",
        "text": "#dfe5ee",
        "text_muted": "#8b96a5",
        "accent": "#388bfd",
        "accent_hover": "#5ba0ff",
        "accent_soft": "#1d3a63",
        "on_accent": "#ffffff",
        "success": "#3fb950", "success_soft": "#16301f",
        "warning": "#d29922", "warning_soft": "#3a2e0e",
        "danger": "#f85149", "danger_soft": "#3d1a1d",
        "purple": "#a371f7",
        "diff_add_bg": "#12301c", "diff_add_fg": "#56d364",
        "diff_del_bg": "#3a1519", "diff_del_fg": "#ff7b72",
        "diff_add_strong_bg": "#1f6f34", "diff_add_strong_fg": "#d2ffd9",
        "diff_del_strong_bg": "#8e2a33", "diff_del_strong_fg": "#ffd9d6",
        "diff_hunk_bg": "#12263f", "diff_hunk_fg": "#79c0ff",
        "diff_meta": "#8b96a5", "diff_filler": "#1a2029", "diff_nav": "#f0883e",
        "gutter_bg": "#1a2029", "gutter_fg": "#6b7686",
        "badge_head": "#bf360c", "badge_head_bd": "#ff8a65",   # Material Deep Orange 900 / 300
        "badge_local": "#17361f", "badge_remote": "#173055", "badge_tag": "#34244f",
        "badge_other": "#232b36", "badge_bd": "#4a5565", "badge_text": "#dfe5ee",
        "badge_head_strong": "#d84315",   # Material Deep Orange 800
        "badge_strong_text": "#ffffff",
        "current_bg": "#14301c", "current_bd": "#3fb950",
        "hl_line": "#ff3da5", "hl_bg": "#3d1230", "hl_bg_strong": "#6b1a50",
    },
}

# 아이콘 색: 한 번 그려 두는 그림이라 라이트/다크 어느 바탕에서도 보이는 중간 밝기로 정한다.
ICON = {
    "green": "#2da44e", "blue": "#388bfd", "orange": "#e8801a", "red": "#e5484d",
    "purple": "#8957e5", "gray": "#8b96a5", "yellow": "#d9a21b",
}
# 작성자 아바타 원 색(이름을 해시해 고른다)
AVATAR = ["#5b8def", "#2da44e", "#e5484d", "#c9803a", "#8957e5",
          "#1fa6b8", "#4fa66a", "#e8801a", "#d6479a", "#7a8b6f"]

# 글꼴 후보: 앞에서부터 있는 것을 쓴다(Windows 와 우분투 chroot 의 나눔 글꼴 모두에서 동작).
UI_FONTS = ["Segoe UI", "Malgun Gothic", "맑은 고딕", "NanumGothic", "Noto Sans CJK KR",
            "Noto Sans KR", "DejaVu Sans", "sans-serif"]
MONO_FONTS = ["D2Coding", "Cascadia Mono", "Consolas", "NanumGothicCoding",
              "Noto Sans Mono CJK KR", "DejaVu Sans Mono", "monospace"]
UI_POINT = 9.5

_name = "light"


def name() -> str:
    return _name


def c(key: str) -> str:
    """현재 테마의 색(예: c("accent")). 그릴 때마다 불러야 테마 전환이 바로 반영된다."""
    return PALETTES[_name][key]


# 그래프 선 색 150개. 앞 10개는 손으로 고른 뚜렷한 색, 나머지는 앞의 색들과 가장 먼 색을 차례로 골라 만든다.
# 어느 선에 어느 색을 줄지는 models.build_graph 가 정한다(같이 보이는 선끼리는 멀리 떨어진 색).
def _make_lane_colors(count: int = 150) -> list:
    colors = ["#1f6fe0", "#f5820a", "#23963a", "#e0243a", "#8b45d6",
              "#00b8d9", "#ff70c0", "#c9b400", "#8a5530", "#8c939d"]
    pool = [QColor.fromHsv(h, s, v).name() for s, v in ((220, 230), (160, 185), (250, 170), (120, 225))
            for h in range(0, 360, 5)]
    # 밝은 화면·어두운 화면 모두에서 선이 보이는 밝기만 남긴다
    pool = [p for p in dict.fromkeys(pool)
            if p not in colors and 70 <= sum(w * x for w, x in zip((0.299, 0.587, 0.114), _rgb(p))) <= 180]
    gap = {p: min(_color_distance(p, u) for u in colors) for p in pool}
    while len(colors) < count:
        pick = max(gap, key=gap.get)
        del gap[pick]
        colors.append(pick)
        for p in gap:
            gap[p] = min(gap[p], _color_distance(p, pick))
    return colors


@lru_cache(maxsize=None)
def _rgb(name: str) -> tuple:
    q = QColor(name)
    return q.red(), q.green(), q.blue()


def _color_distance(a: str, b: str) -> float:
    """눈에 보이는 색 차이의 근삿값."""
    x, y = _rgb(a), _rgb(b)
    r = (x[0] + y[0]) / 2
    return (2 + r / 256) * (x[0] - y[0]) ** 2 + 4 * (x[1] - y[1]) ** 2 + (2 + (255 - r) / 256) * (x[2] - y[2]) ** 2


LANE_COLORS = _make_lane_colors()
LANE_FAR = 150 ** 2   # 이 거리보다 가까우면 비슷한 색으로 본다


@lru_cache(maxsize=None)
def lane_distance(i: int, j: int) -> float:
    return _color_distance(LANE_COLORS[i], LANE_COLORS[j])


def lane_color(index: int) -> str:
    return LANE_COLORS[index % len(LANE_COLORS)]


def qc(key: str) -> QColor:
    return QColor(c(key))


def ui_font(point: float = UI_POINT, bold: bool = False) -> QFont:
    f = QFont()
    f.setFamilies(UI_FONTS)
    f.setPointSizeF(point)
    f.setBold(bold)
    return f


def mono_font(point: float = 10) -> QFont:
    f = QFont()
    f.setFamilies(MONO_FONTS)
    f.setStyleHint(QFont.Monospace)
    f.setFixedPitch(True)
    f.setPointSizeF(point)
    return f


def _palette() -> QPalette:
    """스타일시트가 닿지 않는 위젯도 같은 색이 되도록 팔레트도 같은 값으로 채운다."""
    p = QPalette()
    R = QPalette.ColorRole
    for role, key in ((R.Window, "bg"), (R.WindowText, "text"), (R.Base, "surface"),
                      (R.AlternateBase, "surface_alt"), (R.Text, "text"), (R.Button, "surface"),
                      (R.ButtonText, "text"), (R.ToolTipBase, "surface"), (R.ToolTipText, "text"),
                      (R.Highlight, "accent"), (R.HighlightedText, "on_accent"),
                      (R.Link, "accent"), (R.PlaceholderText, "text_muted")):
        p.setColor(role, qc(key))
    p.setColor(R.BrightText, qc("danger"))
    for role in (R.Text, R.WindowText, R.ButtonText):
        p.setColor(QPalette.ColorGroup.Disabled, role, qc("text_muted"))
    return p


def _arrow_png(color: str) -> str:
    """드롭다운 버튼의 ▾ 화살표를 직접 그려 임시 폴더에 PNG 로 둔다(스타일시트가 파일 경로를 요구한다).
    스타일 엔진이 기본 화살표를 못 그리는 환경(우분투 등)에서 검은 막대로 보이는 문제를 피한다."""
    import os
    import tempfile
    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QImage, QPainter, QPen
    path = os.path.join(tempfile.gettempdir(), "gitgui_arrow_%s.png" % color.lstrip("#"))
    if not os.path.exists(path):
        img = QImage(20, 20, QImage.Format_ARGB32)
        img.fill(Qt.transparent)
        p = QPainter(img)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setPen(QPen(QColor(color), 2.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawPolyline([QPointF(5, 7.5), QPointF(10, 12.5), QPointF(15, 7.5)])
        p.end()
        img.save(path)
    return path.replace("\\", "/")


def stylesheet() -> str:
    t = dict(PALETTES[_name])
    t["arrow_url"] = _arrow_png(t["text_muted"])
    return """
QMainWindow, QDialog { background: %(bg)s; }
QToolTip { background: %(surface)s; color: %(text)s; border: 1px solid %(border_strong)s;
           border-radius: 4px; padding: 4px 6px; }

QMenuBar { background: %(bg)s; border-bottom: 1px solid %(border)s; }
QMenuBar::item { padding: 5px 10px; border-radius: 4px; background: transparent; }
QMenuBar::item:selected { background: %(accent_soft)s; }
QMenu { background: %(surface)s; border: 1px solid %(border)s; border-radius: 6px; padding: 4px; }
QMenu::item { padding: 5px 26px 5px 12px; border-radius: 4px; }
QMenu::item:selected { background: %(accent_soft)s; color: %(text)s; }
QMenu::item:disabled { color: %(text_muted)s; }
QMenu::separator { height: 1px; background: %(border)s; margin: 4px 8px; }

QToolBar { background: %(bg)s; border: 0; border-bottom: 1px solid %(border)s; spacing: 4px; padding: 4px 6px; }
QToolButton { background: transparent; border: 1px solid transparent; border-radius: 6px; padding: 3px 7px; }
QToolButton:hover { background: %(surface_alt)s; border-color: %(border)s; }
QToolButton:pressed, QToolButton:checked { background: %(accent_soft)s; border-color: %(accent)s; }
QToolButton::menu-indicator { image: none; }
QToolButton::menu-button { background: transparent; border: 0; width: 14px; border-radius: 4px; }
QToolButton::menu-button:hover { background: %(accent_soft)s; }
QToolButton::menu-arrow { image: url("%(arrow_url)s"); width: 10px; height: 10px; }

QPushButton { background: %(surface)s; color: %(text)s; border: 1px solid %(border_strong)s;
              border-radius: 6px; padding: 4px 14px; min-height: 18px; }
QPushButton:hover { background: %(surface_alt)s; border-color: %(accent)s; }
QPushButton:pressed { background: %(accent_soft)s; }
QPushButton:default { border-color: %(accent)s; }
QPushButton:focus { border-color: %(accent)s; }
QPushButton:disabled { color: %(text_muted)s; border-color: %(border)s; }

QLineEdit, QPlainTextEdit, QTextEdit, QTextBrowser, QComboBox, QSpinBox {
    background: %(surface)s; color: %(text)s; border: 1px solid %(border)s; border-radius: 6px;
    padding: 3px 6px; selection-background-color: %(accent)s; selection-color: %(on_accent)s; }
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QComboBox:focus, QSpinBox:focus {
    border-color: %(accent)s; }
QComboBox::drop-down { border: 0; width: 22px; }
/* 고를 항목이나 설명이 길면(긴 커밋 제목·경로) 창이 화면보다 넓어져 확인 버튼을 못 누른다 */
QInputDialog QComboBox, QInputDialog QLabel { max-width: 900px; }

QListWidget, QTreeWidget, QTableView, QTableWidget {
    background: %(surface)s; alternate-background-color: %(surface_alt)s; color: %(text)s;
    border: 1px solid %(border)s; border-radius: 6px; outline: 0;
    selection-background-color: %(accent_soft)s; selection-color: %(text)s; }
QListWidget::item, QTreeWidget::item { padding: 3px 4px; border-radius: 4px; }
QListWidget::item:hover, QTreeWidget::item:hover { background: %(surface_alt)s; }
QListWidget::item:selected, QTreeWidget::item:selected { background: %(accent_soft)s; color: %(text)s; }
QTableView::item:selected { background: %(accent_soft)s; color: %(text)s; }
QHeaderView::section { background: %(surface_alt)s; color: %(text_muted)s; border: 0;
    border-bottom: 1px solid %(border)s; border-right: 1px solid %(border)s;
    padding: 4px 8px; font-weight: 600; }

QTabWidget::pane { border: 1px solid %(border)s; border-radius: 6px; top: -1px; }
QTabBar::tab { background: transparent; color: %(text_muted)s; padding: 6px 14px;
    border: 0; border-bottom: 2px solid transparent; }
QTabBar::tab:hover { color: %(text)s; }
QTabBar::tab:selected { color: %(text)s; font-weight: 600; border-bottom: 2px solid %(accent)s; }

QScrollBar:vertical { background: transparent; width: 11px; margin: 0; }
QScrollBar:horizontal { background: transparent; height: 11px; margin: 0; }
QScrollBar::handle:vertical { background: %(border_strong)s; border-radius: 4px; min-height: 28px; margin: 1px; }
QScrollBar::handle:horizontal { background: %(border_strong)s; border-radius: 4px; min-width: 28px; margin: 1px; }
QScrollBar::handle:hover { background: %(accent)s; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: none; }

QSplitter::handle { background: %(bg)s; }
QSplitter::handle:hover { background: %(accent_soft)s; }
QSplitter::handle:horizontal { width: 5px; }
QSplitter::handle:vertical { height: 5px; }

QStatusBar { background: %(bg)s; color: %(text_muted)s; border-top: 1px solid %(border)s; }
QStatusBar::item { border: 0; }

QProgressBar { background: %(surface_alt)s; border: 0; border-radius: 5px; min-height: 10px;
    max-height: 10px; text-align: center; color: %(text)s; }
QProgressBar::chunk { background: %(accent)s; border-radius: 5px; }

QCheckBox, QRadioButton { spacing: 6px; }
QLabel[role="heading"] { font-weight: 600; color: %(text)s; padding: 2px 2px 3px 2px;
    border-bottom: 2px solid %(accent)s; }
QWidget#opBanner { background: %(warning_soft)s; border: 1px solid %(warning)s; border-radius: 6px; }
QWidget#opBanner QLabel { color: %(warning)s; font-weight: 600; background: transparent; }
""" % t


def apply(theme_name: str):
    """앱 전체에 테마를 적용한다(Fusion 바탕 + 같은 값의 팔레트 + 전역 글꼴 + 스타일시트)."""
    global _name
    _name = theme_name if theme_name in PALETTES else "light"
    app = QApplication.instance()
    # Qt 6.5+ 는 OS가 다크 모드면 네이티브 스타일이 팔레트를 계속 다크로 되돌리려 한다.
    # styleHints 로 의도한 색상 스킴을 명시해 그 동기화를 끈다.
    hints = app.styleHints()
    if hasattr(hints, "setColorScheme"):
        hints.setColorScheme(Qt.ColorScheme.Dark if _name == "dark" else Qt.ColorScheme.Light)
    app.setStyle(QStyleFactory.create("Fusion"))
    app.setPalette(_palette())
    app.setFont(ui_font())
    app.setStyleSheet(stylesheet())
