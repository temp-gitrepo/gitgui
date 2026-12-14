# -*- coding: utf-8 -*-
"""처음 실행할 때 한 번 뜨는 설정 창(테마·언어). 고른 값은 이후 실행에도 그대로 쓴다."""
from __future__ import annotations

from PySide6.QtWidgets import (QApplication, QDialog, QGroupBox, QHBoxLayout, QLabel, QPushButton,
                               QRadioButton, QVBoxLayout)

from . import __version__, i18n, theme
from .i18n import tr

# 설정 창을 마친 버전을 저장한다. 값이 없으면(1.6 이하에서 올라온 경우 포함) 한 번 보여 준다.
FLAG = "setup_done_version"


class SetupDialog(QDialog):
    """고르는 즉시 창에 반영해, 어떤 모습이 되는지 보고 정할 수 있게 한다."""

    def __init__(self, theme_name: str, language: str):
        super().__init__()
        self.theme_name, self.language = theme_name, language
        self.setMinimumWidth(420)
        lay = QVBoxLayout(self)
        self.theme_box, self.themes = self._group(lay, (("light", ""), ("dark", "")), theme_name, self._pick_theme)
        self.lang_box, _ = self._group(lay, tuple(i18n.LANGUAGES.items()), language, self._pick_language)
        self.hint = QLabel()
        self.hint.setWordWrap(True)
        lay.addWidget(self.hint)
        row = QHBoxLayout()
        row.addStretch(1)
        self.start = QPushButton()
        self.start.setDefault(True)
        self.start.clicked.connect(self.accept)
        row.addWidget(self.start)
        lay.addLayout(row)
        self._retranslate()

    def _group(self, lay, choices, current, on_pick):
        box, buttons = QGroupBox(), {}
        inner = QHBoxLayout(box)
        for key, label in choices:
            button = QRadioButton(label)
            button.setChecked(key == current)
            button.toggled.connect(lambda on, k=key: on and on_pick(k))
            inner.addWidget(button)
            buttons[key] = button
        lay.addWidget(box)
        return box, buttons

    def _pick_theme(self, name: str):
        self.theme_name = name
        theme.apply(name)

    def _pick_language(self, code: str):
        self.language = code
        i18n.set_language(code)
        self._retranslate()

    def _retranslate(self):
        self.setWindowTitle(tr("GitGui 첫 설정"))
        self.theme_box.setTitle(tr("화면 테마"))
        self.themes["light"].setText(tr("라이트 모드"))
        self.themes["dark"].setText(tr("다크 모드"))
        self.lang_box.setTitle("Language / 언어")
        self.hint.setText(tr("나중에 메뉴의 '보기'(테마)와 '언어'에서 바꿀 수 있습니다."))
        self.start.setText(tr("시작하기"))


def run_if_needed(settings):
    """첫 실행이면 설정 창을 띄우고 고른 값을 저장한다. 화면이 없는 실행(자동 시험)에서는 띄우지 않는다."""
    if settings.value(FLAG, "") or QApplication.platformName() == "offscreen":
        return
    stored = str(settings.value("theme", "light") or "light")
    theme.apply(stored)
    dialog = SetupDialog(stored, i18n.language())
    dialog.exec()      # 창을 그냥 닫아도 화면에 보이던 선택을 저장한다
    settings.setValue("theme", dialog.theme_name)
    settings.setValue("language", dialog.language)
    settings.setValue(FLAG, __version__)
    settings.sync()
