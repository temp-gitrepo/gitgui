# -*- coding: utf-8 -*-
"""git 실행 파일을 subprocess로 감싼 얇은 클라이언트.

- 모든 호출은 `git -c core.quotepath=false ...` 로 실행해 한글 파일명이 깨지지 않게 한다.
- 표준출력은 utf-8(errors='replace')로 디코드한다.
- 결과는 되도록 dataclass 로 돌려준다. UI 레이어는 git 명령어 문자열을 몰라도 되게.
- 오래 걸리는 네트워크 작업(fetch/pull/push)도 여기서는 그냥 blocking 으로 두고,
  호출하는 쪽(workers.py)에서 스레드로 돌린다.
"""
from __future__ import annotations

import codecs
import errno
import os
import queue
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from typing import Optional

from .i18n import tr

# Windows 에서 콘솔 창이 깜빡이지 않도록
_NO_WINDOW = 0
if os.name == "nt":
    _NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

# 사용자의 git 설정이 출력을 바꾸면 화면이 잘못 읽는다(색 문자, a/ b/ 없는 경로, 서명 확인 글). 늘 같은 모양으로 받는다.
_GIT = ["git"]
for _opt in ("core.quotepath=false", "color.ui=false", "color.diff=false", "log.showSignature=false",
             # 옛 안내대로 cp949 로 둔 PC 에서는 메시지가 깨져 읽히고, 그대로 수정(amend)하면 깨진 글이 저장된다
             "i18n.logOutputEncoding=UTF-8", "i18n.commitEncoding=UTF-8",
             "log.showRoot=true", "log.diffMerges=separate",        # 첫 커밋·머지 커밋의 변경이 빈 칸으로 나온다
             "status.renames=true", "diff.renames=true",            # copies 면 복사본을 내릴 때 원본까지 내려간다
             "blame.coloring=none", "commit.cleanup=whitespace"):    # strip 이면 "#1234 수정" 처럼 # 로 시작하는 줄이 커밋·체리픽·리베이스에서 지워진다
    _GIT += ["-c", _opt]
_DIFF_OPTS = ["--no-ext-diff", "--src-prefix=a/", "--dst-prefix=b/"]

_UNIT = "\x1f"   # 필드 구분자
_REC = "\x1e"    # 레코드 구분자


class GitError(RuntimeError):
    """git 명령이 0이 아닌 종료코드를 냈을 때. from_git=True: git 이 낸 글이라 앞에 우리말 안내를 붙인다."""

    def __init__(self, args, returncode, stdout, stderr, from_git=False):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr
        msg = stderr.strip() or stdout.strip()      # 오류를 표준 출력으로 내는 명령도 있다
        if from_git:
            msg = _with_hint(msg)
        super().__init__(msg or tr(f"git {' '.join(args)} 실패 (코드 {returncode})"))


@dataclass
class FileChange:
    path: str
    # 인덱스(스테이지) 상태 / 워킹트리 상태. git status 의 XY 코드.
    index_status: str = " "
    work_status: str = " "
    orig_path: Optional[str] = None   # rename 원본
    staged: bool = False              # 이 항목이 '스테이지됨' 목록에 속하는지
    conflicted: bool = False

    @property
    def display_status(self) -> str:
        if self.conflicted:
            return tr("충돌")
        code = self.index_status if self.staged else self.work_status
        return {
            "M": tr("수정"), "A": tr("추가"), "D": tr("삭제"), "R": tr("이름변경"),
            "C": tr("복사"), "?": tr("추적안함"), "!": tr("무시됨"), "T": tr("타입변경"),
        }.get(code.strip(), code.strip() or "?")

    @property
    def status_code(self) -> str:
        """목록에서 색 아이콘으로 구분하기 위한 한 글자 코드(git 포셀린 코드 그대로)."""
        if self.conflicted:
            return "U"
        code = (self.index_status if self.staged else self.work_status).strip()
        return code if code in ("M", "A", "D", "R", "C", "T", "?", "!") else "M"


def _with_hint(err: str) -> str:
    """git 의 영어 오류 앞에 까닭과 할 일을 적는다. 표에 없는 오류에도 안내 한 줄은 꼭 붙는다."""
    hints = (
        (r"terminal prompts disabled|could not read (Username|Password)",
         tr("원격 저장소에 로그인이 필요합니다. 터미널에서 한 번 로그인해 자격 증명을 저장한 뒤 다시 하세요.")),
        (r"Host key verification failed",
         tr("처음 접속하는 SSH 서버입니다. 터미널에서 ssh 로 한 번 접속해 서버를 확인한 뒤 다시 하세요.")),
        (r"Permission denied \(",
         tr("SSH 로그인이 거부됐습니다. 키가 서버에 등록됐는지 확인하세요. 키에 암호가 있으면 ssh-agent 에 키를 먼저 넣으세요(ssh-add).")),
        (r"Authentication failed",
         tr("로그인에 실패했습니다. 아이디와 암호(또는 토큰)를 확인하세요. 저장된 자격 증명이 옛것이면 지우고 다시 로그인하세요.")),
        (r"ould not resolve host",
         tr("서버 주소를 찾지 못했습니다. 네트워크 연결과 원격 주소를 확인하세요.")),
        (r"Failed to connect to|Connection timed out|Connection refused",
         tr("서버에 연결하지 못했습니다. 네트워크 연결과 프록시 설정을 확인하세요.")),
        (r"SSL certificate problem|certificate verification failed",
         tr("서버의 인증서를 확인하지 못했습니다. 사내 서버이면 회사 인증서를 git 설정 http.sslCAInfo 에 등록하세요.")),
        (r"does not appear to be a git repository|repository '.*' (not found|does not exist)|Repository not found",
         tr("그 주소에 저장소가 없거나 볼 권한이 없습니다. 주소를 확인하세요. 등록한 원격의 주소는 원격 메뉴의 '원격 관리…'에 있습니다.")),
        (r"\[rejected\].*\((fetch first|non-fast-forward)\)",
         tr("원격에 아직 받지 않은 커밋이 있어 Push 가 거부됐습니다. Pull 을 먼저 하거나 Sync 를 쓰세요.")),
        (r"\[rejected\].*\(stale info\)",
         tr("마지막 Fetch 뒤에 원격 브랜치가 바뀌어 강제 Push 를 하지 않았습니다. Fetch 로 바뀐 내용을 확인한 뒤 다시 하세요.")),
        (r"\[rejected\].*\((already exists|would clobber existing tag)\)",
         tr("로컬과 원격에 이름이 같고 가리키는 커밋이 다른 태그가 있습니다. 한쪽 태그를 지우고 다시 하세요.")),
        (r"deleting the current branch is denied|refusing to delete the current branch",
         tr("원격 저장소의 기본 브랜치라 지울 수 없습니다. 서버에서 기본 브랜치를 바꾼 뒤 다시 하세요.")),
        (r"refusing to update checked out branch",
         tr("원격이 작업 폴더가 있는 저장소이고 그 브랜치를 쓰고 있어 Push 할 수 없습니다. 다른 이름의 브랜치로 Push 하거나 bare 저장소를 쓰세요.")),
        (r"\[remote rejected\]",
         tr("서버가 거부했습니다. 보호된 브랜치이거나 서버의 규칙에 맞지 않는 커밋입니다. 자세한 까닭은 아래 remote: 줄에 있습니다.")),
        (r"tell me who you are|empty ident name|auto-detect email address",
         tr("작성자 이름과 이메일이 정해지지 않았습니다. 저장소 메뉴의 '저장소 설정…'에 넣고 다시 하세요. "
            "모든 저장소에 쓰려면 'Git 설정 파일 편집'의 전역 설정에 적으세요.")),
        (r"index\.lock'",
         tr("다른 git 작업이 이 저장소를 쓰고 있습니다. 쓰는 작업이 없으면 중간에 끊긴 작업이 남긴 잠금 파일입니다. "
            "그때는 아래의 index.lock 파일을 지우고 다시 하세요.")),
        (r"needs merge|: unmerged \(|resolve your current index|middle of a merge|unmerged files|not concluded your|"
         r"already a rebase-\w+ directory|is being rebased|is already in progress",
         tr("해결하지 않은 충돌이나 끝내지 않은 작업이 있습니다. '충돌 해결…'로 처리한 뒤 '계속'을 누르거나 '중단'을 누르고 다시 하세요.")),
        (r"nothing( yet)? to amend|object name:? '?HEAD|resolve 'HEAD'|argument 'HEAD\S*': unknown|does not have any commits yet",
         tr("아직 커밋이 없습니다. 첫 커밋을 한 뒤에 다시 하세요.")),
        (r"nothing (added )?to commit|no changes added to commit",
         tr("커밋할 변경이 없습니다. 파일을 스테이지에 올린 뒤 다시 하세요.")),
        (r"index file (smaller than expected|corrupt)|bad index file|bad signature 0x",
         tr("스테이지 기록 파일(.git/index)이 깨졌습니다. 터미널에서 그 파일을 지운 뒤 git reset 을 하세요. 작업 파일은 그대로 남습니다.")),
        (r"(external|clean|smudge) filter '?.* failed|'git-lfs' was not found",
         tr("이 저장소가 파일을 바꿀 때 쓰는 프로그램(보통 Git LFS)이 없거나 실패했습니다. git-lfs 를 설치한 뒤 다시 하세요.")),
        (r"is not fully merged",
         tr("아직 합치지 않은 커밋이 있는 브랜치입니다. 지우면 그 커밋을 찾기 어려워집니다.")),
        (r"bad (boolean |numeric )?config|bad config line|bad grep\.|invalid color value|(unable|failed) to parse '|"
         r"invalid value (for )?'|invalid mode for object creation|Could not find merge strategy|for submodule\.\w+ is not recog",
         tr("git 설정에 이 git 이 읽지 못하는 값이 있습니다. 저장소 메뉴의 'Git 설정 파일 편집'에서 아래 이름의 설정을 고치거나 지우세요.")),
        (r"has no upstream information", tr("업스트림이 정해지지 않은 브랜치입니다.")),
        (r"[Nn]ot a valid object name|not something we can merge|unknown revision|invalid reference|(branch|tag) '.*' not found",
         tr("그런 브랜치·태그·커밋이 없습니다. 이름을 확인하고 새로고침(F5)한 뒤 다시 하세요.")),
        (r"pathspec '.*' did not match any file",
         tr("파일이 그 사이에 없어졌거나 이름이 바뀌었습니다. 새로고침(F5)한 뒤 다시 하세요.")),
        (r"already exists, no checkout",
         tr("보관한 새 파일과 이름이 같은 파일이 이미 있어 되돌리지 못했습니다. 그 파일을 옮기거나 지운 뒤 다시 하세요.")),
        (r"^fatal: (CR)?LF would be replaced by",
         tr("줄 끝(LF·CRLF)이 섞였거나 바뀌는 파일이라 git 설정 core.safecrlf 가 막았습니다. "
            "줄 끝을 맞추거나 저장소 메뉴의 'Git 설정 파일 편집'에서 core.safecrlf 를 false 나 warn 으로 바꾸세요.")),
        (r"paths are ignored by one of your",
         tr("무시 목록(.gitignore)에 있는 파일이라 올릴 수 없습니다. 올리려면 .gitignore 에서 그 줄을 지우세요.")),
        (r"repo URL: '.*' must be absolute",
         tr("서브모듈 주소는 전체 주소(https://…, 서버:경로)이거나 ./ 또는 ../ 로 시작해야 합니다.")),
        (r"overwritten by",
         tr("커밋하지 않은 변경이나 새 파일을 덮어쓰게 되어 하지 않았습니다. 커밋하거나 스태시에 보관한 뒤 다시 하세요.")),
        (r"refusing to merge unrelated histories",
         tr("공통된 커밋이 하나도 없는 두 이력이라 합치지 않았습니다. 그래도 합치려면 터미널에서 "
            "git merge --allow-unrelated-histories 를 쓰세요.")),
        (r"ot possible to fast-forward",
         tr("두 브랜치가 갈라져 있어 빨리 감기로 합칠 수 없습니다. 머지나 리베이스를 쓰세요.")),
        (r"checked out at|already used by worktree",
         tr("이 작업 폴더나 다른 워크트리에서 쓰고 있는 브랜치라 할 수 없습니다.")),
        (r"not a valid (branch|tag) name|unable to create directory for .git/refs",
         tr("이름에 쓸 수 없는 글자가 있습니다. 빈칸 ~ ^ : ? * [ \\ 와 연속된 점(..)은 쓸 수 없고, - 로 시작하거나 .lock 으로 끝날 수 없습니다. "
            "윈도우에서는 < > | \" 도 쓸 수 없습니다. HEAD 라는 이름도 쓸 수 없습니다.")),
        (r"(branch named|tag) '.*' already exists",
         tr("같은 이름이 이미 있습니다.")),
        (r"cannot lock ref .* exists; cannot create",
         tr("이름이 겹쳐 만들 수 없습니다. 'a' 가 있으면 'a/b' 를 만들 수 없고, 반대도 같습니다.")),
    )
    if not err.strip():
        return ""
    return next((h for pattern, h in hints if re.search(pattern, err)),
                tr("git 이 이 작업을 하지 못했습니다. 까닭은 아래에 있는 git 의 글에 있습니다.")) + "\n\n" + err.strip()


def error_text(e: BaseException) -> str:
    """화면에 보일 오류 글. 파일 오류(OSError)는 영어로만 나오므로 앞에 까닭을 적는다."""
    if not isinstance(e, OSError):
        return str(e)
    known = {errno.EACCES: tr("권한이 없거나 다른 프로그램이 쓰고 있는 파일입니다."),
             errno.ENOENT: tr("파일이나 폴더가 없습니다. 그 사이에 지웠거나 옮겼을 수 있습니다."),
             errno.ENOSPC: tr("디스크에 남은 공간이 없습니다."),
             errno.EROFS: tr("읽기만 할 수 있는 디스크입니다.")}
    known[errno.EPERM] = known[errno.EACCES]
    return known.get(e.errno, tr("파일을 읽거나 쓰지 못했습니다.")) + f"\n\n{e}"


def _git_env() -> dict:
    """git 을 부를 때의 환경. 화면 앱에는 편집기를 띄울 터미널이 없으므로 git 이 편집기를 열면 그대로 통과시킨다
    (없으면 cherry-pick·rebase 계속, squash 가 실패하거나 멈춘다)."""
    env = dict(os.environ, GIT_EDITOR="true", GIT_MERGE_AUTOEDIT="no", LC_MESSAGES="C")
    # LC_MESSAGES: git 의 글이 번역되면 안내 표(_with_hint)와 맞지 않는다. LC_ALL 이 있으면 이 값이 무시되므로 풀어 적는다
    if env.get("LC_ALL"):
        env["LANG"] = env["LC_CTYPE"] = env.pop("LC_ALL")
    if os.name == "nt":     # 콘솔 창이 숨어 있어 아이디·암호를 물으면 끝없이 기다린다(로그인 창을 띄우는 도우미는 그대로 동작)
        env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def decode_text(data: bytes) -> tuple:
    """(글, 인코딩). utf-8 이 아니면 cp949, 그것도 아니면 바이트를 잃지 않는 latin-1 로 읽는다."""
    for encoding in ("utf-8", "cp949"):
        try:
            return data.decode(encoding), encoding
        except UnicodeDecodeError:
            pass
    return data.decode("latin-1"), "latin-1"


def message_text(data: bytes) -> str:
    """git 의 안내·오류 글. 훅이나 서버가 낸 글은 cp949 일 수 있어(한글 윈도우의 스크립트) 줄마다 읽는다."""
    return "\n".join(decode_text(line)[0] for line in data.replace(b"\r\n", b"\n").replace(b"\r", b"\n").split(b"\n"))


ENCODINGS = ("utf-8", "cp949", "cp932", "gbk", "latin-1")
_COMMON_HANZI = set("的一是在不了有和人这中大为上个国我以要他时来用们生到作地于出就分对成会可主发年动同工也能下过子说产种面而方后多定行学法所民得经")


def _encoding_score(data: bytes, encoding: str, partial: bool = False) -> float:
    """data 를 encoding 으로 읽었을 때 그 말의 글처럼 보이는 정도. 읽을 수 없으면 -1."""
    try:
        text = codecs.getincrementaldecoder(encoding)().decode(data, not partial)
    except UnicodeDecodeError:
        return -1.0
    if encoding == "utf-8":     # 우연히 utf-8 로 읽히는 다른 인코딩은 거의 없다
        return 2.0
    if encoding == "latin-1":   # 서유럽 글은 강세 문자가 영문 사이에 한 글자씩 있다
        runs = re.findall(r"[^\x00-\x7f]+", text)
        return 0.6 if sum(len(r) == 1 for r in runs) > 0.8 * len(runs) else 0.05
    wide = [c for c in text if c > "\x7f"]
    total = 0.0
    for c in wide:
        b = c.encode(encoding)
        lead, trail = b[0], b[-1]
        if encoding == "cp949":
            if "가" <= c <= "힣" and lead >= 0xA1 and trail >= 0xA1:
                total += 1.0
            elif 0xA1 <= lead <= 0xAC and trail >= 0xA1:
                total += 0.5
        elif encoding == "cp932":
            if "\u3040" <= c <= "\u30ff":
                total += 1.0
            elif 0x88 <= lead <= 0x98:
                total += 0.6
            elif lead == 0x81:
                total += 0.5
        else:
            if c in _COMMON_HANZI:
                total += 2.0
            elif 0xB0 <= lead <= 0xD7 and trail >= 0xA1:
                total += 0.7
            elif 0xA1 <= lead <= 0xA3:
                total += 0.5
    return total / len(wide) if wide else 0.0


def guess_encodings(data: bytes) -> list:
    """data 를 읽을 수 있는 인코딩을 그럴듯한 순서로. 영문·숫자뿐이면 가릴 것이 없어 빈 목록."""
    partial = False
    if len(data) > 100000:      # 큰 파일은 앞부분만. 줄 끝이 없으면 끝의 잘린 글자는 점수 함수가 버린다
        cut = data.rfind(b"\n", 0, 100000)
        partial = cut < 0
        data = data[:100000 if partial else cut + 1]
    if data.isascii() or b"\0" in data:
        return []
    scored = [(_encoding_score(data, enc, partial), -i, enc) for i, enc in enumerate(ENCODINGS)]
    return [enc for score, _, enc in sorted(scored, reverse=True) if score >= 0]


def looks_garbled(data: bytes) -> bool:
    """자동으로 읽은 결과(decode_text)가 깨져 보일 것 같은지."""
    guess = guess_encodings(data)
    if not guess:
        return False
    used = decode_text(data)[1]
    return guess[0] != used or (used == "latin-1" and _encoding_score(data, used) < 0.5)


def read_text_file(path: str) -> str:
    """파일을 화면에서 고칠 글(줄바꿈은 \n)로 읽는다. 파일이 없으면 빈 문자열."""
    if not os.path.exists(path):
        return ""
    with open(path, "rb") as f:
        return decode_text(f.read())[0].replace("\r\n", "\n")


def save_text_file(path: str, content: str, encoding: str = None):
    """원래 파일의 인코딩과 줄바꿈(CRLF)을 지켜서 저장한다."""
    old = b""
    if os.path.exists(path):
        with open(path, "rb") as f:
            old = f.read()
    encoding = encoding or decode_text(old)[1]
    if old.startswith(b"\xef\xbb\xbf") and encoding.startswith("utf") and not content.startswith("\ufeff"):    # BOM 은 편집 창에 안 보인다
        content = "\ufeff" + content
    if b"\r\n" in old:
        content = content.replace("\r\n", "\n").replace("\n", "\r\n")
    try:
        data = content.encode(encoding)
    except UnicodeEncodeError:
        raise GitError(["save"], 1, "", tr(f"이 파일의 인코딩({encoding})으로 저장할 수 없는 글자가 있습니다: {path}"))
    with open(path, "wb") as f:
        f.write(data)


def ignore_pattern(path: str) -> str:
    """파일 이름을 그 이름 하나만 가리키는 .gitignore 패턴으로. 그대로 쓰면 a[1].txt 는 a1.txt 를 뜻한다."""
    path = re.sub(r"([\\*?\[])", r"\\\1", path)
    path = re.sub(r" (?=$)", "[ ]", path)        # 끝의 공백은 git 이 버린다
    return "\\" + path if path[:1] in ("#", "!") else path


def _remove_readonly(func, path, exc_info):
    """윈도우는 읽기 전용 파일(.git/objects 등)을 못 지워 폴더가 반만 지워진다. 읽기 전용을 풀고 다시 지운다."""
    os.chmod(path, stat.S_IWRITE)
    func(path)


def _clean_env():
    """git 을 부르는 데 방해가 되는 환경 변수를 지운다."""
    # 훅이나 git 별칭에서 앱을 띄우면 남아 있다. 모든 폴더가 한 저장소로 읽히거나, 파일을 못 찾거나, diff 모양이 달라진다
    for key in ("DIR", "WORK_TREE", "INDEX_FILE", "COMMON_DIR", "OBJECT_DIRECTORY", "ALTERNATE_OBJECT_DIRECTORIES",
                "PREFIX", "NAMESPACE", "QUARANTINE_PATH", "LITERAL_PATHSPECS", "GLOB_PATHSPECS", "NOGLOB_PATHSPECS",
                "ICASE_PATHSPECS", "DIFF_OPTS", "REFLOG_ACTION"):
        os.environ.pop("GIT_" + key, None)
    # 리눅스 실행 파일(PyInstaller)은 딸려 온 라이브러리 폴더를 LD_LIBRARY_PATH 에 넣는다.
    # git·ssh 가 그 라이브러리를 잡으면 실패하므로 원래 값으로 돌린다.
    if getattr(sys, "frozen", False) and sys.platform.startswith("linux"):
        original = os.environ.pop("LD_LIBRARY_PATH_ORIG", None)
        os.environ.pop("LD_LIBRARY_PATH", None)
        if original is not None:
            os.environ["LD_LIBRARY_PATH"] = original


_clean_env()


@dataclass
class Commit:
    hash: str
    short: str
    parents: list = field(default_factory=list)
    author_name: str = ""
    author_email: str = ""
    when: int = 0            # author time, epoch seconds
    refs: str = ""           # " (HEAD -> master, origin/master)"
    subject: str = ""
    # 그래프 배치 결과(LogModel 이 채운다)
    lane: int = 0
    lanes_in: list = field(default_factory=list)   # 이 행을 지나가는 (lane, child_lane) 연결
    lanes_out: list = field(default_factory=list)
    current: bool = False   # 이 커밋이 "현재 위치"(HEAD / 작업 트리)인지


@dataclass
class Ref:
    name: str          # 표시용 짧은 이름 (master, origin/master, v1.0)
    full: str          # refs/heads/master ...
    kind: str          # local | remote | tag
    target: str        # 커밋 해시
    upstream: str = ""
    ahead: int = 0
    behind: int = 0
    is_head: bool = False


def ref_arg(ref, refs) -> str:
    """git 에 넘길 이름. 짧은 이름이 다른 것도 뜻할 수 있으면 전체 이름을 쓴다(태그·원격과 이름이 같은 브랜치, "heads/x",
    git 이 스스로 쓰는 FETCH_HEAD·stash 등). 겹치지 않으면 짧은 이름이라야 머지 메시지가 읽기 좋다."""
    means = {p + ref.name for p in ("refs/", "refs/tags/", "refs/heads/", "refs/remotes/")}     # git 이 찾는 차례
    clear = [o.full for o in refs if o.full in means] == [ref.full]
    return ref.name if clear and not re.fullmatch(r"(.*_)?HEAD|stash|AUTO_MERGE", ref.name) else ref.full


def short_ref(full: str) -> str:
    """화면에 쓸 이름. git 이 줄여 주는 이름은 태그와 겹치면 "heads/x" 가 되므로 전체 이름에서 앞부분만 뗀다."""
    return re.sub(r"^refs/(heads|remotes|tags)/", "", full)


def _has_terminal() -> bool:
    """git·ssh 가 아이디나 암호를 묻고 답을 받을 터미널이 있는지(리눅스·맥의 터미널에서 띄운 앱).
    앱을 백그라운드(&)로 띄웠으면 없는 것이다. 그때 git 이 터미널에 물으면 리눅스가 앱까지 정지시킨다."""
    if os.name == "nt":
        return False
    try:
        fd = os.open("/dev/tty", os.O_RDWR)
    except OSError:
        return False
    try:
        return os.tcgetpgrp(fd) == os.getpgrp()
    except OSError:
        return False
    finally:
        os.close(fd)


def _spawn_opts() -> dict:
    """git 을 띄울 때의 공통 옵션. 답을 받을 터미널이 없으면 떼어 내서, 묻지 못하고 바로 실패하게 한다."""
    return {"creationflags": _NO_WINDOW, "start_new_session": os.name != "nt" and not _has_terminal()}


@dataclass
class RepoStatus:
    branch: str = "(detached)"
    upstream: str = ""
    ahead: int = 0
    behind: int = 0
    staged: list = field(default_factory=list)      # list[FileChange]
    unstaged: list = field(default_factory=list)    # list[FileChange]
    conflicts: list = field(default_factory=list)   # list[FileChange]

    @property
    def clean(self) -> bool:
        return not (self.staged or self.unstaged or self.conflicts)


class Cancelled(Exception):
    """사용자가 진행 팝업에서 취소를 눌러 작업이 멈췄다."""

    def __init__(self):
        super().__init__(tr("취소됨"))


_TRUST_LOCK = threading.Lock()


def _kill_tree(pid: int):
    """git 과 git 이 띄운 하위 프로세스(ssh, git-remote-https 등)를 함께 끝낸다. git 만 끝내면 ssh 가 남아 계속 기다린다."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, creationflags=_NO_WINDOW)
        return
    kids = {}
    for line in subprocess.run(["ps", "-A", "-o", "pid=,ppid="], stdout=subprocess.PIPE,
                               encoding="ascii", errors="replace").stdout.splitlines():
        child, parent = map(int, line.split())
        kids.setdefault(parent, []).append(child)
    tree = [pid]
    for p in tree:
        tree += kids.get(p, [])
    for p in tree:
        try:
            os.kill(p, signal.SIGTERM)      # git 이 잠금 파일을 정리하고 끝나게 한다
        except OSError:
            pass


class GitClient:
    # 지금 실행 중인 git 명령(진행 팝업의 진행 상태 칸에 보여줌). 문자열 대입이라 스레드 간 읽기 안전.
    last_command = ""
    # 네트워크 작업 취소. 진행 창이 모달이라 취소할 수 있는 작업은 한 번에 하나뿐이다.
    _cancel = threading.Event()
    _stream_proc = None
    # 저장소마다 마지막 Pull·Push 를 취소할 자료. 저장소를 바꿨다 돌아와도 남고, 앱을 끄면 사라진다.
    _undo_log = {}

    def __init__(self, workdir: str):
        self.notice = ""    # 성공했지만 사용자에게 알려야 하는 말(화면이 보여 주고 비운다)
        self.workdir = os.path.abspath(workdir)
        self._diff_encoding = "utf-8"    # 마지막으로 보여 준 diff 본문의 인코딩(헝크 패치를 같은 바이트로 되돌린다)
        self._diff_lossy = False         # 인코딩이 섞였거나 손실 디코딩이면 헝크 적용을 막는다
        self.encoding_override = {}      # {경로: 사용자가 고른 인코딩}

    # ------------------------------------------------------------------ core
    def _exec(self, args, data: bytes = None, env=None) -> tuple:
        """git 을 한 번 부르고 (종료 코드, 표준 출력 바이트, 오류 글)을 돌려준다. 진행률을 읽는 _run_streaming 말고는
        모두 여기를 거친다. 설정 고정, 환경, 폴더 신뢰, 글자 읽기가 부르는 자리마다 달라지지 않게."""
        args = list(args)
        command = next((a for i, a in enumerate(args) if not a.startswith("-") and args[i - 1:i] != ["-c"]), "")
        if command in ("log", "diff", "show", "reset", "format-patch") and "--" not in args:
            args.append("--")       # 없으면 HEAD(윈도우는 head 도)라는 파일·폴더가 있을 때 어느 쪽인지 몰라 멈춘다
        GitClient.last_command = "git " + " ".join(args)[:100]
        # 표준 입력을 비워 둔다. 터미널에서 띄운 앱이면 훅이 그 터미널의 입력을 끝없이 기다린다
        feed = {"stdin": subprocess.DEVNULL} if data is None else {"input": data}

        def run():
            # 오류 출력은 파일로 받는다. 훅이 백그라운드로 띄운 프로그램이 파이프를 물려받으면 그것이 끝날 때까지 기다리게 된다
            with tempfile.TemporaryFile() as err:
                proc = subprocess.run([*_GIT, *args], cwd=self.workdir, stdout=subprocess.PIPE, stderr=err,
                                      env=env or _git_env(), **_spawn_opts(), **feed)
                err.seek(0)
                return proc.returncode, proc.stdout, message_text(err.read())
        code, out, err = run()
        if code != 0 and self._trust_if_refused(err):
            code, out, err = run()
        return code, out, err

    def _run(self, *args, check=True, stdin_text=None, env=None) -> str:
        code, data, err = self._exec(args, None if stdin_text is None else stdin_text.encode("utf-8"), env)
        # 파일 이름 목록(-z). 리눅스에는 utf-8 이 아닌 이름(cp949 한글)도 있어, 바이트를 잃지 않게 읽어야 다시 git 에 넘길 수 있다
        out = data.decode("utf-8", "surrogateescape") if os.name != "nt" and "-z" in args else \
            data.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")
        if check and code != 0:
            raise GitError(list(args), code, out, err, from_git=True)
        return out

    def _on_paths(self, args, paths, check=True) -> str:
        """파일 이름을 글자 그대로 넘기고(* [ ] : 를 패턴으로 읽지 않게), 명령줄 한계를 넘지 않게 나눠 부른다."""
        out, batch, size = [], [], 0
        paths = list(paths)
        for i, path in enumerate(paths):
            batch.append(path)
            size += len(path) + 3
            if size > 20000 or i == len(paths) - 1:
                out.append(self._run("--literal-pathspecs", *args, "--", *batch, check=check))
                batch, size = [], 0
        return "".join(out)

    def _diff_text(self, *args, encoding: str = None) -> str:
        """diff 를 바이트로 받아, 본문은 파일의 인코딩으로 읽는다(줄 끝 \r 도 남겨야 패치가 적용된다)."""
        code, data, err = self._exec(args)
        if code != 0:       # 빈 diff 로 보이면 바뀐 것이 없는 줄 안다
            raise GitError(list(args), code, "", err, from_git=True)
        head, mark, body = data.partition(b"\n@@")
        raw = mark + body
        self._diff_lossy = False
        if encoding:
            try:
                picked = raw.decode(encoding)
                if picked.encode(encoding) == raw:
                    text, self._diff_encoding = picked, encoding
                else:
                    text, self._diff_encoding, self._diff_lossy = raw.decode(encoding, "replace"), encoding, True
            except UnicodeError:
                text, self._diff_encoding, self._diff_lossy = raw.decode(encoding, "replace"), encoding, True
        else:
            text, self._diff_encoding = decode_text(raw)
        return head.decode("utf-8", "surrogateescape") + text      # 이름의 바이트를 지켜야 헝크 패치가 적용된다

    def _mixed_text(self, *args) -> str:
        """커밋 diff·blame 처럼 여러 파일 내용이 섞인 출력은 줄마다 인코딩을 알아내 읽는다(cp949 파일이 섞여도 안 깨지게)."""
        code, out, err = self._exec(args)
        if code != 0 and "files to diff" in err:        # 문서를 글로 바꾸는 프로그램(textconv)이 없는 PC. 바꾸지 않고 읽는다
            at = 1 if args[0].startswith("--") else 0
            code, out, err = self._exec([*args[:at + 1], "--no-textconv", *args[at + 1:]])
        if code != 0:
            raise GitError(list(args), code, "", err, from_git=True)

        def line(raw: bytes) -> str:
            try:
                return raw.decode("utf-8")
            except UnicodeDecodeError:   # blame 은 작성자(utf-8)와 내용(cp949)이 한 줄에 있어 ") " 에서 나눠 읽는다
                return ") ".join(decode_text(part)[0] for part in raw.split(b") ", 1))
        return "\n".join(line(raw.rstrip(b"\r")) for raw in out.split(b"\n"))

    @staticmethod
    def reset_cancel():
        GitClient._cancel.clear()

    @staticmethod
    def cancel_streaming():
        """받기·보내기 중인 git 을 끊는다(다른 스레드에서 불러도 된다)."""
        GitClient._cancel.set()
        proc = GitClient._stream_proc
        if proc is not None and proc.poll() is None:
            _kill_tree(proc.pid)

    def _remove_stale_locks(self, since: float):
        """윈도우에서 강제로 끝낸 git 은 잠금 파일을 못 지운다. 남으면 다음 Fetch·Push 가 계속 실패한다.
        받기·보내기가 쓰는 잠금 중 그 작업이 시작된 뒤에 생긴 것만 지운다(index.lock 은 건드리지 않는다)."""
        git_dir = self._run("rev-parse", "--git-common-dir", check=False).strip()
        if not git_dir:
            return
        git_dir = os.path.join(self.workdir, git_dir)
        locks = [os.path.join(git_dir, n) for n in ("packed-refs.lock", "config.lock", "shallow.lock")]
        locks += [os.path.join(cur, f) for cur, _dirs, files in os.walk(os.path.join(git_dir, "refs"))
                  for f in files if f.endswith(".lock")]
        for path in locks:
            for _try in range(10):
                try:
                    if os.path.getmtime(path) >= since:
                        os.remove(path)
                    break
                except FileNotFoundError:
                    break
                except OSError:
                    time.sleep(0.1)     # 끝낸 프로세스가 파일을 아직 놓지 않았다

    def _network_env(self) -> dict:
        """윈도우에서는 콘솔이 숨어 있어 ssh 가 서버 확인·키 암호를 물으면 끝없이 기다린다. 묻지 않고 실패하게 한다.
        사용자가 정한 ssh 명령은 그대로 두고 옵션만 덧붙인다. ssh 가 아니거나 암호 창(SSH_ASKPASS)이 있으면 손대지 않는다."""
        env = _git_env()
        if os.name != "nt" or env.get("SSH_ASKPASS") or (env.get("GIT_SSH") and not env.get("GIT_SSH_COMMAND")):
            return env
        cmd = env.get("GIT_SSH_COMMAND") or self._run("config", "--get", "core.sshCommand", check=False).strip() or "ssh"
        try:
            program = re.split(r"[/\\]", shlex.split(cmd)[0])[-1].lower()
        except (ValueError, IndexError):
            return env
        if program in ("ssh", "ssh.exe"):
            env["GIT_SSH_COMMAND"] = cmd + " -o BatchMode=yes"
        return env

    def _run_streaming(self, *args, on_progress=None, check=True, cancelable=True) -> str:
        """fetch/pull/push 처럼 오래 걸리고 진행률(%)을 내보내는 명령용.

        git 이 --progress 로 내보내는 줄은 터미널에 붙어있지 않으면 보통 '\\r' 로
        갱신되는데, Popen 을 텍스트 모드(encoding 지정)로 열면 '\\r'/'\\n'/'\\r\\n'
        이 전부 universal newline 으로 '\\n' 하나로 정규화되므로 그냥 줄 단위로
        순회하면 된다. stderr 를 stdout 에 합쳐서 한 스트림만 읽는다.
        읽기는 따로 도는 스레드가 한다. 훅·ssh(ControlPersist)가 백그라운드로 띄운 프로그램이 파이프를
        잡고 있으면 git 이 끝나도 읽기가 끝나지 않으므로, git 이 끝나고 조용해지면 그만 기다린다.
        """
        cmd = [*_GIT, *args]
        GitClient.last_command = "git " + " ".join(args)[:100]

        env = self._network_env()

        def run():
            if cancelable and GitClient._cancel.is_set():
                raise Cancelled()
            started = time.time() - 2       # 파일 시각이 거친 디스크(FAT 은 2초)도 있다
            proc = subprocess.Popen(
                cmd, cwd=self.workdir, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                encoding="latin-1",         # 바이트 그대로 받아 줄마다 인코딩을 알아낸다
                env=env, **_spawn_opts(),
            )
            if cancelable:
                GitClient._stream_proc = proc
                if GitClient._cancel.is_set():      # 띄우는 사이에 취소를 눌렀다
                    _kill_tree(proc.pid)
            lines, box = [], queue.Queue()

            def read():
                for raw_line in proc.stdout:
                    box.put(decode_text(raw_line.rstrip("\r\n").encode("latin-1"))[0])
                box.put(None)
            threading.Thread(target=read, daemon=True).start()
            quiet = 0
            while True:
                try:
                    line = box.get(timeout=1)
                except queue.Empty:
                    if proc.poll() is not None:
                        break
                    quiet += 1
                    if quiet == 5 and on_progress and _has_terminal() and not any("%" in x for x in lines):
                        on_progress(tr("응답을 기다립니다. 앱을 띄운 터미널이 아이디나 암호를 묻고 있는지 보세요."))
                    continue
                quiet = 0
                if line is None:
                    break
                if not line:
                    continue
                lines.append(line)
                if on_progress:
                    on_progress(line)
            proc.wait()
            GitClient._stream_proc = None
            if cancelable and proc.returncode != 0 and GitClient._cancel.is_set():
                if os.name == "nt":
                    self._remove_stale_locks(started)
                raise Cancelled()
            return proc, "\n".join(lines)
        proc, out = run()
        if proc.returncode != 0 and self._trust_if_refused(out):
            proc, out = run()
        if check and proc.returncode != 0:
            # 진행률 줄은 수백 줄이라 그대로 두면 오류 창이 화면을 넘고 정작 까닭은 맨 아래에 묻힌다
            out = re.sub(r"(?m)^.*: +\d+% \(\d+/\d+\).*\n?", "", out)
            raise GitError(list(args), proc.returncode, out, "", from_git=True)
        return out

    # -------------------------------------------------------------- discovery
    @staticmethod
    def find_repo(path: str) -> Optional[str]:
        path = os.path.abspath(path)
        if os.path.basename(path) == ".git":      # .git 폴더를 고른 것은 그 저장소를 고른 것
            path = os.path.dirname(path)
        if not os.path.isdir(path):               # 없는 폴더(초기화 안 한 서브모듈 등)에서 git 을 부르면 FileNotFoundError
            return None
        try:
            return GitClient(path)._run("rev-parse", "--show-toplevel", check=False).strip() or None
        except (NotADirectoryError, PermissionError):
            return None

    @staticmethod
    def repo_error(path: str) -> str:
        """find_repo 가 실패한 이유(git 이 낸 오류 그대로)."""
        try:
            return GitClient(path)._exec(["rev-parse", "--show-toplevel"])[2].strip()
        except OSError as e:
            return error_text(e)

    @staticmethod
    def inside_git_dir(path: str) -> bool:
        """bare 저장소나 .git 안쪽 폴더인지(여기에 git init 을 하면 안 된다)."""
        try:
            return GitClient(path)._run("rev-parse", "--is-inside-git-dir", check=False).strip() == "true"
        except OSError:
            return False

    @staticmethod
    def untrusted_dir(error: str) -> str:
        """소유자가 달라 git 이 거부한 경우, git 이 알려 준 신뢰 대상 경로. 그 외에는 빈 문자열."""
        m = re.search(r"--add safe\.directory\s+(.+)", error)
        return m.group(1).strip().strip("'\"") if m else ""

    @staticmethod
    def _trust_if_refused(error: str) -> bool:
        """폴더 소유자가 달라 거부됐으면 그 폴더만 신뢰 목록에 넣는다(여는 것 자체가 열겠다는 뜻이라 묻지 않는다)."""
        directory = GitClient.untrusted_dir(error)
        if not directory:
            return False
        for _try in range(5):
            try:
                with _TRUST_LOCK:     # 저장소 목록은 여러 개를 동시에 읽는다. 설정 파일은 한 번에 하나만 쓸 수 있다
                    GitClient.trust_dir(directory)
                return True
            except (GitError, OSError):
                time.sleep(0.2)       # 다른 프로그램이 설정 파일을 잠깐 잡은 경우
        return False                  # 끝내 못 쓰면 git 의 원래 오류를 그대로 보여 준다

    @staticmethod
    def trust_dir(directory: str):
        GitClient(os.path.expanduser("~"))._run("config", "--global", "--add", "safe.directory", directory)

    # ------------------------------------------------------ 저장소 만들기/찾기
    @staticmethod
    def init_repo(path: str) -> str:
        os.makedirs(path, exist_ok=True)
        return GitClient(path)._run("init")

    @staticmethod
    def clone(url: str, dest: str, on_progress=None) -> str:
        parent = os.path.dirname(os.path.abspath(dest)) or "."
        os.makedirs(parent, exist_ok=True)
        dest = os.path.abspath(dest)
        existed = os.path.isdir(dest)
        fresh = not os.path.lexists(dest) or (existed and not os.listdir(dest))
        try:
            return GitClient(parent)._run_streaming("clone", "--progress", "--", url, dest, on_progress=on_progress)
        except Cancelled:
            if fresh and os.path.isdir(dest):    # 받다 만 폴더를 남기지 않는다(전부터 내용이 있던 폴더는 건드리지 않는다)
                shutil.rmtree(dest, onerror=_remove_readonly)
                if existed:
                    os.mkdir(dest)
            raise

    @staticmethod
    def find_repos(root: str, max_depth: int = 8, on_step=None, is_cancelled=None) -> list:
        """root 아래(최대 max_depth 단계)에서 .git 이 있는 폴더를 찾는다(파일 시스템만 봄).
        저장소 안에 또 저장소가 있을 수 있으므로 찾은 저장소 안쪽도 계속 본다.

        on_step(찾은 개수, 0, 안내 글): 진행 팝업용(전체 폴더 수를 미리 알 수 없어 전체는 0).
        is_cancelled(): True 를 돌려주면 Cancelled 를 일으켜 멈춘다."""
        found = []
        root = os.path.abspath(root)
        base_depth = root.rstrip("\\/").count(os.sep)
        skip = {"node_modules", ".venv", "venv", "__pycache__", ".git"}
        last_emit = 0.0
        seen = set()      # 링크를 따라가므로 같은 실제 폴더는 한 번만 본다(링크가 빙 도는 경우 포함)
        for cur, dirs, files in os.walk(root, followlinks=True):
            if is_cancelled and is_cancelled():
                raise Cancelled()
            real = os.path.realpath(cur)
            if real in seen:
                dirs[:] = []
                continue
            seen.add(real)
            now = time.monotonic()
            if on_step and now - last_emit > 0.05:   # 폴더마다 보내면 화면이 밀리므로 0.05초 간격
                last_emit = now
                on_step(len(found), 0, tr(f"찾은 저장소 {len(found)}개 — 검사 중: {cur}"))
            if ".git" in dirs or ".git" in files:
                found.append(cur)
                if on_step:
                    on_step(len(found), 0, tr(f"찾은 저장소 {len(found)}개 — 방금 찾음: {os.path.basename(cur) or cur}"))
            if cur.count(os.sep) - base_depth >= max_depth:
                dirs[:] = []
                continue
            dirs[:] = [d for d in dirs if d not in skip and not d.startswith(".")]
        return sorted(found)

    # --------------------------------------------------------------- worktree
    def worktree_list(self) -> list:
        """[(경로, 브랜치 또는 "(detached)", HEAD 해시), ...] — 첫 항목이 메인 작업 트리."""
        out = self._run("worktree", "list", "--porcelain", check=False)
        res, cur = [], {}
        for line in out.splitlines() + [""]:
            if not line:
                if cur:
                    res.append((os.path.normpath(cur.get("worktree", "")),
                                short_ref(cur.get("branch", "(detached)")),
                                cur.get("HEAD", "")))
                cur = {}
                continue
            key, _sp, val = line.partition(" ")
            cur[key] = val
        return res

    def worktree_add(self, path: str, new_branch: str = "", start: str = "") -> str:
        args = ["worktree", "add"]
        if new_branch:
            args += ["-b", new_branch]
        args.append(path)
        if start:
            args.append(start)
        return self._run(*args)

    def worktree_remove(self, path: str, force: bool = False) -> str:
        args = ["worktree", "remove", path]
        if force:
            args[2:2] = ["--force", "--force"]      # 잠근 워크트리는 두 번 써야 지워진다
        return self._run(*args)

    def worktree_prune(self) -> str:
        return self._run("worktree", "prune", "-v")

    # ----------------------------------------------------------------- config
    def config_get(self, key: str, scope: str = "local") -> str:
        return self._run("config", f"--{scope}", "--get", key, check=False).strip()

    def config_set(self, key: str, value: str, scope: str = "local"):
        if value == "":
            return self._run("config", f"--{scope}", "--unset-all", key, check=False)
        return self._run("config", f"--{scope}", "--replace-all", key, value)    # 같은 키가 여러 줄이면 하나로 합친다

    def config_path(self, scope: str) -> str:
        """설정 파일 경로: local=.git/config, global=~/.gitconfig."""
        if scope == "local":     # 추가 워크트리는 설정을 메인 저장소와 같이 쓴다. 워크트리의 git 폴더에는 config 가 없다
            return os.path.join(self.workdir, self._run("rev-parse", "--git-common-dir", check=False).strip(), "config")
        # HOME 이 사용자 폴더와 다르거나 ~/.config/git/config 를 쓰는 PC 가 있어 git 에게 묻는다. 아직 없으면 만들 자리
        first = self._run("config", "--global", "--show-origin", "--list", "-z", check=False).split("\0")[0]
        return os.path.normpath(first[5:]) if first.startswith("file:") else \
            os.path.join(os.environ.get("HOME") or os.path.expanduser("~"), ".gitconfig")

    # ------------------------------------------------------------- submodule
    def submodules(self) -> list:
        """[(경로, 상태, 커밋), ...] 상태: 정상/초기화 안 됨/다른 커밋/충돌."""
        if not os.path.exists(os.path.join(self.workdir, ".gitmodules")):
            return []      # 윈도우에서 submodule status 는 2초 가까이 걸리므로 서브모듈이 있을 때만 부른다
        code, data, _err = self._exec(["submodule", "status", "--recursive"])
        out = data.decode("utf-8", "replace")
        if code != 0:       # .gitmodules 에 적히지 않은 안쪽 저장소가 있으면 git 이 거기서 멈춘다. 적힌 것만 하나씩 읽는다
            listed = self._run("config", "-z", "--file", ".gitmodules", "--get-regexp", r"\.path$", check=False)
            out = "\n".join(self._run("submodule", "status", "--recursive", "--", item.split("\n", 1)[1], check=False)
                            for item in listed.split("\0") if "\n" in item)
        res = []
        for line in out.splitlines():
            if not line.strip():
                continue
            flag, rest = line[0], line[1:].split(" ", 1)
            if len(rest) < 2:
                continue
            state = {"-": tr("초기화 안 됨"), "+": tr("다른 커밋"), "U": tr("충돌")}.get(flag, tr("정상"))
            res.append((re.sub(r" \([^()]*\)$", "", rest[1]), state, rest[0][:9]))   # 경로의 공백은 남기고 뒤의 (설명)만 뗀다
        return res

    def submodule_update(self) -> str:
        if not os.path.exists(os.path.join(self.workdir, ".gitmodules")):
            raise GitError(["submodule"], 1, "", tr("이 저장소에는 서브모듈이 없습니다."))
        return self._run_streaming("submodule", "update", "--init", "--recursive", cancelable=False)

    def submodule_add(self, url: str, path: str) -> str:
        return self._run_streaming("submodule", "add", "--", url, path, cancelable=False)

    # ------------------------------------------------------------------ status
    # 보기 메뉴 "추적 안 되는 파일 표시" 토글(False 면 status 에서 ?? 파일을 뺀다)
    show_untracked = True

    def status(self) -> RepoStatus:
        out = self._run("status", "--porcelain=v2", "--branch", "-z",
                        "-unormal" if self.show_untracked else "-uno")
        st = RepoStatus()
        tokens = out.split("\0")
        i = 0
        while i < len(tokens):
            tok = tokens[i]
            if not tok:
                i += 1
                continue
            if tok.startswith("# branch.head"):
                st.branch = tok.split(" ", 2)[2]
            elif tok.startswith("# branch.upstream"):
                st.upstream = re.sub("^remotes/", "", tok.split(" ", 2)[2])     # 같은 이름의 로컬 브랜치가 있으면 붙는다
            elif tok.startswith("# branch.ab"):
                # "# branch.ab +1 -2"
                parts = tok.split()
                for p in parts[2:]:
                    if p.startswith("+"):
                        st.ahead = int(p[1:])
                    elif p.startswith("-"):
                        st.behind = int(p[1:])
            elif tok.startswith("1 ") or tok.startswith("2 "):
                # ordinary / renamed change
                #  "1 <XY> <sub> <mH> <mI> <mW> <hH> <hI> <path>"
                #  "2 <XY> <sub> <mH> <mI> <mW> <hH> <hI> <X><score> <path>"  (+ 다음 토큰이 orig path)
                renamed = tok.startswith("2 ")
                fields = tok.split(" ", 9 if renamed else 8)    # 마지막 칸(경로)에는 공백이 있을 수 있다
                xy = fields[1]
                path = fields[-1]
                orig = None
                if renamed:
                    orig = tokens[i + 1]
                    i += 1
                idx_s, work_s = xy[0], xy[1]
                if idx_s not in " .":
                    st.staged.append(FileChange(path, idx_s, work_s, orig, staged=True))
                if work_s not in " .":
                    st.unstaged.append(FileChange(path, idx_s, work_s, orig, staged=False))
            elif tok.startswith("u "):
                # unmerged (conflict): "u <xy> <sub> <m1> <m2> <m3> <mW> <h1> <h2> <h3> <path>"
                path = tok.split(" ", 10)[-1]
                fc = FileChange(path, "U", "U", conflicted=True)
                st.conflicts.append(fc)
            elif tok.startswith("? "):
                st.unstaged.append(FileChange(tok[2:], "?", "?", staged=False))
            elif tok.startswith("! "):
                pass  # ignored
            i += 1
        return st

    # ------------------------------------------------------------------- log
    _LOG_FMT = _UNIT.join(["%H", "%h", "%P", "%an", "%ae", "%at", "%D", "%s"]) + _REC

    @staticmethod
    def _parse_commits(out: str) -> list:
        commits = []
        for rec in out.split(_REC):
            rec = rec.strip("\n")
            if not rec:
                continue
            fields = rec.split(_UNIT, 7)
            if len(fields) != 8:      # 제목에 구분 문자가 섞인 조각
                continue
            h, sh, par, an, ae, at, refs, sub = fields
            commits.append(Commit(
                hash=h, short=sh,
                parents=par.split() if par else [],
                author_name=an, author_email=ae,
                when=int(at) if at else 0,
                refs=refs, subject=sub,
            ))
        return commits

    def log(self, limit=800, refs: Optional[list] = None) -> list:
        """refs=None 이면 --all(모든 레퍼런스). refs=[] 면 그냥 HEAD. 아니면 그 이름들만.

        브랜치 이름과 같은 이름의 파일/디렉터리가 저장소 루트에 있으면(예:
        "master" 라는 브랜치 + "master/" 디렉터리) git 이 revision 인지 path 인지
        모호하다며 에러를 내고 커밋을 하나도 못 돌려준다 — 그래프가 통째로
        안 보이는 버그였다. 뒤에 "--" 를 붙여 전부 revision 이라고 못박는다.
        """
        # --decorate=full: %D 를 refs/heads/…, refs/remotes/… 로 받아야 "feature/a" 같은
        # 슬래시 있는 로컬 브랜치를 원격으로 잘못 분류하지 않는다(_parse_refs).
        # --topo-order: 한 브랜치의 커밋을 이어서 보여 준다. 날짜순은 브랜치가 섞여 긴 선이 여러 개 생기고,
        # 글이 그 선들 오른쪽에 한 줄로 정렬돼 보였다.
        args = ["log", f"--pretty=format:{self._LOG_FMT}", f"-n{limit}", "--topo-order",
                "--decorate=full", "--no-show-signature", "--encoding=UTF-8"]
        stdin_text = None
        if refs is None:
            args.append("--all")
        elif refs:
            # 브랜치가 많으면 명령줄 길이 한계를 넘어 저장소가 열리지 않으므로 표준 입력으로 넘긴다.
            # --ignore-missing: 객체가 사라진 ref 하나 때문에 그래프 전체가 비지 않게 한다.
            args += ["--ignore-missing", "--stdin"]
            stdin_text = "".join(f"{r}\n" for r in refs)
        commits = self._parse_commits(self._run(*args, stdin_text=stdin_text))
        # 공통 조상이 없는 히스토리가 섞이면 첫 커밋(부모 없음)들을 맨 아래로 내린다. 그러면 먼저 나온 줄기가
        # 끝까지 열려 있어, 다른 히스토리가 같은 칸에 이어 붙지 않고 옆 칸에 그려진다.
        return ([c for c in commits if c.parents] +
                [c for c in commits if not c.parents][::-1])

    def commits_between(self, base: str, tip: str = "HEAD") -> list:
        """base(제외) ~ tip 사이 커밋, 과거 -> 최신 순(인터랙티브 리베이스 목록용)."""
        out = self._run("log", "--reverse", "--topo-order", "--no-merges",   # git 의 기본 목록처럼 머지 커밋은 뺀다
                        f"--pretty=format:{self._LOG_FMT}", f"{base}..{tip}")
        return self._parse_commits(out)

    # ------------------------------------------------------------------ refs
    def refs(self) -> list:
        fmt = _UNIT.join([
            "%(refname)", "%(objectname)", "%(upstream)", "%(HEAD)", "%(upstream:track)",
        ])
        out = self._run(
            "for-each-ref", f"--format={fmt}",
            "refs/heads", "refs/remotes", "refs/tags",
        )
        result = []
        for line in out.splitlines():
            if not line.strip():
                continue
            full, oid, upstream, head, track = (line.split(_UNIT) + [""] * 5)[:5]
            if full.startswith("refs/heads/"):
                kind = "local"
            elif full.startswith("refs/remotes/"):
                kind = "remote"
            elif full.startswith("refs/tags/"):
                kind = "tag"
            else:
                kind = "other"
            ahead = behind = 0
            if track:
                # "[ahead 1, behind 2]" / "[ahead 3]" / "[behind 4]" / "[gone]"
                for piece in track.strip("[]").split(", "):
                    if piece.startswith("ahead "):
                        ahead = int(piece[6:])
                    elif piece.startswith("behind "):
                        behind = int(piece[7:])
            short = short_ref(full)
            if kind == "remote" and short.endswith("/HEAD"):
                continue
            result.append(Ref(
                name=short, full=full, kind=kind, target=oid,
                upstream=short_ref(upstream), ahead=ahead, behind=behind,
                is_head=(head == "*"),
            ))
        return result

    def stashes(self) -> list:
        out = self._run("stash", "list", "--pretty=format:%gd%x1f%s")
        res = []
        for line in out.splitlines():
            if _UNIT in line:
                ref, subject = line.split(_UNIT, 1)
                res.append((ref, subject))
        return res

    def remotes(self) -> list:
        return [l for l in self._run("remote").splitlines() if l.strip()]

    def remote_url(self, name: str) -> str:
        return self._run("remote", "get-url", name, check=False).strip()

    def remote_add(self, name: str, url: str):
        return self._run("remote", "add", name, url)

    def remote_remove(self, name: str):
        return self._run("remote", "remove", name)

    def remote_rename(self, old: str, new: str):
        return self._run("remote", "rename", old, new)

    def remote_set_url(self, name: str, url: str):
        return self._run("remote", "set-url", name, url)

    # ------------------------------------------------------------------ diff
    def _blob(self, spec: str) -> bytes:
        """git 이 가진 파일 내용. 없으면 빈 바이트."""
        code, out, _err = self._exec(["cat-file", "blob", spec])
        return out if code == 0 else b""

    def encoding_info(self, path: str, staged: bool = False, commit: str = None, orig_path: str = None) -> dict:
        """비교 화면에 보일 파일의 (이전, 지금) 내용으로 인코딩을 살핀다.
        {"garbled": 깨져 보일 것 같은지, "best": 추천, "old"/"new": 쪽별 추정(없으면 None)}"""
        old_path = orig_path or path
        if commit:
            old, new = self._blob(f"{commit}^:{old_path}"), self._blob(f"{commit}:{path}")
        elif staged:
            old, new = self._blob(f"HEAD:{old_path}"), self._blob(f":{path}")
        else:
            old = self._blob(f":{path}")
            full = os.path.join(self.workdir, path)
            new = b""
            if os.path.isfile(full):
                with open(full, "rb") as f:
                    new = f.read(1000000)
        now = new or old
        old_guess, new_guess = (guess_encodings(d)[:1] for d in (old, new))
        return {"garbled": looks_garbled(now), "best": (guess_encodings(now) or [None])[0],
                "old": old_guess[0] if old_guess else None, "new": new_guess[0] if new_guess else None}

    def _stageable_diff(self, opts: list, enc, *paths) -> str:
        """헝크를 적용할 수 있게 변환(textconv)하지 않은 내용을 보인다. 문서처럼 바이너리면 변환한 글을 보인다."""
        # --submodule: diff 설정이면 서브모듈 안쪽 파일의 헝크가 나와 이 저장소에 적용할 수 없다
        args = ["--literal-pathspecs", "diff", "--submodule=short", *opts, *_DIFF_OPTS]
        text = self._diff_text(*args, "--no-textconv", "--", *paths, encoding=enc)
        if "\nBinary files " in text and "\n@@ " not in text:
            try:
                return self._diff_text(*args, "--", *paths, encoding=enc)
            except GitError:        # 변환하는 프로그램이 없는 PC
                pass
        return text

    def diff(self, path: str, staged: bool, conflicted: bool = False, orig_path: str = None) -> str:
        """orig_path(이름을 바꾸기 전 경로)를 주면 파일 전체가 아니라 실제로 바뀐 줄만 나온다."""
        enc = self.encoding_override.get(path)
        # 앞뒤 줄이 3줄보다 적으면(diff.context=0 설정) 헝크를 적용할 수 없다
        around = self._run("config", "--get", "diff.context", check=False).strip()
        around = f"-U{max(3, int(around)) if around.isdigit() else 3}"
        if conflicted:
            return self._diff_text("--literal-pathspecs", "diff", *_DIFF_OPTS, "--", path)
        if staged:
            if orig_path:
                return self._stageable_diff(["--cached", "-M", around], enc, orig_path, path)
            return self._stageable_diff(["--cached", around], enc, path)
        # untracked 파일은 diff 가 비어서 나오므로 내용 자체를 보여준다
        fc_new = self._on_paths(["status", "--porcelain", "-unormal"], [path], check=False)
        if fc_new.startswith("??"):
            full = os.path.join(self.workdir, path)
            # 전체가 추적 안 된 디렉터리는 git status 가 파일 하나처럼 한 줄로
            # 묶어서 보여준다(예: "?? master/"). 이걸 그냥 파일로 열려고 하면
            # Windows 에서 open() 이 디렉터리를 "Permission denied"(Errno 13)로
            # 거부해 diff 패널이 깨진 것처럼 보였다 — 미리 걸러 안내 문구를 보여준다.
            if os.path.isdir(full):
                return tr(f"(디렉터리 전체가 추적되지 않음: {path}\n" \
                      "폴더 자체는 diff 로 보여줄 수 없습니다. 하위 파일을 개별적으로 커밋하거나 .gitignore 를 확인하세요.)")
            try:
                with open(full, "rb") as f:
                    head = f.read(8000)
                binary = b"\0" in head and not head.startswith((b"\xff\xfe", b"\xfe\xff"))
                if binary or os.path.getsize(full) > 5_000_000:
                    return tr(f"(바이너리이거나 5MB 가 넘어 내용을 보여주지 않습니다: {path})")
                if enc:
                    with open(full, "rb") as f:
                        body = f.read().decode(enc, "replace")
                else:
                    body = read_text_file(full)
            except OSError as e:
                return tr(f"(파일을 읽을 수 없음: {e})")
            return "".join(f"+{ln}\n" for ln in (body[:-1] if body.endswith("\n") else body).split("\n") if body)
        return self._stageable_diff([around], enc, path)

    def conflict_versions(self, path: str, encoding: str = None) -> dict:
        """충돌 파일의 base(:1)/ours(:2)/theirs(:3) 버전. 추가/삭제 충돌이라 해당 스테이지가
        없으면 빈 문자열(3-way 충돌 해결 에디터용)."""
        out = {}
        for key, stage in (("base", "1"), ("ours", "2"), ("theirs", "3")):
            data = self._blob(f":{stage}:{path}")
            enc = encoding or (guess_encodings(data) or ["utf-8"])[0]
            out[key] = data.decode(enc, "replace").replace("\r\n", "\n")
        return out

    def _branch_of(self, rev: str) -> str:
        """rev 를 가리키는 브랜치 이름. 없으면 짧은 해시."""
        names = self._run("for-each-ref", "--points-at", rev, "--format=%(refname)",
                          "refs/heads", "refs/remotes", check=False).split()
        names = [short_ref(n) for n in names if not re.match("refs/remotes/.*/HEAD$", n)]
        return ", ".join(names[:2]) or self._run("rev-parse", "--short", rev, check=False).strip()

    def conflict_sides(self, path: str) -> tuple:
        """충돌 파일의 (ours 설명, theirs 설명) — 어느 브랜치의 파일인지 이름으로 알려 준다."""
        current = short_ref(self._run("symbolic-ref", "-q", "HEAD", check=False).strip()) or self._branch_of("HEAD")
        ours = tr(f"현재 브랜치 '{current}' 의 파일")
        gd = self._git_dir()

        def read(*parts):
            try:
                with open(os.path.join(gd, *parts), encoding="utf-8") as f:
                    return f.read().strip()
            except OSError:
                return ""

        for d in ("rebase-merge", "rebase-apply"):     # 리베이스 중에는 ours 가 "올라탈 곳" 이다
            onto = read(d, "onto")
            if onto:
                branch = short_ref(read(d, "head-name"))
                return (tr(f"'{self._branch_of(onto)}' 의 파일 (올라탈 대상)"),
                        tr(f"'{branch}' 의 파일 (리베이스 중인 내 커밋)"))
        for head in ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD"):
            rev = read(head).split("\n")[0]
            if rev:
                return ours, tr(f"'{self._branch_of(rev)}' 의 파일 ({head.split('_')[0].lower()} 대상)")
        # 스태시: 충돌의 theirs(:3) 와 같은 내용을 가진 stash 를 찾아 보관한 브랜치를 알려 준다
        entry = [ln.split() for ln in self._on_paths(["ls-files", "-u"], [path], check=False).splitlines()]
        blob = next((e[1] for e in entry if e[2] == "3"), "")
        for line in self._run("stash", "list", "--format=%gd%x09%gs", check=False).splitlines():
            ref, _, subject = line.partition("\t")
            if blob and self._run("rev-parse", "-q", "--verify", f"refs/{ref}:{path}", check=False).strip() == blob:
                where = subject.split(":")[0].split(" on ")[-1].replace("On ", "")
                return ours, tr(f"'{where}' 에서 작업하던 내 파일 ({ref} 에 보관)")
        return ours, tr("가져오던 쪽의 파일")

    def is_binary_file(self, path: str) -> bool:
        try:
            with open(os.path.join(self.workdir, path), "rb") as f:
                return b"\0" in f.read(8000)
        except OSError:
            return False

    def conflict_stages(self, path: str) -> set:
        """충돌 파일에 남아 있는 쪽: "1"(공통 조상) "2"(ours) "3"(theirs). 2나 3이 없으면 그쪽에서 지운 것이다."""
        out = self._on_paths(["ls-files", "-u"], [path], check=False)
        return {line.split()[2] for line in out.splitlines()}

    def take_side(self, path: str, side: str):
        """충돌 파일을 한쪽 것으로 정하고 스테이지한다. side: "ours" / "theirs". 그쪽에서 지웠으면 파일을 지운다."""
        if ("2" if side == "ours" else "3") not in self.conflict_stages(path):
            self._on_paths(["rm", "-f", "--quiet"], [path])
            return
        self._on_paths(["checkout", f"--{side}"], [path])
        self.stage([path])

    def is_utf16_conflict(self, path: str) -> bool:
        return any(self._blob(f":{n}:{path}")[:2] in (b"\xff\xfe", b"\xfe\xff") for n in ("2", "3"))

    def conflict_encodings(self, path: str) -> dict:
        """충돌 파일의 쪽별 인코딩 추정.
        {"ours"/"theirs": 인코딩 또는 None(영문뿐), "save": 저장에 쓸 인코딩 또는 None, "warn": 안내할지}"""
        ours, theirs = ((guess_encodings(self._blob(f":{n}:{path}")) or [None])[0] for n in ("2", "3"))
        with open(os.path.join(self.workdir, path), "rb") as f:
            garbled = looks_garbled(f.read())
        return {"ours": ours, "theirs": theirs, "save": ours or theirs,
                "warn": bool(ours and theirs and ours != theirs) or garbled}

    def conflict_text(self, path: str, encoding: str = None) -> str:
        """충돌 표시가 든 작업 파일을 편집할 글로 읽는다. 인코딩을 고르지 않으면 충돌 구간마다 그 쪽 인코딩으로 읽는다."""
        with open(os.path.join(self.workdir, path), "rb") as f:
            data = f.read()
        if encoding:
            return data.decode(encoding, "replace").replace("\r\n", "\n")
        sides = self.conflict_encodings(path)
        ours = sides["ours"] or sides["theirs"] or "utf-8"
        theirs = sides["theirs"] or ours
        base = (guess_encodings(self._blob(f":1:{path}")) or [ours])[0]
        out, enc, inside = [], ours, False
        for line in data.splitlines(True):
            mark = True
            if line.startswith(b"<<<<<<<"):
                enc, inside = ours, True
            elif inside and line.startswith(b"|||||||"):      # diff3 / zdiff3 의 공통 조상 구간
                enc = base
            elif inside and line.startswith(b"======="):
                enc = theirs
            elif inside and line.startswith(b">>>>>>>"):
                enc, inside = ours, False
            else:
                mark = False
            out.append(line.decode("utf-8" if mark else enc, "replace"))
        return "".join(out).replace("\r\n", "\n")

    def resolve_conflict(self, path: str, content: str, encoding: str = None):
        """해결한 내용을 파일에 쓰고 스테이지한다."""
        full = os.path.join(self.workdir, path)
        save_text_file(full, content, encoding or self.conflict_encodings(path)["save"])
        self.stage([path])

    def commit_diff(self, commit_hash: str) -> str:
        return self._mixed_text("show", *_DIFF_OPTS, "-m", "--first-parent", "--stat", "--patch", "--format=fuller", commit_hash)

    def head_hash(self) -> str:
        return self._run("rev-parse", "-q", "--verify", "HEAD", check=False).strip()

    def commit_files(self, commit_hash: str) -> list:
        """커밋에서 변경된 파일 목록(우측 파일 패널용). FileChange 를 재사용한다."""
        out = self._run("show", "-m", "--first-parent", "--name-status", "-z", "--format=", commit_hash)
        files = []
        tokens = iter(out.split("\0"))     # -z: 따옴표·탭이 든 이름도 바뀌지 않고 온다
        for status in tokens:
            code = status.strip()[:1]
            if not code:
                continue
            orig = next(tokens, None) if code in ("R", "C") else None
            files.append(FileChange(next(tokens, ""), code, code, orig))
        return files

    def commit_file_diff(self, commit_hash: str, path: str, orig_path: str = None) -> str:
        paths = ["-M", "--format=", commit_hash, "--", orig_path, path] if orig_path else \
            ["--format=", commit_hash, "--", path]
        enc = self.encoding_override.get(path)
        if enc:
            args = ["--literal-pathspecs", "show", *_DIFF_OPTS, "-m", "--first-parent", *paths]
            code, out, err = self._exec(args)
            if code != 0:
                raise GitError(args, code, "", err, from_git=True)
            head, mark, body = out.partition(b"\n@@")
            return head.decode("utf-8", "replace") + (mark + body).decode(enc, "replace").replace("\r\n", "\n")
        return self._mixed_text("--literal-pathspecs", "show", *_DIFF_OPTS, "-m", "--first-parent", *paths)

    def apply_patch(self, patch_text: str, cached: bool = False, reverse: bool = False, path: str = None):
        """단일 헝크 패치 적용(헝크 단위 스테이지/언스테이지/되돌리기).

        path: 그 파일. 이름만 등록한 새 파일(git add -N)은 등록을 풀어야 헝크를 스테이지할 수 있다.

        줄 끝이 바뀌면 패치의 앞뒤 줄이 맞지 않으므로 바이트로 넘긴다.
        """
        args = ["apply", "--whitespace=nowarn"]
        if cached:
            args.append("--cached")
        if reverse:
            args.append("-R")
        args.append("-")
        if self._diff_lossy:
            raise GitError(args, 1, "", tr("인코딩이 섞였거나 손실이 있어 헝크 단위로 적용할 수 없습니다. 파일 단위로 처리하세요."))
        head, mark, body = patch_text.partition("\n@@")    # 머리글은 utf-8, 본문은 파일의 인코딩
        data = head.encode("utf-8", "surrogateescape") + (mark + body).encode(self._diff_encoding)
        named = cached and not reverse and path in self._name_only()
        if named:
            self.unstage([path])
        code, _out, err = self._exec(args, data)
        if code != 0:
            if named:
                self._on_paths(["add", "-N"], [path])
            raise GitError(args, code, "", err, from_git=True)

    def reflog(self, limit: int = 300) -> str:
        return self._run("reflog", "--date=iso", f"-n{limit}") if self.head_hash() else ""

    def blame(self, path: str) -> str:
        args = ["--literal-pathspecs", "blame", "-w", "--date=short", "--", path]
        try:
            return self._mixed_text(*args)
        except GitError:
            if not (path in self.tracked_files() and self.head_hash()):
                return ""       # 추적하지 않는 파일. 화면이 그렇게 안내한다
            skip = self._run("config", "--path", "--get-all", "blame.ignoreRevsFile", check=False).splitlines()
            gone = [f for f in skip if f and not os.path.exists(os.path.join(self.workdir, f))]
            if gone:
                raise GitError(args, 1, "", tr("git 설정 blame.ignoreRevsFile 이 가리키는 파일이 없어 Blame 을 볼 수 없습니다. "
                                               "그 파일을 만들거나 설정을 지우세요:") + "\n" + "\n".join(gone)) from None
            raise

    def file_log(self, path: str, limit: int = 300) -> str:
        fmt = "%h  %ad  %an : %s"
        if not self.head_hash():
            return ""
        return self._run("--literal-pathspecs", "log", "--follow", f"--pretty=format:{fmt}", "--date=short",
                         f"-n{limit}", "--", path)

    # ------------------------------------------------------- staging / commit
    def stage(self, paths):
        paths = list(paths)
        folders = [p for p in paths if p.endswith("/")]     # 추적하지 않는 폴더. 안에 다른 저장소가 있을 수 있다
        failed = None
        try:
            self._on_paths(["add"], paths)
        except GitError as e:
            failed = e
        listed = self._on_paths(["ls-files", "-s", "-z"], folders).split("\0") if folders else [""]
        if failed or listed == [""]:        # git 2.24 는 올리지 않고도 성공으로 끝낸다
            empty = [r for r in self.nested_repos(folders)
                     if not self._run("-C", r, "rev-parse", "-q", "--verify", "HEAD", check=False).strip()]
            if empty:
                raise GitError(["add"], 1, "", tr("커밋이 하나도 없는 다른 git 저장소가 안에 있어 올릴 수 없습니다. 파일을 올리려면 "
                                                  "그 폴더의 .git 을 지우세요:") + "\n" + "\n".join(empty))
        if failed:
            raise failed
        links = [line.split("\t", 1)[1] for line in listed if line.startswith("160000 ")]
        if links:
            self.notice = tr("안에 다른 git 저장소가 있습니다. 그 안의 파일은 올라가지 않고 커밋 번호만 기록됩니다. 파일을 올리려면 "
                             "언스테이지한 뒤 그 폴더의 .git 을 지우고, 저장소로 두려면 '서브모듈 추가…'를 쓰세요:") + "\n" + "\n".join(links)

    def unstage(self, paths):
        paths = list(paths)
        if not paths:
            return
        if not self.head_hash():        # 첫 커밋 전(HEAD 없음)에는 restore/reset 이 모두 실패한다
            self._on_paths(["rm", "-r", "-f", "--cached", "--quiet"], paths)     # --cached 라 디스크는 그대로
            return
        # git 2.23+ : restore --staged. 실패하면 reset 으로 폴백.
        try:
            self._on_paths(["restore", "--staged"], paths)
        except GitError:
            self._on_paths(["reset", "--quiet", "HEAD"], paths)

    def _name_only(self) -> set:
        """이름만 등록한 새 파일(git add -N). 내용은 git 에 없어 restore 하면 파일이 비워진다."""
        return set(filter(None, self._run("diff", "--name-only", "-z", "--diff-filter=A", check=False).split("\0")))

    def discard(self, paths):
        """워킹트리 변경 되돌리기 (untracked 는 삭제)."""
        paths = list(paths)
        conflicted = set(self.unmerged())
        self._on_paths(["reset", "-q"], [p for p in paths if p in conflicted])   # 충돌 상태는 먼저 풀어야 되돌릴 수 있다
        tracked = set(self._run("ls-files", "-z").split("\0")) - self._name_only()
        new = [p for p in paths if p not in tracked]
        for p in new:       # 지우기 전에 모두 확인한다
            full = os.path.join(self.workdir, p.rstrip("/"))
            if os.path.isdir(full) and not os.path.islink(full) \
                    and any(".git" in dirs + files for _cur, dirs, files in os.walk(full)):
                raise GitError(["discard"], 1, "", tr(f"안에 다른 git 저장소가 있어 지우지 않았습니다: {p}"))
        self.delete_files(new)
        restore = [p for p in paths if p in tracked]
        if restore:
            subs = [line.split("\t", 1)[1] for line in self._on_paths(["ls-files", "-s", "-z"], restore).split("\0")
                    if line.startswith("160000 ")]
            if subs:        # git restore 는 서브모듈을 건드리지 않고 성공으로 끝낸다
                self.notice = tr("서브모듈은 되돌리지 않았습니다. 안쪽 변경은 그 서브모듈을 열어 되돌리고, 기록된 커밋으로 돌리려면 "
                                 "'서브모듈 모두 초기화/업데이트'를 쓰세요.") + "\n\n" + "\n".join(subs)
            try:
                self._on_paths(["restore"], restore)
            except GitError:
                self._on_paths(["checkout"], restore)

    def untrack(self, paths) -> str:
        """추적 중지(파일은 디스크에 남김): git rm --cached.
        -f: 스테이지한 뒤 다시 고친 파일은 git 이 거부한다. --cached 라서 디스크 파일은 그대로다."""
        return self._on_paths(["rm", "-r", "-f", "--cached"], paths)

    def clean_preview(self) -> list:
        """git clean 으로 지워질 추적 안 되는 파일/폴더 목록(실제로 지우지 않음)."""
        # "clean -n" 의 "Would remove" 문장은 git 이 한국어로 번역하면 못 읽는다. 목록은 ls-files 로 만든다.
        out = self._run("ls-files", "-z", "--others", "--directory", "--exclude-standard")
        return [p for p in out.split("\0")      # clean -d 는 안에 든 다른 저장소를 지우지 않는다
                if p and not os.path.exists(os.path.join(self.workdir, p.rstrip("/"), ".git"))]

    def clean(self, paths) -> str:
        """확인 창에 보여 준 것만 지운다(그 뒤에 생긴 파일까지 지우지 않게)."""
        return self._on_paths(["clean", "-fd"], paths)

    def undo_last_commit(self) -> str:
        """마지막 커밋 취소(변경은 스테이지에 그대로 남김). 첫 커밋(부모 없음)도 지원."""
        if not self._run("rev-parse", "-q", "--verify", "HEAD~1", check=False).strip():
            # 얕은 복제는 이전 커밋이 있어도 내려받지 않았다. 원본 머리글의 parent 로 가린다
            if "\nparent " in self._run("cat-file", "-p", "HEAD").split("\n\n", 1)[0]:
                raise GitError(["reset"], 1, "", tr("얕은 복제라 이전 커밋이 없어 마지막 커밋을 취소할 수 없습니다."))
            if not self._run("symbolic-ref", "-q", "HEAD", check=False).strip():    # 지우면 저장소가 깨진다
                raise GitError(["update-ref"], 1, "", tr("분리된 HEAD 의 첫 커밋은 취소할 수 없습니다."))
            return self._run("update-ref", "-d", "HEAD")
        return self._run("reset", "--soft", "HEAD~1")

    def tracked_files(self) -> list:
        return [p for p in self._run("ls-files", "-z").split("\0") if p]

    def need_remote(self):
        if not self.remotes():
            raise GitError(["remote"], 1, "", tr("등록된 원격 저장소가 없습니다. 원격 메뉴의 '원격 관리…'에서 먼저 추가하세요."))

    def set_upstream(self, branch: str, upstream: str) -> str:
        return self._run("branch", f"--set-upstream-to={upstream}", branch)

    def unset_upstream(self, branch: str) -> str:
        return self._run("branch", "--unset-upstream", branch)

    def delete_tag(self, name: str) -> str:
        return self._run("tag", "-d", name)

    def push_tags(self, remote: str = "", on_progress=None) -> str:
        self.need_remote()
        return self._run_streaming("push", "--progress", remote or self.default_remote(), "--tags",
                                   on_progress=on_progress)

    def delete_remote_branch(self, remote: str, branch: str, on_progress=None) -> str:
        # 같은 이름의 태그가 있으면 이름만으로는 어느 것인지 몰라 git 이 거부한다
        return self._run_streaming("push", "--progress", remote, "--delete", f"refs/heads/{branch}",
                                   on_progress=on_progress)

    def diff_refs(self, a: str, b: str) -> str:
        """두 ref/커밋 사이 전체 diff(a 기준으로 b 에서 바뀐 것)."""
        return self._mixed_text("diff", *_DIFF_OPTS, a, b, "--")

    def gc(self) -> str:
        return self._run("gc")

    def fsck(self) -> str:
        # 손상 내용은 오류 출력으로도 나온다. 표준 출력만 보면 "문제 없음" 으로 잘못 알린다
        return self._run_streaming("fsck", "--no-progress", check=False, cancelable=False)

    def commit(self, message: str, amend=False) -> str:
        args = ["commit", "-F", "-"]        # 메시지는 표준 입력으로. 길면 명령줄 한계를 넘는다
        if amend:
            args.append("--amend")
        try:
            return self._run(*args, stdin_text=message)
        except GitError:
            # 수정한 결과가 직전 커밋의 부모와 같아 빈 커밋이 되는지는 상태로 본다(git 의 오류 문장은 번역될 수 있다)
            if amend and self._run("rev-parse", "-q", "--verify", "HEAD^", check=False).strip() \
                    and not self._run("diff", "--cached", "--name-only", "HEAD^", check=False).strip():
                raise GitError(args, 1, "", tr("수정한 결과가 이전 커밋과 같아 빈 커밋이 됩니다. 스테이지한 변경을 확인하세요.")) from None
            raise

    def files_to_delete(self, paths) -> tuple:
        """paths 를 지울 때 영구히 사라지는 것: (git 이 모르는 새 파일·폴더, 그 안에 섞인 무시 파일)."""
        tracked = set(self._run("ls-files", "-z").split("\0")) - self._name_only()
        new = [p for p in paths if p not in tracked]
        if not new:
            return [], []
        def others(*a):
            return set(filter(None, self._on_paths(["ls-files", "-z", "-o", *a], new).split("\0")))
        return new, sorted(others() - others("--exclude-standard"))

    def nested_repos(self, paths) -> list:
        """paths 폴더 안에 든 다른 Git 저장소. 지우면 그 저장소의 이력도 함께 사라진다."""
        found = []
        for p in paths:
            full = os.path.join(self.workdir, p.rstrip("/"))
            if not os.path.isdir(full) or os.path.islink(full):
                continue
            for root, dirs, files in os.walk(full):
                if ".git" in dirs or ".git" in files:
                    found.append(os.path.relpath(root, self.workdir).replace(os.sep, "/") + "/")
                    dirs[:] = []
        return found

    def delete_files(self, paths):
        """작업 폴더에서 파일(폴더면 통째로)을 디스크에서 지운다. 추적 중이던 파일은 '삭제됨' 변경으로 남는다."""
        named = self._name_only().intersection(paths)
        for p in paths:
            full = os.path.join(self.workdir, p.rstrip("/"))
            if os.path.isdir(full) and not os.path.islink(full):   # 폴더 링크는 링크만 지운다
                shutil.rmtree(full, onerror=_remove_readonly)
            elif os.path.lexists(full):
                os.remove(full)
        self.unstage(named)     # 등록한 이름도 지운다. 남기면 빈 파일이 지워진 것처럼 보인다

    def ignore(self, patterns) -> list:
        """.gitignore 맨 끝에 패턴을 덧붙인다(이미 있는 줄은 건너뜀). 새로 넣은 패턴 목록을 돌려준다."""
        gi = os.path.join(self.workdir, ".gitignore")
        old = read_text_file(gi)
        have = set(old.splitlines())
        new = [p for p in dict.fromkeys(patterns) if p not in have]
        if new:
            save_text_file(gi, old + ("" if not old or old.endswith("\n") else "\n") + "\n".join(new) + "\n")
        return new

    def _merging(self) -> bool:
        gd = self._git_dir()
        return any(os.path.exists(os.path.join(gd, n)) for n in ("MERGE_HEAD", "CHERRY_PICK_HEAD"))

    def check_amend(self):
        """마지막 커밋을 고칠 수 없는 상태면 까닭을 알린다. 화면은 메시지를 묻기 전에 부른다."""
        if self._merging() or self.unmerged():
            raise GitError(["commit", "--amend"], 1, "", tr("머지·체리픽이 진행 중이거나 충돌이 남아 있을 때는 마지막 커밋을 고칠 수 없습니다. "
                                                            "먼저 끝내거나 '중단'을 누르세요."))

    def check_commit_paths(self, paths):
        """파일을 골라 커밋할 수 없는 상태면 까닭을 알린다. 화면은 메시지를 묻기 전에 부른다."""
        if self._merging():     # git 이 거부한다. 스테이지를 건드리기 전에 알린다
            raise GitError(["commit"], 1, "", tr("머지·체리픽·리베이스가 진행 중일 때는 파일을 골라 커밋할 수 없습니다. "
                                                 "스테이지에 올린 뒤 위의 '계속'이나 '커밋' 버튼을 쓰세요."))
        if len({p.lower() for p in paths}) < len(set(paths)) \
                and self._run("config", "--get", "core.ignoreCase", check=False).strip() == "true":
            raise GitError(["commit"], 1, "", tr("이름의 대소문자만 바꾼 파일은 골라서 커밋할 수 없습니다. 스테이지에 올린 뒤 커밋 버튼으로 커밋하세요."))
        # 파일 지정 커밋은 나눠 부를 수 없다. 윈도우 명령줄 한계(약 32000자)를 넘으면 git 을 부르기 전에 알린다.
        if os.name == "nt" and sum(len(p) + 3 for p in paths) > 30000:
            raise GitError(["commit"], 1, "", tr("고른 파일이 너무 많습니다. 스테이지에 올린 뒤 커밋 버튼으로 커밋하세요."))

    def commit_paths(self, message: str, paths) -> str:
        """지정한 파일만 커밋한다(스테이지에 올린 다른 파일은 그대로 남김). 추적 안 하는 새 파일·삭제도 포함."""
        self.check_commit_paths(paths)
        # 삭제가 이미 스테이지된 파일은 add 할 대상이 없어 git 이 거부하므로 뺀다
        self.stage([p for p in paths if os.path.lexists(os.path.join(self.workdir, p))
                    or self._on_paths(["ls-files"], [p]).strip()])
        if not self._on_paths(["status", "--porcelain"], paths, check=False).strip():
            raise GitError(["commit"], 1, "", tr("고른 파일에 커밋할 변경이 없습니다."))
        return self._run("--literal-pathspecs", "commit", "--only", "-F", "-", "--", *paths, stdin_text=message)

    def last_commit_message(self) -> str:
        return self.commit_message("HEAD") if self.head_hash() else ""

    def commit_message(self, rev: str) -> str:
        """커밋 전체 메시지(제목 + 본문)."""
        return self._run("log", "-1", "--pretty=%B", rev, "--").rstrip("\n")

    # ------------------------------------------------------------ branches
    def unmerged(self) -> list:
        return [p for p in self._run("diff", "--name-only", "-z", "--diff-filter=U", check=False).split("\0") if p]

    def left_markers(self, paths) -> list:
        """고른 파일 가운데 충돌 표시(<<<<<<<)가 그대로 남은 충돌 파일."""
        left = []
        for path in sorted(set(self.unmerged()) & set(paths)):
            try:
                with open(os.path.join(self.workdir, path), "rb") as f:
                    if re.search(rb"^(<{7}|>{7})( |\r?$)", f.read(), re.M):
                        left.append(path)
            except OSError:         # 한쪽에서 지운 파일
                pass
        return left

    def _after_autostash(self, args):
        """자동 보관한 변경을 되돌리다 난 충돌을 확인한다(git 은 이때도 성공으로 끝낸다)."""
        if self.unmerged() and self._restore_binary_conflicts():
            raise GitError(args, 1, "", tr("작업은 끝났지만 커밋하지 않은 변경을 되돌려 놓다가 충돌이 났습니다.\n"
                                           "충돌 표시가 있는 파일을 고치세요. 원래 변경은 stash 목록에도 남아 있습니다."))

    def _restore_binary_conflicts(self, stash: str = "refs/stash") -> bool:
        """보관한 변경을 되돌리다 난 충돌 중 바이너리는 합칠 수 없으므로 내 파일(보관본)을 그대로 쓴다.
        반환값: 손대야 할 충돌이 남았는지. 보관본은 stash 목록에 그대로 둔다."""
        restored = []
        for path in self.unmerged():
            if not self._on_paths(["diff", "--numstat", "HEAD", stash], [path], check=False).startswith("-\t-"):
                continue
            try:
                self._on_paths(["checkout", "--theirs"], [path])
            except GitError:        # 한쪽에서 지운 파일 등은 사람이 고른다
                continue
            self._on_paths(["reset", "-q"], [path])
            restored.append(path)
        if restored:
            self.notice = tr("바이너리 파일은 합칠 수 없어 작업하던 내 파일을 그대로 두었습니다. 지금 브랜치의 파일이 필요하면 "
                             "'되돌리기'를 하세요. 보관본은 stash 목록에도 남아 있습니다.") + "\n\n" + "\n".join(restored)
        return bool(self.unmerged())

    def _checkout_keeping_changes(self, *args):
        """체크아웃한다. 커밋하지 않은 변경 때문에 거부되면 보관 → 체크아웃 → 되돌리기."""
        # --no-overwrite-ignore: 무시 파일(로컬 설정 등)을 말없이 덮어쓰지 않는다. 보관에도 안 들어가 되살릴 수 없다.
        # 끝의 "--": 브랜치가 그사이 지워졌고 같은 이름의 폴더가 있으면, git 이 폴더의 변경을 되돌려 버린다.
        return self._keeping_changes("checkout", "--no-overwrite-ignore", *args, "--")

    def _keeping_changes(self, *cmd):
        try:
            return self._run(*cmd)
        except GitError as refused:
            top = lambda: self._run("rev-parse", "-q", "--verify", "refs/stash", check=False).strip()
            before = top()
            self._run("stash", "push", "-u", "-m", f"{cmd[0]} autostash", check=False)
            if top() == before:             # 보관할 것이 없었다. 남의 stash 를 꺼내면 안 된다
                raise refused
            try:
                out = self._run(*cmd)
            except GitError:
                self._run("stash", "pop", "--index", check=False)
                raise
        try:
            try:
                self._run("stash", "pop", "--index")
            except GitError:                # 스테이지 상태까지는 못 살리는 경우
                if self._run("diff", "--name-only", "--diff-filter=U", check=False).strip():
                    raise
                self._run("stash", "pop")
        except GitError as e:
            if self._run("diff", "--name-only", "--diff-filter=U", check=False).strip() \
                    and not self._restore_binary_conflicts():
                return out
            if not self.unmerged():
                raise GitError(["stash", "pop"], 1, "", tr("작업은 끝났지만 커밋하지 않은 변경을 모두 되돌려 놓지 못했습니다. "
                               "원래 변경은 stash 목록에 남아 있습니다.") + "\n\n" + str(e))
            raise GitError(["stash", "pop"], 1, "", tr("작업은 끝났지만 커밋하지 않은 변경을 되돌려 놓다가 충돌이 났습니다.\n"
                           "충돌 표시가 있는 파일을 고치세요. 원래 변경은 stash 목록에도 남아 있습니다."))
        return out

    def checkout(self, name: str):
        return self._checkout_keeping_changes(name)

    def checkout_new(self, name: str, start_point: str = None):
        args = ["-b", name]
        if start_point:
            args.append(start_point)
        return self._checkout_keeping_changes(*args)

    def create_branch(self, name: str, start_point: str = "HEAD"):
        return self._run("branch", "--", name, start_point)    # --: "-D" 같은 이름을 옵션으로 읽지 않게

    def delete_branch(self, name: str, force=False):
        return self._run("branch", "-D" if force else "-d", name)

    def rename_branch(self, old: str, new: str):
        # 윈도우·맥은 대소문자만 다른 이름을 같은 파일로 봐서 "이미 있다" 고 거부한다. 정말 다른 브랜치가 아니면 -M 으로 바꾼다
        same = old.lower() == new.lower() and new not in [r.name for r in self.refs() if r.kind == "local"]
        return self._run("branch", "-M" if same else "-m", "--", old, new)

    # ---------------------------------------------------------- integrate
    def _branch_first(self, ref: str) -> str:
        """태그와 이름이 같은 브랜치는 git 이 태그로 읽으므로 브랜치 전체 이름을 넘긴다."""
        def has(full):
            return bool(self._run("rev-parse", "-q", "--verify", full, check=False).strip())
        return f"refs/heads/{ref}" if has(f"refs/tags/{ref}") and has(f"refs/heads/{ref}") else ref

    def _or_conflict(self, error: GitError, before) -> str:
        """합치다 충돌로 멈춘 것은 실패가 아니라 이어서 할 일이다. 다른 오류면 그대로 던진다. before: 전부터 있던 충돌."""
        if before or not self.unmerged():
            raise error
        self.notice = tr("충돌이 나서 멈췄습니다. '충돌 해결…'로 처리한 뒤 '계속'을 누르세요. 그만두려면 '중단'을 누르세요.") \
            if self.current_operation() else tr("충돌이 났습니다. '충돌 해결…'로 처리한 뒤 커밋하세요.")
        return ""

    def merge(self, ref: str, no_ff=False, ff_only=False, no_commit=False, squash=False):
        """no_commit=True: 결과를 작업 트리/스테이지에만 반영하고 커밋은 나중에
        (MERGE_HEAD 가 남아 다음 커밋이 머지 커밋이 된다).
        squash=True: 상대 브랜치 변경 전체를 스테이지에만 올린다(MERGE_HEAD 없음 —
        다음 커밋은 부모 1개짜리 일반 커밋, 브랜치 이력은 이어지지 않음)."""
        ref, before = self._branch_first(ref), self.unmerged()
        tip = self._rev(ref + "^{commit}")
        if tip and self._run("merge-base", tip, "HEAD", check=False).strip() == tip:     # git 은 말없이 성공으로 끝낸다
            raise GitError(["merge"], 1, "", tr("이미 현재 브랜치에 반영된 변경이라 바뀔 것이 없습니다."))
        args = ["merge", ref]
        if squash:
            args[1:1] = ["--ff", "--squash"]        # --ff: merge.ff=no 설정이면 git 이 스쿼시를 거부한다
        if no_ff:
            args.insert(1, "--no-ff")
        if ff_only:
            args.insert(1, "--ff-only")
        if no_commit:
            args.insert(1, "--no-commit")
        try:
            return self._run(*args)
        except GitError as e:
            return self._or_conflict(e, before)

    def amend_message(self, message: str):
        """HEAD 커밋 메시지만 바꾼다(--only: 스테이지된 변경은 끼워 넣지 않음)."""
        return self._run("commit", "--amend", "--only", "-F", "-", stdin_text=message)

    def format_patch(self, commit_hash: str, out_dir: str) -> str:
        """커밋 하나를 .patch 파일로 저장하고 만든 파일 경로를 돌려준다."""
        if self._mainline(commit_hash):     # git 은 말없이 다른 커밋(머지가 아닌 앞 커밋)의 패치를 만든다
            raise GitError(["format-patch"], 1, "", tr("머지 커밋은 패치 파일로 저장할 수 없습니다. 합쳐진 커밋을 하나씩 저장하세요."))
        path = self._run("-c", "format.useAutoBase=false", "format-patch", "-1", "--no-cover-letter", *_DIFF_OPTS, commit_hash, "-o", out_dir).strip()
        # git 은 파일 이름에서 한글을 빼므로 한글 제목이면 모두 "0001-.patch" 가 되어 앞에 저장한 패치를 덮어쓴다
        title = self._run("log", "-1", "--format=%h-%s", commit_hash, "--")
        named = os.path.join(out_dir, re.sub(r"[^\w.]+", "-", title)[:60].strip("-.") + ".patch")
        os.replace(path, named)
        return named

    def _recover_autostash(self) -> bool:
        """git 2.24 등은 시작하자마자 거부된 리베이스에서 자동 보관한 변경을 되돌리지 않는다. 변경은 사라져 보이고
        '중단'도 실패한다. 보관본을 stash 목록에 넣고(되돌리지 못해도 남는다) 멈춘 표시를 지운 뒤 꺼낸다."""
        for name in ("rebase-apply", "rebase-merge"):
            folder = os.path.join(self._git_dir(), name)
            saved = os.path.join(folder, "autostash")
            if not os.path.exists(saved) or os.path.exists(os.path.join(folder, "head-name")):
                continue
            with open(saved, encoding="ascii") as f:
                self._run("stash", "store", "-m", "autostash", f.read().strip())
            shutil.rmtree(folder, onerror=_remove_readonly)
            try:
                self._run("stash", "pop", "--index")
            except GitError:
                if not self.unmerged():
                    self._run("stash", "pop", check=False)
            return True
        return False

    def rebase(self, upstream: str):
        args, before = ["-c", "rebase.autoStash=true", "rebase", self._branch_first(upstream)], self.unmerged()
        head = self.head_hash()
        try:
            out = self._run(*args)
        except GitError as e:
            if self._recover_autostash():
                raise
            return self._or_conflict(e, before)
        self._after_autostash(args)
        if self.head_hash() == head:
            self.notice = tr("이미 그 위에 있어 바뀐 것이 없습니다.")
        return out

    def rebase_interactive(self, base: str, todo_text: str) -> str:
        """todo_text 로 git-rebase-todo 를 미리 정해서 'git rebase -i' 를 비대화형으로 돌린다.

        GIT_SEQUENCE_EDITOR 를 "미리 쓴 목록 파일을 덮어쓰는 cp" 로 지정해, 실제 에디터 창을
        띄우지 않고 우리가 이미 정한 pick/edit/squash/drop 순서를 적용한다. git 이 이 값을 sh 로
        실행하므로 파이썬이 필요 없다(exe 로 빌드해도 동작).
        edit 로 멈추거나 충돌이 나면 그대로 반환되며, current_operation() 으로 감지해 보여준다.
        """
        fd, todo_path = tempfile.mkstemp(suffix=".txt", prefix="gitgui_todo_")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
                f.write(todo_text)
            env = _git_env()
            env["GIT_SEQUENCE_EDITOR"] = "cp " + shlex.quote(todo_path.replace("\\", "/"))
            # missingCommitsCheck: 사용자가 창에서 drop 을 골랐으므로 git 이 다시 따지지 않게 한다
            # 스쿼시는 안내 글을 주석으로 붙였다가 지운다. 주석 문자가 # 이면 "#1234 수정" 같은 메시지까지 지워진다
            squash = re.search(r"^s ", todo_text, re.M)
            before = self.unmerged()
            try:
                out = self._run(*(self._COMMENT if squash else []), "-c", "rebase.missingCommitsCheck=ignore",
                                "-c", "rebase.autoStash=true", "rebase", "-i", base, env=env)
            except GitError as e:
                if self._recover_autostash():
                    raise
                return self._or_conflict(e, before)
            self._after_autostash(["rebase", "-i", base])
            return out
        finally:
            try:
                os.remove(todo_path)
            except OSError:
                pass

    # 편집기를 거치는 커밋에는 git 이 안내 글을 주석으로 붙이므로 주석을 지우게 한다. 주석 문자는 메시지에 쓰일 리 없는 것으로 바꾼다
    _STRIP = ["-c", "commit.cleanup=strip"]
    _COMMENT = [*_STRIP, "-c", "core.commentChar=\x01"]

    def _keep_hash_lines(self) -> list:
        """이어 가는 커밋의 메시지에서 # 로 시작하는 줄이 지워지지 않게 하는 옵션.
        git 이 메시지 끝에 붙인 충돌 파일 목록은 주석으로 지워지지 않게 되므로 여기서 뺀다."""
        gd = self._git_dir()
        try:
            with open(os.path.join(gd, "rebase-merge", "message-squash"), "rb") as f:
                if not f.read(1) == b"\x01":      # 터미널에서 시작한 스쿼시는 그때의 주석 문자를 써야 이어진다
                    return self._STRIP
        except OSError:
            pass
        for name in ("MERGE_MSG", os.path.join("rebase-merge", "message")):
            try:
                with open(os.path.join(gd, name), "r+b") as f:
                    old = f.read()
                    new = re.sub(rb"(?m)\n*^(\S) Conflicts:\n(?:\1\t.*\n?)+", b"\n", old)
                    if new != old:
                        f.seek(0)
                        f.write(new)
                        f.truncate()
            except OSError:
                pass
        return self._COMMENT

    def operation_continue(self, op: str) -> str:
        keep = self._keep_hash_lines()
        if op == "merge":
            return self._run("commit", "--no-edit")
        try:
            out = self._run(*keep, op, "--continue")
        except GitError:
            if self.unmerged():
                return self._next_conflict()
            nothing = not self.unmerged() and not self._run("diff", "--cached", "--name-only", check=False).strip()
            if nothing and self.current_operation() == op:     # 고른 내용이 상대 쪽과 같아 빈 커밋이 됨
                raise GitError([op, "--continue"], 1, "", tr("해결한 결과가 바뀐 것이 없어 커밋할 것이 없습니다. '건너뛰기'를 누르세요."))
            raise
        self._after_autostash([op, "--continue"])
        return out

    def operation_skip(self, op: str) -> str:
        keep = self._keep_hash_lines()
        try:
            out = self._run(*keep, op, "--skip")
        except GitError:
            if self.unmerged():
                return self._next_conflict()
            raise
        self._after_autostash([op, "--skip"])
        return out

    def _next_conflict(self) -> str:
        """계속/건너뛰기 뒤에 다음 커밋이 또 충돌한 것은 실패가 아니다."""
        self.notice = tr("다음 커밋에서 충돌이 났습니다. '충돌 해결…'을 눌러 이어서 처리하세요.")
        return ""

    def operation_abort(self, op: str) -> str:
        if op == "rebase" and self._recover_autostash():     # 터미널에서 거부된 리베이스가 남긴 상태
            return ""
        return self._run(op, "--abort")

    def _mainline(self, commit_hash: str) -> list:
        """머지 커밋은 어느 부모를 기준으로 할지 알려야 한다. 첫 부모(합쳐 받은 쪽)를 쓴다."""
        merged = self._run("rev-parse", "-q", "--verify", f"{commit_hash}^2", check=False).strip()
        return ["-m", "1"] if merged else []

    def _apply_commit(self, op: str, commit_hash: str, *opts) -> str:
        """cherry-pick / revert. 이미 반영된 변경이라 할 일이 없으면 멈춘 상태를 풀고 그렇게 알린다."""
        busy, before = self.current_operation(), self.unmerged()
        try:
            return self._run(op, *opts, *self._mainline(commit_hash), commit_hash)
        except GitError as e:
            if not busy and not before and self.unmerged():
                return self._or_conflict(e, before)
            stopped = self.current_operation() == op     # 변경 때문에 거부된 것이면 진행 중이 아니고 stderr 에 이유가 있다
            if busy or self.unmerged() or not (stopped or not e.stderr.strip()) \
                    or self._run("diff", "--cached", "--name-only", check=False).strip():
                raise
            if stopped:
                self._run(op, "--skip")
            raise GitError([op], 1, "", tr("이미 현재 브랜치에 반영된 변경이라 바뀔 것이 없습니다.")) from None

    def cherry_pick(self, commit_hash: str):
        return self._apply_commit("cherry-pick", commit_hash)

    def reset(self, target: str, mode="--mixed"):
        return self._run("reset", mode, target)

    def revert(self, commit_hash: str):
        return self._apply_commit("revert", commit_hash, "--no-edit")

    def tag(self, name: str, target: str = "HEAD"):
        if name == "HEAD":      # git 은 받아 주지만, 그 뒤로 HEAD 가 현재 위치인지 태그인지 모호해진다
            raise GitError(["tag"], 1, "", tr("HEAD 는 현재 위치를 뜻하는 이름이라 태그 이름으로 쓸 수 없습니다."))
        return self._run("-c", "tag.gpgSign=false", "tag", "--", name, target)    # 서명 태그는 설명이 필요해 이름만으로 만들 수 없다

    # ---------------------------------------------------------------- stash
    def stash_push(self, message: str = "", include_untracked=True):
        args = ["stash", "push"]
        if include_untracked:
            args.append("-u")
        if message:
            args += ["-m", message]
        if not self.head_hash():
            raise GitError(args, 1, "", tr("첫 커밋을 하기 전에는 변경을 보관할 수 없습니다."))
        before = self._rev("refs/stash")
        out = self._run(*args)
        if self._rev("refs/stash") == before:
            self.notice = tr("보관할 변경이 없습니다.")
        return out

    def stash_apply(self, ref: str, pop=False):
        ref = "refs/" + ref         # "stash" 라는 브랜치가 있으면 stash@{0} 은 어느 쪽인지 알 수 없다
        clean = not self.unmerged()     # 이미 충돌 중이면 남의 충돌을 건드리지 않는다
        try:
            return self._run("stash", "pop" if pop else "apply", ref)
        except GitError:
            if not (clean and self.unmerged()):
                raise
            if self._restore_binary_conflicts(ref):     # 사람이 풀 충돌은 실패가 아니라 다음에 할 일이다
                self.notice = tr("보관한 변경을 되돌리다 충돌이 났습니다. '충돌 해결…'로 처리하세요. 보관본은 stash 목록에 남아 있습니다.")
            return ""

    def stash_ids(self) -> dict:
        """{stash@{n}: 커밋 해시}. 번호는 밀리므로 화면에 보인 것과 같은 stash 인지 해시로 확인한다."""
        out = self._run("stash", "list", "--format=%gd%x09%H", check=False)
        return dict(line.split("\t", 1) for line in out.splitlines() if "\t" in line)

    def stash_drop(self, ref: str):
        return self._run("stash", "drop", "refs/" + ref)

    # -------------------------------------------------------------- network
    # fetch.pruneTags 설정이 있으면 --prune 이 아직 올리지 않은 로컬 태그까지 지운다
    _PRUNE = ["--prune", "--no-prune-tags"]

    def fetch(self, prune=True, on_progress=None):
        self.need_remote()
        args = ["fetch", "--all", "--progress"]
        if prune:
            args += self._PRUNE
        return self._run_streaming(*args, on_progress=on_progress)

    def _refuse_overwriting(self, target: str, args):
        """target 이 새로 넣는 파일이 이미 디스크에 있고 git 이 모르는 파일이면 멈춘다.
        fast-forward 는 무시 파일(로컬 설정 등)을 말없이 덮어쓰고, 그 내용은 어디에도 남지 않는다."""
        if not self.head_hash() or not self._rev(target):
            return
        out = self._run("diff", "--name-only", "-z", "--no-renames", "--diff-filter=A", "HEAD", target)
        tracked = set(self._run("ls-files", "-z").split("\0"))
        risk = [p for p in out.split("\0")
                if p and p not in tracked and os.path.lexists(os.path.join(self.workdir, p))]
        if risk:
            raise GitError(args, 1, "", tr("받으면 git 이 모르는 내 파일이 덮어써져서 멈췄습니다. 파일을 옮긴 뒤 다시 하세요.")
                           + "\n\n" + "\n".join(risk[:20]))

    PULL_MODES = {"rebase": ["--rebase"], "merge": ["--no-rebase", "--ff", "--no-edit"],
                  "ff": ["--no-rebase", "--ff-only"]}

    @property
    def _undo(self) -> dict:
        return GitClient._undo_log.setdefault(os.path.normcase(self.workdir), {})

    def undo_info(self, kind: str):
        """마지막 "pull"/"push" 를 취소할 자료. 없으면 None. "pending" 은 취소를 눌러 결과를 모르는 Push."""
        return self._undo.get(kind)

    def pull(self, mode="", on_progress=None):
        """Pull 하고, 취소할 수 있게 전 위치를 적어 둔다. 합치는 중에 취소를 눌렀으면 끝난 뒤 전 상태로 돌린다."""
        self._undo.pop("pull", None)
        before, branch = self.head_hash(), self._run("symbolic-ref", "-q", "HEAD", check=False).strip()
        busy = self.current_operation()     # 전부터 진행 중이던 작업은 취소해도 건드리지 않는다
        try:
            return self._pull(mode, on_progress)
        except GitError:
            op = self.current_operation()
            if GitClient._cancel.is_set() and op and not busy:      # 충돌로 멈췄다
                self.operation_abort(op)
                raise Cancelled()
            raise
        finally:
            after = self.head_hash()
            if before and branch and after != before and not self.current_operation():
                self._undo["pull"] = {"branch": branch, "before": before, "after": after}
                if GitClient._cancel.is_set() and not self.unmerged():
                    self.undo_pull()
                    raise Cancelled()

    def undo_pull(self) -> str:
        """마지막 Pull 전 위치로 돌린다. 커밋하지 않은 변경은 남긴다."""
        rec, args = self._undo["pull"], ["reset", "--keep"]
        if self.current_operation() or self.unmerged():
            raise GitError(args, 1, "", tr("진행 중인 작업이나 충돌이 있습니다. 먼저 끝내거나 중단한 뒤 다시 하세요."))
        if self.head_hash() != rec["after"] or \
                self._run("symbolic-ref", "-q", "HEAD", check=False).strip() != rec["branch"]:
            raise GitError(args, 1, "", tr("Pull 뒤에 커밋했거나 브랜치를 바꿔서 취소할 수 없습니다. 그 커밋까지 사라지기 때문입니다."))
        out = self._keeping_changes("reset", "--keep", rec["before"])
        self._undo.pop("pull", None)
        return out

    def _pull(self, mode, on_progress):
        """mode: "rebase" / "merge" / "ff". 비우면 git 설정을 따른다."""
        # 커밋하지 않은 변경은 잠시 보관했다가 pull 뒤에 되돌린다(없으면 pull.rebase 설정에서 pull 이 거부된다)
        config = ["-c", "rebase.autoStash=true", "-c", "merge.autoStash=true"]
        args = [*config, "pull", "--progress", *self.PULL_MODES.get(mode, [])]
        # --prune: 원격에서 지운 브랜치를 낡은 기록으로 "이미 최신" 이라 하지 않게
        self._run_streaming("fetch", *self._PRUNE, "--progress", on_progress=on_progress)
        if GitClient._cancel.is_set():      # 여기까지는 끊어도 안전하다. 합치기는 끝까지 간 뒤 pull 이 되돌린다
            raise Cancelled()
        self._refuse_overwriting("@{upstream}", args)
        if mode in self.PULL_MODES:     # 방금 받았으므로 다시 받지 않는다(검사한 것과 합치는 것이 같아진다)
            if not self._run("rev-parse", "-q", "--verify", "@{upstream}", check=False).strip():
                raise GitError(args, 1, "", tr("받아올 업스트림 브랜치가 없습니다. 원격에서 지웠거나 정해지지 않았습니다."))
            # 인자 없는 rebase 는 pull 처럼 업스트림과 fork-point 를 쓴다
            args = [*config, "rebase"] if mode == "rebase" else \
                [*config, "merge", "--progress", *self.PULL_MODES[mode][1:], "@{upstream}"]
        before = self.unmerged()
        try:
            out = self._run_streaming(*args, on_progress=on_progress, cancelable=False)
        except GitError:
            if not self._recover_autostash() and not before and self.unmerged():    # 실패로 끝내야 Sync 가 Push 까지 가지 않는다
                raise GitError(args, 1, "", tr("받은 변경을 합치다 충돌이 나서 멈췄습니다. '충돌 해결…'로 처리한 뒤 '계속'을 누르세요. "
                                               "그만두려면 '중단'을 누르세요.")) from None
            raise
        self._after_autostash(args)
        return out

    def split_remote(self, name: str) -> tuple:
        """"origin/feature/a" → ("origin", "feature/a"). 원격 이름에도 / 가 있을 수 있어 등록된 이름과 맞춰 본다."""
        remote = max((r for r in self.remotes() if name.startswith(r + "/")), key=len, default=name.split("/", 1)[0])
        return remote, name[len(remote) + 1:]

    def default_remote(self) -> str:
        """origin 이 있으면 origin, 없으면 등록된 첫 원격."""
        names = self.remotes()
        return "origin" if "origin" in names or not names else names[0]

    def push_target(self):
        """지금 브랜치를 올릴 (원격, 원격 브랜치 ref). 정해지지 않았으면 None.
        업스트림 이름이 다르면(origin/main 에서 만든 브랜치 등) push.default=upstream 일 때만 그쪽으로 올린다."""
        def get(*a):
            return self._run(*a, check=False).strip()
        branch = short_ref(get("symbolic-ref", "-q", "HEAD"))
        if not branch:
            return None
        merge = get("config", "--get", f"branch.{branch}.merge")
        remote = (get("config", "--get", f"branch.{branch}.pushRemote") or get("config", "--get", "remote.pushDefault")
                  or get("config", "--get", f"branch.{branch}.remote"))
        if not merge or not remote:
            return None
        if merge != f"refs/heads/{branch}" and get("config", "--get", "push.default") not in ("upstream", "tracking"):
            return None
        return remote, merge

    def push(self, set_upstream_branch: str = "", remote="", force=False, on_progress=None):
        args = ["push", "--progress", "--porcelain"]     # --porcelain: 원격이 어디서 어디로 바뀌었는지 읽는다
        if force:
            args.append("--force-with-lease")
        if set_upstream_branch:
            self.need_remote()
            # 이름만 넘기면 그 이름의 로컬 브랜치가 올라간다. 지금 브랜치를 그 이름의 원격 브랜치로 보낸다.
            target = remote or self.default_remote(), f"refs/heads/{set_upstream_branch}"
            args += ["--set-upstream", target[0], f"HEAD:{target[1]}"]
        else:
            # 올릴 곳을 꼭 적는다. 생략하면 push.default=matching 설정에서 다른 브랜치까지 (강제) 올라간다.
            target = self.push_target()
            if target is None:
                raise GitError(args, 1, "", tr("올릴 원격 브랜치가 정해지지 않았습니다. Push 버튼으로 원격 브랜치 이름을 정하세요."))
            args += [target[0], f"HEAD:{target[1]}"]
        remote, ref = target
        branch = self._run("symbolic-ref", "-q", "HEAD", check=False).strip()
        rec = {"remote": remote, "ref": ref, "after": self.head_hash(), "branch": branch,
               # 취소하면 git 출력을 못 읽으므로 마지막으로 본 원격 위치를 적어 둔다. 비었으면 없던 브랜치
               "before": self._rev(ref.replace("refs/heads/", f"refs/remotes/{remote}/", 1)),
               "upstream": self._run("for-each-ref", "--format=%(upstream)", branch, check=False).strip()
               if set_upstream_branch and branch else None}
        self._undo.pop("push", None)
        self._undo["pending"] = rec
        try:
            out = self._run_streaming(*args, on_progress=on_progress)
        except GitError:
            self._undo.pop("pending", None)
            raise
        moved = re.search(r"([ *+])\tHEAD:" + re.escape(ref) + r"\t(?:([0-9a-f]+)\.\.)?", out)
        if GitClient._cancel.is_set() and moved:      # 취소보다 Push 가 먼저 끝났다
            raise Cancelled()
        self._undo.pop("pending", None)
        if moved:
            self._undo["push"] = dict(rec, before=self._rev(moved.group(2)) if moved.group(2) else "")
        return "\n".join(line for line in out.splitlines() if line != "Done")

    def _rev(self, name: str) -> str:
        return self._run("rev-parse", "-q", "--verify", name, check=False).strip()

    def push_landed(self) -> bool:
        """취소한 Push 가 그래도 원격에 올라갔는지 본다. 올라갔으면 undo_push 로 되돌릴 수 있게 한다."""
        rec = self._undo.pop("pending")
        if rec["before"] == rec["after"]:
            return False
        self._undo["push"] = rec        # 확인이 실패하거나 취소돼도 나중에 되돌릴 수 있게 먼저 적는다
        if self._remote_tip(rec) == rec["after"]:
            return True
        self._undo.pop("push", None)
        return False

    def _remote_tip(self, rec: dict) -> str:
        """원격 브랜치가 지금 가리키는 커밋. 없으면 빈 문자열."""
        out = self._run_streaming("ls-remote", rec["remote"], rec["ref"])
        return next((line.split("\t")[0] for line in out.splitlines() if line.endswith("\t" + rec["ref"])), "")

    def undo_push(self, on_progress=None) -> str:
        """원격 브랜치를 마지막 Push 전으로 돌린다(새로 만든 브랜치면 지운다).
        원격이 내가 올린 그대로일 때만 한다. 그 뒤에 다른 사람이 올린 커밋은 지우지 않는다."""
        rec = self._undo["push"]
        args = ["push", "--progress", f"--force-with-lease={rec['ref']}:{rec['after']}",
                rec["remote"], f"{rec['before']}:{rec['ref']}"]
        try:
            out = self._run_streaming(*args, on_progress=on_progress)
        except GitError:
            try:
                tip = self._remote_tip(rec)
            except GitError:        # 연결이 안 되면 처음 오류를 보여 준다
                tip = None
            if tip == rec["before"]:      # 앞서 취소가 끝났거나 처음부터 올라가지 않았다
                out = ""
            elif tip is not None and tip != rec["after"]:     # git 의 "stale info" 는 번역될 수 있어 원격 위치로 가린다
                raise GitError(args, 1, "", tr("Push 뒤에 원격 브랜치가 바뀌어 취소하지 않았습니다. 다른 사람이 올린 커밋이 사라질 수 있습니다."))
            else:
                raise
        self._undo.pop("push", None)
        if rec["upstream"] is not None and not rec["before"]:       # 그 Push 가 정한 업스트림도 전으로
            self._run("branch", *([f"--set-upstream-to={rec['upstream']}"] if rec["upstream"] else ["--unset-upstream"]),
                      short_ref(rec["branch"]), check=False)
        return out

    # ---------------------------------------------------------------- misc
    def _git_dir(self) -> str:
        gd = self._run("rev-parse", "--git-dir", check=False).strip()
        if not gd:
            return ""
        return os.path.join(self.workdir, gd) if not os.path.isabs(gd) else gd

    def squash_message(self) -> str:
        """merge --squash 가 만들어 둔 SQUASH_MSG(합쳐진 커밋 목록). 없으면 빈 문자열."""
        gd = self._git_dir()
        try:
            with open(os.path.join(gd, "SQUASH_MSG"), encoding="utf-8", errors="replace") as f:
                return f.read().strip()
        except OSError:
            return ""

    def current_operation(self) -> str:
        """진행 중인 merge/rebase/cherry-pick 이 있으면 그 이름을 돌려준다."""
        gd = self._git_dir()
        if not gd:
            return ""
        if os.path.exists(os.path.join(gd, "MERGE_HEAD")):
            return "merge"
        if os.path.exists(os.path.join(gd, "rebase-apply", "applying")):      # 터미널에서 git am 으로 패치를 적용하다 멈춤
            return "am"
        if os.path.exists(os.path.join(gd, "rebase-merge")) or os.path.exists(os.path.join(gd, "rebase-apply")):
            return "rebase"
        if os.path.exists(os.path.join(gd, "CHERRY_PICK_HEAD")):
            return "cherry-pick"
        if os.path.exists(os.path.join(gd, "REVERT_HEAD")):
            return "revert"
        return ""
