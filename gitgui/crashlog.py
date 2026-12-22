# -*- coding: utf-8 -*-
"""처리되지 않은 예외를 파일로 남긴다 — 재현 없이도 원인을 알 수 있게."""
from __future__ import annotations

import os
import sys
import traceback
from datetime import datetime

_log_path_cache = None


def log_path() -> str:
    global _log_path_cache
    if _log_path_cache is None:
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        log_dir = os.path.join(base, "gitgui", "logs")
        os.makedirs(log_dir, exist_ok=True)
        _log_path_cache = os.path.join(log_dir, "crash.log")
    return _log_path_cache


def log_exception(exc_type, exc_value, exc_tb, context: str = ""):
    """예외를 크래시 로그 파일에 append 한다. 이 함수 자체는 절대 예외를 내지 않는다."""
    try:
        with open(log_path(), "a", encoding="utf-8") as f:
            f.write(f"\n--- {datetime.now().isoformat(timespec='seconds')} {context} ---\n")
            f.write("".join(traceback.format_exception(exc_type, exc_value, exc_tb)))
    except OSError:
        pass


def install():
    """sys.excepthook 을 걸어 처리되지 않은 예외를 모두 크래시 로그에 남긴다."""
    default_hook = sys.excepthook

    def _hook(exc_type, exc_value, exc_tb):
        log_exception(exc_type, exc_value, exc_tb, context="unhandled")
        default_hook(exc_type, exc_value, exc_tb)

    sys.excepthook = _hook
    try:
        return log_path()
    except OSError:     # 로그 폴더를 만들 수 없어도(쓰기 금지 홈 등) 앱은 떠야 한다
        return ""
