# -*- coding: utf-8 -*-
"""재사용 위젯: 단일 diff 뷰어 + 커밋 그래프 컬럼 델리게이트."""
from __future__ import annotations

import difflib
import html
import os
import re
import time
from functools import partial

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (QColor, QFont, QFontMetrics, QIcon, QPainter, QPainterPath, QPen, QPixmap,
                           QPolygonF, QTextBlockFormat, QTextCharFormat, QTextCursor)
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QComboBox, QDialog, QFrame,
                               QDialogButtonBox, QFileDialog, QFormLayout,
                               QHBoxLayout, QInputDialog,
                               QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QMenu, QMessageBox,
                               QPlainTextEdit, QProgressBar, QPushButton,
                               QRadioButton, QSplitter,
                               QStyle, QStyledItemDelegate,
                               QTableView, QTableWidget, QTableWidgetItem, QToolTip,
                               QVBoxLayout, QWidget)

from .i18n import tr
from . import theme
from .gitclient import ENCODINGS

# 파일 상태 코드 -> (배경색, 기호). +(추가)/−(삭제)처럼 기호로도 구분되게 한다.
_FILE_STATUS_STYLE = {
    "A": (theme.ICON["green"], "+"), "D": (theme.ICON["red"], "−"), "M": (theme.ICON["orange"], "M"),
    "R": (theme.ICON["purple"], "R"), "C": (theme.ICON["purple"], "C"), "T": (theme.ICON["blue"], "T"),
    "?": (theme.ICON["gray"], "?"), "!": (theme.ICON["gray"], "!"), "U": (theme.ICON["red"], "!"),
}


def amp(text: str) -> str:
    """메뉴·버튼 글의 & 는 단축 글자 표시라 화면에서 사라진다. 이름에 든 & 를 그대로 보이게 한다."""
    return text.replace("&", "&&")


def editor_text(editor: QPlainTextEdit) -> str:
    """편집 창의 글. toPlainText 는 줄바꿈 없는 공백(U+00A0)을 보통 공백으로 바꿔, 고치지 않은 줄까지 달라진다."""
    return editor.document().toRawText().replace("\u2029", "\n").replace("\u2028", "\n")


def status_icon(code: str, size: int = 14) -> QIcon:
    """파일 상태 한 글자 코드를 색 배지 아이콘으로: 목록 텍스트("수정"/"추가" 등)를
    그대로 두고 아이콘만 덧붙여 한눈에 구분되게 한다(가시성 보강)."""
    color, symbol = _FILE_STATUS_STYLE.get(code, (theme.ICON["gray"], "?"))
    pix = QPixmap(size, size)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setBrush(QColor(color))
    p.setPen(Qt.NoPen)
    p.drawRoundedRect(0, 0, size, size, 3, 3)
    f = QFont()
    f.setBold(True)
    f.setPointSize(int(size * 0.55))
    p.setFont(f)
    p.setPen(QColor("white"))
    p.drawText(pix.rect(), Qt.AlignCenter, symbol)
    p.end()
    return QIcon(pix)


def avatar_pixmap(name: str, size: int = 40) -> QPixmap:
    """작성자 이름을 해시한 색 원 안에 이니셜을 넣은 간단한 아바타(네트워크 없이 로컬 생성)."""
    name = (name or "?").strip()
    seed = sum(ord(ch) for ch in name) if name else 0
    color = theme.AVATAR[seed % len(theme.AVATAR)]
    pix = QPixmap(size, size)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setBrush(QColor(color))
    p.setPen(Qt.NoPen)
    p.drawEllipse(0, 0, size, size)
    f = QFont()
    f.setPointSize(int(size * 0.42))
    f.setBold(True)
    p.setFont(f)
    p.setPen(QColor("white"))
    p.drawText(pix.rect(), Qt.AlignCenter, name[:1].upper() or "?")
    p.end()
    return pix


def _stroke(p: QPainter, color: str, w: float = 2.6):
    """아이콘 공통 선: 같은 굵기·둥근 끝·둥근 꺾임, 안쪽은 비움(선 아이콘 스타일)."""
    p.setPen(QPen(QColor(color), w, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    p.setBrush(Qt.NoBrush)


def _arrow(p: QPainter, x: float, y1: float, y2: float, color: str, w: float = 2.6):
    """(x, y1) 에서 (x, y2) 로 가는 선 화살표(머리는 y2 쪽)."""
    _stroke(p, color, w)
    d = 5 if y2 > y1 else -5
    p.drawLine(QPointF(x, y1), QPointF(x, y2))
    p.drawPolyline(QPolygonF([QPointF(x - 5, y2 - d), QPointF(x, y2), QPointF(x + 5, y2 - d)]))


def _tray(p: QPainter):
    _stroke(p, theme.ICON["gray"])
    p.drawPolyline(QPolygonF([QPointF(5, 20), QPointF(5, 27), QPointF(27, 27), QPointF(27, 20)]))


def _page(p: QPainter):
    _stroke(p, theme.ICON["gray"], 2.2)
    p.drawRoundedRect(QRect(7, 3, 18, 25), 3, 3)


def action_icon(kind: str, size: int = 32) -> QIcon:
    """툴바 아이콘(외부 이미지 없이 직접 그림). 모두 같은 선 굵기·둥근 끝의 선 아이콘이고,
    색으로 성격을 나누되 버튼 밑에 글자도 같이 쓴다.
    pull/fetch=받기(초록/파랑 ↓), push=보내기(주황 ↑), sync=둘 다, stage=＋, unstage=－,
    discard=되돌리기(빨강 ↺), stash_save/stash_apply=상자에 넣기/꺼내기."""
    I = theme.ICON
    pix = QPixmap(32, 32)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing, True)
    if kind == "pull":
        _tray(p); _arrow(p, 16, 3, 21, I["green"])
    elif kind == "fetch":
        _tray(p); _arrow(p, 16, 3, 21, I["blue"])
    elif kind == "push":
        _tray(p); _arrow(p, 16, 21, 3, I["orange"])
    elif kind == "sync":
        _tray(p); _arrow(p, 10, 3, 21, I["green"], 2.4); _arrow(p, 22, 21, 3, I["orange"], 2.4)
    elif kind in ("stage", "unstage", "discard"):
        _page(p)
        color = {"stage": I["green"], "unstage": I["orange"], "discard": I["red"]}[kind]
        _stroke(p, color, 2.8)
        if kind == "stage":
            p.drawLine(QPointF(16, 10), QPointF(16, 22)); p.drawLine(QPointF(10, 16), QPointF(22, 16))
        elif kind == "unstage":
            p.drawLine(QPointF(10, 16), QPointF(22, 16))
        else:
            p.drawArc(QRect(9, 9, 14, 14), 90 * 16, 270 * 16)
            p.drawPolyline(QPolygonF([QPointF(19, 5.5), QPointF(15, 9), QPointF(19, 12.5)]))
    elif kind in ("stash_save", "stash_apply"):
        _stroke(p, I["gray"], 2.2)
        p.drawRoundedRect(QRect(5, 17, 22, 11), 3, 3)
        if kind == "stash_save":
            _arrow(p, 16, 2, 20, I["green"])
        else:
            _arrow(p, 16, 20, 2, I["orange"])
    elif kind == "open":
        _stroke(p, I["blue"], 2.2)
        fill = QColor(I["blue"])
        fill.setAlpha(45)
        p.setBrush(fill)
        p.drawPolygon(QPolygonF([QPointF(4, 8), QPointF(12, 8), QPointF(15, 11), QPointF(28, 11),
                                 QPointF(28, 26), QPointF(4, 26)]))
    elif kind == "refresh":
        _stroke(p, I["blue"], 2.8)
        p.drawArc(QRect(6, 6, 20, 20), 60 * 16, 300 * 16)
        p.drawPolyline(QPolygonF([QPointF(21, 2.5), QPointF(21.5, 8), QPointF(16, 8.5)]))
    p.end()
    if size != 32:
        pix = pix.scaled(size, size, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    return QIcon(pix)


_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)")
_HUNK_FULL_RE = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@(.*)$")


def build_partial_patch(file_header: str, raw: list, selected: set, reverse: bool):
    """헝크 하나(raw[0]=@@ 머리글)에서 selected(raw 인덱스)에 든 '-'/'+' 줄만 남긴 패치.

    git apply 방향 기준으로 '선택 안 한 줄'을 중립으로 만든다(git-gui 와 같은 방식):
    - 정방향(스테이지): 선택 안 한 '-' 는 문맥(' ')으로, 선택 안 한 '+' 는 버림
    - 역방향(-R: 언스테이지/되돌리기): 선택 안 한 '+' 는 문맥으로, 선택 안 한 '-' 는 버림
    바뀐 줄이 하나도 없으면 None.
    """
    m = _HUNK_FULL_RE.match(raw[0])
    if not m:
        return None
    out, changed, prev_kept = [], False, True     # out: [표시(" " "-" "+"), 내용, 줄바꿈 없음 표시]
    for i, line in enumerate(raw[1:], start=1):
        tag = line[:1]
        if tag == "\\":                       # "\ No newline at end of file" 은 앞 줄을 따라감
            if prev_kept and out:
                out[-1][2] = line
            continue
        prev_kept = True
        if tag in ("+", "-"):
            if i in selected:
                out.append([tag, line[1:], ""]); changed = True
            elif (tag == "+") == reverse:      # 적용 대상에 이미 있는 줄은 문맥으로, 없는 줄은 버린다
                out.append([" ", line[1:], ""])
            else:
                prev_kept = False
        else:
            out.append([" ", line[1:], ""])
    if not changed:
        return None

    # 줄바꿈 없는 줄은 이전/이후 각 쪽의 맨 끝에만 있을 수 있다. 뒤에 줄이 더 생긴 쪽은 줄바꿈을 붙인다
    # (그러지 않으면 두 줄이 붙어 저장된다).
    def last(i, side):
        return not any(entry[0] in (" ", side) for entry in out[i + 1:])
    result, old, new = [], 0, 0
    for i, (tag, text, mark) in enumerate(out):
        old += tag != "+"
        new += tag != "-"
        if not mark:
            result.append(tag + text)
        elif tag != " ":
            result += [tag + text] + ([mark] if last(i, tag) else [])
        else:
            old_end, new_end = last(i, "-"), last(i, "+")
            if old_end == new_end:
                result += [" " + text] + ([mark] if old_end else [])
            else:
                result += ["-" + text] + ([mark] if old_end else []) + ["+" + text] + ([mark] if new_end else [])
    out = result
    # 삭제한(새로 만든) 파일에서 일부 줄만 고르면 결과에 파일이 남으므로 "삭제/생성" 이 아니라 수정 패치여야 한다.
    old_start, new_start = m.group(1), m.group(2)
    lines = file_header.split("\n")
    for gone, mode, empty, other, count in (("+++ ", "deleted file mode", "+++ /dev/null", "--- ", new),
                                            ("--- ", "new file mode", "--- /dev/null", "+++ ", old)):
        if count and any(x.startswith(mode) for x in lines):
            other_line = next((x for x in lines if x.startswith(other)), None)
            if other_line is None:
                continue
            source = other_line[4:]
            swapped = source.replace("a/", "b/", 1) if gone == "+++ " else source.replace("b/", "a/", 1)
            lines = [gone + swapped if x.startswith(empty) else x
                     for x in lines if not x.startswith((mode, "index "))]
            file_header = "\n".join(lines)
            if gone == "+++ ":
                new_start = "1" if new_start == "0" else new_start
            else:
                old_start = "1" if old_start == "0" else old_start
    head = f"@@ -{old_start},{old} +{new_start},{new} @@{m.group(3)}"
    return file_header + "\n" + head + "\n" + "\n".join(out) + "\n"


def _mk_fmt(bg, fg):
    fmt = QTextCharFormat()
    if bg:
        fmt.setBackground(QColor(bg))
    if fg:
        fmt.setForeground(QColor(fg))
    return fmt


class _LineNumberArea(QWidget):
    """_DiffPane 왼쪽에 붙는 줄 번호 칸."""

    def __init__(self, editor):
        super().__init__(editor)
        self.editor = editor

    def sizeHint(self):
        return QSize(self.editor._line_number_area_width(), 0)

    def paintEvent(self, event):
        self.editor._paint_line_numbers(event)


class _DiffPane(QPlainTextEdit):
    """나란히 보기의 한쪽 컬럼(읽기 전용).

    interactive=True 면 헝크 위에서 우클릭해 스테이지/언스테이지/되돌리기를
    할 수 있다(작업 트리 파일에서만 사용, 커밋 히스토리 diff 는 읽기 전용).
    goto_next_hunk/goto_prev_hunk 로 이동한 헝크는 테두리로 감싸 강조한다.
    """

    peer = None     # 나란히 보기의 반대쪽

    def __init__(self, parent=None, interactive: bool = False):
        super().__init__(parent)
        self.setReadOnly(True)
        self.setLineWrapMode(QPlainTextEdit.NoWrap)
        f = theme.mono_font()
        self.setFont(f)
        self._fmts, self._backgrounds, self._painted = [], {}, set()
        self._nav_highlight = None   # [(start_row, end_row), ...] — 이전/다음 변경으로 강조할, 실제로 바뀐 줄 묶음
        self._hunks: list = []       # [(start_row, end_row, ndel, nadd, patch), ...]
        self._interactive = interactive
        self._side = "L"             # "L"=왼쪽(이전, '-' 줄) / "R"=오른쪽(이후, '+' 줄)
        self._ctx_path = None
        self._ctx_staged = False
        self.on_hunk_action = None   # Callable[[str, str, str], None] (action, path, patch)
        if interactive:
            self.setContextMenuPolicy(Qt.CustomContextMenu)
            self.customContextMenuRequested.connect(self._show_hunk_menu)

        # 줄마다 실제 파일 줄 번호(왼쪽=이전 파일, 오른쪽=이후 파일). 머리글/빈 채움 줄은 None.
        self._line_nums: list = []
        self._line_number_area = _LineNumberArea(self)
        self.updateRequest.connect(self._update_line_number_area)
        self._update_line_number_area_width()

    # ------------------------------------------------------ 줄 색칠
    _BREAKS = {0x0D: "␍", 0x2028: "␤", 0x2029: "␤", 0xFDD0: "\ufffd", 0xFDD1: "\ufffd"}

    def set_lines(self, lines: list, fmts: list, backgrounds: dict):
        """글을 넣고 보이는 줄만 칠한다. 나머지는 스크롤해서 보일 때 칠한다(큰 diff 에서 화면이 멈추지 않게).
        fmts[i]: 글자 서식, 구간 목록을 만드는 함수, 또는 None. backgrounds: {줄: 배경색 이름}."""
        self._fmts, self._backgrounds, self._painted = [], {}, set()    # 글을 바꾸는 동안에는 칠하지 않는다
        # 줄 가운데의 CR 등을 Qt 는 새 줄로 나눈다. 그러면 좌우가 어긋나고 우클릭이 다른 헝크를 고르므로 기호로 바꾼다
        self.setPlainText(("\n".join(lines) + "\n").replace("\r\n", "\n")[:-1].translate(self._BREAKS))
        self._fmts, self._backgrounds = fmts, backgrounds
        self._paint_visible_rows()

    def _paint_visible_rows(self):
        first = self.firstVisibleBlock()
        rows = self.viewport().height() // max(1, self.fontMetrics().height()) + 2
        block, todo = first, []
        while block.isValid() and block.blockNumber() < min(first.blockNumber() + rows, len(self._fmts)):
            if block.blockNumber() not in self._painted:
                todo.append(block)
            block = block.next()
        if not todo:
            return
        cur = QTextCursor(self.document())
        cur.beginEditBlock()    # 줄마다 다시 배치하지 않게 한 묶음으로 칠한다
        for block in todo:
            row = block.blockNumber()
            self._painted.add(row)
            name = self._backgrounds.get(row)
            if name:
                bf = QTextBlockFormat()
                bf.setBackground(theme.qc(name))
                cur.setPosition(block.position())
                cur.setBlockFormat(bf)
            fmt, text = self._fmts[row], block.text()
            if fmt is None:
                continue
            for start, end, f in fmt() if callable(fmt) else [(0, len(text), fmt)]:
                # Qt 는 UTF-16 단위로 센다. 이모지처럼 두 칸인 글자 뒤는 파이썬 위치와 어긋난다.
                start, end = (len(text[:i].encode("utf-16-le", "surrogatepass")) // 2 for i in (start, end))
                cur.setPosition(block.position() + start)
                cur.setPosition(block.position() + end, QTextCursor.KeepAnchor)
                cur.setCharFormat(f)
        cur.endEditBlock()

    def changeEvent(self, event):
        """Ctrl+휠로 글자 크기를 바꾸면 반대쪽도 같이 바꾼다(한쪽만 바뀌면 줄이 어긋난다)."""
        super().changeEvent(event)
        if event.type() == QEvent.FontChange and self.peer is not None:
            self._update_line_number_area_width()
            self._paint_visible_rows()
            if self.peer.font() != self.font():
                self.peer.setFont(self.font())

    def scrollContentsBy(self, dx, dy):
        super().scrollContentsBy(dx, dy)
        if dy:
            self._paint_visible_rows()

    # ------------------------------------------------------ 줄 번호 칸
    def set_line_numbers(self, nums: list):
        self._line_nums = nums
        self._update_line_number_area_width()
        self._line_number_area.update()

    def _line_number_area_width(self) -> int:
        biggest = max((n for n in self._line_nums if n), default=1)
        return 10 + self.fontMetrics().horizontalAdvance("9") * len(str(biggest))

    def _update_line_number_area_width(self):
        self.setViewportMargins(self._line_number_area_width(), 0, 0, 0)

    def _update_line_number_area(self, rect, dy):
        if dy:
            self._line_number_area.scroll(0, dy)
        else:
            self._line_number_area.update(0, rect.y(), self._line_number_area.width(), rect.height())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        cr = self.contentsRect()
        self._line_number_area.setGeometry(
            QRect(cr.left(), cr.top(), self._line_number_area_width(), cr.height()))
        self._paint_visible_rows()

    def _paint_line_numbers(self, event):
        painter = QPainter(self._line_number_area)
        painter.fillRect(event.rect(), theme.qc("gutter_bg"))
        painter.setPen(theme.qc("gutter_fg"))
        block = self.firstVisibleBlock()
        top = int(self.blockBoundingGeometry(block).translated(self.contentOffset()).top())
        while block.isValid() and top <= event.rect().bottom():
            bottom = top + int(self.blockBoundingRect(block).height())
            n = block.blockNumber()
            num = self._line_nums[n] if n < len(self._line_nums) else None
            if num and bottom >= event.rect().top():
                painter.drawText(0, top, self._line_number_area.width() - 5,
                                 self.fontMetrics().height(), Qt.AlignRight, str(num))
            block = block.next()
            top = bottom

    def _show_hunk_menu(self, pos):
        # 파일이 없으면 커밋·브랜치 비교·충돌 화면이다. 거기서 적용하면 작업 폴더의 엉뚱한 파일이 바뀐다
        if not self._hunks or not self.on_hunk_action or self._ctx_path is None:
            return
        row = self.cursorForPosition(pos).blockNumber()
        hunk = next((h for h in self._hunks if h[0] <= row <= h[1]), None)
        if hunk is None:
            return
        patch = hunk[4]
        # 줄 단위: 드래그로 고른 줄들(선택이 없으면 우클릭한 줄)을 이 패널 쪽 줄('-'=왼쪽,
        # '+'=오른쪽)에 대응시켜 그 줄만 담은 패치를 만든다.
        cur = self.textCursor()
        if cur.hasSelection():
            doc = self.document()
            a = doc.findBlock(cur.selectionStart()).blockNumber()
            end = cur.selectionEnd()
            if doc.findBlock(end).position() == end:    # 다음 줄 맨 앞까지만 끈 것은 그 줄을 고른 게 아니다
                end -= 1
            b = doc.findBlock(end).blockNumber()
            rows = range(min(a, b), max(a, b) + 1)
        else:
            rows = [row]
        rowmap = hunk[7] if self._side == "L" else hunk[8]
        picked = {rowmap[r] for r in rows if r in rowmap}

        def lines_patch(reverse):
            return build_partial_patch(hunk[5], hunk[6], picked, reverse) if picked else None

        menu = QMenu(self)
        n = len(picked)
        if self._ctx_staged:
            menu.addAction(tr("이 헝크 언스테이지"),
                           lambda: self.on_hunk_action("unstage", self._ctx_path, patch))
            if n:
                menu.addAction(tr(f"선택한 줄만 언스테이지 ({n}줄)"),
                               lambda: self.on_hunk_action("unstage", self._ctx_path, lines_patch(True)))
        else:
            menu.addAction(tr("이 헝크 스테이지"),
                           lambda: self.on_hunk_action("stage", self._ctx_path, patch))
            menu.addAction(tr("이 헝크 되돌리기"),
                           lambda: self.on_hunk_action("discard", self._ctx_path, patch))
            if n:
                menu.addSeparator()
                menu.addAction(tr(f"선택한 줄만 스테이지 ({n}줄)"),
                               lambda: self.on_hunk_action("stage", self._ctx_path, lines_patch(False)))
                menu.addAction(tr(f"선택한 줄만 되돌리기 ({n}줄)"),
                               lambda: self.on_hunk_action("discard", self._ctx_path, lines_patch(True)))
        menu.exec(self.viewport().mapToGlobal(pos))
        menu.deleteLater()

    def paintEvent(self, event):
        super().paintEvent(event)
        if self._nav_highlight is None:
            return
        # 테두리는 글자를 침범해 읽기 어려웠다. 바뀐 줄 묶음마다 ① 옅은 포인트색 덮개(글자는 그대로 읽힘)
        # ② 왼쪽 굵은 띠, 두 가지로만 표시한다. 바뀌지 않은 줄은 칠하지 않는다.
        painter = QPainter(self.viewport())
        tint = QColor(theme.qc("diff_nav"))
        tint.setAlpha(30)
        for start_no, end_no in self._nav_highlight:
            start = self.document().findBlockByNumber(start_no)
            end = self.document().findBlockByNumber(end_no)
            if not start.isValid() or not end.isValid():
                continue
            top = int(self.blockBoundingGeometry(start).translated(self.contentOffset()).top())
            bottom = int(self.blockBoundingGeometry(end).translated(self.contentOffset()).bottom())
            if bottom < 0 or top > self.viewport().height():
                continue   # 지금 화면 밖이면 그릴 필요 없음
            painter.fillRect(QRect(0, top, self.viewport().width(), bottom - top), tint)
            painter.fillRect(QRect(0, top, 4, bottom - top), theme.qc("diff_nav"))


class _DiffConnector(QWidget):
    """나란히 보기에서 좌/우 패널 사이, 지워진 줄 묶음과 추가된 줄 묶음을
    사다리꼴 선으로 이어주는 좁은 가운데 영역. 두 묶음의 줄 수가 다르면
    위/아래가 비스듬히 이어져 "이 블록이 저 블록으로 바뀌었다"가 한눈에
    보인다(참고로 보여준 커넥터 화살표 diff 뷰와 같은 방식)."""

    def __init__(self, left: QPlainTextEdit, right: QPlainTextEdit, parent=None):
        super().__init__(parent)
        self._left = left
        self._right = right
        self._groups: list = []
        self.setFixedWidth(26)
        left.verticalScrollBar().valueChanged.connect(lambda _v: self.update())
        right.verticalScrollBar().valueChanged.connect(lambda _v: self.update())

    def set_groups(self, groups: list):
        self._groups = groups
        self.update()

    def _row_y(self, pane: QPlainTextEdit, line_no: int, bottom: bool) -> int:
        block = pane.document().findBlockByNumber(line_no)
        if not block.isValid():
            return 0
        geo = pane.blockBoundingGeometry(block).translated(pane.contentOffset())
        y = int(geo.bottom() if bottom else geo.top())
        # 패널과 가운데 커넥터가 서로 형제 위젯이라 좌표계가 달라서,
        # 전역 좌표를 거쳐 이쪽 좌표로 옮긴다.
        return self.mapFromGlobal(pane.viewport().mapToGlobal(QPoint(0, y))).y()

    # 묶음 종류별 색(채움, 선) — 삭제만=빨강, 추가만=초록, 교체=주황
    _COLOR_KEYS = {"del": "diff_del_fg", "add": "diff_add_fg", "mod": "diff_nav"}

    def paintEvent(self, event):
        if not self._groups:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        w = self.width()
        h = self.height()
        # 좌우는 줄이 나란하므로 보이는 줄 범위에 걸친 묶음만 그린다(묶음이 많으면 스크롤이 멈춘다)
        first = min(p.firstVisibleBlock().blockNumber() for p in (self._left, self._right))
        last = first + h // max(1, self._left.fontMetrics().height()) + 2
        for start, ndels, nadds in self._groups:
            if start > last:
                break
            if start + max(ndels, nadds) < first:
                continue
            # 한쪽이 0줄이면(순수 삭제/추가) 그쪽은 묶음 위치의 한 점으로 모아
            # 쐐기 모양이 되게 한다 — "여기 있던 줄이 없어졌다/새로 생겼다".
            lt = self._row_y(self._left, start, bottom=False)
            lb = self._row_y(self._left, start + ndels - 1, bottom=True) if ndels else lt
            rt = self._row_y(self._right, start, bottom=False)
            rb = self._row_y(self._right, start + nadds - 1, bottom=True) if nadds else rt
            kind = "mod" if ndels and nadds else ("del" if ndels else "add")
            line = theme.qc(self._COLOR_KEYS[kind])
            fill = QColor(line)
            fill.setAlpha(70)
            painter.setBrush(fill)
            painter.setPen(QPen(line, 1))
            if max(lt, lb, rt, rb) < 0 or min(lt, lb, rt, rb) > h:
                continue   # 화면 밖이면 그리지 않음
            poly = QPolygonF([
                QPointF(0, lt), QPointF(w, rt), QPointF(w, rb), QPointF(0, lb),
            ])
            painter.drawPolygon(poly)


class SideBySideDiffView(QWidget):
    """unified diff 텍스트를 좌(이전)/우(이후) 두 컬럼으로 나눠 보여준다.
    항상 이 모습이 기본이자 유일한 모습이다 — 통합(한 칼럼) 보기로 되돌리는
    토글은 없다.

    같은 헝크 안에서 연속된 '-' 줄들과 연속된 '+' 줄들을 줄 단위로 나란히
    짝지어 배치한다(개수가 다르면 짧은 쪽을 빈 줄로 채움) — diff-to-side-by-side
    변환의 표준적인 방식으로, 완벽한 줄 단위 정렬은 아니지만 리뷰용으로 충분하다.
    가운데 _DiffConnector 가 지워진/추가된 줄 묶음을 선으로 이어 보여주고,
    각 헝크 머리글 줄에 그 헝크의 -N/+M 줄 수를 붙여 보여준다.
    goto_next_hunk()/goto_prev_hunk() 로 헝크 단위로 이동하며 양쪽 패널을
    함께 테두리로 강조한다. interactive=True 면 헝크 우클릭 메뉴도 된다.
    """

    def __init__(self, parent=None, interactive: bool = False):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(1)
        self.left = _DiffPane(self, interactive=interactive)
        self.right = _DiffPane(self, interactive=interactive)
        self.right._side = "R"
        self.left.peer, self.right.peer = self.right, self.left
        self._connector = _DiffConnector(self.left, self.right)
        lay.addWidget(self.left)
        lay.addWidget(self._connector)
        lay.addWidget(self.right)

        self._syncing = False
        self.left.verticalScrollBar().valueChanged.connect(
            lambda v: self._sync(self.right, v))
        self.right.verticalScrollBar().valueChanged.connect(
            lambda v: self._sync(self.left, v))

        self._hunks: list = []   # [(start_row, end_row, ndel, nadd, patch), ...]
        self._nav_index = -1

    @property
    def on_hunk_action(self):
        return self.left.on_hunk_action

    @on_hunk_action.setter
    def on_hunk_action(self, fn):
        self.left.on_hunk_action = fn
        self.right.on_hunk_action = fn

    def _sync(self, other, value):
        if self._syncing:
            return
        self._syncing = True
        other.verticalScrollBar().setValue(value)
        self._syncing = False

    def show_text(self, text: str, path: str = None, staged: bool = False):
        left_lines, right_lines, lfmt, rfmt, groups, hunks, lnum, rnum = self._split(text or "")
        # 변경 줄은 글자 뒤만이 아니라 줄 전체 폭을 칠하고, 반대편의 빈 채움 줄은
        # 회색으로 칠해 "이쪽엔 대응하는 줄이 없다"를 보이게 한다.
        lbg, rbg = {}, {}
        for start, ndels, nadds in groups:
            for i in range(max(ndels, nadds)):
                lbg[start + i] = "diff_del_bg" if i < ndels else "diff_filler"
                rbg[start + i] = "diff_add_bg" if i < nadds else "diff_filler"
        self.left.set_lines(left_lines, lfmt, lbg)
        self.right.set_lines(right_lines, rfmt, rbg)
        self.left.set_line_numbers(lnum)
        self.right.set_line_numbers(rnum)
        self._connector.set_groups(groups)
        self._hunks = hunks
        self._change_groups = groups   # 이전/다음 변경 강조가 "실제로 바뀐 줄"만 칠하는 데 쓴다
        self._nav_index = -1
        for pane in (self.left, self.right):
            pane._hunks = hunks
            pane._ctx_path, pane._ctx_staged = path, staged
            pane._nav_highlight = None
            pane.viewport().update()

    @staticmethod
    def _split(text):
        fmt_add = _mk_fmt(theme.c("diff_add_bg"), theme.c("diff_add_fg"))
        fmt_del = _mk_fmt(theme.c("diff_del_bg"), theme.c("diff_del_fg"))
        fmt_add_strong = _mk_fmt(theme.c("diff_add_strong_bg"), theme.c("diff_add_strong_fg"))   # 수정된 줄에서 실제로 바뀐 글자
        fmt_del_strong = _mk_fmt(theme.c("diff_del_strong_bg"), theme.c("diff_del_strong_fg"))
        fmt_hunk = _mk_fmt(theme.c("diff_hunk_bg"), theme.c("diff_hunk_fg"))
        fmt_meta = _mk_fmt(None, theme.c("diff_meta"))

        def char_spans(old: str, new: str, is_left: bool) -> list:
            """같은 줄이 양쪽에 다 있을 때(수정된 줄) 어느 글자가 바뀌었는지
            찾아 그 구간만 진한 색으로, 그대로인 구간은 옅은 색으로 돌려준다
            (줄 전체가 아니라 '여기가 바뀌었다'를 한눈에 보여주기 위함)."""
            base, strong = (fmt_del, fmt_del_strong) if is_left else (fmt_add, fmt_add_strong)
            sm = difflib.SequenceMatcher(None, old, new)
            spans = []
            for tag, i1, i2, j1, j2 in sm.get_opcodes():
                start, end = (i1, i2) if is_left else (j1, j2)
                if end <= start:
                    continue
                spans.append((start, end, base if tag == "equal" else strong))
            return spans

        left, right, lfmt, rfmt = [], [], [], []
        lnum, rnum = [], []   # 줄마다 실제 파일 줄 번호(머리글/빈 채움 줄은 None)
        old_no = new_no = 0
        dels, adds = [], []
        dels_idx, adds_idx = [], []   # 각 '-'/'+' 줄이 cur_hunk_raw 의 몇 번째인지(줄 단위 스테이징용)
        groups = []     # [(start_row, ndels, nadds), ...] — 연속 변경 묶음(삭제만/추가만/교체, 커넥터·줄 배경용)
        # [(start_row, end_row, ndel, nadd, patch, file_header, raw_lines, lmap, rmap), ...]
        # — 헝크(@@) 단위(이동/강조/우클릭용). lmap/rmap: 화면 행 -> raw_lines 인덱스.
        hunks = []
        header_lines: list = []   # 첫 헝크 전까지의 "diff --git"/"---"/"+++" 등 — 단일 파일 diff 가정
        cur_hunk_start = None
        cur_hunk_raw: list = []
        cur_lmap: dict = {}
        cur_rmap: dict = {}

        def flush():
            nonlocal old_no, new_no
            n = max(len(dels), len(adds))
            if dels or adds:
                groups.append((len(left), len(dels), len(adds)))
            for i in range(n):
                d = dels[i] if i < len(dels) else ""
                a = adds[i] if i < len(adds) else ""
                if d and dels_idx[i] is not None:
                    cur_lmap[len(left)] = dels_idx[i]
                if a and adds_idx[i] is not None:
                    cur_rmap[len(right)] = adds_idx[i]
                left.append(d)
                right.append(a)
                lnum.append(old_no + i if d else None)
                rnum.append(new_no + i if a else None)
                if d and a:
                    lfmt.append(partial(char_spans, d, a, True))      # 비교는 그 줄이 보일 때 한다
                    rfmt.append(partial(char_spans, d, a, False))
                else:
                    lfmt.append(fmt_del if d else None)
                    rfmt.append(fmt_add if a else None)
            old_no += len(dels)
            new_no += len(adds)
            dels.clear()
            adds.clear()
            dels_idx.clear()
            adds_idx.clear()

        def close_hunk(end_row):
            nonlocal cur_hunk_start, cur_hunk_raw, cur_lmap, cur_rmap
            if cur_hunk_start is None:
                return
            s = cur_hunk_start
            ndel = sum(1 for i in range(s, end_row + 1) if left[i].startswith("-"))
            nadd = sum(1 for i in range(s, end_row + 1) if right[i].startswith("+"))
            # 헝크 머리글에 "-N"/"+M" 줄 수를 붙여, 어느 쪽에 몇 줄이 바뀌었는지
            # 바로 보이게 한다("왼쪽에 -가 몇 개고 오른쪽에 +가 몇 갠지" 피드백).
            if ndel:
                left[s] = left[s] + f"   (-{ndel})"
            if nadd:
                right[s] = right[s] + f"   (+{nadd})"
            patch = "\n".join(header_lines) + "\n" + "\n".join(cur_hunk_raw) + "\n"
            hunks.append((s, end_row, ndel, nadd, patch, "\n".join(header_lines),
                          list(cur_hunk_raw), cur_lmap, cur_rmap))
            cur_hunk_start = None
            cur_hunk_raw = []
            cur_lmap, cur_rmap = {}, {}

        lines = text.split("\n")
        if lines and lines[-1] == "":
            lines = lines[:-1]
        for line in lines:
            # 헝크 안에서는 "diff " 만 새 파일의 시작이다. "---"/"+++" 로 시작해도 지운/더한 본문 줄이다.
            # untracked 파일(cur_hunk_start is None, header_lines 없음)의 "+ ++i" → "+++i" 도 헤더로 오인하지 않는다.
            is_meta = cur_hunk_start is None and (
                line.startswith(("index ", "new file", "deleted file", "similarity ", "rename ",
                                 "old mode", "new mode", "+++ b/", "+++ /dev/null", "--- a/", "--- /dev/null"))
                or (bool(header_lines) and line.startswith(("+++ ", "--- ")))
            )
            if line.startswith("diff ") or is_meta:
                flush()
                close_hunk(len(left) - 1)
                if not hunks:
                    header_lines.append(line)
                left.append(line); lfmt.append(fmt_meta); lnum.append(None)
                right.append(line); rfmt.append(fmt_meta); rnum.append(None)
            elif line.startswith("@@"):
                flush()
                close_hunk(len(left) - 1)
                m = _HUNK_RE.match(line)
                if m:
                    old_no, new_no = int(m.group(1)), int(m.group(2))
                cur_hunk_start = len(left)
                cur_hunk_raw = [line]
                left.append(line); lfmt.append(fmt_hunk); lnum.append(None)
                right.append(line); rfmt.append(fmt_hunk); rnum.append(None)
            elif line.startswith("-") and cur_hunk_start is not None:     # 헝크 밖의 "---" 는 커밋 설명과 목록 사이의 구분선
                dels_idx.append(len(cur_hunk_raw))
                cur_hunk_raw.append(line)
                dels.append(line)
            elif line.startswith("+"):
                adds_idx.append(len(cur_hunk_raw) if cur_hunk_start is not None else None)
                if cur_hunk_start is not None:
                    cur_hunk_raw.append(line)
                adds.append(line)
            else:
                flush()
                if cur_hunk_start is not None:
                    cur_hunk_raw.append(line)
                if cur_hunk_start is None or line.startswith("\\"):
                    # 헝크 밖 줄, "\ No newline at end of file" 은 실제 파일 줄이 아님
                    lnum.append(None); rnum.append(None)
                else:
                    lnum.append(old_no); rnum.append(new_no)
                    old_no += 1
                    new_no += 1
                left.append(line); lfmt.append(None)
                right.append(line); rfmt.append(None)
        flush()
        close_hunk(len(left) - 1)
        return left, right, lfmt, rfmt, groups, hunks, lnum, rnum

    # ------------------------------------------------- 이전/다음 변경으로 이동
    def goto_next_hunk(self):
        self._goto_hunk(1)

    def goto_prev_hunk(self):
        self._goto_hunk(-1)

    def _goto_hunk(self, direction: int):
        if not self._hunks:
            return
        self._nav_index = (self._nav_index + direction) % len(self._hunks)
        start_row, end_row = self._hunks[self._nav_index][:2]
        start = self.left.document().findBlockByNumber(start_row)
        if not start.isValid():
            return
        # 캐럿은 줄 맨 앞(칸 0)에만 둔다 — 범위 전체를 실제 선택(selection)으로
        # 잡으면 Qt 가 가로 스크롤을 제멋대로 옆으로 끌고 간다("스크롤이 옆으로
        # 드래그되면 안 돼" 버그). 강조는 테두리 오버레이로만, 양쪽 패널 모두에 한다.
        self.left.setTextCursor(QTextCursor(start))
        self.left.centerCursor()   # 스크롤 동기화로 right 도 같이 움직인다
        self.left.horizontalScrollBar().setValue(0)
        self.right.horizontalScrollBar().setValue(0)
        # 헝크 전체(@@ 머리글·바뀌지 않은 앞뒤 줄 포함)가 아니라, 그 안에서 실제로 바뀐 줄 묶음만 강조한다.
        ranges = [(gs, gs + max(nd, na) - 1) for gs, nd, na in getattr(self, "_change_groups", [])
                  if start_row <= gs <= end_row]
        self.left._nav_highlight = ranges or [(start_row, end_row)]
        self.right._nav_highlight = ranges or [(start_row, end_row)]
        self.left.viewport().update()
        self.right.viewport().update()


class DiffPanel(QWidget):
    """나란히 보기(좌=이전/우=이후) diff 패널. "▲ 이전 변경"/"▼ 다음 변경"
    버튼으로 헝크 단위 이동을 제공하고, interactive=True 면 헝크 우클릭으로
    스테이지/언스테이지/되돌리기도 된다. 통합(한 칼럼) 보기 토글은 없다 —
    항상 나란히 보기가 기본이자 유일한 모습이다."""

    def __init__(self, parent=None, interactive: bool = False):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)

        toggle_row = QHBoxLayout()
        # 왼쪽 위: 지금 보고 있는 파일 이름과 상태(수정/추가/삭제/이름 변경), 줄 수
        self.title_label = QLabel()
        self.title_label.setTextFormat(Qt.RichText)
        toggle_row.addWidget(self.title_label)
        toggle_row.addStretch(1)
        self._prev_hunk_btn = QPushButton(tr("▲ 이전 변경"))
        self._prev_hunk_btn.setToolTip(tr("이전으로 변경된 부분으로 이동해 강조 표시"))
        self._prev_hunk_btn.clicked.connect(lambda: self.view.goto_prev_hunk())
        self._next_hunk_btn = QPushButton(tr("▼ 다음 변경"))
        self._next_hunk_btn.setToolTip(tr("다음으로 변경된 부분으로 이동해 강조 표시"))
        self._next_hunk_btn.clicked.connect(lambda: self.view.goto_next_hunk())
        toggle_row.addWidget(self._prev_hunk_btn)
        toggle_row.addWidget(self._next_hunk_btn)
        lay.addLayout(toggle_row)

        self._enc_label = QLabel()
        self._enc_band = _encoding_band(self._enc_label)
        self._enc_combo = QComboBox()
        self._enc_combo.addItem(tr("자동"), None)
        for name in ENCODINGS:
            self._enc_combo.addItem(encoding_name(name), name)
        self._enc_combo.activated.connect(lambda i: self._on_encoding(self._enc_combo.itemData(i)))
        self._enc_band.layout().addWidget(self._enc_combo)
        self._on_encoding = None
        self._shown = ("", None, False)
        self._enc_band.hide()
        lay.addWidget(self._enc_band)

        self.view = SideBySideDiffView(interactive=interactive)
        lay.addWidget(self.view)

    @property
    def on_hunk_action(self):
        return self.view.on_hunk_action

    @on_hunk_action.setter
    def on_hunk_action(self, fn):
        self.view.on_hunk_action = fn

    def set_encoding_note(self, note: str, current: str, on_pick):
        """인코딩 안내 띠를 보인다. on_pick(인코딩 또는 None=자동)."""
        self._enc_label.setText(note)
        self._enc_combo.setCurrentIndex(max(0, self._enc_combo.findData(current)))
        self._on_encoding = on_pick
        self._enc_band.show()

    def show_text(self, text: str, path: str = None, staged: bool = False):
        self._enc_band.hide()
        self._shown = (text, path, staged)
        self.view.show_text(text, path=path, staged=staged)
        has_hunks = bool(self.view._hunks)
        self._prev_hunk_btn.setEnabled(has_hunks)
        self._next_hunk_btn.setEnabled(has_hunks)
        self.title_label.setText(_diff_title(text or "", self.view._hunks))


    def restyle(self):
        """테마가 바뀌면 보던 자리 그대로 새 색으로 다시 칠한다."""
        v, (text, path, staged) = self.view, self._shown
        bar, nav, marks = v.left.verticalScrollBar(), v._nav_index, v.left._nav_highlight
        pos = bar.value()
        v.show_text(text, path=path, staged=staged)
        v._nav_index = nav
        v.left._nav_highlight = v.right._nav_highlight = marks
        bar.setValue(pos)
        self.title_label.setText(_diff_title(text or "", v._hunks))


# diff 파일 상태 → (글자, 색). 색만으로 구분하지 않도록 글자를 같이 쓴다.
_FILE_STATUS = {
    "added": (tr("추가"), "diff_add_fg"),
    "deleted": (tr("삭제"), "diff_del_fg"),
    "renamed": (tr("이름 변경"), "purple"),
    "modified": (tr("수정"), "warning"),
}


def _diff_files(text: str) -> list:
    """unified diff 텍스트 → [(경로, 상태), ...] (상태는 _FILE_STATUS 키)."""
    files = []
    for line in text.split("\n"):
        if line.startswith("diff --git "):
            # "diff --git a/X b/Y" — 이후 경로(b/ 쪽)를 쓴다. X 와 Y 가 같으면 반으로 나눈다(경로에 " b/" 가 들어 있어도 맞다)
            pair = line[11:]
            half = pair[len(pair) // 2 + 3:]
            path = half if pair == f"a/{half} b/{half}" else pair.split(" b/", 1)[-1]
            files.append([path, "modified"])
        elif not files:
            continue
        elif line.startswith("new file mode"):
            files[-1][1] = "added"
        elif line.startswith("deleted file mode"):
            files[-1][1] = "deleted"
        elif line.startswith("rename from"):
            files[-1][1] = "renamed"
    return [tuple(f) for f in files]


def _diff_title(text: str, hunks: list) -> str:
    files = _diff_files(text)
    ndel = sum(h[2] for h in hunks)
    nadd = sum(h[3] for h in hunks)
    counts = (f'&nbsp;&nbsp;<span style="color:{theme.c("diff_del_fg")}">-{ndel}</span>'
              f' <span style="color:{theme.c("diff_add_fg")}">+{nadd}</span>')
    if not files:
        return ""
    if len(files) == 1:
        path, st = files[0]
        word, color = _FILE_STATUS[st]
        color = theme.c(color)
        return (f'<b>{html.escape(path)}</b>&nbsp;&nbsp;'
                f'<span style="color:{color}">[{word}]</span>{counts}')
    by = {}
    for _p, st in files:
        by[st] = by.get(st, 0) + 1
    parts = " · ".join(f'<span style="color:{theme.c(_FILE_STATUS[k][1])}">{_FILE_STATUS[k][0]} {v}</span>'
                       for k, v in by.items())
    return tr(f"<b>파일 {len(files)}개 변경</b>&nbsp;&nbsp;({parts}){counts}")


class CheckoutDialog(QDialog):
    """그래프 행 더블클릭/우클릭 "체크아웃…" 창.

    그 커밋에 있는 기존 브랜치로 이동하거나, 이름을 받아 그 커밋에서 새
    브랜치를 만들어 이동한다(분리된 HEAD 로 가는 선택지는 두지 않는다).
    branches: [(이름, "local"|"remote", 현재 브랜치 여부), ...]
    result(): ("branch", 이름, 종류) 또는 ("new", 새 브랜치 이름)
    """

    def __init__(self, parent, short_hash: str, subject: str, branches: list):
        super().__init__(parent)
        self.setWindowTitle(tr("체크아웃"))
        self.setMinimumWidth(380)
        self._branches = branches
        lay = QVBoxLayout(self)
        title = QLabel(tr(f"커밋 {short_hash}  {subject}"))
        title.setTextFormat(Qt.PlainText)       # 제목에 <b> 같은 글자가 있어도 그대로 보인다
        lay.addWidget(title)

        self.existing_rb = QRadioButton(tr("기존 브랜치로 이동"))
        self.branch_combo = QComboBox()
        for name, kind, current in branches:
            label = tr(f"{name} (로컬)") if kind == "local" else tr(f"{name} (원격)")
            self.branch_combo.addItem(label + (tr(" — 현재") if current else ""))
        lay.addWidget(self.existing_rb)
        lay.addWidget(self.branch_combo)

        self.new_rb = QRadioButton(tr("새 브랜치 만들어서 이동"))
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText(tr("새 브랜치 이름"))
        lay.addWidget(self.new_rb)
        lay.addWidget(self.name_edit)

        self._buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self._buttons.accepted.connect(self.accept)
        self._buttons.rejected.connect(self.reject)
        lay.addWidget(self._buttons)

        if branches:
            self.existing_rb.setChecked(True)
        else:
            self.existing_rb.setEnabled(False)
            self.branch_combo.setEnabled(False)
            self.new_rb.setChecked(True)
        # 이름 칸을 누르거나 입력하면 "새 브랜치" 쪽으로 자동 전환
        self.name_edit.textEdited.connect(lambda _t: self.new_rb.setChecked(True))
        self.branch_combo.activated.connect(lambda _i: self.existing_rb.setChecked(True))
        self.existing_rb.toggled.connect(self._update_ok)
        self.name_edit.textChanged.connect(self._update_ok)
        self._update_ok()
        if not branches:
            self.name_edit.setFocus()

    def _update_ok(self, *_):
        ok = self.existing_rb.isChecked() or bool(self.name_edit.text().strip())
        self._buttons.button(QDialogButtonBox.Ok).setEnabled(ok)

    def result_choice(self):
        if self.existing_rb.isChecked() and self._branches:
            name, kind, _current = self._branches[self.branch_combo.currentIndex()]
            return ("branch", name, kind)
        return ("new", self.name_edit.text().strip())


class TextDialog(QDialog):
    """Blame / 파일 히스토리처럼 읽기 전용 텍스트를 보여주는 간단한 창."""

    def __init__(self, parent, title: str, text: str):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(900, 600)
        view = QPlainTextEdit(self)
        view.setReadOnly(True)
        view.setLineWrapMode(QPlainTextEdit.NoWrap)
        f = theme.mono_font()
        view.setFont(f)
        view.setPlainText(text)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.addWidget(view)
        copy = QPushButton(tr("전체 복사"))
        copy.clicked.connect(lambda: QApplication.clipboard().setText(text))
        lay.addWidget(copy, 0, Qt.AlignRight)


def show_message(parent, title: str, text: str, kind: str = "critical"):
    """알림 창. 긴 글(훅의 검사 결과, 덮어쓰게 될 파일 목록 등)은 스크롤되는 창에 띄운다. 알림 창은 글만큼 커져서
    화면을 넘으면 버튼을 못 누른다."""
    if text.count("\n") > 25:
        TextDialog(parent, title, text).exec()
    else:
        getattr(QMessageBox, kind)(parent, title, text)


class ProgressDialog(QDialog):
    """오래 걸리는 작업의 진행 상황을 보여주는 창(진행 막대 + 진행률 + 진행 상태 + 경과 시간).

    진행 정보는 세 가지 중 하나로 들어온다.
      - update_line(줄): git --progress 줄. 퍼센트("45%")가 보이면 그 값으로 막대를 채우고,
        안 보이면(압축 전 단계 등) 막대를 불확정(인디터미닛) 모드로 돌린다.
      - update_step(현재, 전체, 이름): "3/12  이름" 형태. 전체가 0 이면 전체를 모르는 작업이라 불확정 막대.
      - status_provider(): 진행 정보가 따로 없는 작업에서, 0.3초마다 읽어 진행 상태 칸에 보여줄 글
        (예: 지금 실행 중인 git 명령).
    modal=True 면 작업이 끝날 때까지 다른 창을 막는다(닫기 버튼·Esc 무시). cancelable=True 면
    "취소" 버튼이 생기고, 누르면 canceled 시그널만 보낸다(작업이 스스로 멈춘다).
    """

    _PERCENT = re.compile(r"(\d{1,3})%")
    canceled = Signal()

    def __init__(self, parent, title: str, *, cancelable: bool = False, modal: bool = False,
                 status_provider=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setWindowModality(Qt.ApplicationModal if modal else Qt.NonModal)
        self.resize(480, 140)
        self._cancelable = cancelable
        self._locked = modal and not cancelable
        self._cancel_sent = False
        self._status_provider = status_provider
        self._has_detail = False
        self._t0 = time.monotonic()
        if self._locked:
            self.setWindowFlag(Qt.WindowCloseButtonHint, False)
        lay = QVBoxLayout(self)
        self.label = QLabel(tr("준비 중…"))
        self.label.setWordWrap(True)
        lay.addWidget(self.label)
        self.bar = QProgressBar()
        self.bar.setRange(0, 0)
        lay.addWidget(self.bar)
        row = QHBoxLayout()
        self.time_label = QLabel(tr("경과 0초"))
        row.addWidget(self.time_label)
        row.addStretch(1)
        if cancelable:
            self.cancel_btn = QPushButton(tr("취소"))
            self.cancel_btn.clicked.connect(self.reject)
            row.addWidget(self.cancel_btn)
        lay.addLayout(row)
        self._tick = QTimer(self)
        self._tick.setInterval(300)
        self._tick.timeout.connect(self._on_tick)

    def showEvent(self, e):
        super().showEvent(e)
        self._on_tick()
        self._tick.start()

    def hideEvent(self, e):
        self._tick.stop()
        super().hideEvent(e)

    def _on_tick(self):
        sec = int(time.monotonic() - self._t0)
        self.time_label.setText(tr(f"경과 {sec // 60}분 {sec % 60}초") if sec >= 60 else tr(f"경과 {sec}초"))
        if self._status_provider and not self._has_detail:
            text = self._status_provider()
            if text:
                self.label.setText(text)

    def reject(self):
        if self._cancelable:
            if not self._cancel_sent:
                self._cancel_sent = True
                self.cancel_btn.setEnabled(False)
                self.cancel_btn.setText(tr("취소 중…"))
                self.label.setText(tr("취소하는 중…"))
                self._has_detail = True
                self.canceled.emit()
            return
        if self._locked:
            return
        super().reject()

    def finish(self):
        """작업이 끝났을 때 창을 닫는다(잠금·취소 처리를 건너뜀)."""
        self._tick.stop()
        self.accept()

    def update_line(self, line: str):
        if self._cancel_sent:
            return
        self._has_detail = True
        self.label.setText(line)
        m = self._PERCENT.search(line)
        if m:
            self.bar.setRange(0, 100)
            self.bar.setValue(min(100, int(m.group(1))))
        else:
            self.bar.setRange(0, 0)

    def update_step(self, cur: int, total: int, name: str):
        if self._cancel_sent:
            return
        self._has_detail = True
        if total > 0:
            self.bar.setRange(0, total)
            self.bar.setValue(min(cur, total))
            self.label.setText(f"{cur}/{total}  {name}")
        else:
            self.bar.setRange(0, 0)
            self.label.setText(name)


class GitignoreDialog(QDialog):
    """텍스트 파일 하나를 직접 편집하는 창(.gitignore, git config 파일 등)."""

    def __init__(self, parent, text: str, title: str = tr(".gitignore 편집")):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(700, 500)
        lay = QVBoxLayout(self)
        self.editor = QPlainTextEdit(self)
        self.editor.setLineWrapMode(QPlainTextEdit.NoWrap)
        f = theme.mono_font()
        self.editor.setFont(f)
        self.editor.setPlainText(text)
        lay.addWidget(self.editor)

        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)

    def text(self) -> str:
        return editor_text(self.editor)


def _ok_cancel(dlg: QDialog, lay) -> QDialogButtonBox:
    buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    buttons.accepted.connect(dlg.accept)
    buttons.rejected.connect(dlg.reject)
    lay.addWidget(buttons)
    return buttons


def _path_row(parent, edit: QLineEdit, caption: str) -> QHBoxLayout:
    """경로 입력칸 + "찾아보기…" 버튼."""
    row = QHBoxLayout()
    row.addWidget(edit, 1)
    btn = QPushButton(tr("찾아보기…"))
    btn.clicked.connect(lambda: (lambda d: d and edit.setText(d))(
        QFileDialog.getExistingDirectory(parent, caption, edit.text())))
    row.addWidget(btn)
    return row


class CheckListDialog(QDialog):
    """체크박스 목록에서 여러 개 고르는 창(저장소 찾기 결과 등)."""

    def __init__(self, parent, title: str, label: str, items: list, checked: bool = True):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(600, 420)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(label))
        self.list = QListWidget()
        for text in items:
            it = QListWidgetItem(text)
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked if checked else Qt.Unchecked)
            self.list.addItem(it)
        lay.addWidget(self.list)
        _ok_cancel(self, lay)

    def checked_items(self) -> list:
        return [self.list.item(i).text() for i in range(self.list.count())
                if self.list.item(i).checkState() == Qt.Checked]


class CloneDialog(QDialog):
    def __init__(self, parent, default_dir: str):
        super().__init__(parent)
        self.setWindowTitle(tr("저장소 클론"))
        self.setMinimumWidth(560)
        lay = QVBoxLayout(self)
        form = QFormLayout()
        self.url_edit = QLineEdit()
        self.url_edit.setPlaceholderText(tr("https://… 또는 git@…:…/….git"))
        self.dir_edit = QLineEdit(default_dir)
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText(tr("비우면 URL 의 저장소 이름"))
        form.addRow(tr("원격 URL:"), self.url_edit)
        form.addRow(tr("저장할 상위 폴더:"), _path_row(self, self.dir_edit, tr("클론할 상위 폴더")))
        form.addRow(tr("폴더 이름:"), self.name_edit)
        lay.addLayout(form)
        self._buttons = _ok_cancel(self, lay)
        self.url_edit.textChanged.connect(self._update)
        self._update()

    def _update(self):
        self._buttons.button(QDialogButtonBox.Ok).setEnabled(bool(self.url_edit.text().strip()))

    def dest(self) -> str:
        url = re.sub(r"([/\\]\.git|\.git)$", "", self.url_edit.text().strip().rstrip("/\\"))
        name = self.name_edit.text().strip() or re.split(r"[/:\\]", url)[-1]
        return os.path.join(self.dir_edit.text().strip(), name)


class WorktreeAddDialog(QDialog):
    def __init__(self, parent, default_dir: str, current_branch: str):
        super().__init__(parent)
        self.setWindowTitle(tr("워크트리 추가"))
        self.setMinimumWidth(560)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(tr("같은 저장소를 다른 폴더에 다른 브랜치로 동시에 체크아웃합니다.")))
        form = QFormLayout()
        self.path_edit = QLineEdit(default_dir)
        self.branch_edit = QLineEdit()
        self.branch_edit.setPlaceholderText(tr("새로 만들 브랜치 이름(비우면 시작 위치를 그대로 체크아웃)"))
        self.start_edit = QLineEdit(current_branch)
        self.start_edit.setPlaceholderText(tr("시작 위치(브랜치/커밋), 비우면 HEAD"))
        form.addRow(tr("워크트리 폴더:"), _path_row(self, self.path_edit, tr("워크트리 폴더")))
        form.addRow(tr("새 브랜치:"), self.branch_edit)
        form.addRow(tr("시작 위치:"), self.start_edit)
        lay.addLayout(form)
        self._buttons = _ok_cancel(self, lay)
        self.path_edit.textChanged.connect(self._update)
        self._update()

    def _update(self):
        self._buttons.button(QDialogButtonBox.Ok).setEnabled(bool(self.path_edit.text().strip()))

    def values(self) -> tuple:
        return (self.path_edit.text().strip(), self.branch_edit.text().strip(),
                self.start_edit.text().strip())


class RepoSettingsDialog(QDialog):
    """저장소별 git 설정(로컬 config). 빈 값/"(설정 안 함)"은 해당 키를 지운다(전역 값 사용)."""

    FIELDS = [
        ("user.name", tr("작성자 이름"), None),
        ("user.email", tr("작성자 이메일"), None),
        ("pull.rebase", tr("Pull 방식"), [tr("(설정 안 함)"), "false", "true"]),
        ("core.autocrlf", tr("줄바꿈 변환(autocrlf)"), [tr("(설정 안 함)"), "true", "input", "false"]),
        ("fetch.prune", tr("Fetch 시 사라진 원격 브랜치 정리"), [tr("(설정 안 함)"), "true", "false"]),
        ("push.autoSetupRemote", tr("Push 때 업스트림 자동 설정"), [tr("(설정 안 함)"), "true", "false"]),
    ]

    def __init__(self, parent, values: dict, globals_: dict):
        super().__init__(parent)
        self.setWindowTitle(tr("저장소 설정"))
        self.setMinimumWidth(520)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(tr("이 저장소에만 적용됩니다(.git/config). 비우면 전역 설정을 따릅니다.")))
        form = QFormLayout()
        self._widgets = {}
        for key, label, choices in self.FIELDS:
            hint = globals_.get(key, "")
            if choices is None:
                w = QLineEdit(values.get(key, ""))
                w.setPlaceholderText(tr(f"전역: {hint}") if hint else tr("(전역 값 없음)"))
            else:
                w = QComboBox()
                w.addItems(choices)
                cur = values.get(key, "")
                if cur and w.findText(cur) < 0:
                    w.addItem(cur)      # 목록에 없는 값(예: pull.rebase=merges)도 그대로 둔다. 안 그러면 저장할 때 지워진다
                w.setCurrentIndex(max(w.findText(cur), 0) if cur else 0)
                if hint:
                    w.setToolTip(tr(f"전역 값: {hint}"))
            self._widgets[key] = w
            form.addRow(f"{label}:", w)
        lay.addLayout(form)
        _ok_cancel(self, lay)

    def values(self) -> dict:
        out = {}
        for key, w in self._widgets.items():
            if isinstance(w, QLineEdit):
                out[key] = w.text().strip()
            else:
                out[key] = "" if w.currentIndex() == 0 else w.currentText()
        return out


class InteractiveRebaseDialog(QDialog):
    """pick/edit/squash/drop 순서를 정해 비대화형 'git rebase -i' 를 위한 todo 를 만드는 창."""

    ACTIONS = ["pick", "edit", "squash", "drop"]

    def __init__(self, parent, commits: list):
        super().__init__(parent)
        self.setWindowTitle(tr("인터랙티브 리베이스"))
        self.resize(640, 420)
        self._commits = list(commits)   # 과거 -> 최신 순, 화면도 같은 순서(위 = 과거)

        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(
            tr("위에서 아래로 적용됩니다(위 = 과거 커밋). 행을 선택하고 ▲▼로 순서를 바꿀 수 있습니다.")))

        self.table = QTableWidget(len(self._commits), 3)
        self.table.setHorizontalHeaderLabels([tr("동작"), tr("커밋"), tr("메시지")])
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setSelectionMode(QTableWidget.SingleSelection)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setColumnWidth(0, 90)
        self.table.setColumnWidth(1, 80)
        for row, c in enumerate(self._commits):
            combo = QComboBox()
            combo.addItems(self.ACTIONS)
            self.table.setCellWidget(row, 0, combo)
            for col, text in ((1, c.short), (2, c.subject)):
                item = QTableWidgetItem(text)
                item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)      # 고른 행이 보여야 ▲▼ 로 무엇이 움직이는지 안다
                self.table.setItem(row, col, item)
        lay.addWidget(self.table)

        btn_row = QHBoxLayout()
        up = QPushButton(tr("▲ 위로"))
        up.clicked.connect(lambda: self._move(-1))
        down = QPushButton(tr("▼ 아래로"))
        down.clicked.connect(lambda: self._move(1))
        btn_row.addWidget(up)
        btn_row.addWidget(down)
        btn_row.addStretch(1)
        lay.addLayout(btn_row)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)

    def _move(self, delta: int):
        row = self.table.currentRow()
        target = row + delta
        if row < 0 or target < 0 or target >= self.table.rowCount():
            return
        a, b = self.table.cellWidget(row, 0), self.table.cellWidget(target, 0)
        ai, bi = a.currentIndex(), b.currentIndex()
        a.setCurrentIndex(bi)
        b.setCurrentIndex(ai)
        for col in (1, 2):
            a_item, b_item = self.table.item(row, col), self.table.item(target, col)
            a_text, b_text = a_item.text(), b_item.text()
            a_item.setText(b_text)
            b_item.setText(a_text)
        self._commits[row], self._commits[target] = self._commits[target], self._commits[row]
        self.table.selectRow(target)

    def accept(self):
        # 첫 커밋은 합칠 앞 커밋이 없다. git 에 넘기면 리베이스 도중에 멈춘 상태로 남는다.
        actions = [self.table.cellWidget(r, 0).currentText() for r in range(self.table.rowCount())]
        if next((a for a in actions if a != "drop"), "") == "squash":
            QMessageBox.warning(self, tr("인터랙티브 리베이스"),
                                tr("맨 위 커밋은 합칠 앞 커밋이 없어 squash 할 수 없습니다. pick 으로 바꾸세요."))
            return
        super().accept()

    def build_todo(self) -> str:
        code = {"pick": "p", "edit": "e", "squash": "s"}
        lines = []
        for row, c in enumerate(self._commits):
            action = self.table.cellWidget(row, 0).currentText()
            if action == "drop":
                continue
            lines.append(f"{code[action]} {c.short} {c.subject}")
        return "\n".join(lines) + ("\n" if lines else "")


def encoding_name(enc: str) -> str:
    """화면에 보일 인코딩 이름."""
    lang = {"cp949": tr("한국어"), "cp932": tr("일본어"), "gbk": tr("중국어"), "latin-1": tr("서유럽")}.get(enc)
    return f"{enc.upper()} ({lang})" if lang else enc.upper()


def _encoding_band(label: QLabel) -> QFrame:
    """경고 색 띠 안에 안내 글을 담는다(색 띠 + 글자)."""
    band = QFrame()
    band.setObjectName("opBanner")
    row = QHBoxLayout(band)
    row.setContentsMargins(8, 4, 8, 4)
    label.setWordWrap(True)
    row.addWidget(label, 1)
    return band


class ConflictResolveDialog(QDialog):
    """충돌 파일의 base/ours/theirs 를 나란히 보여주고, 고친 내용을 저장+스테이지한다."""

    def __init__(self, parent, path: str, base_text: str, ours_text: str,
                theirs_text: str, merged_text: str, sides: tuple = None, enc: dict = None):
        """enc: GitClient.conflict_encodings() 결과에 reload(인코딩) → (versions, merged) 를 더한 것."""
        super().__init__(parent)
        self._enc, self._path = enc, path
        self.setWindowTitle(tr(f"충돌 해결 — {path}"))
        self.resize(1000, 650)

        lay = QVBoxLayout(self)
        ours_name, theirs_name = sides or (tr("OURS(내 쪽)"), tr("THEIRS(상대 쪽)"))
        if enc and enc["warn"]:
            ours, theirs, save = enc["ours"], enc["theirs"], enc["save"]
            text = tr("인코딩이 달라 글자가 깨질 수 있습니다.")
            if ours and theirs:
                text += " " + tr(f"① {encoding_name(ours)}, ② {encoding_name(theirs)}.")
            if save:
                text += " " + tr(f"추천 저장 인코딩: {encoding_name(save)} (내 쪽 기준).")
            lay.addWidget(_encoding_band(QLabel(text + " " + tr("글자가 깨져 보이면 아래에서 읽는 인코딩을 바꾸세요."))))
        self._texts = (ours_text, theirs_text)
        top = QSplitter(Qt.Horizontal)
        self._panes = [self._readonly_pane(title, text) for title, text in
                       ((tr("BASE(공통 조상)"), base_text), (f"① {ours_name}", ours_text),
                        (f"② {theirs_name}", theirs_text))]
        for pane in self._panes:
            top.addWidget(pane)
        lay.addWidget(top, 3)

        lay.addWidget(QLabel(tr("<b>결과(직접 편집 후 저장)</b>")))
        self.editor = QPlainTextEdit()
        self.editor.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.editor.setFont(self._mono_font())
        self.editor.setPlainText(merged_text)
        lay.addWidget(self.editor, 2)

        btn_row = QHBoxLayout()
        use_ours = QPushButton(amp(tr(f"① 전체 사용: {ours_name}")))
        use_ours.clicked.connect(lambda: self._use(0))
        use_theirs = QPushButton(amp(tr(f"② 전체 사용: {theirs_name}")))
        use_theirs.clicked.connect(lambda: self._use(1))
        btn_row.addWidget(use_ours)
        btn_row.addWidget(use_theirs)
        btn_row.addStretch(1)
        lay.addLayout(btn_row)

        self._save_combo = None
        if enc and (enc["warn"] or enc["save"]):
            row = QHBoxLayout()
            row.addWidget(QLabel(tr("읽는 인코딩:")))
            self._read_combo = QComboBox()
            self._read_combo.addItem(tr("자동"), None)
            self._save_combo = QComboBox()
            for name in ENCODINGS:
                self._read_combo.addItem(encoding_name(name), name)
                self._save_combo.addItem(encoding_name(name), name)
            self._read_combo.activated.connect(self._reload)
            self._read_index = 0
            self._save_combo.setCurrentIndex(max(0, self._save_combo.findData(enc["save"] or "utf-8")))
            row.addWidget(self._read_combo)
            row.addSpacing(16)
            row.addWidget(QLabel(tr("저장 인코딩:")))
            row.addWidget(self._save_combo)
            row.addStretch(1)
            lay.addLayout(row)

        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)

    def _use(self, side: int):
        self.editor.setPlainText(self._texts[side])
        self.editor.document().setModified(True)     # 읽는 인코딩을 바꾸면 사라지므로 고친 것으로 친다

    def _reload(self, index: int):
        """읽는 인코딩을 바꿔 네 칸을 다시 읽는다."""
        if index == self._read_index:
            return
        if self.editor.document().isModified() and QMessageBox.question(
                self, tr("읽는 인코딩"), tr("결과 칸에 고친 내용이 사라집니다. 다시 읽을까요?"),
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            self._read_combo.setCurrentIndex(self._read_index)
            return
        name = self._read_combo.itemData(index)
        got = self._enc["reload"](name)
        if got is None:         # 읽지 못했다(까닭은 이미 알렸다)
            self._read_combo.setCurrentIndex(self._read_index)
            return
        versions, merged = got
        self._read_index = index
        for pane, key in zip(self._panes, ("base", "ours", "theirs")):
            pane.findChild(QPlainTextEdit).setPlainText(versions[key] or tr("(없음 — 추가/삭제된 쪽)"))
        self._texts = (versions["ours"], versions["theirs"])
        self.editor.setPlainText(merged)
        if name:
            self._save_combo.setCurrentIndex(self._save_combo.findData(name))

    def save_encoding(self):
        """고른 저장 인코딩. 고를 것이 없었으면 None(파일 그대로)."""
        return self._save_combo.currentData() if self._save_combo else None

    def accept(self):
        name = self.save_encoding()
        if name:
            try:
                editor_text(self.editor).encode(name)
            except UnicodeError:     # 창을 닫은 뒤에 실패하면 고친 내용이 사라진다
                QMessageBox.warning(self, tr("저장 인코딩"), tr(
                    f"{encoding_name(name)} 로는 저장할 수 없는 글자가 있습니다. 저장 인코딩을 UTF-8 로 바꾸거나 그 글자를 고치세요."))
                return
        super().accept()

    @staticmethod
    def _mono_font() -> QFont:
        f = theme.mono_font()
        return f

    @classmethod
    def _readonly_pane(cls, title: str, text: str) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(2, 2, 2, 2)
        lay.addWidget(QLabel(f"<b>{html.escape(title)}</b>"))
        view = QPlainTextEdit()
        view.setReadOnly(True)
        view.setLineWrapMode(QPlainTextEdit.NoWrap)
        view.setFont(cls._mono_font())
        view.setPlainText(text or tr("(없음 — 추가/삭제된 쪽)"))
        lay.addWidget(view)
        return w

    def resolved_text(self) -> str:
        return editor_text(self.editor)


class RemoteManagerDialog(QDialog):
    """원격(remote) 추가/삭제/이름변경/URL변경을 즉시 적용하는 창."""

    def __init__(self, parent, client):
        super().__init__(parent)
        self.client = client
        self.setWindowTitle(tr("원격 관리"))
        self.resize(560, 320)
        lay = QVBoxLayout(self)

        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels([tr("이름"), "URL"])
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setSelectionMode(QTableWidget.SingleSelection)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        lay.addWidget(self.table)

        btn_row = QHBoxLayout()
        for text, slot in [(tr("추가…"), self._add), (tr("삭제"), self._remove),
                           (tr("이름 변경…"), self._rename), (tr("URL 변경…"), self._set_url)]:
            b = QPushButton(text)
            b.clicked.connect(slot)
            btn_row.addWidget(b)
        btn_row.addStretch(1)
        lay.addLayout(btn_row)

        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.accept)
        lay.addWidget(buttons)

        self._reload()

    def _reload(self):
        from .workers import run_blocking
        picked = max(0, self.table.currentRow())
        ok, remotes = run_blocking(self, lambda: [(n, self.client.remote_url(n)) for n in self.client.remotes()], tr("원격 관리"))
        if not ok:
            show_message(self, tr("git 오류"), remotes)
            return
        self.table.setRowCount(0)
        for name, url in remotes:
            row = self.table.rowCount()
            self.table.insertRow(row)
            self.table.setItem(row, 0, QTableWidgetItem(name))
            self.table.setItem(row, 1, QTableWidgetItem(url))
        self.table.selectRow(min(picked, self.table.rowCount() - 1))    # 고른 것이 없으면 삭제·이름 변경 단추를 눌러도 반응이 없다

    def _selected_name(self):
        row = self.table.currentRow()
        return self.table.item(row, 0).text() if row >= 0 else None

    def _run(self, fn):
        from .workers import run_blocking
        ok, err = run_blocking(self, fn, tr("원격 관리"))    # 브랜치가 많으면 이름 변경·삭제가 오래 걸린다
        if not ok:
            show_message(self, tr("git 오류"), err)
        self._reload()

    def _add(self):
        name, ok = QInputDialog.getText(self, tr("원격 추가"), tr("이름:"))
        name = name.strip()
        if not ok or not name:
            return
        url, ok = QInputDialog.getText(self, tr("원격 추가"), "URL:")
        url = url.strip()
        if not ok or not url:
            return
        self._run(lambda: self.client.remote_add(name, url))

    def _remove(self):
        name = self._selected_name()
        if not name:
            return
        if QMessageBox.question(self, tr("원격 삭제"), tr(f"'{name}' 을(를) 삭제할까요?")) != QMessageBox.Yes:
            return
        self._run(lambda: self.client.remote_remove(name))

    def _rename(self):
        name = self._selected_name()
        if not name:
            return
        new, ok = QInputDialog.getText(self, tr("이름 변경"), tr("새 이름:"), text=name)
        new = new.strip()
        if not ok or not new or new == name:
            return
        self._run(lambda: self.client.remote_rename(name, new))

    def _set_url(self):
        name = self._selected_name()
        if not name:
            return
        cur_url = self.table.item(self.table.currentRow(), 1).text()
        url, ok = QInputDialog.getText(self, tr("URL 변경"), tr("새 URL:"), text=cur_url)
        url = url.strip()
        if not ok or not url:
            return
        self._run(lambda: self.client.remote_set_url(name, url))


REPO_CURRENT_ROLE = Qt.UserRole + 3   # 지금 열어 보고 있는 저장소인지


class RepoItemDelegate(QStyledItemDelegate):
    """현재 저장소는 배경색 + 왼쪽 띠 + "▶" + 굵게. 선택이 풀려도 남는다."""

    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        if index.data(REPO_CURRENT_ROLE):
            name = option.text.lstrip()
            option.text = option.text[:len(option.text) - len(name)] + "▶ " + name
            option.font.setBold(True)

    def paint(self, painter, option, index):
        current = index.data(REPO_CURRENT_ROLE)
        if current:
            painter.fillRect(option.rect, theme.qc("current_bg"))
        super().paint(painter, option, index)
        if current:
            r = option.rect
            painter.fillRect(r.x(), r.y(), 4, r.height(), theme.qc("current_bd"))


class RepoListWidget(QListWidget):
    """저장소 목록. 저장소를 끌어다 그룹 머리글(또는 그 그룹 안 저장소) 위에 놓으면 그 그룹으로,
    그룹에 속하지 않은 저장소나 빈 곳에 놓으면 그룹에서 뺀다. 실제 이동은 repo_dropped 를 받는 쪽이 한다."""

    repo_dropped = Signal(str, object)   # (저장소 경로, 대상 그룹 이름 또는 None)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setItemDelegate(RepoItemDelegate(self))
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(True)
        self.setDefaultDropAction(Qt.IgnoreAction)   # 목록 안에서 항목을 직접 옮기지 않는다(다시 그림)

    def _target_group(self, pos):
        it = self.itemAt(pos)
        if it is None:
            return None
        name = it.data(Qt.UserRole + 1)              # 그룹 머리글
        return name if name is not None else it.data(Qt.UserRole + 2)

    def dragMoveEvent(self, e):
        e.acceptProposedAction()
        self.clearSelection()
        it = self.itemAt(e.position().toPoint())
        if it is not None and it.data(Qt.UserRole + 1) is not None:
            it.setSelected(True)                      # 놓을 그룹 머리글을 눈에 띄게

    def dropEvent(self, e):
        src = self.currentItem()
        path = src.data(Qt.UserRole) if src else None
        target = self._target_group(e.position().toPoint())
        e.setDropAction(Qt.IgnoreAction)
        e.accept()
        if path and target != src.data(Qt.UserRole + 2):
            QTimer.singleShot(0, lambda: self.repo_dropped.emit(path, target))   # 목록을 다시 그리기 전에 드롭 처리를 끝낸다


class SmoothScroll(QObject):
    """앱의 모든 목록·표·트리를 칸 단위가 아니라 픽셀 단위로 스크롤한다. QApplication 에 한 번 건다."""

    STEP = 16   # 스크롤바 화살표 한 번의 이동량(px). 휠 한 칸은 보통 이것의 3배

    def eventFilter(self, obj, e):
        if e.type() == QEvent.Polish and isinstance(obj, QAbstractItemView):
            obj.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
            obj.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
            obj.horizontalScrollBar().setSingleStep(self.STEP)
            obj.verticalScrollBar().setSingleStep(self.STEP)
        return False


class LogView(QTableView):
    """커밋 로그 표. "그래프 / 메시지" 열이 작성자·날짜·커밋 열을 뺀 남는 폭을 모두 쓴다."""

    MIN_MESSAGE = 560    # 창이 좁으면 메시지를 이만큼 지키고 뒤 열은 가로 스크롤로 본다
    graph_min = 0        # 그래프 레인이 많을 때 필요한 최소 폭

    def setModel(self, model):
        super().setModel(model)
        self.horizontalHeader().sectionResized.connect(
            lambda col, _old, _new: col and self.fit_message_column())

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.fit_message_column()

    def fit_message_column(self):
        header = self.horizontalHeader()
        others = sum(header.sectionSize(i) for i in range(1, header.count()))
        width = self.viewport().width()
        self.setColumnWidth(0, max(width - others, min(self.MIN_MESSAGE, width), self.graph_min))


class GraphDelegate(QStyledItemDelegate):
    """LogModel 0번 컬럼: 왼쪽에 그래프 레인, 오른쪽에 refs 배지 + 메시지."""

    COL_W = 14          # 레인 간격(px)
    DOT_R = 4           # 노드 반지름

    def __init__(self, model, parent=None):
        super().__init__(parent)
        self.model = model
        self._hidden_refs: dict = {}   # 행 번호 -> 배지 칸이 모자라 접힌 ref 이름들(툴팁용)
        self.highlight = False         # 고른 브랜치 강조 중(models.mark_branch 가 Commit.hl 을 채운 상태)

    def _graph_px(self):
        return self.model.graph_width * self.COL_W + 8

    def paint(self, painter: QPainter, option, index):
        commit = index.data(Qt.UserRole)
        if commit is None:
            super().paint(painter, option, index)
            return

        painter.save()
        is_current = getattr(commit, "current", False)
        hl = getattr(commit, "hl", set()) if self.highlight else set()
        on_branch = "node" in hl
        if on_branch:   # 고른 브랜치의 커밋 행은 선택 색 대신 강조 바탕
            selected = option.state & QStyle.StateFlag.State_Selected
            painter.fillRect(option.rect, theme.qc("hl_bg_strong" if selected else "hl_bg"))
            text_color = option.palette.text().color()
        elif option.state & QStyle.StateFlag.State_Selected:
            painter.fillRect(option.rect, option.palette.highlight())
            text_color = option.palette.highlightedText().color()
        else:
            if is_current:
                painter.fillRect(option.rect, theme.qc("current_bg"))
            text_color = option.palette.text().color()

        r = option.rect
        if is_current:
            painter.setPen(QPen(theme.qc("current_bd"), 3))
            painter.drawLine(r.left() + 1, r.top(), r.left() + 1, r.bottom())
        painter.setRenderHint(QPainter.Antialiasing, True)
        cx0 = r.left() + 6
        midy = r.center().y() + 1

        def lane_x(col):
            return cx0 + col * self.COL_W + self.COL_W / 2

        def color(index):
            c = QColor(theme.lane_color(index))
            if self.highlight:
                c.setAlpha(60)   # 강조 중에는 다른 선을 흐리게
            return c

        strong = []   # 강조할 선: 다른 선에 가리지 않게 맨 나중에 그린다

        def line(key, pen, x1, y1, x2, y2):
            if key in hl:
                strong.append((x1, y1, x2, y2))
            else:
                painter.setPen(pen)
                link(x1, y1, x2, y2)

        # 커밋하지 않은 '작업 트리' 에서 HEAD 로 가는 선은 얇고 옅게(아직 반영되지 않았다는 뜻)
        faint_pen = QPen(theme.qc("text_muted"), 1)
        fc = QColor(theme.qc("text_muted"))
        fc.setAlpha(150)
        faint_pen.setColor(fc)
        faint_lane = getattr(commit, "faint_lane", None)

        def link(x1, y1, x2, y2):
            # 레인이 다르면 위/아래로 수직 접선을 가진 S자 곡선으로 잇는다
            # (갈라지고 합쳐지는 지점이 꺾인 직선보다 부드럽게 보이게).
            if abs(x1 - x2) < 0.5:
                painter.drawLine(QPointF(x1, y1), QPointF(x2, y2))
                return
            ym = (y1 + y2) / 2
            path = QPainterPath(QPointF(x1, y1))
            path.cubicTo(QPointF(x1, ym), QPointF(x2, ym), QPointF(x2, y2))
            painter.setBrush(Qt.NoBrush)
            painter.drawPath(path)

        # 통과 레인
        for col in commit.passthru:
            x = lane_x(col)
            line(("pass", col), faint_pen if col == faint_lane else QPen(color(commit.colors_in[col]), 2), x, r.top(), x, r.bottom())

        nx = lane_x(commit.lane)
        # 위쪽(자식)에서 들어오는 선
        for col in commit.child_lanes:
            line(("in", col), QPen(color(commit.colors_in[col]), 2), lane_x(col), r.top(), nx, midy)
        # 노드 위 절반(자식 방향으로 이어지는 세로선)
        if getattr(commit, "has_child", True):   # 자식이 없는 끝 커밋은 위로 선이 이어지면 안 된다
            line("up", faint_pen if getattr(commit, "faint_up", False) else QPen(color(commit.colors_in[commit.lane]), 2),
                 nx, r.top(), nx, midy)
        # 아래쪽(부모)으로 나가는 선
        uncommitted = commit.hash == ""   # '작업 트리' 가상 행
        for col in commit.parent_lanes:
            line(("out", col), faint_pen if uncommitted else QPen(color(commit.colors_out[col]), 2), nx, midy, lane_x(col), r.bottom())

        # 고른 브랜치: 옅은 후광 위에 굵은 선
        halo = theme.qc("hl_line")
        halo.setAlpha(80)
        for width, c in ((11, halo), (6, theme.qc("hl_line"))):
            painter.setPen(QPen(c, width, Qt.SolidLine, Qt.FlatCap))
            for seg in strong:
                link(*seg)

        # 노드('작업 트리' 는 속이 빈 옅은 원: 아직 커밋되지 않음)
        radius = self.DOT_R
        if uncommitted:
            painter.setPen(faint_pen)
            painter.setBrush(Qt.NoBrush)
        elif on_branch:
            radius += 2
            painter.setPen(QPen(theme.qc("hl_line"), 3))
            painter.setBrush(theme.qc("surface"))
        else:
            painter.setPen(QPen(color(commit.color).darker(130), 1))
            painter.setBrush(color(commit.color))
        painter.drawEllipse(QPointF(nx, midy), radius, radius)

        # refs 배지 + 메시지. 로그 전체의 그래프 폭이 아니라 이 행에 그려진 가장 오른쪽 선 바로 옆에서 시작한다.
        last = max([commit.lane, *commit.passthru, *commit.child_lanes, *commit.parent_lanes])
        x = cx0 + (last + 1) * self.COL_W + 4
        painter.setRenderHint(QPainter.Antialiasing, False)
        fm = option.fontMetrics
        if is_current:
            label = tr("현재 위치")
            bold = QFont(option.font)
            bold.setBold(True)
            w = QFontMetrics(bold).horizontalAdvance(label) + 10     # 굵게 쓰므로 폭도 굵은 글꼴로 잰다
            painter.setBrush(theme.qc("badge_local"))
            painter.setPen(QPen(theme.qc("current_bd")))
            painter.drawRoundedRect(x, r.top() + 3, w, r.height() - 6, 3, 3)
            painter.setFont(bold)
            painter.setPen(QPen(theme.qc("badge_text")))
            painter.drawText(x + 5, midy + fm.ascent() // 2 - 1, label)
            painter.setFont(option.font)
            x += w + 4
        segs = {}   # (라벨, 종류) -> [(글자, 색 종류), ...]  합친 배지를 구간별 색으로 칠하기 위한 정보

        def badge(x, label, kind):
            w = fm.horizontalAdvance(label) + 10
            parts = segs.get((label, kind))
            if parts:
                # 합친 배지: "origin/" 구간은 원격 색, 나머지 "브랜치명 (로컬)" 구간은 로컬(또는 HEAD) 색. 테두리는 하나.
                # 진한 색은 지금 체크아웃한 브랜치만 쓴다. 다른 브랜치까지 진하면 현재 위치가 묻힌다.
                bgkey = {"head": "badge_head_strong", "local": "badge_local", "remote": "badge_remote"}
                path = QPainterPath()
                path.addRoundedRect(x, r.top() + 3, w, r.height() - 6, 3, 3)
                painter.save()
                painter.setClipPath(path)
                painter.setPen(Qt.NoPen)
                px = x
                spans = []
                for si, (txt, sk) in enumerate(parts):
                    sw = fm.horizontalAdvance(txt) + (5 if si == 0 else 0) + (5 if si == len(parts) - 1 else 0)
                    painter.setBrush(theme.qc(bgkey[sk]))
                    painter.drawRect(px, r.top() + 3, sw, r.height() - 6)
                    spans.append((px + (5 if si == 0 else 0), txt, sk))
                    px += sw
                painter.restore()
                painter.setBrush(Qt.NoBrush)
                painter.setPen(QPen(theme.qc("badge_head_bd"), 2) if kind == "head" else QPen(theme.qc("badge_bd")))
                painter.drawRoundedRect(x, r.top() + 3, w, r.height() - 6, 3, 3)
                for tx, txt, sk in spans:
                    painter.setPen(QPen(theme.qc("badge_strong_text" if sk == "head" else "badge_text")))
                    painter.drawText(tx, midy + fm.ascent() // 2 - 1, txt)
                return x + w + 4
            if kind == "more":
                painter.setBrush(theme.qc("warning_soft"))
                painter.setPen(QPen(theme.qc("warning")))
            else:
                bg = {"head": "badge_head_strong", "local": "badge_local",
                      "remote": "badge_remote", "tag": "badge_tag"}.get(kind, "badge_other")
                painter.setBrush(theme.qc(bg))
                pen = QPen(theme.qc("badge_head_bd"), 2) if kind == "head" else QPen(theme.qc("badge_bd"))
                if kind == "remote_head":
                    pen.setStyle(Qt.DashLine)
                painter.setPen(pen)
            painter.drawRoundedRect(x, r.top() + 3, w, r.height() - 6, 3, 3)
            painter.setPen(QPen(theme.qc("warning" if kind == "more" else
                                         "badge_strong_text" if kind == "head" else "badge_text")))
            painter.drawText(x + 5, midy + fm.ascent() // 2 - 1, label)
            return x + w + 4

        parsed = _parse_refs(commit.refs)
        # 같은 이름의 로컬과 원격(origin/x)이 같은 커밋에 있으면 배지를 하나로 합친다:
        # 원격 이름 뒤에 "(로컬)" 을 붙여 두 브랜치가 같은 자리에 있음을 가장 좁은 칸으로 알린다.
        remote_of = {}      # 같은 이름이 여러 원격에 있으면 origin 쪽과 합친다
        for n, k in parsed:
            if k == "remote" and (n.split("/", 1)[-1] not in remote_of or n.startswith("origin/")):
                remote_of[n.split("/", 1)[-1]] = n
        merged = {n for n, k in parsed if k in ("head", "local") and n in remote_of}
        refs = []
        behind = getattr(commit, "behind", 0)
        for n, k in parsed:
            lag = f" ↓{behind}" if k == "head" and behind else ""   # 추적 원격보다 뒤처진 커밋 수
            if k == "remote" and n in {remote_of[m] for m in merged}:   # 합친 배지에 든 원격만 뺀다(upstream/x 등은 남긴다)
                continue
            if k in ("head", "local") and n in merged:
                rn = remote_of[n]
                lab = _ref_label(rn, k) + lag
                prefix = rn[:len(rn) - len(n)]          # "origin/"
                tail_txt = tr(f"{n} (로컬)") + lag
                # 체크아웃된 곳은 ▶ 표시를 로컬 이름 앞에 붙인다("origin/" + "▶ 이름 (로컬)").
                segs[(lab, k)] = [(prefix, "remote"), (HEAD_MARK + tail_txt if k == "head" else tail_txt, k)]
                refs.append((lab, k))
            else:
                refs.append((_ref_label(n, k) + lag, k))
        # HEAD(현재 체크아웃) 와 origin/HEAD 배지는 칸이 모자라도 절대 접지 않는다.
        # HEAD 는 맨 앞, origin/HEAD 는 맨 뒤에 고정하고, 나머지 브랜치/태그만 메시지
        # 자리(행 폭의 25%, 최소 120px)와 뒤에 고정할 배지 폭을 뺀 칸에 들어가는 만큼
        # 그린 뒤 "+N개 더" 로 접는다(접힌 이름은 툴팁, helpEvent). 메시지는 남은 칸에서 "…" 로 잘림.
        tail = [ref for ref in refs if ref[1] == "remote_head"]
        body = [ref for ref in refs if ref[1] == "head"] + \
               [ref for ref in refs if ref[1] not in ("head", "remote_head")]
        tail_w = sum(fm.horizontalAdvance(lb) + 14 for lb, _k in tail)
        # 칼럼이 화면보다 넓으면 메시지가 "…" 없이 화면 끝에서 잘렸다 — 실제로
        # 보이는 오른쪽 끝(뷰포트)까지만 쓴다.
        right = r.right()
        if option.widget is not None and hasattr(option.widget, "viewport"):
            right = min(right, option.widget.viewport().rect().right())
        limit = right - max(120, int((right - r.left()) * 0.25)) - tail_w
        more_w = fm.horizontalAdvance(tr("+99개 더 태그 +99개")) + 10
        self._hidden_refs.pop(index.row(), None)
        for i, (label, kind) in enumerate(body):
            w = fm.horizontalAdvance(label) + 10
            reserve = more_w + 4 if i < len(body) - 1 else 0
            # HEAD 는 항상, HEAD 가 없으면 첫 배지 하나는 항상 그림
            if kind != "head" and i > 0 and x + w + reserve > limit:
                hidden = body[i:]
                self._hidden_refs[index.row()] = [lb for lb, _k in hidden]
                # 개수는 체크아웃 창에 나오는 브랜치만 센다(태그는 따로 "태그 +N개", 이름은 툴팁에 모두).
                # 같은 이름 로컬이 이 행에 있는 원격(origin/x)은 체크아웃해도 그 로컬이라 같은 것으로 보고 세지 않는다.
                local_names = {n for n, k in _parse_refs(commit.refs) if k in ("head", "local")}
                n_tag = sum(1 for _lb, k in hidden if k == "tag")
                n_br = sum(1 for lb, k in hidden if k in ("head", "local") or
                           (k == "remote" and lb.split("/", 1)[-1] not in local_names))
                text = (tr(f"+{n_br}개 더") if n_br else "") + (" " if n_br and n_tag else "") + \
                       (tr(f"태그 +{n_tag}개") if n_tag else "")
                if text:
                    x = badge(x, text, "more")
                break
            x = badge(x, label, kind)
        for label, kind in tail:
            x = badge(x, label, kind)

        painter.setPen(QPen(text_color))
        msg_rect = r.adjusted(x - r.left() + 2, 0, right - r.right() - 4, 0)
        if on_branch:
            bold = QFont(option.font)
            bold.setBold(True)
            painter.setFont(bold)
        elided = painter.fontMetrics().elidedText(commit.subject, Qt.ElideRight, msg_rect.width())
        painter.drawText(msg_rect, Qt.AlignVCenter | Qt.AlignLeft, elided)
        painter.restore()

    def sizeHint(self, option, index):
        return QSize(self._graph_px() + 240, 22)

    def helpEvent(self, event, view, option, index):
        hidden = self._hidden_refs.get(index.row())
        if event.type() == QEvent.ToolTip and hidden:
            QToolTip.showText(event.globalPos(), tr("접힌 ref:\n") + "\n".join(hidden), view)
            return True
        return super().helpEvent(event, view, option, index)


HEAD_MARK = "▶ "   # 지금 체크아웃된(현재 위치) 브랜치 배지 앞에 붙이는 재생 표시


def _ref_label(name: str, kind: str) -> str:
    # 원격 배지는 이름에 "origin/..." 이 붙어 로컬과 구분되지만, 로컬/HEAD
    # 배지는 색만 다르고 글자로는 구분이 안 됐다 — "로컬이면 로컬이라고
    # 옆에 붙이라"는 지적대로 글자를 덧붙인다(색만으로 구분 금지).
    # origin/HEAD 는 체크아웃할 브랜치가 아니므로 회색 + 점선 테두리 + 글자로 구분.
    # HEAD 는 노란색만으로는 "지금 체크아웃된 곳"인지 안 보인다는 지적대로 글자로 명시.
    if kind == "head":
        # 로컬인지 아닌지는 배지 폭이 모자라도 반드시 브랜치 이름 옆에 글자로 쓴다(사용자 지시).
        return HEAD_MARK + (tr("HEAD (분리됨)") if name == "HEAD" else tr(f"{name} (로컬)"))
    if kind == "local":
        return tr(f"{name} (로컬)")
    if kind == "remote_head":
        return tr(f"{name} (원격 기본)")
    return name


def _parse_refs(decoration: str):
    """git %D 문자열 -> [(표시이름, 종류), ...]"""
    out = []
    if not decoration:
        return out
    for raw in decoration.split(", "):
        raw = raw.strip()
        if not raw:
            continue
        # --decorate=full 형식: 접두어로 종류를 정확히 안다
        is_head = raw.startswith("HEAD -> ")
        full = raw[8:] if is_head else raw
        if full.startswith("refs/heads/"):
            out.append((full[11:], "head" if is_head else "local"))
            continue
        if full.startswith("refs/remotes/"):
            name = full[13:]
            out.append((name, "remote_head" if name.endswith("/HEAD") else "remote"))
            continue
        if full.startswith("tag: refs/tags/"):
            out.append((full[15:], "tag"))
            continue
        if full.startswith("refs/"):    # refs/stash 등 브랜치가 아닌 것
            continue
        # 짧은 형식(예전 호출/테스트용): 슬래시로 원격을 추정
        if raw.startswith("HEAD -> "):
            out.append((raw[8:], "head"))
        elif raw == "HEAD":
            out.append(("HEAD", "head"))
        elif raw.startswith("tag: "):
            out.append((raw[5:], "tag"))
        elif raw.endswith("/HEAD"):
            # origin/HEAD: 브랜치가 아니라 "원격의 기본 브랜치"를 가리키는 별칭
            out.append((raw, "remote_head"))
        elif "/" in raw:
            out.append((raw, "remote"))
        else:
            out.append((raw, "local"))
    return out
