# -*- coding: utf-8 -*-
"""화면 문구 번역(한국어 ↔ 영어).

- 코드에는 한국어 원문을 쓰고 `tr("원문")` 으로 감싼다. 한국어를 고르면 원문 그대로,
  영어를 고르면 `i18n_en.EN` 사전에서 찾아 바꾼다. 사전에 없으면 원문(한국어)이 그대로 나온다.
- 값을 끼워 넣는 문구(f-string)는 `tr(f"{n}개 선택")` 처럼 완성된 글을 넘긴다. 사전 키는
  `"{}개 선택": "{} selected"` 처럼 `{}` 자리표시자를 쓰고, 완성된 글에서 값을 뽑아 끼운다.
- 기본 언어는 영어. 고른 언어는 QSettings("gitgui", "GitGui") 의 "language" 에 저장한다.
  환경변수 GITGUI_LANG=ko|en 이 있으면 그것을 우선한다(시험용).
"""
from __future__ import annotations

import os
import re

LANGUAGES = {"en": "English", "ko": "한국어"}
DEFAULT_LANGUAGE = "en"

_lang = None
_patterns = None   # [(정규식, 영어 템플릿)] — {} 가 있는 키만


def _stored_language() -> str:
    env = os.environ.get("GITGUI_LANG", "").strip().lower()
    if env in LANGUAGES:
        return env
    try:
        from PySide6.QtCore import QSettings
        v = str(QSettings("gitgui", "GitGui").value("language", DEFAULT_LANGUAGE) or DEFAULT_LANGUAGE)
    except Exception:
        v = DEFAULT_LANGUAGE
    return v if v in LANGUAGES else DEFAULT_LANGUAGE


def language() -> str:
    global _lang
    if _lang is None:
        _lang = _stored_language()
    return _lang


def set_language(code: str):
    """현재 언어를 바꾼다(저장은 호출하는 쪽이 한다)."""
    global _lang
    _lang = code if code in LANGUAGES else DEFAULT_LANGUAGE


def install_qt_translation(app):
    """창의 기본 버튼(확인·저장·취소·예·아니요)과 입력 칸 우클릭 메뉴는 Qt 가 가진 글이라 따로 번역을 싣는다."""
    if language() != "ko":
        return
    from PySide6.QtCore import QLibraryInfo, QTranslator
    translator = QTranslator(app)
    if translator.load("qtbase_ko", QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)):
        app.installTranslator(translator)


def _build_patterns():
    from .i18n_en import EN
    pats = []      # 값이 빈 글일 수도 있다(덧붙일 경고가 없는 확인 창 등)
    for ko, en in EN.items():
        if "{}" not in ko:
            continue
        rx = "".join("(.*?)" if part == "{}" else re.escape(part) for part in re.split(r"(\{\})", ko))
        pats.append((re.compile("^" + rx + "$", re.S), en, len(ko.replace("{}", ""))))
    pats.sort(key=lambda p: -p[2])   # 고정 글자가 많은(더 구체적인) 틀을 먼저
    return pats


def tr(text: str) -> str:
    """text(한국어 원문 또는 완성된 한국어 글)를 현재 언어로 바꿔 돌려준다."""
    global _patterns
    if language() == "ko" or not text:
        return text
    from .i18n_en import EN
    hit = EN.get(text)
    if hit is not None:
        return hit
    if _patterns is None:
        _patterns = _build_patterns()
    for rx, en, _n in _patterns:
        m = rx.match(text)
        if m:
            parts = iter(m.groups())
            return re.sub(r"\{\}", lambda _m: tr(next(parts, "")), en)
    return text
