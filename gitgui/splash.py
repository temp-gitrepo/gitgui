# -*- coding: utf-8 -*-
"""시작 화면: 아이콘 + 이름 + 진행 상태 + 진행률(%).

앱이 뜨는 동안에만 `active` 가 있다. 다른 모듈은 stage() 만 부르면 된다(시작 화면이 없으면 아무 일도 안 함).
"""
from __future__ import annotations

import os

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QApplication, QLabel, QProgressBar, QVBoxLayout, QWidget

from . import __version__
from .i18n import tr

ICON_PATH = os.path.join(os.path.dirname(__file__), "assets", "icon.png")
active: "Splash | None" = None


class Splash(QWidget):
    def __init__(self):
        super().__init__(None, Qt.SplashScreen | Qt.FramelessWindowHint)
        self._base, self._until, self._end = 0, 0, 0
        lay = QVBoxLayout(self)
        lay.setContentsMargins(32, 24, 32, 24)
        lay.setSpacing(10)
        icon = QLabel()
        icon.setPixmap(QPixmap(ICON_PATH).scaled(96, 96, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        name = QLabel(f"GitGui v{__version__}")
        font = name.font()
        font.setPointSize(font.pointSize() + 10)
        font.setBold(True)
        name.setFont(font)
        self.text = QLabel()
        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        self.bar.setTextVisible(False)   # 얇은 막대에 겹치면 안 보여 %는 아래에 따로 쓴다
        self.percent = QLabel("0%")
        self.percent.setAlignment(Qt.AlignCenter)
        for w in (icon, name, self.text):
            w.setAlignment(Qt.AlignCenter)
            lay.addWidget(w)
        lay.addWidget(self.bar)
        lay.addWidget(self.percent)
        self.setFixedWidth(380)

    def set(self, percent: int, text: str, events: bool = True):
        self.bar.setValue(max(self.bar.value(), percent))   # 진행률은 뒤로 가지 않는다
        self.percent.setText(f"{self.bar.value()}%")
        self.text.setText(self.fontMetrics().elidedText(text, Qt.ElideMiddle, 310))
        if events:
            QApplication.processEvents()
        else:
            self.repaint()


def show() -> Splash:
    global active
    active = Splash()
    active.adjustSize()
    screen = QApplication.primaryScreen()
    if screen:
        active.move(screen.availableGeometry().center() - active.rect().center())
    active.show()
    return active


def stage(percent: int, text: str, until: int = None):
    """진행 단계. until 은 이 단계 안의 작업(operation)들이 채울 수 있는 끝 값."""
    if active:
        active._base = active._until = percent
        active._end = until or percent
        active.set(percent, text)


def operation(text: str):
    """단계 안의 작업 하나 시작. 몇 개가 올지 몰라 남은 폭의 절반을 이 작업에 준다."""
    if active:
        active._base = active.bar.value()
        active._until = active._base + max(active._end - active._base, 0) // 2
        active.set(active._base, text)


def step(current: int, total: int, name: str):
    """run_blocking 의 on_step 과 같은 모양: "3/12  이름"."""
    if active:
        span = (active._until - active._base) * current // total if total else 0
        count = f"{current}/{total}" if total else str(current)
        active.set(active._base + span, f"{count}  {name}")


def note(text: str):
    if active:
        active.set(active.bar.value(), text)


def close():
    global active
    if active:
        # 여기서 이벤트를 처리하면 안 된다. app.exec() 전이라, 이때 창이 닫히면 "끝내라"는 알림이 버려져
        # 창 없는 프로그램이 계속 남는다.
        active.set(100, tr("준비 완료"), events=False)
        active.close()
        active.deleteLater()
        active = None
