# -*- coding: utf-8 -*-
"""QApplication 부트스트랩."""
from __future__ import annotations

import os
import sys

from PySide6.QtCore import QSettings
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from . import crashlog, firstrun, splash, theme
from .i18n import install_qt_translation, tr


def main(argv=None):
    crashlog.install()
    argv = list(argv or [])
    app = QApplication(sys.argv[:1] + argv)
    app.setApplicationName("GitGui")
    app.setOrganizationName("gitgui")
    if sys.platform == "win32":
        # 이게 없으면 작업 표시줄이 앱을 python 으로 묶어 파이썬 아이콘을 보여준다.
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("gitgui.GitGui")
    app.setWindowIcon(QIcon(splash.ICON_PATH))

    settings = QSettings("gitgui", "GitGui")
    firstrun.run_if_needed(settings)                  # 첫 실행이면 테마·언어를 먼저 고른다
    install_qt_translation(app)                       # 첫 실행에서 언어를 고른 뒤에
    theme.apply(settings.value("theme", "light"))     # 시작 화면도 고른 테마로
    splash.show()
    splash.stage(10, tr("프로그램 불러오는 중"))
    from .mainwindow import MainWindow   # 시작 화면을 먼저 띄운 뒤 불러온다
    from .widgets import SmoothScroll
    app.installEventFilter(SmoothScroll(app))   # 창을 만들기 전에 걸어야 모든 목록에 적용된다

    splash.stage(40, tr("화면 만드는 중"))
    start = argv[0] if argv else ""
    win = MainWindow(start)
    win.show()
    splash.close()   # 창을 띄운 뒤에 닫아야 "마지막 창 닫힘"으로 종료되지 않는다
    return app.exec()
