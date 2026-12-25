# -*- coding: utf-8 -*-
"""오래 걸리는 작업(fetch/pull/push/merge/rebase/저장소 찾기 …)을 UI 스레드 밖에서 실행.

- run_async   : 백그라운드로 돌리고 끝나면 on_done 호출(기다리지 않음).
- run_blocking: 백그라운드로 돌리되, 끝날 때까지 이 자리에서 기다린다(이벤트 루프는 계속 돌아
                화면이 멈추지 않음). 일정 시간(기본 0.3초)이 넘으면 진행 팝업을 띄운다.
                호출하는 쪽 코드는 동기 함수처럼 쓸 수 있다.
"""
from __future__ import annotations

import sys
import threading

from PySide6.QtCore import QEvent, QEventLoop, QObject, QThread, QTimer, Signal
from PySide6.QtWidgets import QApplication, QMainWindow

from . import crashlog, splash
from .gitclient import Cancelled, GitClient, GitError, error_text
from .i18n import tr


_waiting = 0      # 끝나지 않은 run_blocking 의 수(겹칠 수 있다)


def busy(parent) -> bool:
    """parent 의 작업이 돌고 있거나, 작업을 기다리던 코드가 아직 마무리 중인가."""
    return _waiting > 0 or any(t.isRunning() for t in parent.findChildren(QThread))


class _InputBlock(QObject):
    """진행 팝업이 뜨기 전(0.3초) 동안의 클릭·키·닫기를 버린다. 그 틈에 다른 git 작업이 겹치지 않게.

    메인 창 닫기는 버리지 않는다. 메인 창의 closeEvent 가 작업이 끝나기를 기다렸다가 닫는다."""

    _BLOCKED = {QEvent.MouseButtonPress, QEvent.MouseButtonDblClick, QEvent.KeyPress, QEvent.Shortcut,
                QEvent.ShortcutOverride, QEvent.ContextMenu, QEvent.Drop, QEvent.Close}

    def eventFilter(self, obj, e):
        if e.type() not in self._BLOCKED:
            return False
        if e.type() == QEvent.ShortcutOverride:
            e.accept()      # 단축키로 넘어가지 않게
        elif e.type() == QEvent.Close:
            if obj.isWindowType() or isinstance(obj, QMainWindow):   # QWindow 는 이 이벤트를 자기 위젯에 넘긴다
                return False
            e.ignore()
        return True


class GitTask(QObject):
    """콜러블 하나를 별도 스레드에서 실행하고 결과를 시그널로 보낸다."""

    finished = Signal(bool, object)   # (성공?, 결과 또는 오류 메시지)
    progress = Signal(str)            # fetch/pull/push 의 --progress 출력 한 줄씩
    step = Signal(int, int, str)      # (현재, 전체, 이름) — 전체가 0 이면 전체를 모름

    def __init__(self, fn, *args, want_progress=False, want_step=False, **kwargs):
        super().__init__()
        self._fn = fn
        self._args = args
        self._kwargs = kwargs
        self._want_progress = want_progress
        self._want_step = want_step
        self._cancel = threading.Event()

    def cancel(self):
        self._cancel.set()

    def run(self):
        try:
            kw = dict(self._kwargs)
            if self._want_progress:
                kw["on_progress"] = self.progress.emit
            if self._want_step:
                kw["on_step"] = self.step.emit
                kw["is_cancelled"] = self._cancel.is_set
            out = self._fn(*self._args, **kw)
            self.finished.emit(True, "" if out is None else out)
        except (GitError, Cancelled, OSError) as e:
            self.finished.emit(False, error_text(e))
        except Exception as e:      # 앱의 잘못. 기록에 남겨야 원인을 찾는다
            crashlog.log_exception(*sys.exc_info(), context="GitTask")
            self.finished.emit(False, tr("예상치 못한 오류가 발생했습니다(로그에 남겼습니다):") + f"\n\n{type(e).__name__}: {e}")


class _Cleanup(QObject):
    """task.finished 를 메인 스레드에서 받기 위한 QObject.

    일반 함수/클로저를 슬롯으로 연결하면 Qt 가 수신측 스레드 소속을 알 수 없어
    direct connection 으로 처리한다 — 그 결과 백그라운드 스레드에서 그대로
    on_done(결국 refresh(), GUI 코드)이 실행되어 세그폴트가 났다(pull 중 크래시).
    QObject 의 바운드 메서드를 슬롯으로 쓰면 이 QObject 가 사는 스레드(메인 스레드,
    parent 를 부모로 둬서 그대로 상속)로 Qt 가 자동으로 큐잉해 준다.
    """

    def __init__(self, parent, thread, task, on_done, on_progress=None, on_step=None):
        super().__init__(parent)
        self._parent = parent
        self._thread = thread
        self._task = task
        self._on_done = on_done
        self._on_progress = on_progress
        self._on_step = on_step

    def run(self, ok, msg):
        self._thread.quit()
        self._thread.wait()
        if self._on_done:
            self._on_done(ok, msg)
        self._task.deleteLater()
        self._thread.deleteLater()
        try:
            self._parent._tasks.discard((self._thread, self._task))
        except AttributeError:
            pass
        self.deleteLater()

    def on_progress(self, line):
        if self._on_progress:
            self._on_progress(line)

    def on_step(self, cur, total, name):
        if self._on_step:
            self._on_step(cur, total, name)


def run_async(parent, fn, *args, on_done=None, on_progress=None, on_step=None, **kwargs):
    """fn 을 스레드로 돌리고 끝나면 on_done(ok, msg) 를 메인스레드에서 호출한다.

    on_progress 를 주면 fn 이 on_progress=콜백 인자를 받는다고 보고(fetch/pull/push
    전용), 그 콜백이 보내는 줄을 메인 스레드의 on_progress(line) 로 그대로 전달한다.
    on_step 을 주면 fn 이 on_step(현재, 전체, 이름) 과 is_cancelled() 콜백을 받는다고 보고
    진행 단계를 메인 스레드의 on_step 으로 전달한다. 반환한 스레드의 gg_task.cancel() 로 취소를 요청한다.
    QThread/객체 수명을 parent 에 매달아 GC 로 사라지지 않게 한다.
    """
    thread = QThread(parent)
    task = GitTask(fn, *args, want_progress=on_progress is not None,
                   want_step=on_step is not None, **kwargs)
    task.moveToThread(thread)
    thread.started.connect(task.run)
    thread.gg_task = task

    cleanup = _Cleanup(parent, thread, task, on_done, on_progress, on_step)
    task.finished.connect(cleanup.run)
    if on_progress:
        task.progress.connect(cleanup.on_progress)
    if on_step:
        task.step.connect(cleanup.on_step)

    if not hasattr(parent, "_tasks"):
        parent._tasks = set()
    parent._tasks.add((thread, task))
    thread.start()
    return thread


def run_blocking(parent, fn, label, *, delay_ms=300, cancelable=False,
                 use_step=False, use_line=False, show_command=True):
    """fn 을 백그라운드로 돌리고 끝날 때까지 기다린 뒤 (성공?, 결과/오류 메시지) 를 돌려준다.

    기다리는 동안 이벤트 루프가 돌아 화면은 멈추지 않는다. delay_ms 가 지나도 안 끝나면
    진행 팝업(진행 막대·경과 시간·진행 상태)을 띄운다. 팝업은 창 전체를 막아(모달) 작업이
    겹치지 않게 한다. fn 에 대한 약속:
      use_step=True  → fn(on_step=, is_cancelled=) 로 호출되고 on_step(현재, 전체, 이름) 으로 진행을 알린다.
      use_line=True  → fn(on_progress=) 로 호출되고 git --progress 줄을 알린다.
      둘 다 아니면 진행 상태 칸에 지금 실행 중인 git 명령을 보여준다(show_command).
    fn 은 백그라운드 스레드에서 돌므로 화면 위젯을 건드리면 안 된다.
    """
    global _waiting
    from .widgets import ProgressDialog

    _waiting += 1
    try:
        return _run_blocking(ProgressDialog, parent, fn, label, delay_ms, cancelable, use_step, use_line, show_command)
    finally:
        _waiting -= 1


def _run_blocking(ProgressDialog, parent, fn, label, delay_ms, cancelable, use_step, use_line, show_command):
    dlg = ProgressDialog(parent, label, cancelable=cancelable, modal=True,
                         status_provider=(lambda: GitClient.last_command)
                         if show_command and not (use_step or use_line) else None)
    result = {}
    loop = QEventLoop(parent)
    timer = QTimer(parent)
    timer.setSingleShot(True)
    block = _InputBlock()
    app = QApplication.instance()

    def _show():
        app.removeEventFilter(block)   # 팝업이 뜨면 모달이 막아 준다(취소 버튼은 눌려야 한다)
        dlg.show()

    timer.timeout.connect(_show)

    def _done(ok, msg):
        result["ok"], result["msg"] = ok, msg
        timer.stop()
        dlg.finish()
        loop.quit()

    # 앱이 뜨는 중이면 팝업을 따로 띄우지 않고 시작 화면에 진행 상태를 보여준다.
    starting = splash.active is not None
    splash.operation(label)
    thread = run_async(parent, fn, on_done=_done,
                       on_progress=(splash.note if starting else dlg.update_line) if use_line else None,
                       on_step=(splash.step if starting else dlg.update_step) if use_step else None)
    dlg.canceled.connect(thread.gg_task.cancel)
    if not starting:
        timer.start(delay_ms)
    if "ok" not in result:
        app.installEventFilter(block)
        loop.exec()
        app.removeEventFilter(block)
    dlg.deleteLater()
    timer.deleteLater()
    loop.deleteLater()
    # 이벤트 루프가 결과 없이 끝나는 경우(앱 종료 중 등)에도 KeyError 로 죽지 않게 한다.
    return result.get("ok", False), result.get("msg", tr("작업이 중단되었습니다."))
