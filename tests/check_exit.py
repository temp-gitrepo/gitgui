# -*- coding: utf-8 -*-
"""앱을 실제 시작 함수로 띄우고 여러 시점에 닫아, 프로그램이 제대로 끝나는지 본다.

    python tests/check_exit.py          모든 경우 (1분)
    python tests/check_exit.py 닫기     한 경우만

끝나지 않거나, 종료 코드가 다르거나, 창 크기를 저장하지 않으면 종료 코드 1. 임시 폴더만 쓴다.
"""
import os
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WAYS = {      # 끝내는 방법 -> (종료 코드, 새 앱을 띄우는 수)
    "닫기": (0, 0), "메뉴": (0, 0), "끝내기": (0, 0), "뜨자마자 닫기": (0, 0), "뜨자마자 끝내기": (0, 0),
    "읽는 중 닫기": (0, 0), "기다리는 중 닫기": (0, 0), "팝업이 뜬 뒤 닫기": (0, 0), "알림 창이 뜬 채 닫기": (0, 0),
    "다시 시작": (0, 1), "읽는 중 다시 시작": (0, 1), "기다리는 중 다시 시작": (0, 1), "스크립트가 다시 시작": (75, 0),
}


def child(way, temp):
    sys.path.insert(0, ROOT)
    from PySide6 import QtCore
    from PySide6.QtCore import QSettings, QTimer

    class FakeSettings(QSettings):
        def __init__(self, *_):
            super().__init__(os.path.join(temp, "settings.ini"), QSettings.IniFormat)

    QtCore.QSettings = FakeSettings
    from PySide6.QtGui import QAction
    from PySide6.QtWidgets import QApplication, QMessageBox
    from gitgui import app, firstrun, mainwindow, splash, workers

    folder = os.path.join(temp, "repo")
    os.mkdir(folder)
    for args in (["init", "-q"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "1"]):
        subprocess.run(["git", "-C", folder] + args, check=True)
    started = []
    subprocess_popen = subprocess.Popen

    def popen(args, **kw):      # 다시 시작은 띄우는 척만 한다
        if args[0] == sys.executable:
            started.append(args)
            return None
        return subprocess_popen(args, **kw)

    def act(win):
        if "다시 시작" in way:
            subprocess.Popen = popen
            if way.startswith("스크립트"):
                os.environ["GITGUI_RESTART_EXIT"] = "1"
        end = win._restart if "다시 시작" in way else win.close
        if way == "메뉴":
            next(a for a in win.findChildren(QAction) if a.text().replace("&", "").startswith("종료")).trigger()
        elif way.endswith("끝내기"):
            QApplication.quit()
        elif way.startswith("읽는 중"):
            workers.run_async(win, lambda: time.sleep(1))
            end()
        elif way.startswith("기다리는 중"):      # 0.3초 안: 팝업이 뜨기 전. 창의 X 단추처럼 창 이벤트로 보낸다
            QTimer.singleShot(50, end if "다시" in way else win.windowHandle().close)
            print("기다린 결과", workers.run_blocking(win, lambda: time.sleep(0.2) or "x", "시험"), flush=True)
        elif way.startswith("팝업"):
            QTimer.singleShot(600, end)
            print("기다린 결과", workers.run_blocking(win, lambda: time.sleep(1.5) or "x", "시험"), flush=True)
        elif way.startswith("알림"):      # 알림을 읽기 전에 사라지면 안 된다
            box = QMessageBox(win)
            QTimer.singleShot(100, end)
            QTimer.singleShot(1000, lambda: (print("알림 남음", box.isVisible(), flush=True), box.accept()))
            box.exec()
        else:
            end()

    def wait():
        win = next((w for w in QApplication.topLevelWidgets() if isinstance(w, mainwindow.MainWindow)), None)
        early = way.startswith("뜨자마자")
        if win and win.isVisible() and (early or not splash.active and not win.findChildren(QtCore.QThread)):
            act(win)
        else:
            QTimer.singleShot(0 if early else 100, wait)

    firstrun.run_if_needed = lambda *_: QTimer.singleShot(0, wait)
    code = app.main([folder])
    print("끝", code, len(started), "저장됨" if FakeSettings().value("geometry") else "저장 안 됨", flush=True)
    sys.exit(code)


def main() -> int:
    env = dict(os.environ, GITGUI_LANG="ko", PYTHONIOENCODING="utf-8", QT_QPA_PLATFORM=os.environ.get("QT_QPA_PLATFORM", "offscreen"))
    env.pop("GITGUI_RESTART_EXIT", None)
    bad = 0
    for way in sys.argv[1:] or WAYS:
        code, starts = WAYS[way]
        with tempfile.TemporaryDirectory(prefix="gitgui_exit_") as temp:
            try:
                p = subprocess.run([sys.executable, os.path.abspath(__file__), "--child", way, temp], env=env,
                                   timeout=60, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
                out, got = p.stdout.decode("utf-8", "replace"), p.returncode
            except subprocess.TimeoutExpired as e:
                out, got = (e.stdout or b"").decode("utf-8", "replace"), "끝나지 않음"
        ok = (got == code and f"끝 {code} {starts} 저장됨" in out and "False" not in out and "Traceback" not in out)
        bad += not ok
        print(f"{'정상' if ok else '실패'}  {way}: 종료 코드 {got}" + ("" if ok else "\n" + out[-1500:]), flush=True)
    print(f"끝: 실패 {bad}개")
    return 1 if bad else 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["--child"]:
        child(*sys.argv[2:4])
    sys.exit(main())
