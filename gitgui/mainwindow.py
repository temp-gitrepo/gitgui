# -*- coding: utf-8 -*-
"""메인 윈도우 — 3분할 레이아웃."""
from __future__ import annotations

import html
import json
import os
import re
import shutil
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from PySide6.QtCore import QSettings, QSize, Qt, QTimer
from PySide6.QtGui import (QAction, QActionGroup, QColor, QIcon,
                           QKeySequence, QPainter, QPen, QPixmap)
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox,
                               QDialog, QFileDialog, QFrame, QHBoxLayout, QInputDialog,
                               QLabel, QLineEdit, QListWidgetItem,
                               QMainWindow, QMenu, QMessageBox, QPlainTextEdit,
                               QPushButton, QScrollArea, QSplitter, QStackedWidget,
                               QTableView, QTextBrowser, QToolBar,
                               QToolButton, QTreeWidget, QTreeWidgetItem,
                               QVBoxLayout, QWidget)

from . import __version__, i18n, splash
from .i18n import tr
from . import theme
from .gitclient import (Cancelled, Commit, GitClient, GitError, error_text, ignore_pattern,
                        read_text_file, ref_arg, save_text_file)
from .models import FileChangeModel, LogModel, mark_branch, fmt_when
from .widgets import (CheckListDialog, CheckoutDialog, CloneDialog, ConflictResolveDialog,
                      DiffPanel, encoding_name, GitignoreDialog, GraphDelegate, InteractiveRebaseDialog,
                      ProgressDialog, RemoteManagerDialog, RepoListWidget, RepoSettingsDialog, TextDialog,
                      WorktreeAddDialog, _parse_refs, action_icon, amp, avatar_pixmap,
                      REPO_CURRENT_ROLE, LogView, show_message)
from .workers import busy, run_async, run_blocking


class MainWindow(QMainWindow):
    def __init__(self, start_path: str = ""):
        super().__init__()
        self.setWindowTitle("GitGui")
        self.resize(1180, 760)
        self.settings = QSettings("gitgui", "GitGui")
        self.client: GitClient | None = None
        self._repo_status_cache: dict = self._load_status_cache()   # normcase(경로) -> (색, 설명, 브랜치). 저장소 목록 상태 점용(파일에도 저장)
        self._ref_filter: dict = {}   # ref.full -> 로그 그래프에 포함할지(체크박스 상태)
        self._hl_ref, self._refs = "", []   # 강조 중인 브랜치(ref.full)와 마지막으로 읽은 ref 목록
        self._check_clicked = False
        self._current_commit: str | None = None   # 우측 파일 패널이 보여주는 커밋 해시
        self._wt_diff = None   # 아래 패널에 보이는 작업 트리 파일 (목록, 경로)
        self._shown_stashes: dict = {}   # 화면에 보인 stash 번호 -> 커밋 해시
        self._stashes = (None, [])       # (저장소, 새로고침 때 읽은 stash 목록) — 펼침 메뉴가 git 을 부르지 않게
        self._diff_request = 0           # 작업 트리 diff 요청 번호(늦게 끝난 앞 요청을 버린다)
        self._restarting = False         # 닫은 뒤 다시 띄울지
        self._current_op: str = ""   # 진행 중인 merge/rebase/cherry-pick ("" 면 없음)

        self._apply_theme(self.settings.value("theme", "light"))
        self._build_ui()
        self._build_actions()
        self._restore_geometry()
        self._restore_layout()

        splash.stage(60, tr("저장소 여는 중"), until=95)
        target = start_path or self.settings.value("last_repo", "")
        if target:
            self.open_repo(target, silent=True)
            if not self.client and os.path.isdir(target) and shutil.which("git"):
                QTimer.singleShot(0, lambda: self.open_repo(target))   # 창이 뜬 뒤 열지 못한 이유를 알린다
        else:   # 아무것도 지정되지 않으면 현재 폴더가 저장소일 때만 열되, 목록에는 올리지 않는다
            self.open_repo(os.getcwd(), silent=True, remember=False)
        if self.repo_list.count() == 0:   # 저장소를 열지 못했거나 목록에 올리지 않았어도 목록은 보여 준다
            self._populate_repo_list(self._recent_repos(), current=self.client.workdir if self.client else "",
                                     use_cache=True)

    def show_about(self):
        QMessageBox.about(self, tr("GitGui 정보"),
                          f"<h2>GitGui v{__version__}</h2><p>" + tr("개인용 Git UI") + "</p>")

    # ------------------------------------------------------------- language
    def _change_language(self, code: str):
        """고른 언어를 저장한다. 메뉴·대화상자 문구가 모두 바뀌려면 다시 시작해야 한다."""
        if code == self.settings.value("language", i18n.DEFAULT_LANGUAGE):
            return
        self._set("language", code)
        i18n.set_language(code)
        ans = QMessageBox.question(
            self, tr("언어"),
            tr("언어를 바꿨습니다. 다음 실행부터 적용되며, 지금 다시 시작하면 바로 바뀝니다.\n지금 다시 시작할까요?"))
        if ans == QMessageBox.StandardButton.Yes:
            self._restart()

    def _restart(self):
        """창을 닫고 다시 띄운다. 작업 기다리기와 화면 배치 저장은 closeEvent 한 곳에서 한다."""
        self._restarting = True
        self.close()

    def _relaunch(self):
        """같은 인자로 프로그램을 다시 띄우고 지금 프로그램을 끝낸다.

        우분투 실행 스크립트(chroot)가 GITGUI_RESTART_EXIT 를 켜 두면 직접 띄우지 않고 종료 코드 75 로 끝낸다.
        스크립트가 그 코드를 보고 앱을 다시 띄운다. 직접 띄우면 스크립트가 옛 프로세스 종료를 앱 종료로
        보고 chroot 마운트를 풀어, 새 프로세스가 저장소 폴더를 못 찾았다."""
        if os.environ.get("GITGUI_RESTART_EXIT"):
            QApplication.exit(75)
            return
        import subprocess
        # exe 로 빌드하면 argv[0] 이 실행 파일 자신이라 인자로 다시 넘기지 않는다.
        # 파일 하나짜리 exe 는 압축을 푼 임시 폴더를 자식이 물려받으면 안 된다(지금 프로세스가 끝나며 지운다).
        env = dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1")
        subprocess.Popen([sys.executable] + sys.argv[1 if getattr(sys, "frozen", False) else 0:], env=env)
        QApplication.quit()

    # ---------------------------------------------------------------- theme
    def _apply_theme(self, name: str):
        theme.apply(name)   # 색·글꼴·스타일시트는 theme.py 한 곳에서만 정한다
        self._theme = theme.name()
        self._set("theme", self._theme)
        # 이미 그려진 목록(저장소 점·그래프 등)이 새 색으로 다시 그려지게 한다.
        if hasattr(self, "log_view"):
            for w in (self.log_view, self.repo_list, self.tree):
                w.viewport().update()
            self.diff_panel.restyle()
            if self.client:
                self.refresh()

    # ------------------------------------------------------------------ UI
    def _build_ui(self):
        # 위: 저장소/브랜치/그래프/커밋 패널(가로 3분할). 아래: diff 패널 하나를
        # 전체 폭으로 고정 — 작업트리든 과거 커밋이든 파일을 고르면 같은 자리에서
        # diff 를 보여준다(참고로 보여준 다른 Git 클라이언트의 레이아웃과 동일).
        self.top_bottom_splitter = QSplitter(Qt.Vertical)
        self.top_bottom_splitter.setChildrenCollapsible(False)
        self.setCentralWidget(self.top_bottom_splitter)

        self.main_splitter = QSplitter(Qt.Horizontal)

        # --- 좌: "저장소" 패널과 "브랜치" 패널을 세로로 분리(각자 크기 조절 가능) ---
        self.left_splitter = QSplitter(Qt.Vertical)
        self.left_splitter.setChildrenCollapsible(False)

        self.repo_list = RepoListWidget()
        self.repo_list.repo_dropped.connect(self._move_repo_to_group)   # 끌어다 놓기도 메뉴와 같은 핸들러
        self.repo_list.itemClicked.connect(self._repo_list_clicked)
        self.repo_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.repo_list.customContextMenuRequested.connect(self._repo_list_menu)
        self.left_splitter.addWidget(self._titled(self.repo_list, tr("저장소")))

        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setMinimumWidth(220)
        self.tree.itemDoubleClicked.connect(self._tree_double_clicked)
        # 마우스는 itemClicked(같은 브랜치를 다시 누르면 해제), 키보드 이동은 currentItemChanged 로 받는다
        self.tree.itemPressed.connect(lambda _item, _col: setattr(self, "_check_clicked", False))
        self.tree.itemClicked.connect(self._tree_clicked)
        self.tree.currentItemChanged.connect(self._tree_current_changed)
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._tree_menu)
        self.tree.itemChanged.connect(self._tree_item_changed)
        self.left_splitter.addWidget(self._titled(self.tree, tr("브랜치")))
        self.left_splitter.setSizes([140, 500])
        self.main_splitter.addWidget(self.left_splitter)

        # --- 중앙: 커밋 그래프(이것만 보고 작업한다) ---
        self.main_splitter.addWidget(self._build_log_graph())

        # --- 우: 선택한 행에 맞춰 자동으로 바뀌는 파일 패널 ---
        self.right_stack = QStackedWidget()
        self.worktree_page = self._build_worktree_tab()
        self.commit_page = self._build_commit_page()
        self.right_stack.addWidget(self.worktree_page)
        self.right_stack.addWidget(self.commit_page)
        self.main_splitter.addWidget(self.right_stack)

        self.main_splitter.setStretchFactor(0, 0)
        self.main_splitter.setStretchFactor(1, 1)
        self.main_splitter.setStretchFactor(2, 0)
        self.main_splitter.setSizes([220, 560, 420])
        self.top_bottom_splitter.addWidget(self.main_splitter)

        # --- 아래: 전체 폭 diff 패널(작업트리/커밋 공용, 하나만 있으면 됨) ---
        self.diff_panel = DiffPanel(interactive=True)
        self.diff_panel.on_hunk_action = self._hunk_action
        self.top_bottom_splitter.addWidget(self.diff_panel)
        self.top_bottom_splitter.setStretchFactor(0, 1)
        self.top_bottom_splitter.setStretchFactor(1, 0)
        self.top_bottom_splitter.setSizes([480, 280])

        # --- 상태바 ---
        self.status_label = QLabel(tr("저장소 없음"))
        self.status_label.setTextFormat(Qt.RichText)
        self.statusBar().addWidget(self.status_label)

        # --- 진행중 작업 배너(충돌 해결 후 계속/건너뛰기/중단) ---
        self.op_banner = QWidget()
        self.op_banner.setObjectName("opBanner")   # 색 띠 + 글자(경고)는 theme.py 스타일시트가 입힘
        self.op_banner.setAttribute(Qt.WA_StyledBackground, True)
        op_lay = QHBoxLayout(self.op_banner)
        op_lay.setContentsMargins(8, 2, 4, 2)
        self.op_label = QLabel()
        op_lay.addWidget(self.op_label)
        self.op_continue_btn = QPushButton(tr("계속"))
        self.op_continue_btn.clicked.connect(self._op_continue)
        self.op_skip_btn = QPushButton(tr("건너뛰기"))
        self.op_skip_btn.clicked.connect(self._op_skip)
        self.op_abort_btn = QPushButton(tr("중단"))
        self.op_abort_btn.clicked.connect(self._op_abort)
        self.resolve_btn = QPushButton(tr("충돌 해결…"))
        self.resolve_btn.clicked.connect(self._resolve_first_conflict)
        for b in (self.resolve_btn, self.op_continue_btn, self.op_skip_btn, self.op_abort_btn):
            op_lay.addWidget(b)
        op_lay.addStretch(1)
        self.addToolBarBreak()
        self.op_bar = QToolBar()
        self.op_bar.setMovable(False)
        self.op_bar.toggleViewAction().setEnabled(False)
        self.op_bar.addWidget(self.op_banner)
        self.addToolBar(self.op_bar)
        self.op_bar.hide()

    def _build_worktree_tab(self) -> QWidget:
        self.worktree_splitter = v = QSplitter(Qt.Vertical)

        self.worktree_files_splitter = files = QSplitter(Qt.Horizontal)
        self.unstaged_model = FileChangeModel()
        self.staged_model = FileChangeModel()
        self.unstaged_view = self._file_view(self.unstaged_model, self._show_wt_diff)
        self.staged_view = self._file_view(self.staged_model, self._show_wt_diff)
        files.addWidget(self._titled(self.unstaged_view, tr("변경됨 (Unstaged)")))
        files.addWidget(self._titled(self.staged_view, tr("스테이지됨 (Staged)")))
        v.addWidget(files)

        mid = QWidget()
        ml = QVBoxLayout(mid)
        ml.setContentsMargins(4, 4, 4, 4)
        btn_row = QHBoxLayout()
        for text, slot in [(tr("＋ 스테이지"), self.stage_selected),
                           (tr("－ 언스테이지"), self.unstage_selected),
                           (tr("↺ 되돌리기"), self.discard_selected),
                           (tr("새로고침"), self.refresh)]:
            b = QPushButton(text)
            b.clicked.connect(slot)
            btn_row.addWidget(b)
        btn_row.addStretch(1)
        ml.addLayout(btn_row)

        self.commit_msg = QPlainTextEdit()
        self.commit_msg.setPlaceholderText(tr("커밋 메시지…"))
        self.commit_msg.setFixedHeight(90)
        ml.addWidget(self.commit_msg)

        commit_row = QHBoxLayout()
        self.amend_cb = QCheckBox(tr("직전 커밋 수정(amend)"))
        self.amend_cb.toggled.connect(self._amend_toggled)
        self.commit_btn = QPushButton(tr("커밋"))
        self.commit_btn.clicked.connect(self.do_commit)
        commit_row.addWidget(self.amend_cb)
        commit_row.addStretch(1)
        commit_row.addWidget(self.commit_btn)
        ml.addLayout(commit_row)
        v.addWidget(mid)

        v.setSizes([240, 170])
        return v

    def _build_log_graph(self) -> QWidget:
        wrap = QWidget()
        wrap_lay = QVBoxLayout(wrap)
        wrap_lay.setContentsMargins(0, 0, 0, 0)
        wrap_lay.setSpacing(2)

        search_row = QHBoxLayout()
        self.log_search = QLineEdit()
        self.log_search.setPlaceholderText(tr("메시지/작성자/커밋 해시 검색(입력하면 바로 찾음, Enter=다음)"))
        self.log_search.setClearButtonEnabled(True)   # 오른쪽 x 버튼으로 한 번에 지우기
        self.log_search.returnPressed.connect(lambda: self._log_search_step(1))
        # 입력할 때마다 맨 위부터 첫 일치 커밋으로 바로 이동(실시간 검색)
        self.log_search.textChanged.connect(lambda _t: self._log_search_step(1, from_top=True))
        search_row.addWidget(self.log_search)
        prev_btn = QPushButton(tr("◀ 이전"))
        prev_btn.clicked.connect(lambda: self._log_search_step(-1))
        next_btn = QPushButton(tr("다음 ▶"))
        next_btn.clicked.connect(lambda: self._log_search_step(1))
        search_row.addWidget(prev_btn)
        search_row.addWidget(next_btn)
        wrap_lay.addLayout(search_row)

        self.log_model = LogModel()
        self.log_view = LogView()
        self.log_view.setModel(self.log_model)
        self.log_view.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.log_view.setSelectionMode(QAbstractItemView.SingleSelection)
        self.log_view.verticalHeader().setVisible(False)
        self.log_view.setShowGrid(False)
        self.log_view.setAlternatingRowColors(True)
        self.log_delegate = GraphDelegate(self.log_model, self.log_view)
        self.log_view.setItemDelegateForColumn(0, self.log_delegate)
        self.log_view.setColumnWidth(1, 130)
        self.log_view.setColumnWidth(2, 130)
        self.log_view.selectionModel().selectionChanged.connect(self._log_selection)
        self.log_view.doubleClicked.connect(self._log_double_clicked)
        self.log_view.setContextMenuPolicy(Qt.CustomContextMenu)
        self.log_view.customContextMenuRequested.connect(self._log_menu)
        self._build_commit_actions()
        wrap_lay.addWidget(self.log_view)
        return wrap

    def _build_commit_page(self) -> QWidget:
        self.commit_splitter = v = QSplitter(Qt.Vertical)

        # 위: [아바타 | 커밋/작성자/부모/자식 — 회색 이름표 + 값 정렬] / 아래: 전체 메시지
        detail = QWidget()
        detail_v = QVBoxLayout(detail)
        detail_v.setContentsMargins(6, 6, 6, 6)
        detail_v.setSpacing(6)
        head = QHBoxLayout()
        head.setSpacing(10)
        self.commit_avatar = QLabel()
        self.commit_avatar.setFixedSize(56, 56)
        head.addWidget(self.commit_avatar, 0, Qt.AlignTop)
        self.commit_detail_label = QLabel()
        self.commit_detail_label.setTextFormat(Qt.RichText)
        self.commit_detail_label.setTextInteractionFlags(Qt.TextBrowserInteraction)
        self.commit_detail_label.linkActivated.connect(self._commit_detail_link)
        self.commit_detail_label.setWordWrap(True)
        self.commit_detail_label.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        # 자식 커밋이 많거나 이메일이 길어도 패널 폭을 밀어내지 않게 스크롤 칸에 담는다
        # (라벨을 바로 넣으면 그 글 길이가 패널의 최소 폭이 된다)
        info = QScrollArea()
        info.setFrameShape(QFrame.NoFrame)
        info.setWidgetResizable(True)
        info.setWidget(self.commit_detail_label)
        info.setMinimumHeight(info.fontMetrics().lineSpacing() * 7)   # 다섯 항목이 스크롤 없이 보이는 높이
        head.addWidget(info, 1)
        detail_v.addLayout(head)
        self.commit_message_view = QTextBrowser()
        self.commit_message_view.setOpenLinks(False)
        detail_v.addWidget(self.commit_message_view, 1)
        v.addWidget(detail)

        self.commit_files_model = FileChangeModel()
        self.commit_files_view = self._file_view(
            self.commit_files_model, self._show_commit_file_diff, interactive=False)
        files_box = QWidget()
        files_lay = QVBoxLayout(files_box)
        files_lay.setContentsMargins(0, 0, 0, 0)
        files_lay.setSpacing(2)
        self.commit_file_filter = QLineEdit()
        self.commit_file_filter.setPlaceholderText(tr("파일 이름/경로 필터(입력하면 바로 거름)"))
        self.commit_file_filter.setClearButtonEnabled(True)
        self.commit_file_filter.textChanged.connect(lambda _t: self._apply_commit_file_filter())
        files_lay.addWidget(self.commit_file_filter)
        files_lay.addWidget(self.commit_files_view)
        v.addWidget(self._titled(files_box, tr("변경된 파일")))
        v.setSizes([170, 160])
        return v

    def _apply_commit_file_filter(self):
        """커밋 파일 목록에서 경로에 필터 글자가 없는 행을 숨긴다(대소문자 무시)."""
        text = self.commit_file_filter.text().strip().lower()
        for row in range(self.commit_files_model.rowCount()):
            fc = self.commit_files_model.item_at(row)
            hay = f"{fc.orig_path or ''} {fc.path}".lower()
            self.commit_files_view.setRowHidden(row, bool(text) and text not in hay)

    def _file_view(self, model, on_select, interactive=True) -> QTableView:
        view = QTableView()
        view.setModel(model)
        view.setSelectionBehavior(QAbstractItemView.SelectRows)
        view.setSelectionMode(
            QAbstractItemView.ExtendedSelection if interactive else QAbstractItemView.SingleSelection)
        view.verticalHeader().setVisible(False)
        view.setShowGrid(False)
        view.setColumnWidth(0, 170)   # 이름
        view.setColumnWidth(1, 70)    # 상태(나머지 폭은 폴더)
        view.horizontalHeader().setStretchLastSection(True)
        if interactive:
            view.doubleClicked.connect(self._file_double_clicked)
        view.selectionModel().selectionChanged.connect(lambda *_: on_select(view))
        view.setContextMenuPolicy(Qt.CustomContextMenu)
        view.customContextMenuRequested.connect(
            lambda pos, v=view: self._file_menu(v, pos))
        return view

    @staticmethod
    def _titled(widget, title) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(2, 2, 2, 2)
        lay.setSpacing(2)
        head = QLabel(title)
        head.setProperty("role", "heading")   # 굵게 + 포인트색 밑줄(theme.py 강조 규칙 1)
        lay.addWidget(head)
        lay.addWidget(widget)
        return w

    # -------------------------------------------------------------- actions
    def _build_actions(self):
        m_repo = self.menuBar().addMenu(tr("저장소"))
        self._act(m_repo, tr("열기 또는 새로 만들기…"), self.choose_repo, "Ctrl+O", free=True)
        self._act(m_repo, tr("그룹 생성…"), lambda: self._add_repo_group(), free=True)
        self._act(m_repo, tr("클론…"), self._clone_repo, "Ctrl+Shift+O", free=True)
        self._act(m_repo, tr("저장소 찾기…"), self._search_repos, free=True)
        self._act(m_repo, tr("저장소 닫기"), self._close_repo)
        m_repo.addSeparator()
        self._act(m_repo, tr("워크트리 추가…"), self._add_worktree)
        self._act(m_repo, tr("워크트리 제거…"), self._remove_worktree)
        self._act(m_repo, tr("오래된 워크트리 정리"), self._prune_worktrees)
        m_repo.addSeparator()
        self._act(m_repo, tr("서브모듈 추가…"), self._add_submodule)
        self._act(m_repo, tr("서브모듈 모두 초기화/업데이트"), self._update_submodules)
        m_repo.addSeparator()
        self._act(m_repo, tr("저장소 설정…"), self._repo_settings, "Alt+Return")
        m_cfg = m_repo.addMenu(tr("Git 설정 파일 편집"))
        self._act(m_cfg, tr("이 저장소(.git/config)…"), lambda: self._edit_git_config("local"))
        self._act(m_cfg, tr("전역(~/.gitconfig)…"), lambda: self._edit_git_config("global"), free=True)
        self._act(m_repo, tr(".gitignore 편집…"), self._edit_gitignore)
        self._act(m_repo, tr("새로고침"), self.refresh, "F5")
        m_repo.addSeparator()
        self._act(m_repo, tr("종료"), self.close, "Ctrl+Q", free=True)

        m_remote = self.menuBar().addMenu(tr("원격"))
        self._act(m_remote, "Fetch", self.do_fetch)
        self._act(m_remote, "Pull…", self.do_pull)
        self._act(m_remote, "Push", self.do_push)
        self._act(m_remote, tr("Sync (Pull 후 Push)"), self.do_sync)
        self._act(m_remote, tr("강제 Push(--force-with-lease)…"), self.do_force_push)
        self._act(m_remote, tr("태그 모두 Push"), self._push_tags)
        m_remote.addSeparator()
        self._act(m_remote, tr("마지막 Pull 취소…"), self._undo_pull)
        self._act(m_remote, tr("마지막 Push 취소…"), lambda: self._undo_push())
        m_remote.addSeparator()
        self._act(m_remote, tr("원격 브랜치 삭제…"), self._delete_remote_branch)
        m_remote.addSeparator()
        self._act(m_remote, tr("원격 관리…"), self._manage_remotes)

        m_local = self.menuBar().addMenu(tr("로컬"))
        self._act(m_local, tr("커밋 메시지 입력으로 이동"), self._to_commit_box, "Ctrl+K")
        self._act(m_local, tr("스테이지"), self.stage_selected, "Ctrl+T")
        self._act(m_local, tr("언스테이지"), self.unstage_selected, "Ctrl+U")
        self._act(m_local, tr("되돌리기(변경 버림)…"), self.discard_selected)
        self._act(m_local, tr("충돌 해결됨으로 표시"), self.stage_selected)
        m_local.addSeparator()
        self._act(m_local, tr(".gitignore에 추가…"), self._ignore_selected)
        self._act(m_local, tr("추적 중지(파일은 남김)…"), self._untrack_selected)
        self._act(m_local, tr("추적 안 되는 파일 정리(clean)…"), self._clean_untracked)
        m_local.addSeparator()
        self._act(m_local, tr("마지막 커밋 취소(변경은 스테이지에 남김)…"), self._undo_last_commit)
        self._act(m_local, tr("마지막 커밋 메시지 수정"),
                  lambda: (self.amend_cb.setChecked(True), self._to_commit_box()))
        m_local.addSeparator()
        self._act(m_local, tr("스태시 저장…"), self.stash_save)
        self._act(m_local, tr("최근 스태시 적용"), self.apply_latest_stash)

        m_branch = self.menuBar().addMenu(tr("브랜치"))
        self._act(m_branch, tr("체크아웃…"), self._checkout_pick, "Ctrl+Shift+C")
        self._act(m_branch, tr("새 브랜치…"), self.new_branch_here)
        self._act(m_branch, tr("이름 변경…"), lambda: self._pick_local_branch(tr("이름 변경"), self._rename_branch))
        self._act(m_branch, tr("삭제…"), lambda: self._pick_local_branch(tr("삭제"), self._delete_branch))
        m_branch.addSeparator()
        self._act(m_branch, tr("현재 브랜치에 머지…"), self._merge_pick)
        self._act(m_branch, tr("현재 브랜치를 리베이스…"), self._rebase_pick)
        m_branch.addSeparator()
        self._act(m_branch, tr("업스트림 설정…"), self._set_upstream)
        self._act(m_branch, tr("업스트림 해제"), self._unset_upstream)
        m_branch.addSeparator()
        self._act(m_branch, tr("태그 추가(HEAD)…"), lambda: self._tag_at("HEAD"))
        self._act(m_branch, tr("태그 삭제…"), self._delete_tag)

        m_query = self.menuBar().addMenu(tr("조회"))
        self._act(m_query, tr("커밋 검색"), self.log_search.setFocus, "Ctrl+F")
        self._act(m_query, tr("파일 Blame…"), lambda: self._pick_tracked_file("Blame", self._show_blame))
        self._act(m_query, tr("파일 히스토리…"), lambda: self._pick_tracked_file(tr("파일 히스토리"), self._show_file_log))
        self._act(m_query, tr("두 브랜치/커밋 비교…"), self._compare_refs)
        self._act(m_query, "Reflog", self._show_reflog)

        m_tools = self.menuBar().addMenu(tr("도구"))
        self._act(m_tools, tr("탐색기에서 열기"), self._open_in_explorer)
        self._act(m_tools, tr("여기서 터미널 열기"), self._open_terminal)
        m_tools.addSeparator()
        self._act(m_tools, tr("저장소 최적화(gc)"), lambda: self.client and self._run_report(tr("저장소 최적화(gc)"), self.client.gc))
        self._act(m_tools, tr("저장소 무결성 검사(fsck)"), lambda: self.client and self._run_report(tr("저장소 무결성 검사(fsck)"), self.client.fsck))

        m_view = self.menuBar().addMenu(tr("보기"))
        self._act(m_view, "Reflog", self._show_reflog)
        self._act(m_view, tr("모든 브랜치 보기(필터 해제)"), self._show_all_branches)
        untracked_act = QAction(tr("추적 안 되는 파일 표시"), self, checkable=True)
        untracked_act.setChecked(self.settings.value("show_untracked", True, type=bool))
        GitClient.show_untracked = untracked_act.isChecked()
        untracked_act.toggled.connect(self._toggle_untracked)
        m_view.addAction(untracked_act)
        m_view.addSeparator()
        theme_group = QActionGroup(self)
        theme_group.setExclusive(True)
        for label, key in [(tr("라이트 테마"), "light"), (tr("다크 테마"), "dark")]:
            act = QAction(label, self, checkable=True)
            act.setChecked(key == self._theme)
            act.triggered.connect(lambda *_, k=key: self._apply_theme(k))   # PySide 6.6/6.7(우분투)은 인자 개수를 달리 넘겨 checked 를 필수로 두면 TypeError
            theme_group.addAction(act)
            m_view.addAction(act)

        # 언어 메뉴: 고르면 저장되어 다음 실행부터 그 언어로 뜬다(기본은 영어).
        m_lang = self.menuBar().addMenu(tr("언어"))
        lang_group = QActionGroup(self)
        lang_group.setExclusive(True)
        for code, label in i18n.LANGUAGES.items():
            act = QAction(label, self, checkable=True)   # 언어 이름은 번역하지 않고 그 언어로 쓴다
            act.setChecked(code == i18n.language())
            act.triggered.connect(lambda *_, c=code: self._change_language(c))
            lang_group.addAction(act)
            m_lang.addAction(act)

        m_info = self.menuBar().addMenu(tr("정보"))
        self._act(m_info, tr("GitGui 정보"), self.show_about, free=True)

        # 툴바: 아이콘 + 아래 글자(색만으로 구분하지 않게). 드롭다운(▾)은 관련 동작 묶음.
        tb = self.addToolBar("main")
        tb.setMovable(False)
        tb.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
        tb.setIconSize(QSize(28, 28))
        self._act(tb, tr("열기"), self.choose_repo, icon="open", free=True)
        self._act(tb, tr("새로고침"), self.refresh, icon="refresh")
        tb.addSeparator()
        self._act(tb, "Fetch", self.do_fetch, icon="fetch")
        self._act(tb, "Pull", self.do_pull, icon="pull", menu=[
            ("Pull (merge)", lambda: self.do_pull("merge")),
            ("Pull (rebase)", lambda: self.do_pull("rebase")),
            ("Pull (fast-forward only)", lambda: self.do_pull("ff")),
            (tr("Fetch 만"), self.do_fetch),
            (tr("마지막 Pull 취소…"), self._undo_pull)])
        self._act(tb, "Sync", self.do_sync, icon="sync")
        self._act(tb, "Push", self.do_push, icon="push", menu=[
            ("Push", self.do_push),
            (tr("강제 Push(--force-with-lease)…"), self.do_force_push),
            (tr("마지막 Push 취소…"), lambda: self._undo_push())])
        tb.addSeparator()
        self._act(tb, tr("스테이지"), self.stage_selected, icon="stage")
        self._act(tb, tr("언스테이지"), self.unstage_selected, icon="unstage")
        self._act(tb, tr("되돌리기"), self.discard_selected, icon="discard")
        tb.addSeparator()
        self._act(tb, tr("스태시 저장"), self.stash_save, icon="stash_save")
        self.apply_stash_act = self._act(tb, tr("스태시 적용"), self.apply_latest_stash,
                                         icon="stash_apply", menu=[])
        self.apply_stash_act.menu().aboutToShow.connect(self._fill_stash_menu)

    def _need_repo(self) -> bool:
        """열어 둔 저장소가 있는지. 없으면 눌러도 아무 일이 없는 까닭을 상태 표시줄에 알린다."""
        if not self.client:
            self.statusBar().showMessage(tr("저장소를 먼저 여세요."), 4000)
        return bool(self.client)

    def _act(self, target, text, slot, shortcut=None, icon=None, menu=None, free=False):
        """free=True: 저장소를 열지 않아도 쓸 수 있는 동작."""
        def run(fn):
            if not self._repo_gone() and (free or self._need_repo()):
                fn()
        act = QAction(text, self)
        act.triggered.connect(lambda _checked=False: run(slot))
        if shortcut:
            act.setShortcut(QKeySequence(shortcut))
        if icon:
            act.setIcon(action_icon(icon))
        if menu is not None:
            m = QMenu(self)
            for label, fn in menu:
                m.addAction(label, lambda _checked=False, f=fn: run(f))
            act.setMenu(m)
        target.addAction(act)
        if menu is not None and isinstance(target, QToolBar):
            # 버튼 본체를 누르면 기본 동작, 오른쪽 ▾ 를 누르면 메뉴
            target.widgetForAction(act).setPopupMode(QToolButton.MenuButtonPopup)
        return act

    def _fill_stash_menu(self):
        m = self.apply_stash_act.menu()
        m.clear()
        stashes = self._stashes[1] if self.client and self._stashes[0] is self.client else []
        if not stashes:
            m.addAction(tr("(스태시 없음)")).setEnabled(False)
        for ref, msg in stashes:
            shown = msg if len(msg) <= 80 else msg[:80] + "…"       # 길면 화면 밖으로 밀려 뒤의 적용·꺼내기를 구분할 수 없다
            m.addAction(amp(tr(f"{ref}  {shown}  적용")), lambda r=ref, t=msg: self._stash_action("apply", r, t))
            m.addAction(amp(tr(f"{ref}  {shown}  꺼내기(pop)")),
                        lambda r=ref, t=msg: self._stash_action("pop", r, t))

    def apply_latest_stash(self):
        if not self.client:
            return
        client = self.client
        ok, res = run_blocking(self, lambda: (client.stashes(), client.stash_ids()), tr("스태시 읽는 중"))
        if not ok or client is not self.client:
            return
        stashes, self._shown_stashes = res
        if not stashes:
            self.statusBar().showMessage(tr("적용할 스태시가 없습니다"), 3000)
            return
        self._stash_action("apply", *stashes[0])

    def _stash_action(self, action: str, ref: str, msg: str = ""):
        """action: "apply" / "pop" / "drop". 툴바·펼침 메뉴·왼쪽 트리가 모두 여기를 부른다."""
        msg = msg.replace("<", "‹").replace(">", "›")    # 설명에 <b> 같은 글자가 있으면 확인 창이 서식으로 읽는다
        title, question = {
            "apply": (tr("스태시 적용"), tr(f"이 스태시를 적용할까요?\n{ref}  {msg}")),
            "pop": (tr("스태시 꺼내기"), tr(f"이 스태시를 적용하고 목록에서 지울까요?\n{ref}  {msg}")),
            "drop": (tr("스태시 삭제"), tr(f"이 스태시를 삭제할까요? 되돌리기 어렵습니다.\n{ref}  {msg}")),
        }[action]
        default = QMessageBox.No if action == "drop" else QMessageBox.Yes
        if QMessageBox.question(self, title, question, QMessageBox.Yes | QMessageBox.No, default) != QMessageBox.Yes:
            return
        ids = self._read(self.client.stash_ids)
        if ids is None:
            return
        if ids.get(ref) != self._shown_stashes.get(ref):
            QMessageBox.warning(self, title, tr("스태시 목록이 그사이 바뀌었습니다. 새 목록에서 다시 고르세요."))
            self.refresh()
            return
        if action == "drop":
            self._do(lambda: self.client.stash_drop(ref))
        else:
            self._do(lambda: self.client.stash_apply(ref, pop=action == "pop"))

    def _rebase_onto(self, ref: str, shown: str = ""):
        """리베이스는 어디서 눌러도 확인을 거친다."""
        if QMessageBox.question(self, tr("리베이스"),
                                tr(f"현재 브랜치를 {shown or ref} 위로 리베이스할까요?")) == QMessageBox.Yes:
            self._do(lambda: self.client.rebase(ref))

    # ----------------------------------------------------------- repo open
    def _no_git(self) -> bool:
        """git 이 설치되지 않았으면 알린다."""
        if shutil.which("git"):
            return False
        show_message(self, tr("오류"), tr("'git' 실행 파일을 찾을 수 없습니다. PATH를 확인하세요."))
        return True

    def choose_repo(self):
        """폴더를 골라 연다. 저장소가 아니면 아래에서 저장소를 찾고, 없으면 새로 만들지 묻는다."""
        if self._no_git():
            return
        d = QFileDialog.getExistingDirectory(self, tr("Git 저장소 폴더 선택(없으면 새로 만듦)"),
                                             self.settings.value("last_repo", os.getcwd()))
        if not d:
            return
        def look():
            top = GitClient.find_repo(d)
            return top, not top and (os.path.exists(os.path.join(d, ".git")) or GitClient.inside_git_dir(d)
                                     or GitClient.untrusted_dir(GitClient.repo_error(d)))
        got = self._read(look)
        if got is None:
            return
        top, refused = got
        if refused:                                     # 저장소인데 git 이 거부함 — 새로 만들면 안 된다
            self.open_repo(d)                           # git 의 오류 내용을 보여 준다
            return
        if self._search_repos(d):                       # 고른 폴더와 그 안쪽의 저장소를 모두 찾아 등록하고 연다
            return
        if not top:
            if QMessageBox.question(self, tr("새 저장소"),
                                    tr(f"Git 저장소가 아닙니다:\n{d}\n\n여기에 새 저장소를 만들까요(git init)?")
                                    ) != QMessageBox.Yes:
                return
            ok, err = run_blocking(self, lambda: GitClient.init_repo(d), tr("새 저장소"))
            if not ok:
                show_message(self, tr("저장소 만들기 실패"), err)
                return
        self.open_repo(d)

    def _clone_repo(self):
        dlg = CloneDialog(self, self.settings.value("clone_dir", os.path.expanduser("~")))
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        url, dest = dlg.url_edit.text().strip(), dlg.dest()
        self._set("clone_dir", dlg.dir_edit.text().strip())
        if os.path.exists(dest) and (not os.path.isdir(dest) or os.listdir(dest)):
            QMessageBox.warning(self, tr("클론"), tr(f"이미 비어 있지 않은 폴더입니다:\n{dest}"))
            return
        self._async(lambda on_progress=None: GitClient.clone(url, dest, on_progress=on_progress),
                    tr("클론"), on_ok=lambda: self.open_repo(dest))

    def _search_repos(self, root: str = "") -> bool:
        """root(없으면 고르게 함)와 그 안쪽의 저장소를 모두 찾아 목록에 넣는다. root 를 받은 경우(열기 버튼)는
        모두 등록한 뒤 하나를 연다. 반환값: 여기서 처리를 마쳤는지(False 면 저장소가 하나도 없다)."""
        opening = bool(root)
        root = root or QFileDialog.getExistingDirectory(self, tr("저장소를 찾을 상위 폴더"), os.path.expanduser("~"))
        if not root:
            return True
        # 폴더를 훑는 동안 진행 팝업(찾은 개수 + 지금 보는 폴더, 취소 버튼)을 바로 띄운다.
        ok, found = run_blocking(
            self, lambda on_step, is_cancelled: GitClient.find_repos(
                root, on_step=on_step, is_cancelled=is_cancelled),
            tr("저장소 찾기"), delay_ms=300 if opening else 0, cancelable=True, use_step=True)
        if not ok:
            if found != str(Cancelled()):
                show_message(self, tr("저장소 찾기 실패"), found)
            if opening and self._read(lambda: GitClient.find_repo(root) or ""):    # 찾기만 멈춘 것이니 고른 저장소는 연다
                self.open_repo(root)
            return True
        if opening and not found:
            return False
        known = {self._pkey(p) for p in self._recent_repos()} | \
            {self._pkey(q) for ps in self._repo_groups().values() for q in ps}
        new = [p for p in found if self._pkey(p) not in known]
        if opening:
            if new:
                self._register_repos(new)
            path = next((p for p in found if self._pkey(p) == self._pkey(root)), None) \
                or (found[0] if len(found) == 1 else self._pick(tr("저장소 열기"), tr("열 저장소:"), found))
            if path:
                self.open_repo(path)
            return True
        if not new:
            QMessageBox.information(self, tr("저장소 찾기"), tr("새로 추가할 저장소를 찾지 못했습니다."))
            return True
        dlg = CheckListDialog(self, tr("저장소 찾기"), tr(f"{root} 아래에서 찾은 저장소({len(new)}개) — 목록에 추가할 것:"), new)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return True
        self._register_repos(dlg.checked_items())
        return True

    def _register_repos(self, paths):
        """찾은 저장소를 목록에 모두 넣는다(개수 제한으로 빠뜨리지 않는다)."""
        if not paths:
            return
        self._set("recent_repos", list(paths) + self._recent_repos())
        # 새로 등록한 저장소만 상태를 읽는다 — "3/12  저장소이름" 진행 팝업이 뜬다.
        self._populate_repo_list(self._recent_repos(), current=self.client.workdir if self.client else "",
                                 use_cache=True)

    def _clear_views(self):
        """저장소 내용을 보여 주는 칸을 모두 비운다."""
        self._current_commit, self._wt_diff = None, None
        if self.amend_cb.isChecked():      # 다른 저장소의 마지막 커밋을 앞 저장소의 메시지로 고치지 않게
            self.amend_cb.setChecked(False)
            self.commit_msg.clear()
        for m in (self.unstaged_model, self.staged_model, self.commit_files_model):
            m.set_items([])
        self.log_model.set_commits([])
        self.tree.clear()
        self.diff_panel.show_text("")
        self.op_bar.hide()

    def _close_repo(self):
        """현재 저장소를 닫고 빈 화면으로(목록에는 남김)."""
        self.client = None
        self._clear_views()
        self.setWindowTitle("GitGui")
        self.status_label.setText(tr("저장소 없음"))
        self._set("last_repo", "")
        self.repo_list.clearSelection()
        self._mark_current_repo("")

    # ------------------------------------------------------------ worktree
    def _add_worktree(self):
        if not self.client:
            return
        st = self._read(self.client.status)
        if st is None:
            return
        base = os.path.dirname(self.client.workdir)
        default = os.path.join(base, os.path.basename(self.client.workdir) + "-wt")
        dlg = WorktreeAddDialog(self, default, st.branch if st.branch != "(detached)" else "")
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        path, branch, start = dlg.values()
        # 상대 경로는 git 처럼 저장소 폴더 기준이다. 그대로 두면 만든 뒤 열 때 앱의 실행 폴더에서 찾는다.
        path = os.path.normpath(os.path.join(self.client.workdir, os.path.expanduser(path)))
        if self._do(lambda: self.client.worktree_add(path, branch, start)) and \
                QMessageBox.question(self, tr("워크트리"), tr(f"만든 워크트리를 열까요?\n{path}")) == QMessageBox.Yes:
            self.open_repo(path)

    def _remove_worktree(self):
        if not self.client:
            return
        wts = self._read(self.client.worktree_list)
        if wts is None:
            return
        main, wts = wts[:1], wts[1:]            # 첫 항목은 메인 작업 트리 — 제거 대상 아님
        if not wts:
            QMessageBox.information(self, tr("워크트리 제거"), tr("제거할 추가 워크트리가 없습니다."))
            return
        labels = [f"{p}  [{b}]" for p, b, _h in wts]
        choice, ok = QInputDialog.getItem(self, tr("워크트리 제거"), tr("제거할 워크트리:"), labels, 0, False)
        if not ok:
            return
        path = wts[labels.index(choice)][0]
        if QMessageBox.question(self, tr("워크트리 제거"),
                                tr(f"워크트리 폴더를 삭제합니다(브랜치와 커밋은 남음):\n{path}")) != QMessageBox.Yes:
            return
        if self._pkey(path) == self._pkey(self.client.workdir):
            # 지우는 폴더 안에서 git 을 돌리면(윈도우) 파일만 지워지고 실패한다. 메인 작업 트리로 옮긴 뒤 지운다.
            self.open_repo(main[0][0])
        ok, err = run_blocking(self, lambda: self.client.worktree_remove(path), tr("워크트리 제거"))
        if not ok:
            if QMessageBox.warning(self, tr("워크트리 제거"),
                                   tr(f"{err}\n\n커밋 안 된 변경이 있을 수 있습니다. 강제로 제거할까요(변경 사라짐)?"),
                                   QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                return
            self._do(lambda: self.client.worktree_remove(path, force=True), tr("워크트리 강제 제거"))
            return
        self.refresh()

    def _prune_worktrees(self):
        if not self.client:
            return
        ok, out = run_blocking(self, self.client.worktree_prune, tr("워크트리 정리"))
        if not ok:
            show_message(self, tr("워크트리 정리 실패"), out)
            return
        QMessageBox.information(self, tr("워크트리 정리"), out.strip() or tr("정리할 워크트리가 없습니다."))

    # ------------------------------------------------------------ submodule
    def _add_submodule(self):
        if not self.client:
            return
        url, ok = QInputDialog.getText(self, tr("서브모듈 추가"), tr("서브모듈 저장소 URL:"))
        if not ok or not url.strip():
            return
        name = re.sub(r"\.git$", "", re.split(r"[/:\\]", url.strip().rstrip("/"))[-1])
        path, ok = QInputDialog.getText(self, tr("서브모듈 추가"), tr("저장소 안 경로:"), text=name)
        if ok and path.strip():
            self._do(lambda: self.client.submodule_add(url.strip(), path.strip()))

    def _update_submodules(self):
        if self.client and self._do(self.client.submodule_update, tr("서브모듈 업데이트")):
            self.statusBar().showMessage(tr("서브모듈을 저장소에 기록된 커밋에 맞췄습니다."), 4000)

    # ------------------------------------------------------------ settings
    def _repo_settings(self):
        if not self.client:
            return
        keys = [k for k, _l, _c in RepoSettingsDialog.FIELDS]
        got = self._read(lambda: [{k: self.client.config_get(k, scope) for k in keys} for scope in ("local", "global")])
        if got is None:
            return
        local, glob = got
        dlg = RepoSettingsDialog(self, local, glob)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        values = dlg.values()   # 백그라운드 스레드에서 위젯을 읽지 않도록 미리 꺼내 둔다

        def apply():
            for k, v in values.items():
                if v != local.get(k, ""):
                    self.client.config_set(k, v, "local")
        self._do(apply, tr("저장소 설정 저장"))

    def _edit_git_config(self, scope: str):
        if not self.client and (scope == "local" or self._no_git()):
            return
        path = self._read(lambda: (self.client or GitClient(os.getcwd())).config_path(scope))
        if path is None:
            return
        self._edit_file(path, tr(f"Git 설정 편집 — {path}"))

    def open_repo(self, path: str, silent=False, reorder: bool = True, remember: bool = True):
        if not os.path.isdir(path):
            # 지워지거나 옮겨진 폴더(예: 마지막으로 열었던 저장소가 사라짐) — 앱이 죽지 않게 건너뛴다.
            if str(self.settings.value("last_repo", "") or "") == path:
                self._set("last_repo", "")
            if not silent:
                message = tr(f"폴더를 찾을 수 없습니다:\n{path}")
                target = os.path.realpath(path)
                if os.path.normcase(target) != os.path.normcase(os.path.abspath(path)):   # 끊긴 링크
                    message += "\n\n" + tr(f"심볼릭 링크가 가리키는 곳이 없습니다:\n{target}\n"
                                            "gitgui.sh 로 실행 중이면 그 폴더를 GITGUI_BINDS 에 넣고 다시 실행하세요.")
                QMessageBox.warning(self, tr("폴더 없음"), message)
            return
        if self._no_git():
            return
        ok, top = run_blocking(self, lambda: GitClient.find_repo(path) or "", tr("저장소 여는 중"))
        if not ok or not top:
            if not silent:
                self._explain_open_failure(path)
            return
        if self.client and self._pkey(self.client.workdir) != self._pkey(top):
            self._clear_views()   # 새 저장소를 읽지 못해도 앞 저장소의 내용이 남아 있지 않게
        self.client = GitClient(top)
        # 브랜치 체크박스 필터는 ref 이름(예: "refs/heads/master")으로 저장되는데,
        # 저장소를 바꿔도 같은 이름이 쓰일 수 있어 이전 저장소의 필터가 그대로
        # 적용되면서 그래프가 통째로 안 보이는 버그가 있었다. 그래서 저장소별로 저장해 둔 것을 읽는다.
        self._ref_filter = {full: False for full in self._hidden_refs().get(self._pkey(top), [])}
        self._hl_ref, self._refs, self._head = "", [], ""
        self._current_commit = None
        self.setWindowTitle(f"GitGui — {top}")
        if remember:
            self._set("last_repo", top)
            # 목록에서 클릭한 경우 git 이 돌려준 경로(top)가 아니라 클릭한 항목의 경로로 비교·표시한다.
            self._remember_repo(path if not reorder else top, reorder=reorder)
        self.refresh()

    def _explain_open_failure(self, path: str):
        """저장소를 열지 못한 이유를 git 이 낸 오류 그대로 보여 준다."""
        why = run_blocking(self, lambda: GitClient.repo_error(path), tr("저장소 여는 중"))[1]
        QMessageBox.warning(self, tr("저장소 아님"), tr(f"Git 저장소가 아닙니다:\n{path}") + "\n\n" + why)

    def _remember_repo(self, path: str, reorder: bool = True):
        """최근 연 저장소 목록에 추가하고 좌측 목록을 다시 그린다.

        reorder=True(기본, 새 경로를 열었을 때): 맨 위로 올린다(MRU).
        reorder=False(목록에서 이미 있는 항목을 클릭했을 때): 사용자가 클릭한
        자리 그대로 둔다 — 클릭할 때마다 제멋대로 맨 위로 튀어 오르면 안 된다.
        """
        recents = self._recent_repos()
        norm = self._pkey(path)
        in_group = any(self._pkey(p) == norm for ps in self._repo_groups().values() for p in ps)
        already_listed = in_group or any(self._pkey(r) == norm for r in recents)
        if not reorder and already_listed:
            # 목록에서 클릭한 경우: 순서·스크롤을 건드리지 않고 표시만 옮긴다(다시 그리지 않음).
            self._mark_current_repo(path)
            return
        if reorder or not already_listed:
            recents = [r for r in recents if self._pkey(r) != norm]
            recents.insert(0, path)
        recents = recents[:max(self.MAX_RECENT, len(recents) - 1)]   # 한꺼번에 등록한 목록은 줄이지 않는다
        self._set("recent_repos", recents)
        self._populate_repo_list(recents, current=path, use_cache=True)   # 새로 넣은 것만 읽는다

    def _mark_current_repo(self, path: str):
        """목록을 다시 그리지 않고 현재 저장소 강조 + 선택만 옮긴다(스크롤 위치 유지). 빈 경로면 강조를 지운다."""
        cur = self._pkey(path) if path else None
        for i in range(self.repo_list.count()):
            it = self.repo_list.item(i)
            p = it.data(Qt.UserRole)
            if not p:
                continue
            is_cur = self._pkey(p) == cur
            it.setData(REPO_CURRENT_ROLE, is_cur)
            if is_cur:
                it.setSelected(True)

    MAX_RECENT = 30   # 그룹에 넣지 않은 최근 저장소 최대 개수

    def _set(self, key: str, value):
        """설정을 저장하고 바로 디스크에 쓴다(앱을 강제 종료해도 목록 삭제·추가가 되살아나지 않게)."""
        self.settings.setValue(key, value)
        self.settings.sync()

    @staticmethod
    def _pkey(path: str) -> str:
        """저장소 경로 비교용 키 — 심볼릭 링크·구분자·대소문자(윈도우) 차이를 같게 본다."""
        try:
            return os.path.normcase(os.path.realpath(path))
        except OSError:
            return os.path.normcase(path)

    def _recent_repos(self) -> list:
        recents = self.settings.value("recent_repos", []) or []
        recents = [recents] if isinstance(recents, str) else list(recents)
        # 같은 저장소가 경로 표기만 달라(심볼릭 링크 등) 여러 번 저장된 경우 처음 것만 남긴다.
        seen, uniq = set(), []
        for r in recents:
            k = self._pkey(r)
            if k not in seen:
                seen.add(k)
                uniq.append(r)
        if len(uniq) != len(recents):
            self._set("recent_repos", uniq)   # 정리한 결과를 저장해 다음 실행에도 중복이 없게 한다
        return uniq

    def _repo_groups(self) -> dict:
        """{그룹 이름: [경로, ...]} (순서 유지). QSettings 에는 JSON 문자열로 저장."""
        try:
            groups = json.loads(self.settings.value("repo_groups", "{}") or "{}")
        except ValueError:
            return {}
        if not isinstance(groups, dict):
            return {}
        # 같은 저장소가 경로 표기만 달라(심볼릭 링크 등) 그룹 안에 여러 번 들어 있으면 처음 것만 남긴다.
        # (남겨 두면 "그룹에서 빼기" 가 글자가 같은 하나만 지워 나머지가 그대로 보인다.)
        seen, changed = set(), False
        for name, paths in groups.items():
            uniq = []
            for q in paths:
                k = self._pkey(q)
                if k in seen:
                    changed = True
                else:
                    seen.add(k)
                    uniq.append(q)
            groups[name] = uniq
        if changed:
            self._set("repo_groups", json.dumps(groups, ensure_ascii=False))
        return groups

    def _save_repo_groups(self, groups: dict):
        self._set("repo_groups", json.dumps(groups, ensure_ascii=False))
        self._populate_repo_list(self._recent_repos(), current=self.client.workdir if self.client else "",
                                 use_cache=True)

    def _load_status_cache(self) -> dict:
        """지난 실행에서 읽어 둔 저장소 상태. 시작할 때 모든 저장소를 다시 읽지 않게 한다.
        설명 글은 저장한 언어와 지금 언어가 다르면 비운다(점 색·브랜치는 그대로 쓴다)."""
        try:
            data = json.loads(str(self.settings.value("repo_status_cache", "") or "{}"))
            same = data.get("lang") == i18n.language()
            return {k: (v[0], v[1] if same else "", v[2]) for k, v in data.get("items", {}).items()}
        except (ValueError, TypeError, IndexError, AttributeError):
            return {}

    def _save_status_cache(self):
        self._set("repo_status_cache", json.dumps(
            {"lang": i18n.language(), "items": self._repo_status_cache}, ensure_ascii=False))

    def _reload_repo_statuses(self):
        """저장소 목록 전체의 상태를 다시 읽는다(우클릭 메뉴). 진행 팝업이 뜬다."""
        self._populate_repo_list(self._recent_repos(), current=self.client.workdir if self.client else "",
                                 use_cache=False)

    def _repo_status_map(self, paths, use_cache: bool) -> dict:
        """{경로: (색, 설명, 브랜치)}. 읽어야 할 저장소는 4개씩 동시에 백그라운드로 읽고
        "3/12  저장소이름" 형태의 진행 팝업을 띄운다(use_cache 면 이미 읽은 것은 건너뜀)."""
        cache = self._repo_status_cache
        todo = list(dict.fromkeys(p for p in paths
                                  if not (use_cache and os.path.normcase(p) in cache)))
        if todo:
            def work(on_step=None, is_cancelled=None):
                out, total = {}, len(todo)
                with ThreadPoolExecutor(max_workers=4) as pool:
                    futs = {pool.submit(self._repo_status_dot, p): p for p in todo}
                    for n, fut in enumerate(as_completed(futs), 1):
                        p = futs[fut]
                        out[os.path.normcase(p)] = fut.result()
                        on_step(n, total, os.path.basename(p.rstrip("\\/")) or p)
                return out
            ok, res = run_blocking(self, work, tr("저장소 상태 읽는 중"), use_step=True)
            if ok:
                cache.update(res)
                self._save_status_cache()
        unknown = ("text_muted", tr("상태를 읽지 못함"), "")
        return {p: cache.get(os.path.normcase(p), unknown) for p in paths}

    def _populate_repo_list(self, recents, current: str, use_cache: bool = False):
        """그룹에 안 넣은 최근 저장소를 먼저, 그 아래 그룹별 머리글(▼ 이름) + 소속 저장소.
        다시 그려도 스크롤 위치는 그대로 둔다."""
        groups = self._repo_groups()
        grouped = {self._pkey(p) for paths in groups.values() for p in paths}
        shown = [p for p in recents if self._pkey(p) not in grouped]
        status = self._repo_status_map(shown + [p for ps in groups.values() for p in ps], use_cache)
        scroll = self.repo_list.verticalScrollBar().value()
        self.repo_list.clear()

        def add_repo(path, indent="", group=None):
            color_key, tip, branch = status[path]   # 색은 이름표로 들고 있다가 그릴 때 현재 테마 색으로
            it = QListWidgetItem(indent + self._repo_label(path, branch))
            it.setData(Qt.UserRole, path)
            it.setData(Qt.UserRole + 2, group)      # 속한 그룹 이름(없으면 None)
            it.setIcon(self._dot_icon(theme.c(color_key)))
            it.setToolTip(f"{path}\n{tip}")
            self.repo_list.addItem(it)
            if current and self._pkey(path) == self._pkey(current):
                it.setData(REPO_CURRENT_ROLE, True)
                it.setSelected(True)   # 목록에 넣은 뒤라야 선택된다

        for path in recents:
            if self._pkey(path) not in grouped:
                add_repo(path)
        for name, paths in groups.items():
            head = QListWidgetItem(f"▼ {name}  ({len(paths)})")
            head.setData(Qt.UserRole + 1, name)          # 그룹 머리글 표시(경로 없음)
            head.setFlags(Qt.ItemIsEnabled)
            f = head.font()
            f.setBold(True)
            head.setFont(f)
            head.setForeground(theme.qc("accent"))
            self.repo_list.addItem(head)
            for path in paths:
                add_repo(path, "    ", name)
        self.repo_list.verticalScrollBar().setValue(scroll)

    def _add_repo_group(self, path: str = None):
        """새 그룹 만들기. path 를 주면(저장소 우클릭) 그 저장소를 새 그룹에 바로 넣는다."""
        name, ok = QInputDialog.getText(self, tr("그룹 생성"), tr("새 그룹 이름:"))
        name = name.strip()
        if not ok or not name:
            return
        groups = self._repo_groups()
        if name in groups:
            QMessageBox.information(self, tr("그룹 생성"), tr(f"이미 있는 그룹입니다: {name}"))
            return
        groups[name] = []
        self._save_repo_groups(groups)
        if path:
            self._move_repo_to_group(path, name)
        self.statusBar().showMessage(
            tr(f"그룹 '{name}' 생성 — 저장소를 끌어다 놓거나 우클릭 → 그룹 변경"), 5000)

    def _move_repo_to_group(self, path: str, target):
        """저장소를 그룹 target 으로 옮긴다(None 이면 그룹에서 빼서 맨 위 일반 목록으로). 메뉴·드래그가 같이 쓴다."""
        groups = self._repo_groups()
        new = {k: [p for p in v if self._pkey(p) != self._pkey(path)] for k, v in groups.items()}
        recents = self._recent_repos()
        if target is not None and target in new:
            new[target].append(path)
            if not any(self._pkey(r) == self._pkey(path) for r in recents):   # 그룹에서 빠져도 다시 보이도록 최근 목록 유지
                self._set("recent_repos", [path] + recents)
        else:
            self._set("recent_repos", [path] + [r for r in recents if self._pkey(r) != self._pkey(path)])
        self._save_repo_groups(new)

    def _repo_list_menu(self, pos):
        item = self.repo_list.itemAt(pos)
        groups = self._repo_groups()
        menu = QMenu(self)
        group_name = item.data(Qt.UserRole + 1) if item else None
        path = item.data(Qt.UserRole) if item else None
        if group_name is not None:
            def rename():
                new, ok = QInputDialog.getText(self, tr("그룹 이름 변경"), tr("새 이름:"), text=group_name)
                if ok and new.strip() != group_name and new.strip() in groups:
                    QMessageBox.information(self, tr("그룹 이름 변경"), tr(f"이미 있는 그룹입니다: {new.strip()}"))
                elif ok and new.strip() and new.strip() != group_name:
                    self._save_repo_groups({(new.strip() if k == group_name else k): v
                                            for k, v in groups.items()})
            menu.addAction(tr("그룹 생성…"), self._add_repo_group)
            menu.addAction(tr("그룹 이름 변경…"), rename)
            menu.addAction(tr("그룹 제거(저장소는 목록에 남음)"),
                           lambda: self._save_repo_groups({k: v for k, v in groups.items() if k != group_name}))
        elif path:
            cur = item.data(Qt.UserRole + 2)   # 지금 속한 그룹(없으면 None)
            menu.addAction(tr("그룹 생성…(이 저장소를 넣음)"), lambda: self._add_repo_group(path))
            sub = menu.addMenu(tr("그룹 변경") + (amp(tr(f"  (현재: {cur})")) if cur else tr("  (현재: 그룹 없음)")))
            for g in groups:
                a = sub.addAction(amp(g), lambda g=g: self._move_repo_to_group(path, g))
                a.setCheckable(True)
                a.setChecked(g == cur)
                a.setEnabled(g != cur)
            sub.addSeparator()
            a = sub.addAction(tr("그룹 없음(그룹에서 빼기)"), lambda: self._move_repo_to_group(path, None))
            a.setEnabled(cur is not None)
            menu.addSeparator()

            def forget():
                self._set("recent_repos", [r for r in self._recent_repos() if self._pkey(r) != self._pkey(path)])
                if self._pkey(str(self.settings.value("last_repo", "") or "")) == self._pkey(path):
                    self._set("last_repo", "")   # 안 지우면 다음 실행 때 마지막 저장소로 다시 열려 목록에 되살아난다
                self._save_repo_groups({k: [p for p in v if self._pkey(p) != self._pkey(path)]
                                        for k, v in groups.items()})
            menu.addAction(tr("저장소 제거(목록에서만, 폴더는 그대로)"), forget)
        else:
            menu.addAction(tr("그룹 생성…"), self._add_repo_group)
        menu.addSeparator()
        menu.addAction(tr("목록 상태 다시 읽기"), self._reload_repo_statuses)
        menu.exec(self.repo_list.viewport().mapToGlobal(pos))
        menu.deleteLater()

    @staticmethod
    def _dot_icon(color: str) -> QIcon:
        pix = QPixmap(10, 10)
        pix.fill(Qt.transparent)
        p = QPainter(pix)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setBrush(QColor(color))
        p.setPen(QPen(QColor(color).darker(140), 1))
        p.drawEllipse(0, 0, 9, 9)
        p.end()
        return QIcon(pix)

    @staticmethod
    def _repo_label(path: str, branch: str) -> str:
        """목록 표시 이름: "저장소이름 (체크아웃된 브랜치)"."""
        name = os.path.basename(path.rstrip("\\/")) or path
        return f"{name} ({branch})" if branch else name

    def _update_current_repo_label(self, st):
        """새로고침(체크아웃 등) 뒤 목록의 현재 저장소 항목의 브랜치명·상태 점을 갱신."""
        status = self._status_dot_of(st)
        color_key, tip, branch = status
        cur = self._pkey(self.client.workdir)
        self._repo_status_cache[os.path.normcase(self.client.workdir)] = status
        for i in range(self.repo_list.count()):
            it = self.repo_list.item(i)
            path = it.data(Qt.UserRole)
            if path and self._pkey(path) == cur:
                indent = it.text()[:len(it.text()) - len(it.text().lstrip())]
                it.setText(indent + self._repo_label(path, branch))
                it.setIcon(self._dot_icon(theme.c(color_key)))
                it.setToolTip(f"{path}\n{tip}")
                # 목록의 경로가 링크면 저장 키가 다르다. 함께 고치지 않으면 다시 그릴 때 옛 상태가 나온다.
                self._repo_status_cache[os.path.normcase(path)] = status
        self._save_status_cache()

    @staticmethod
    def _status_dot_of(st) -> tuple:
        """상태 → (색 이름표, 설명, 체크아웃된 브랜치). 변경 있음/동기화 필요/정상.
        색 이름표는 theme.c() 로 현재 테마 색을 얻는다(테마를 바꿔도 캐시가 틀리지 않게)."""
        if st.unstaged or st.staged or st.conflicts:
            return "warning", tr("커밋되지 않은 변경 있음"), st.branch
        if st.ahead or st.behind:
            return "accent", tr(f"동기화 필요 (↑{st.ahead} ↓{st.behind})"), st.branch
        return "success", tr("정상 (최신, 변경 없음)"), st.branch

    @staticmethod
    def _repo_status_dot(path: str) -> tuple:
        """최근 저장소 목록의 상태 표시: (색, 설명, 체크아웃된 브랜치).
        닫힘(경로 없음)/변경 있음/동기화 필요/정상. 백그라운드 스레드에서도 불린다."""
        if not os.path.isdir(path):
            return "text_muted", tr("경로를 찾을 수 없음 (닫힘)"), ""
        try:
            st = GitClient(path).status()
        except (GitError, OSError):
            return "text_muted", tr("git 저장소가 아님"), ""
        return MainWindow._status_dot_of(st)

    def _repo_list_clicked(self, item: QListWidgetItem):
        path = item.data(Qt.UserRole)
        if path and (not self.client or self._pkey(path) != self._pkey(self.client.workdir)):
            # 클릭한 자리 그대로 둔다: 열기·새로고침 중 어떤 이유로 목록 스크롤이 바뀌어도 되돌린다.
            sb = self.repo_list.verticalScrollBar()
            pos = sb.value()
            self.open_repo(path, reorder=False)
            sb.setValue(pos)
            QTimer.singleShot(0, lambda: sb.setValue(pos))

    # ------------------------------------------------------------- refresh
    def _repo_gone(self) -> bool:
        """열어 둔 저장소 폴더가 밖에서 지워졌거나 옮겨졌으면 닫고 알린다."""
        if not self.client or os.path.isdir(self.client.workdir):
            return False
        path = self.client.workdir
        self._close_repo()
        QMessageBox.warning(self, tr("폴더 없음"), tr(f"폴더를 찾을 수 없습니다:\n{path}"))
        return True

    def refresh(self):
        """git 정보를 읽어 화면에 반영한다. 이미 새로고침 중이면 끝난 뒤 한 번 더 하도록 예약만 한다.

        새로고침은 진행 팝업 때문에 이벤트 루프를 돌리므로, 그 사이 체크박스를 또 누르면 새로고침이
        겹쳐 불리고 브랜치 트리(self.tree)를 도중에 지워 앱이 죽었다(우분투에서 확인)."""
        if getattr(self, "_refreshing", False):
            self._refresh_pending = True
            return
        if self._repo_gone():
            return
        self._refreshing = True
        try:
            self._refresh_once()
        finally:
            self._refreshing = False
        if getattr(self, "_refresh_pending", False):
            self._refresh_pending = False
            self._refresh_later()

    def _refresh_later(self):
        """지금 처리 중인 이벤트(예: 트리 항목의 itemChanged)가 끝난 뒤 새로고침한다(여러 번 불려도 한 번만)."""
        if getattr(self, "_refresh_queued", False):
            return
        self._refresh_queued = True

        def run():
            self._refresh_queued = False
            self.refresh()
        QTimer.singleShot(0, run)

    def _refresh_once(self):
        """git 정보를 백그라운드로 읽고(0.3초가 넘으면 "1/4 …" 진행 팝업), 화면에는 메인 스레드에서 반영."""
        if not self.client:
            return
        client, ref_filter = self.client, dict(self._ref_filter)
        amend = self.amend_cb.isChecked()
        ok, data = run_blocking(
            self, lambda on_step, is_cancelled: self._collect_refresh(client, ref_filter, amend, on_step),
            tr("새로고침"), use_step=True)
        if not ok:
            show_message(self, tr("git 오류"), data)
            return
        if client is not self.client:   # 기다리는 사이 다른 저장소로 바뀌었으면 버린다
            return
        try:
            self._apply_refresh(data)
            if data["log_error"]:
                QMessageBox.warning(self, tr("git 오류"), tr("커밋 기록을 읽지 못했습니다.") + "\n\n" + data["log_error"])
        except Exception as e:
            from . import crashlog
            crashlog.log_exception(*sys.exc_info(), context="refresh()")
            show_message(
                self, tr("내부 오류"),
                tr(f"새로고침 중 예상치 못한 오류가 발생했습니다(로그에 남겼습니다):\n\n{e}"))

    @staticmethod
    def _collect_refresh(client, ref_filter: dict, amend: bool, on_step) -> dict:
        """백그라운드 스레드에서 도는 부분: git 만 부르고 화면 위젯은 건드리지 않는다."""
        total = 4
        on_step(1, total, tr("작업 트리 상태 읽는 중"))
        st = client.status()
        on_step(2, total, tr("브랜치·태그·스태시 읽는 중"))
        refs = client.refs()
        stashes = client.stashes()
        names = [r.full for r in refs if r.kind in ("local", "remote") and ref_filter.get(r.full, True)]
        head = client.head_hash()   # 커밋이 없는 브랜치에 있으면 빈 문자열
        if head and not any(r.is_head for r in refs):   # 분리된 HEAD: 어느 브랜치에도 없을 수 있으므로 HEAD 자체를 항상 보여 준다
            names.append("HEAD")
        on_step(3, total, tr("커밋 기록 읽는 중"))
        # 브랜치를 전부 체크 해제했으면 names 가 비고 그래프도 비운다(log(refs=[]) 는 HEAD 를 보여 준다).
        commits, log_error = [], ""
        if names:
            try:
                # 오래된 브랜치에 있으면 최근 커밋 목록에 HEAD 가 없다. 현재 위치가 나올 때까지 더 읽는다
                shown = "HEAD" in names or any(r.is_head and r.full in names for r in refs)
                for limit in (800, 5000, 20000):
                    commits = client.log(limit=limit, refs=names)
                    if not shown or len(commits) < limit or any(c.hash == head for c in commits):
                        break
            except GitError as e:      # 기록만 못 읽어도 저장소는 연다
                log_error = str(e)
        # log.excludeDecoration 설정이 현재 브랜치를 가리면 "HEAD" 만 와서 분리된 HEAD 로 보인다
        here = next((r.full for r in refs if r.is_head), "")
        for c in commits:
            if here and re.match(r"HEAD(,|$)", c.refs):
                c.refs = f"HEAD -> {here}" + c.refs[4:]
        on_step(4, total, tr("진행 중인 작업 확인 중"))
        op = client.current_operation()
        subs, worktrees = client.submodules(), client.worktree_list()   # 화면 스레드에서 git 을 부르지 않게 여기서 읽는다
        stash_ids = client.stash_ids() if stashes else {}
        return {"st": st, "refs": refs, "stashes": stashes, "commits": commits, "op": op, "head": head,
                "last_message": client.last_commit_message() if amend and head else "",
                "log_error": log_error, "submodules": subs, "worktrees": worktrees, "stash_ids": stash_ids}

    def _apply_refresh(self, data: dict):
        st, refs, stashes = data["st"], data["refs"], data["stashes"]
        commits, op = data["commits"], data["op"]
        self._update_current_repo_label(st)
        self.unstaged_model.set_items(st.conflicts + st.unstaged)   # 충돌을 맨 위에
        self.staged_model.set_items(st.staged)

        # 아직 커밋되지 않은 작업 트리 변경을 그래프 맨 위에 가상 행으로 보여준다.
        changed = {fc.path for fc in st.unstaged} | {fc.path for fc in st.staged} | {fc.path for fc in st.conflicts}
        head = data["head"]
        if changed:
            # 가상 행은 맨 위에 두고, 선은 로그 맨 위 커밋이 아니라 실제 HEAD 커밋에 잇는다.
            # (예전에는 맨 위 커밋에 이어 브랜치가 여럿이면 엉뚱한 커밋에 붙어 현재 브랜치 배지와 떨어져 보였다.)
            in_log = any(c.hash == head for c in commits)
            parent = head if in_log else ""     # HEAD 가 안 보이면(필터) 다른 커밋에 잇지 않는다
            wt = Commit(hash="", short="", parents=[parent] if parent else [],
                       author_name="", when=int(time.time()),
                       subject=tr(f"작업 트리 ({len(changed)}개 변경)"), current=True)
            commits = [wt] + commits
        else:
            for c in commits:
                if c.hash == head:
                    c.current = True
                    break

        for c in commits:
            c.behind = st.behind   # 현재 브랜치 배지에 뒤처진 커밋 수(↓N)를 붙인다
        self.log_model.set_commits(commits)
        self._refs, self._head = refs, head
        known = {r.full for r in refs}
        if not self._ref_filter.keys() <= known:    # 지운 브랜치를 숨긴 기록이 남으면 같은 이름으로 새로 만든 브랜치가 안 보인다
            self._ref_filter = {full: on for full, on in self._ref_filter.items() if full in known}
            self._save_ref_filter()
        self._apply_highlight()
        self.log_view.graph_min = self.log_model.graph_width * GraphDelegate.COL_W + 300
        self.log_view.fit_message_column()
        self._shown_stashes = data["stash_ids"]
        self._stashes = (self.client, stashes)
        self._populate_tree(refs, stashes, data["submodules"], data["worktrees"])
        if commits:
            # 현재 위치(HEAD, 변경이 있으면 맨 위 '작업 트리' 행)를 골라 첫 줄에 오게 한다.
            # 브랜치가 많아 HEAD 가 한참 아래에 있어도 찾아 내려가지 않게.
            row = next((i for i, c in enumerate(commits) if c.current), 0)
            self.log_view.selectRow(row)
            idx = self.log_model.index(row, 0)

            def place():
                # 맨 위부터 보여 주고(origin 의 앞선 커밋도 보이게), 현재 위치가 한 화면 밖일 때만 내려간다.
                if self.log_view.currentIndex().row() != row:
                    return
                self.log_view.scrollToTop()
                if self.log_view.visualRect(idx).bottom() > self.log_view.viewport().height():
                    self.log_view.scrollTo(idx, QAbstractItemView.PositionAtTop)
            place()
            QTimer.singleShot(0, place)   # 화면 배치가 끝나기 전에는 어긋나므로 배치 뒤 한 번 더 맞춘다
        elif refs and any(not v for v in self._ref_filter.values()):
            self.statusBar().showMessage(
                tr("브랜치 필터로 모든 커밋이 숨겨졌습니다 — 보기 메뉴의 '모든 브랜치 보기'를 확인하세요."), 8000)

        ab = []
        if st.ahead:
            ab.append(f"↑{st.ahead}")
        if st.behind:
            ab.append(f"↓{st.behind}")
        # 업스트림이 없으면 "지금 내가 있는 곳"이 로컬에만 있다는 뜻 — 색만으로는
        # 구분이 안 된다는 피드백이 있어 글자로 명시한다.
        if st.upstream:
            up = f"  ⟶ {html.escape(st.upstream)}"
        else:
            # 색 띠 + 글자를 함께 쓴다(강조 규칙 3)
            up = (tr(f'  <span style="color:{theme.c("warning")}; background-color:{theme.c("warning_soft")};'
                  f' font-weight:bold;">&nbsp;로컬 전용 — 원격에 없음&nbsp;</span>'))
        self.status_label.setText(
            tr(f"브랜치: {html.escape(st.branch)}{up}  {' '.join(ab)}   "
            f"변경 {len(st.unstaged)} · 스테이지 {len(st.staged)} · 충돌 {len(st.conflicts)}"))

        self._current_op = op
        conflicts = [f.path for f in st.conflicts]
        if op:
            self.op_label.setText(tr(f"⚠ 진행 중: {op}  —  충돌 해결 후 계속하거나 중단하세요"))
        elif conflicts:
            self.op_label.setText(tr(f"⚠ 충돌 {len(conflicts)}개: {', '.join(conflicts[:3])}  —  "
                                     "해결하거나 되돌리세요"))
        self.resolve_btn.setVisible(bool(conflicts))
        self.op_continue_btn.setVisible(bool(op))
        self.op_abort_btn.setVisible(bool(op))
        self.op_skip_btn.setVisible(op in ("rebase", "cherry-pick", "revert", "am"))
        self.op_banner.setVisible(bool(op or conflicts))
        self.op_bar.setVisible(bool(op or conflicts))

        self._restore_wt_diff()

        if self.amend_cb.isChecked() and not self.commit_msg.toPlainText().strip():
            self.commit_msg.setPlainText(data["last_message"])

    def _restore_wt_diff(self):
        """스테이지·헝크 적용·새로고침 뒤에 옛 내용(이미 처리한 헝크)이 남지 않게 다시 그린다."""
        if not self._wt_diff:
            return
        view, path = self._wt_diff
        model = view.model()
        for row in range(model.rowCount()):
            fc = model.item_at(row)
            if fc and fc.path == path:
                view.selectRow(row)     # 선택이 바뀌면서 diff 를 다시 읽는다
                return
        self._wt_diff = None            # 그 목록에서 사라졌다(전부 스테이지·커밋·되돌림)
        self.diff_panel.show_text("")

    def _populate_tree(self, refs, stashes, subs=(), wts=()):
        # 체크박스를 눌러 다시 그려도 스크롤·접힘 상태·선택이 그대로여야 한다(맨 위로 튀지 않게).
        # 같은 저장소일 때만 복원한다(다른 저장소로 바뀌면 처음부터).
        repo_id = self.client.workdir if self.client else None
        same_repo = getattr(self, "_tree_repo", None) == repo_id
        scroll = self.tree.verticalScrollBar().value() if same_repo else 0
        collapsed = {self.tree.topLevelItem(i).text(0) for i in range(self.tree.topLevelItemCount())
                     if not self.tree.topLevelItem(i).isExpanded()} if same_repo else set()
        cur = self.tree.currentItem()
        cur_key = (cur.parent().text(0), cur.text(0)) if cur is not None and cur.parent() is not None and same_repo else None
        self._tree_repo = repo_id
        self.tree.blockSignals(True)
        try:
            self.tree.clear()
            roots = {
                "local": QTreeWidgetItem(self.tree, [tr("로컬 브랜치")]),
                "remote": QTreeWidgetItem(self.tree, [tr("원격 브랜치")]),
                "tag": QTreeWidgetItem(self.tree, [tr("태그")]),
            }
            for kind in ("local", "remote"):
                roots[kind].setFlags(roots[kind].flags() | Qt.ItemIsUserCheckable)
            stash_root = QTreeWidgetItem(self.tree, [tr("스태시")])
            for r in sorted(refs, key=lambda x: (x.kind, x.name)):
                if r.kind not in roots:
                    continue
                label = r.name
                if r.is_head:
                    label = "● " + label
                if r.ahead or r.behind:
                    label += f"  (↑{r.ahead} ↓{r.behind})"
                it = QTreeWidgetItem(roots[r.kind], [label])
                it.setData(0, Qt.UserRole, ("ref", r))
                if r.kind in ("local", "remote"):
                    it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
                    checked = self._ref_filter.get(r.full, True)
                    it.setCheckState(0, Qt.Checked if checked else Qt.Unchecked)
            for kind in ("local", "remote"):
                self._update_root_checkstate(roots[kind])
            for ref, subject in stashes:
                it = QTreeWidgetItem(stash_root, [f"{ref}: {subject}"])
                it.setData(0, Qt.UserRole, ("stash", ref))
            extra = []
            # 서브모듈/워크트리는 있을 때만 묶음을 보인다(더블클릭 = 그 폴더를 저장소로 열기)
            if subs:
                sub_root = QTreeWidgetItem(self.tree, [tr("서브모듈")])
                extra.append(sub_root)
                for path, state, sha in subs:
                    it = QTreeWidgetItem(sub_root, [f"{path}  [{state}, {sha}]"])
                    it.setData(0, Qt.UserRole, ("submodule", path))
            if len(wts) > 1:
                wt_root = QTreeWidgetItem(self.tree, [tr("워크트리")])
                extra.append(wt_root)
                for path, branch, _h in wts:
                    here = os.path.normcase(path) == os.path.normcase(os.path.normpath(self.client.workdir))
                    it = QTreeWidgetItem(wt_root, [f"{'● ' if here else ''}{os.path.basename(path)}  [{branch}]"])
                    it.setToolTip(0, path)
                    it.setData(0, Qt.UserRole, ("worktree", path))
            for it in list(roots.values()) + [stash_root] + extra:
                it.setExpanded(it.text(0) not in collapsed)
            if cur_key:
                for i in range(self.tree.topLevelItemCount()):
                    top = self.tree.topLevelItem(i)
                    for j in range(top.childCount()):
                        if (top.text(0), top.child(j).text(0)) == cur_key:
                            self.tree.setCurrentItem(top.child(j))
        finally:
            self.tree.blockSignals(False)
        self.tree.verticalScrollBar().setValue(scroll)
        QTimer.singleShot(0, lambda: self.tree.verticalScrollBar().setValue(scroll))   # 레이아웃이 끝난 뒤 한 번 더

    def _update_root_checkstate(self, root_item: QTreeWidgetItem):
        n = root_item.childCount()
        if n == 0:
            return
        states = {root_item.child(i).checkState(0) for i in range(n)}
        if states == {Qt.Checked}:
            root_item.setCheckState(0, Qt.Checked)
        elif states == {Qt.Unchecked}:
            root_item.setCheckState(0, Qt.Unchecked)
        else:
            root_item.setCheckState(0, Qt.PartiallyChecked)

    def _tree_item_changed(self, item: QTreeWidgetItem, column: int):
        if column != 0 or not self.client:
            return
        self._check_clicked = True   # 체크박스만 누른 클릭은 브랜치 선택으로 치지 않는다
        data = item.data(0, Qt.UserRole)
        if data is None:
            # "로컬 브랜치" / "원격 브랜치" 루트 체크박스: 자식 전체를 한번에 토글
            new_state = item.checkState(0)
            if new_state == Qt.PartiallyChecked:
                return
            self.tree.blockSignals(True)
            try:
                for i in range(item.childCount()):
                    child = item.child(i)
                    child.setCheckState(0, new_state)
                    cdata = child.data(0, Qt.UserRole)
                    if cdata and cdata[0] == "ref":
                        self._ref_filter[cdata[1].full] = (new_state == Qt.Checked)
            finally:
                self.tree.blockSignals(False)
            self._save_ref_filter()
            self._refresh_later()   # 이 시그널을 보낸 항목이 지워지지 않도록 신호가 끝난 뒤에 한다
            return
        kind, payload = data
        if kind == "ref" and payload.kind in ("local", "remote"):
            self._ref_filter[payload.full] = (item.checkState(0) == Qt.Checked)
            self._save_ref_filter()
            self._refresh_later()

    @staticmethod
    def _branch_of(item):
        data = item.data(0, Qt.UserRole) if item is not None else None
        return data[1] if data and data[0] == "ref" and data[1].kind in ("local", "remote") else None

    def _tree_current_changed(self, item, _previous):
        if QApplication.mouseButtons() == Qt.NoButton:   # 마우스 클릭은 _tree_clicked 가 처리한다
            self._tree_branch_selected(item)

    def _tree_clicked(self, item, _column):
        if self._check_clicked:
            return
        ref = self._branch_of(item)
        if ref and ref.full == self._hl_ref:   # 한 번 더 누르면 해제
            self.tree.blockSignals(True)
            self.tree.setCurrentItem(None)
            self.tree.clearSelection()
            self.tree.blockSignals(False)
            self._clear_highlight()
        else:
            self._tree_branch_selected(item)

    def _tree_branch_selected(self, item):
        """브랜치를 고르면 그 브랜치의 마지막 커밋으로 가고 줄기를 강조한다. 다른 항목을 고르면 해제."""
        ref = self._branch_of(item)
        if not ref:
            self._clear_highlight()
            return
        self._hl_ref = ref.full
        self._apply_highlight()
        self._goto_commit(ref.target, QAbstractItemView.PositionAtCenter)

    def _clear_highlight(self):
        """강조만 끈다. 로그의 선택·스크롤은 그대로 둔다."""
        if not self._hl_ref:
            return
        self._hl_ref = ""
        self._apply_highlight()

    def _apply_highlight(self):
        tip = next((r.target for r in self._refs if r.full == self._hl_ref), "")
        commits = [self.log_model.commit_at(i) for i in range(self.log_model.rowCount())]
        self.log_delegate.highlight = mark_branch(commits, tip)
        self.log_view.viewport().update()

    def _hidden_refs(self) -> dict:
        """{저장소 경로 키: [체크 해제한 ref, ...]}. 목록에 없는 ref(새 브랜치 포함)는 체크 상태다."""
        try:
            data = json.loads(str(self.settings.value("hidden_refs", "") or "{}"))
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}

    def _save_ref_filter(self):
        data = self._hidden_refs()
        key = self._pkey(self.client.workdir)
        data[key] = sorted(full for full, shown in self._ref_filter.items() if not shown)
        if not data[key]:
            del data[key]
        self._set("hidden_refs", json.dumps(data, ensure_ascii=False))

    def _show_all_branches(self):
        if self.client:
            self._ref_filter = {}
            self._save_ref_filter()
        self._refresh_later()

    # --------------------------------------------------------- worktree ops
    def _selected_rows(self, view):
        return sorted({i.row() for i in view.selectionModel().selectedRows()})

    def _has_picked(self, paths) -> bool:
        """고른 파일이 있는지. 없으면 단추를 눌러도 아무 일이 없는 까닭을 상태 표시줄에 알린다."""
        if self._need_repo() and not paths:
            self.statusBar().showMessage(tr("파일을 먼저 고르세요."), 4000)
        return bool(self.client and paths)

    def stage_selected(self):
        paths = self.unstaged_model.paths(self._selected_rows(self.unstaged_view))
        if self._has_picked(paths) and self._markers_ok(paths):
            self._do(lambda: self.client.stage(paths))

    def _markers_ok(self, paths) -> bool:
        """충돌 표시가 남은 파일을 올리면 해결된 것으로 처리되어 표시가 그대로 커밋된다. 그 전에 묻는다."""
        left = self._read(lambda: self.client.left_markers(paths))
        return left is not None and (not left or QMessageBox.question(
            self, tr("충돌 해결"), tr("충돌 표시(<<<<<<<)가 남아 있습니다. 그대로 해결된 것으로 할까요?") + "\n\n" + self._names(left),
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes)

    def unstage_selected(self):
        items = [self.staged_model.item_at(r) for r in self._selected_rows(self.staged_view)]
        # 이름 바꾸기는 옛 이름까지 함께 내려야 삭제가 스테이지에 남지 않는다
        paths = [p for fc in items if fc for p in (fc.path, fc.orig_path) if p]
        if not self._has_picked(paths):
            return
        self._do(lambda: self.client.unstage(paths))

    def commit_selected(self, view=None):
        """목록(변경됨 또는 스테이지됨)에서 고른 파일만 바로 커밋한다(메시지를 묻고, 다른 스테이지 파일은 건드리지 않음)."""
        if not self.client:
            return
        view = view or self.unstaged_view
        rows = self._selected_rows(view)
        paths = view.model().paths(rows)
        if not paths:
            return
        # 이름 바꾸기는 옛 이름도 함께 커밋해야 삭제가 남지 않는다
        olds = [fc.orig_path for fc in map(view.model().item_at, rows) if fc and fc.orig_path]
        if self._read(lambda: (self.client.check_commit_paths(paths + olds),)) is None or not self._markers_ok(paths):
            return
        if view is self.staged_view:
            partial = [p for p in paths if p in set(self.unstaged_model.paths(range(self.unstaged_model.rowCount())))]
            if partial and QMessageBox.question(
                    self, tr("선택한 파일 커밋"),
                    tr("다음 파일은 스테이지하지 않은 변경도 있습니다. 여기서 커밋하면 그 변경까지 모두 들어갑니다.\n"
                       "스테이지한 부분만 커밋하려면 아래의 '커밋' 버튼을 쓰세요. 그래도 계속할까요?")
                    + "\n\n" + self._names(partial), QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                return
        if self._ask_message(tr("선택한 파일 커밋"), tr(f"커밋 메시지 (파일 {len(paths)}개):\n") + "\n".join(paths[:8]) +
                             ("\n…" if len(paths) > 8 else ""), self.commit_msg.toPlainText(),
                             lambda msg: self._do(lambda: self.client.commit_paths(msg, paths + olds), tr("커밋"))):
            self.commit_msg.clear()

    def _ask_message(self, title, label, text, commit) -> bool:
        """메시지를 묻고 commit(메시지)를 부른다. 실패하면(훅이 거부 등) 쓴 글 그대로 창을 다시 연다."""
        while True:
            text, ok = QInputDialog.getMultiLineText(self, title, label, text)
            if not ok or not text.strip():
                return False
            if commit(text.strip()):
                return True

    @staticmethod
    def _names(paths) -> str:
        """확인 창에 넣을 파일 목록. 많으면 앞의 20개만 보여 준다(창이 화면을 넘으면 버튼을 못 누른다)."""
        more = len(paths) - 20
        return "\n".join(paths[:20]) + ("\n" + tr(f"… 외 {more}개") if more > 0 else "")

    def _loss_note(self, paths):
        """(확인 창에 덧붙일 말, 영구히 지워질 새 파일). 알아내지 못하면 None — 모른 채 지우지 않는다."""
        client = self.client

        def read():      # 큰 폴더(node_modules 등)는 훑는 데 오래 걸린다
            new, ignored = client.files_to_delete(paths)
            return new, ignored, client.nested_repos(new)
        found = self._read(read, tr("지울 파일 확인 중"))
        if found is None:
            return None
        new, ignored, repos = found
        text = ""
        if repos:
            text += "\n\n" + tr("안에 다른 Git 저장소가 있습니다. 그 저장소의 커밋 이력까지 사라집니다:") + "\n" + self._names(repos)
        if new:
            text += "\n\n" + tr("새 파일은 영구 삭제되어 되살릴 수 없습니다:") + "\n" + self._names(new)
        if ignored:
            text += "\n\n" + tr(".gitignore 로 무시하던 파일도 함께 지워집니다:") + "\n" + self._names(ignored)
        return text, new

    def _really_delete(self, names) -> bool:
        """파일이 디스크에서 지워지기 직전에 한 번 더 묻는다. 기본 버튼은 "아니오"."""
        return QMessageBox.question(
            self, tr("정말 삭제"),
            tr(f"정말 삭제할까요? {len(names)}개 항목이 디스크에서 영구히 지워지며 되살릴 수 없습니다.")
            + "\n\n" + self._names(names), QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes

    def discard_selected(self):
        paths = self.unstaged_model.paths(self._selected_rows(self.unstaged_view))
        loss = self._loss_note(paths) if self._has_picked(paths) else None
        if loss is None:
            return
        note, new = loss
        if QMessageBox.question(self, tr("되돌리기"),
                                tr("선택한 파일의 변경을 버립니다. 계속할까요?\n\n") + self._names(paths)
                                + note, QMessageBox.Yes | QMessageBox.No, QMessageBox.No
                                ) != QMessageBox.Yes:
            return
        if new and not self._really_delete(new):
            return
        self._do(lambda: self.client.discard(paths))

    def _file_double_clicked(self, index):
        view = self.sender()
        fc = view.model().item_at(index.row())
        if fc and fc.conflicted:
            self._resolve_conflict(fc.path)
            return
        if view is self.unstaged_view:
            self.stage_selected()
        else:
            self.unstage_selected()

    def _resolve_first_conflict(self):
        paths = self.client and self._read(self.client.unmerged)
        if paths:
            self._resolve_conflict(paths[0])

    def _resolve_conflict(self, path):
        client = self.client

        def text(name=None):
            return client.conflict_versions(path, name), client.conflict_text(path, name)

        def read():
            stages = client.conflict_stages(path)
            deleted, sides = not {"2", "3"} <= stages, client.conflict_sides(path)
            if deleted or client.is_binary_file(path):   # 합쳐서 고칠 수 없으니 어느 쪽을 쓸지 고른다
                return (path, deleted, sides, stages, client.is_utf16_conflict(path)), None
            return None, (sides, client.conflict_encodings(path), *text())

        got = self._read(read)
        if got is None:
            return
        choose, edit = got
        if choose:
            self._choose_side(*choose)
            return
        sides, enc, versions, merged = edit
        dlg = ConflictResolveDialog(self, path, versions["base"], versions["ours"], versions["theirs"], merged, sides,
                                    dict(enc, reload=lambda name: self._read(lambda: text(name))))
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        content = dlg.resolved_text()      # 창의 글은 화면 스레드에서 읽는다
        if re.search(r"^(<{7}|>{7})( |$)", content, re.M) and QMessageBox.question(
                self, tr("충돌 해결"), tr("충돌 표시(<<<<<<<)가 남아 있습니다. 그대로 해결된 것으로 할까요?"),
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        save = dlg.save_encoding()
        self._do(lambda: self.client.resolve_conflict(path, content, save))

    def _choose_side(self, path, deleted: bool, sides: tuple, stages: set, utf16: bool):
        """바이너리이거나 한쪽에서 지운 파일: 어느 쪽을 쓸지만 고른다(지운 쪽을 고르면 파일을 지운다)."""
        ours_name, theirs_name = sides
        ours_name += "" if "2" in stages else tr(" — 지움")
        theirs_name += "" if "3" in stages else tr(" — 지움")
        box = QMessageBox(self)
        box.setWindowTitle(tr("충돌 해결"))
        box.setIcon(QMessageBox.Question)
        box.setText(tr(f"한쪽에서 지운 파일입니다. 어느 쪽을 쓸까요?\n{path}") if deleted
                    else tr(f"바이너리 파일입니다. 어느 쪽 파일을 쓸까요?\n{path}"))
        box.setInformativeText(f"① {ours_name}\n② {theirs_name}" + (
            "\n\n" + tr("UTF-16 글 파일이라 git 이 바이너리로 봅니다. 줄 단위로 합칠 수 없으니 한쪽을 고르세요.") if utf16 else ""))
        ours = box.addButton(amp(f"① {ours_name}"), QMessageBox.AcceptRole)
        theirs = box.addButton(amp(f"② {theirs_name}"), QMessageBox.ActionRole)
        box.addButton(tr("취소"), QMessageBox.RejectRole)
        box.exec()
        side = {ours: "ours", theirs: "theirs"}.get(box.clickedButton())
        if side:
            self._do(lambda: self.client.take_side(path, side))

    def _show_wt_diff(self, view):
        rows = self._selected_rows(view)
        if not rows:
            return
        model = view.model()
        fc = model.item_at(rows[0])
        if not fc:
            return
        staged = view is self.staged_view
        orig = fc.orig_path if staged and fc.index_status == "R" else None
        client = self.client
        self._diff_request += 1
        request = self._diff_request
        def read():
            text = client.diff(fc.path, staged=staged, conflicted=fc.conflicted, orig_path=orig)
            return text, None if fc.conflicted else self._encoding_info(client, fc.path, staged=staged,
                                                                        orig_path=fc.orig_path)
        ok, res = run_blocking(self, read, tr("변경 내용 읽는 중"))
        if request != self._diff_request or client is not self.client:    # 그사이 다른 파일·저장소를 골랐다
            return
        text, info = res if ok else (res, None)
        # 이름을 바꾼 파일의 헝크를 따로 내리면 이름 변경까지 풀린다. 충돌 화면처럼 보기만 한다
        self.diff_panel.show_text(text, path=None if fc.conflicted or orig else fc.path, staged=staged)
        self._wt_diff = (view, fc.path)     # 새로고침 뒤에 같은 파일을 다시 보여 준다
        self._note_encoding(fc.path, lambda: self._show_wt_diff(view), info)

    def _hunk_action(self, action: str, path: str, patch: str):
        if not self.client:
            return
        if action == "discard" and QMessageBox.question(
                self, tr("헝크 되돌리기"),
                tr(f"'{path}'의 선택한 헝크 변경을 버립니다. 계속할까요?"),
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        client = self.client
        flags = {"stage": {"cached": True}, "unstage": {"cached": True, "reverse": True},
                 "discard": {"reverse": True}}[action]
        ok, msg = run_blocking(self, lambda: client.apply_patch(patch, path=path, **flags), tr("헝크 적용 중"))
        if not ok:
            show_message(self, tr("헝크 적용 실패"), msg)
        self.refresh()

    def _file_menu(self, view, pos):
        rows = self._selected_rows(view)
        if not rows or not self.client:
            return
        fc = view.model().item_at(rows[0])
        if not fc:
            return
        menu = QMenu(self)
        paths = view.model().paths(rows)   # 고른 파일 전부(복사·열기·삭제·무시는 이 목록에 적용)
        # 작업 트리 목록(변경됨/스테이지됨)에서는 기본 동작을 맨 위에 둔다. 선택한 파일 전부에 적용된다.
        if view is self.unstaged_view:
            menu.addAction(tr("스테이지에 올리기  (Ctrl+T)"), self.stage_selected)
            menu.addAction(tr("이 파일만 커밋…"), lambda *_: self.commit_selected(self.unstaged_view))
            menu.addAction(tr("되돌리기(변경 버림)…"), self.discard_selected)
            menu.addAction(tr("삭제(디스크에서 지움)…"), lambda *_: self._delete_files(paths))
            # 추적 중인 파일은 .gitignore 에 넣어도 계속 추적되므로, 추적 안 하는 새 파일(?)에만 켠다.
            untracked = all(fc2.work_status == "?" for fc2 in
                            (view.model().item_at(r) for r in rows) if fc2)
            ign = menu.addMenu(tr("무시(.gitignore)") if untracked else tr("무시(.gitignore) — 추적 중인 파일은 불가"))
            ign.setEnabled(untracked)
            if untracked:
                self._fill_ignore_menu(ign, paths)
            menu.addSeparator()
        elif view is self.staged_view:
            menu.addAction(tr("언스테이지(스테이지에서 내리기)  (Ctrl+U)"), self.unstage_selected)
            menu.addAction(tr("이 파일만 커밋…"), lambda *_: self.commit_selected(self.staged_view))
            menu.addSeparator()
        if fc.conflicted:
            menu.addAction(tr("충돌 해결…"), lambda: self._resolve_conflict(fc.path))
            menu.addSeparator()
        menu.addAction("Blame", lambda: self._show_blame(fc.path))
        menu.addAction(tr("파일 히스토리(로그)"), lambda: self._show_file_log(fc.path))
        menu.addSeparator()
        menu.addAction(tr("파일 열기"), lambda *_: self._open_files(paths))
        menu.addAction(tr("폴더에서 보기"), lambda *_: self._reveal_file(paths[0]))
        menu.addAction(tr("경로 복사"), lambda *_: self._copy_text(
            "\n".join(os.path.normpath(os.path.join(self.client.workdir, p)) for p in paths)))
        menu.addAction(tr("상대 경로 복사"), lambda *_: self._copy_text("\n".join(paths)))
        menu.addAction(tr("이름 복사"), lambda *_: self._copy_text(
            "\n".join(os.path.basename(p.rstrip("/")) for p in paths)))
        menu.exec(view.viewport().mapToGlobal(pos))
        menu.deleteLater()

    def _copy_text(self, text: str):
        QApplication.clipboard().setText(text)
        self.statusBar().showMessage(tr(f"복사했습니다: {text.splitlines()[0] if text else ''}"), 4000)

    def _open_files(self, paths):
        """파일을 연결된 기본 프로그램으로 연다(윈도우·맥·리눅스 공통)."""
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        for p in paths:
            full = os.path.join(self.client.workdir, p)
            if not os.path.lexists(full):       # 지운 파일이나 옛 커밋에만 있는 파일
                self.statusBar().showMessage(tr(f"작업 폴더에 없는 파일입니다: {p}"), 5000)
                continue
            QDesktopServices.openUrl(QUrl.fromLocalFile(full))

    def _reveal_file(self, path: str):
        """파일 관리자에서 그 파일이 든 폴더를 연다(윈도우·맥은 파일을 골라 줌)."""
        import subprocess
        full = os.path.normpath(os.path.join(self.client.workdir, path))
        try:
            if sys.platform == "win32" and os.path.exists(full):
                subprocess.Popen(["explorer", "/select,", full])
                return
            if sys.platform == "darwin" and os.path.exists(full):
                subprocess.Popen(["open", "-R", full])
                return
        except OSError:
            pass
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(full) if os.path.exists(full) else self.client.workdir))

    def _delete_files(self, paths):
        loss = self._loss_note(paths) if paths else None
        if loss is None:
            return
        if QMessageBox.question(self, tr("삭제"),
                                tr("선택한 파일을 디스크에서 지웁니다. 되돌릴 수 없습니다. 계속할까요?\n\n") +
                                self._names(paths) + loss[0], QMessageBox.Yes | QMessageBox.No,
                                QMessageBox.No) != QMessageBox.Yes:
            return
        if not self._really_delete(paths):
            return
        self._do(lambda: self.client.delete_files(paths), tr("삭제"))

    def _fill_ignore_menu(self, menu, paths):
        """무시 하위 메뉴: 이 파일 / 확장자 / 폴더. 고른 항목을 .gitignore 에 덧붙인다."""
        p0 = paths[0].rstrip("/")
        ext = os.path.splitext(p0)[1]
        folder = os.path.dirname(p0)
        choices = [(tr(f"이 파일 무시: {p0}"), ["/" + ignore_pattern(q.rstrip("/")) + ("/" if q.endswith("/") else "") for q in paths])]
        if ext:
            choices.append((tr(f"확장자 무시: *{ext}"), ["*" + ignore_pattern(ext)]))
        if folder:
            choices.append((tr(f"폴더 무시: {folder}/"), ["/" + ignore_pattern(folder) + "/"]))
        for label, pats in choices:
            menu.addAction(amp(label), lambda *_, pats=pats: self._ignore(pats))

    def _ignore(self, patterns):
        try:
            added = self.client.ignore(patterns)
        except (GitError, OSError) as e:
            show_message(self, tr("오류"), error_text(e))
            return
        self.statusBar().showMessage(
            tr(f".gitignore 에 추가: {', '.join(added)}") if added else tr("이미 .gitignore 에 있습니다"), 5000)
        self.refresh()

    def _show_blame(self, path):
        ok, text = run_blocking(self, lambda: self.client.blame(path), f"Blame — {path}")
        if not ok:
            show_message(self, tr("Blame 실패"), text)
            return
        TextDialog(self, f"Blame — {path}", text or tr("(내용 없음, 추적되지 않는 파일일 수 있습니다)")).exec()

    def _show_reflog(self):
        if not self.client:
            return
        ok, text = run_blocking(self, self.client.reflog, "Reflog")
        if not ok:
            show_message(self, tr("Reflog 실패"), text)
            return
        TextDialog(self, "Reflog", text or tr("(이력 없음)")).exec()

    def _show_file_log(self, path):
        ok, text = run_blocking(self, lambda: self.client.file_log(path), tr(f"파일 히스토리 — {path}"))
        if not ok:
            show_message(self, tr("파일 히스토리 실패"), text)
            return
        TextDialog(self, tr(f"파일 히스토리 — {path}"), text or tr("(이력 없음)")).exec()

    def _to_commit_box(self):
        """커밋 메시지 칸으로 간다. 그래프에서 커밋을 보고 있으면 이 칸이 가려져 있으므로 스테이징 화면으로 바꾼다."""
        top = self.log_model.commit_at(0)
        if top and not top.hash:
            self.log_view.selectRow(0)          # '작업 트리' 행
        else:
            self.log_view.clearSelection()      # 같은 커밋을 다시 눌러도 커밋 화면으로 돌아가게
            self._current_commit = None
            self.right_stack.setCurrentWidget(self.worktree_page)
        self.commit_msg.setFocus()

    def _amend_toggled(self, on):
        if not self.client:
            return
        text = self.commit_msg.toPlainText().strip()
        if on == bool(text):
            return
        last = self._read(self.client.last_commit_message) if self._head else ""
        if on:
            self.commit_msg.setPlainText(last or "")
        elif text == (last or "").strip():
            self.commit_msg.clear()     # 자동으로 채운 앞 커밋의 메시지가 새 커밋에 쓰이지 않게

    def do_commit(self):
        if not self._need_repo():
            return
        msg = self.commit_msg.toPlainText().strip()
        if not msg:
            QMessageBox.information(self, tr("안내"), tr("커밋 메시지를 입력하세요."))
            return
        amend = self.amend_cb.isChecked()
        if not self.staged_model.rowCount() and not amend:
            QMessageBox.information(self, tr("안내"), tr("스테이지된 변경이 없습니다."))
            return
        ok, err = run_blocking(self, lambda: self.client.commit(msg, amend=amend), tr("커밋"))
        if not ok:
            show_message(self, tr("커밋 실패"), err)
            return
        self.commit_msg.clear()
        self.amend_cb.setChecked(False)
        self.refresh()

    def _do(self, fn, label: str = tr("작업 진행 중")) -> bool:
        """git 작업 fn 을 백그라운드로 돌리고 끝날 때까지 기다린다. 0.3초가 넘으면 진행 팝업
        (진행 막대 · 경과 시간 · 지금 실행 중인 git 명령)을 띄운다. 끝나면 새로고침."""
        ok, msg = run_blocking(self, fn, label)
        if not ok:
            show_message(self, tr("git 오류"), msg)
        self.refresh()
        self._show_notice()
        return ok

    def _read(self, fn, label: str = tr("저장소 읽는 중")):
        """화면을 멈추지 않고 git 정보를 읽는다. 실패하면 알리고 None."""
        ok, res = run_blocking(self, fn, label)
        if not ok:
            show_message(self, tr("git 오류"), res)
            return None
        return res

    def _show_notice(self):
        if self.client and self.client.notice:
            notice, self.client.notice = self.client.notice, ""
            show_message(self, "GitGui", notice, "information")

    # --------------------------------------------------------- 진행 중 작업 배너
    def _op_continue(self):
        self._do(lambda: self.client.operation_continue(self._current_op))

    def _op_skip(self):
        if QMessageBox.question(
                self, tr("건너뛰기"),
                tr("지금 적용하던 커밋을 버리고 다음으로 넘어갑니다. 그 커밋의 변경과 해결하던 내용은 결과에서 빠집니다. 계속할까요?"),
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        self._do(lambda: self.client.operation_skip(self._current_op))

    def _op_abort(self):
        if QMessageBox.question(self, tr("중단"), tr(f"{self._current_op} 을(를) 중단할까요?") + "\n\n"
                                + tr("지금까지 충돌을 해결하며 고친 내용은 사라집니다."),
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        self._do(lambda: self.client.operation_abort(self._current_op))

    # ------------------------------------------------------------ network
    def _async(self, fn, label, on_ok=None, on_cancel=None):
        """fn(on_progress=...) 을 백그라운드로 돌리며 진행 상황 창을 띄운다.
        on_ok: 성공했을 때 UI 스레드에서 이어서 할 일(예: 클론한 저장소 열기). on_cancel: 취소됐을 때 이어서 할 일."""
        self.status_label.setText(f"{label}…")
        # 모달: 작업 중에 저장소 바꾸기·체크아웃·되돌리기·종료가 끼어들지 못하게
        # 취소: 받기·보내기는 바로 끊는다. Pull 의 합치기는 끝난 뒤 전 상태로 되돌린다(gitclient.pull).
        GitClient.reset_cancel()
        dlg = ProgressDialog(self, label, modal=True, cancelable=True)
        dlg.canceled.connect(lambda: threading.Thread(target=GitClient.cancel_streaming, daemon=True).start())
        dlg.show()
        self._progress_dlg = dlg   # GC 로 바로 사라지지 않게 붙잡아 둠

        def _done(ok, msg):
            dlg.finish()
            self._progress_dlg = None
            self._async_done(ok, msg, label)
            if ok and on_ok:
                on_ok()
            elif not ok and on_cancel and msg == str(Cancelled()):
                on_cancel()

        run_async(self, fn, on_done=_done, on_progress=dlg.update_line)

    def _async_done(self, ok, msg, label):
        if not ok and msg == str(Cancelled()):
            self.statusBar().showMessage(tr(f"{label}: 취소했습니다"), 5000)
        elif not ok:
            show_message(self, tr(f"{label} 실패"), msg)
        elif msg.strip():
            self.statusBar().showMessage(f"{label}: {msg.strip().splitlines()[-1]}", 5000)
        self.refresh()
        self._show_notice()

    def do_fetch(self):
        if self.client:
            self._async(lambda on_progress=None: self.client.fetch(on_progress=on_progress), "Fetch")

    def _pull_mode(self) -> str:
        """Pull 선택 창에서 마지막으로 고른 방식(처음에는 리베이스). Sync 도 이 값을 쓴다."""
        last = self.settings.value("pull_mode", "")
        return last if last in self.client.PULL_MODES else "rebase"

    def do_pull(self, mode=""):
        """mode 가 없으면(Pull 버튼) 방식을 고르게 하고, 있으면(펼침 메뉴) 확인만 받는다."""
        if not self.client:
            return
        if mode not in self.client.PULL_MODES:      # 버튼의 triggered 신호가 넘기는 False 도 여기로
            modes = list(self.client.PULL_MODES)
            labels = [tr("리베이스 — 내 커밋을 원격 커밋 뒤에 다시 쌓기"),
                      tr("머지 — 원격 변경을 합치기(갈라졌으면 머지 커밋)"),
                      tr("fast-forward only — 갈라졌으면 받지 않고 멈추기")]
            last = self._pull_mode()
            choice, ok = QInputDialog.getItem(self, "Pull", tr("Pull 방식:"), labels, modes.index(last), False)
            if not ok:
                return
            mode = modes[labels.index(choice)]
            self._set("pull_mode", mode)
        elif QMessageBox.question(self, "Pull", tr("정말 Pull 하시겠습니까?")) != QMessageBox.Yes:
            return
        self._async(lambda on_progress=None:
                    self.client.pull(mode, on_progress=on_progress), "Pull")

    def do_push(self):
        if not self.client:
            return
        client = self.client
        info = self._read(lambda: (client.need_remote(), client.status(), client.push_target(), client.default_remote()))
        if info is None:
            return
        _none, st, target, remote = info
        if not st.upstream or target is None:
            if st.branch == "(detached)":
                QMessageBox.information(self, "Push", tr("분리된 HEAD 는 Push 할 수 없습니다. 브랜치를 만든 뒤 Push 하세요."))
                return
            why = tr(f"업스트림({st.upstream})과 브랜치 이름이 다릅니다.") if st.upstream else tr("업스트림이 없습니다.")
            name, ok = QInputDialog.getText(self, "Push", why + " " + tr("푸시할 원격 브랜치 이름:"),
                                            text=st.branch)
            name = name.strip()
            if not ok or not name:
                return
            if QMessageBox.question(
                    self, "Push", tr(f"정말 Push 하시겠습니까?\n({st.branch} → {remote}/{name})")) != QMessageBox.Yes:
                return
            self._async(lambda on_progress=None:
                        self.client.push(set_upstream_branch=name, remote=remote, on_progress=on_progress), "Push",
                        on_cancel=self._after_push_cancel)
        else:
            if QMessageBox.question(
                    self, "Push", tr(f"정말 Push 하시겠습니까?\n({st.branch})")) != QMessageBox.Yes:
                return
            self._async(lambda on_progress=None: self.client.push(on_progress=on_progress), "Push",
                        on_cancel=self._after_push_cancel)

    def do_sync(self):
        """Sync = Pull 후 Push 를 한 번에(백그라운드 한 작업으로)."""
        if not self.client:
            return
        client = self.client      # Pull 과 Push 가 같은 저장소에서 돌게
        info = self._read(lambda: (client.status(), client.push_target()))
        if info is None:
            return
        st, target = info
        if not st.upstream:
            QMessageBox.information(self, "Sync", tr("업스트림이 없어 Sync 할 수 없습니다. 먼저 Push 로 업스트림을 정하세요."))
            return
        if target is None:     # Pull 만 되고 Push 에서 멈추지 않게 먼저 알린다
            QMessageBox.information(self, "Sync", tr("올릴 원격 브랜치가 정해지지 않았습니다. Push 버튼으로 원격 브랜치 이름을 정하세요."))
            return
        if QMessageBox.question(self, "Sync", tr(f"Pull 후 Push 합니다. 계속할까요?\n({st.branch} ↔ {st.upstream})")) != QMessageBox.Yes:
            return

        mode = self._pull_mode()     # 설정은 화면 스레드에서 읽는다

        def run(on_progress=None):
            out = client.pull(mode, on_progress=on_progress)
            return (out or "") + (client.push(on_progress=on_progress) or "")
        self._async(run, "Sync", on_cancel=lambda: self._after_push_cancel(sync=True))

    def do_force_push(self):
        if not self.client:
            return
        client = self.client
        info = self._read(lambda: (client.status(), client.push_target()))
        if info is None:
            return
        st, target = info
        if target is None:
            QMessageBox.information(self, tr("강제 Push"), tr("올릴 원격 브랜치가 정해지지 않았습니다. Push 버튼으로 원격 브랜치 이름을 정하세요."))
            return
        if QMessageBox.warning(
                self, tr("강제 Push"),
                tr(f"원격 '{st.upstream or st.branch}' 을(를) 로컬 '{st.branch}' 로 덮어씁니다.\n"
                "(--force-with-lease: 그 사이 다른 사람이 올린 커밋이 있으면 거부됨)\n\n계속할까요?")
                + ("\n\n" + tr(f"주의: 원격에만 있는 커밋 {st.behind}개가 사라집니다.") if st.behind else ""),
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        self._async(lambda on_progress=None: self.client.push(force=True, on_progress=on_progress), tr("강제 Push"),
                    on_cancel=self._after_push_cancel)

    def _after_push_cancel(self, sync=False):
        """취소를 눌렀을 때 이미 원격에 올라갔는지 확인한다. 올라갔으면 되돌릴지 묻는다. Sync 면 Pull 한 것도 되돌린다."""
        client = self.client
        if not client.undo_info("pending"):     # Sync 의 Pull 단계에서 취소했다(이미 되돌렸다)
            return
        landed = []

        def check(on_progress=None):
            time.sleep(1)       # 끊기 직전에 다 보냈으면 서버가 잠시 뒤에 반영한다
            landed.append(client.push_landed())
            return ""

        def undo_pull():
            if sync and client.undo_info("pull"):
                self._do(client.undo_pull, tr("마지막 Pull 취소"))

        def checked():
            if not landed[0]:
                undo_pull()
                self.statusBar().showMessage(tr("취소했습니다. 원격은 바뀌지 않았습니다."), 5000)
            else:
                self._undo_push(tr("취소하기 전에 이미 원격에 올라갔습니다.") + "\n", on_ok=undo_pull)
        self._async(check, tr("원격에 올라갔는지 확인 중"), on_ok=checked)

    def _undo_push(self, why="", on_ok=None):
        rec = self.client and self.client.undo_info("push")
        title = tr("마지막 Push 취소")
        if not rec:
            QMessageBox.information(self, title, tr("취소할 Push 가 없습니다. 앱을 켠 뒤 이 저장소에서 마지막으로 한 Push 만 취소할 수 있습니다."))
            return
        name = rec["remote"] + "/" + rec["ref"].replace("refs/heads/", "", 1)
        what = tr(f"원격 '{name}' 을(를) Push 전({rec['before'][:9]})으로 되돌립니다.") if rec["before"] else \
            tr(f"Push 로 새로 만든 원격 브랜치 '{name}' 을(를) 지웁니다.")
        if QMessageBox.warning(
                self, title, (why or "") + what + "\n" + tr("내 커밋은 로컬에 그대로 남습니다.\n"
                "그 사이 받아 간 사람이 있으면 그 사람의 기록과 어긋납니다. 계속할까요?"),
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        client = self.client
        self._async(lambda on_progress=None: client.undo_push(on_progress=on_progress), title, on_ok=on_ok)

    def _undo_pull(self):
        rec = self.client and self.client.undo_info("pull")
        title = tr("마지막 Pull 취소")
        if not rec:
            QMessageBox.information(self, title, tr("취소할 Pull 이 없습니다. 앱을 켠 뒤 이 저장소에서 마지막으로 한 Pull 만 취소할 수 있습니다."))
            return
        if QMessageBox.question(
                self, title, tr(f"'{rec['branch'].replace('refs/heads/', '', 1)}' 브랜치를 Pull 전({rec['before'][:9]})으로 되돌립니다.\n"
                "커밋하지 않은 변경은 그대로 남습니다. 계속할까요?"),
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
            self._do(self.client.undo_pull, title)

    def _manage_remotes(self):
        if not self.client:
            return
        RemoteManagerDialog(self, self.client).exec()
        self.refresh()

    def _edit_gitignore(self):
        if not self.client:
            return
        self._edit_file(os.path.join(self.client.workdir, ".gitignore"), tr(".gitignore 편집"))

    def _edit_file(self, path: str, title: str):
        """글 파일 하나를 고친다. 저장에 실패하면 고친 글 그대로 창을 다시 연다(입력한 내용이 사라지지 않게)."""
        try:
            text = read_text_file(path)
        except OSError as e:
            show_message(self, tr("오류"), error_text(e))
            return
        while True:
            dlg = GitignoreDialog(self, text, title)
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            text = dlg.text()
            try:
                save_text_file(path, text)
                break
            except (GitError, OSError) as e:
                show_message(self, tr("오류"), error_text(e))
        self.refresh()

    # ------------------------------------------------------------- stash
    def stash_save(self):
        if not self.client:
            return
        msg, ok = QInputDialog.getText(self, tr("스태시 저장"), tr("설명(선택):"))
        if not ok:
            return
        self._do(lambda: self.client.stash_push(msg))

    # -------------------------------------------------------- tree actions
    def _tree_double_clicked(self, item):
        data = item.data(0, Qt.UserRole)
        if not data:
            return
        kind, payload = data
        if kind == "ref":
            self._checkout_branch(payload.name, payload.kind)
        elif kind == "submodule":
            self._open_submodule(payload)
        elif kind == "worktree":
            self.open_repo(payload)

    def _open_submodule(self, rel_path: str):
        full = os.path.join(self.client.workdir, rel_path)
        top = self._read(lambda: GitClient.find_repo(full) or "")
        if not top or os.path.normcase(top) == \
                os.path.normcase(self.client.workdir):
            if QMessageBox.question(self, tr("서브모듈"), tr(f"'{rel_path}' 가 아직 초기화되지 않았습니다. "
                                    "초기화/업데이트할까요?")) != QMessageBox.Yes:
                return
            if not self._do(self.client.submodule_update):
                return
        self.open_repo(full)

    def _checkout_branch(self, name: str, kind: str):
        """브랜치 체크아웃 공용 핸들러(브랜치 트리 더블클릭/우클릭, 그래프 행 더블클릭).
        원격 브랜치는 같은 이름 로컬 브랜치가 있으면 그걸, 없으면 트래킹 브랜치를 만든다."""
        client = self.client
        got = self._read(lambda: (client.split_remote(name)[1], client.refs())) if kind == "remote" else (name, [])
        if got is None:
            return
        local, refs = got
        if self._ref_filter.pop(f"refs/heads/{local}", None) is not None:
            self._save_ref_filter()     # 그래프에서 숨긴 브랜치를 체크아웃하면 현재 위치가 보여야 한다
        if kind == "local":
            self._do(lambda: self.client.checkout(name))
        elif kind == "remote":
            if any(r.kind == "local" and r.name == local for r in refs):
                self._do(lambda: self.client.checkout(local))
            else:
                self._do(lambda: self.client.checkout_new(local, f"refs/remotes/{name}"))

    def _log_double_clicked(self, index):
        c = self.log_model.commit_at(index.row())
        if c and c.hash:   # 맨 위 "작업 트리" 가상 행은 제외
            self._checkout_at(c)

    def _checkout_at(self, c: Commit):
        """커밋 체크아웃 공용 핸들러(그래프 행 더블클릭, 커밋 우클릭 "체크아웃…").
        현재 위치든 아니든 창을 띄워 그 커밋의 기존 브랜치로 이동할지, 이름을
        받아 그 커밋에서 새 브랜치를 만들어 이동할지 고르게 한다
        (분리된 HEAD 로는 보내지 않는다)."""
        if not self.client:
            return
        refs = _parse_refs(c.refs)
        here = {name for name, kind in refs if kind in ("head", "local")}
        branches = []
        for name, kind in refs:
            if kind == "head" and name != "HEAD":
                branches.append((name, "local", True))
            elif kind == "local":
                branches.append((name, "local", False))
            elif kind == "remote" and not name.endswith("/HEAD") \
                    and name.split("/", 1)[-1] not in here:
                # 같은 이름 로컬 브랜치가 이 행에 있으면 체크아웃 결과가 같으므로 원격은 생략
                # (그래프 "+N개 더" 도 같은 기준으로 센다: widgets.GraphDelegate.paint)
                branches.append((name, "remote", False))
        dlg = CheckoutDialog(self, c.short, c.subject, branches)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        choice = dlg.result_choice()
        if choice[0] == "new":
            self._do(lambda: self.client.checkout_new(choice[1], c.hash))
        elif any(n == choice[1] and cur for n, _k, cur in branches):
            self.statusBar().showMessage(tr(f"이미 '{choice[1]}' 브랜치에 있습니다"), 3000)
        else:
            self._checkout_branch(choice[1], choice[2])

    def _tree_menu(self, pos):
        item = self.tree.itemAt(pos)
        if not item or not self.client:
            return
        data = item.data(0, Qt.UserRole)
        if not data:
            return
        kind, payload = data
        menu = QMenu(self)
        if kind == "ref":
            r = payload
            if r.kind in ("local", "remote"):
                menu.addAction(tr("체크아웃"), lambda: self._checkout_branch(r.name, r.kind))
                ref = ref_arg(r, self._refs)
                menu.addAction(tr("현재 브랜치에 머지…"), lambda: self._merge_ref(ref, tr(f"'{r.name}' 브랜치")))
                menu.addAction(tr("현재 브랜치를 여기로 리베이스"),
                               lambda: self._rebase_onto(ref, r.name))
            if r.kind == "local":
                menu.addSeparator()
                menu.addAction(tr("이름 변경…"), lambda: self._rename_branch(r.name))
                menu.addAction(tr("브랜치 삭제…"), lambda: self._delete_branch(r.name))
            elif r.kind == "remote" and not r.name.endswith("/HEAD"):
                menu.addSeparator()
                menu.addAction(tr("원격 브랜치 삭제…"), lambda: self._delete_branch(r.name, "remote"))
            if r.kind == "tag":
                menu.addAction(tr("체크아웃(detached)"), lambda: self._do(lambda: self.client.checkout(r.full)))
        elif kind == "stash":
            menu.addAction(tr("적용(apply)"), lambda: self._stash_action("apply", payload))
            menu.addAction(tr("적용 후 삭제(pop)"), lambda: self._stash_action("pop", payload))
            menu.addAction(tr("삭제(drop)"), lambda: self._stash_action("drop", payload))
        elif kind == "submodule":
            menu.addAction(tr("서브모듈 열기"), lambda: self._open_submodule(payload))
            menu.addAction(tr("모든 서브모듈 초기화/업데이트"), self._update_submodules)
        elif kind == "worktree":
            menu.addAction(tr("이 워크트리 열기"), lambda: self.open_repo(payload))
            menu.addAction(tr("워크트리 제거…"), self._remove_worktree)
        if not menu.isEmpty():
            menu.exec(self.tree.viewport().mapToGlobal(pos))
            menu.deleteLater()

    def _rename_branch(self, old):
        new, ok = QInputDialog.getText(self, tr("브랜치 이름 변경"), tr("새 이름:"), text=old)
        new = new.strip()
        if ok and new and new != old:
            self._do(lambda: self.client.rename_branch(old, new))

    def _delete_branch(self, name, kind="local"):
        """브랜치 삭제 공용 핸들러(브랜치 트리 우클릭, 그래프 행 우클릭, 브랜치 메뉴).
        로컬 브랜치는 로컬만 지울지, 짝이 되는 원격(origin) 브랜치까지 지울지 묻는다."""
        if not self.client:
            return
        if kind == "remote":
            self._delete_remote_ref(name)
            return
        refs = self._read(self.client.refs) or []
        me = next((r for r in refs if r.kind == "local" and r.name == name), None)
        if me is None:
            return
        if me.is_head:
            QMessageBox.information(self, tr("브랜치 삭제"),
                                    tr(f"'{name}' 은(는) 지금 체크아웃된 브랜치라 삭제할 수 없습니다.\n"
                                    "다른 브랜치로 체크아웃한 뒤 삭제하세요."))
            return
        remotes = {r.name for r in refs if r.kind == "remote"}
        up = self._read(lambda: self.client.split_remote(me.upstream)) if me.upstream in remotes else None
        # 짝 원격 브랜치: 업스트림이 있으면 그것, 없으면 같은 이름의 origin/브랜치
        # 업스트림이 다른 이름이면(origin/main 에서 만든 브랜치) 짝이 아니다. 같이 지우자고 권하면 안 된다.
        remote = me.upstream if up and up[1] == name else \
            (f"origin/{name}" if f"origin/{name}" in remotes else "")

        box = QMessageBox(self)
        box.setWindowTitle(tr("브랜치 삭제"))
        box.setIcon(QMessageBox.Warning)
        text = tr(f"로컬 브랜치 '{name}' 을(를) 삭제합니다.")
        if remote:
            text += tr(f"\n\n원격 브랜치 '{remote}' 도 같이 삭제할까요?\n(원격 삭제는 다른 사람에게도 반영되며 되돌리기 어렵습니다)")
        else:
            text += tr("\n\n(짝이 되는 원격 브랜치는 없습니다)")
        box.setText(text)
        local_btn = box.addButton(tr("로컬만 삭제"), QMessageBox.AcceptRole)
        both_btn = box.addButton(amp(tr(f"로컬 + {remote} 삭제")), QMessageBox.DestructiveRole) if remote else None
        box.addButton(tr("취소"), QMessageBox.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        if clicked not in (local_btn, both_btn) or clicked is None:
            return

        ok, err = run_blocking(self, lambda: self.client.delete_branch(name), tr("브랜치 삭제"))
        if not ok:               # 머지 안 됨 말고도 다른 워크트리에서 사용 중 같은 이유가 있다
            if QMessageBox.question(self, tr("강제 삭제"),
                                    err + "\n\n" + tr("브랜치를 지우지 못했습니다(머지되지 않았을 수 있습니다). 강제 삭제(-D)할까요?"),
                                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                self.refresh()
                return    # 로컬을 안 지웠으면 원격도 건드리지 않음
            if not self._do(lambda: self.client.delete_branch(name, force=True)):
                return
        if clicked is both_btn:
            r_name, r_branch = self._read(lambda: self.client.split_remote(remote)) or ("", "")
            if not r_name:
                return
            self._async(lambda on_progress=None:
                        self.client.delete_remote_branch(r_name, r_branch, on_progress=on_progress),
                        tr("원격 브랜치 삭제"))
        else:
            self.refresh()

    def _delete_remote_ref(self, name):
        """원격 브랜치(origin/x) 하나 삭제: 경고 후 push --delete(백그라운드)."""
        if "/" not in name:
            return
        remote, branch = self._read(lambda: self.client.split_remote(name)) or ("", "")
        if not remote or QMessageBox.warning(self, tr("원격 브랜치 삭제"),
                               tr(f"원격 '{remote}' 에서 '{branch}' 브랜치를 지웁니다. 되돌리기 어렵습니다.\n계속할까요?"),
                               QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        self._async(lambda on_progress=None:
                    self.client.delete_remote_branch(remote, branch, on_progress=on_progress), tr("원격 브랜치 삭제"))

    def new_branch_here(self):
        if not self.client:
            return
        name, ok = QInputDialog.getText(self, tr("새 브랜치"), tr("이름:"))
        name = name.strip()
        if ok and name:
            self._do(lambda: self.client.checkout_new(name))

    # ------------------------------------- 메뉴바(로컬/브랜치/원격/조회/도구) 핸들러
    def _pick(self, title, label, items):
        """목록에서 하나 고르기. 취소/빈 목록이면 None."""
        if not items:
            QMessageBox.information(self, title, tr("고를 항목이 없습니다."))
            return None
        choice, ok = QInputDialog.getItem(self, title, label, items, 0, False)
        return choice if ok else None

    def _pick_ref(self, title, label, *kinds):
        """브랜치·태그 하나를 고르게 한다. 반환값: (Ref, git 에 넘길 이름). 안 골랐으면 None."""
        refs = self._read(self.client.refs) or []
        items = self._ref_labels([r for r in refs if r.kind in kinds])
        name = self._pick(title, label, list(items))
        return (items[name], ref_arg(items[name], refs)) if name else None

    @staticmethod
    def _ref_labels(refs) -> dict:
        """{화면에 보일 이름: Ref}. 이름이 같은 것이 있을 때만 뒤에 종류를 붙인다."""
        names = [r.name for r in refs]
        kinds = {"local": lambda n: tr(f"{n} (로컬)"), "remote": lambda n: tr(f"{n} (원격)"), "tag": lambda n: tr(f"{n} (태그)")}
        return {kinds[r.kind](r.name) if names.count(r.name) > 1 else r.name: r for r in refs}

    def _checkout_pick(self):
        if self.client:
            got = self._pick_ref(tr("체크아웃"), tr("브랜치:"), "local", "remote")
            if got:
                self._checkout_branch(got[0].name, got[0].kind)

    def _pick_local_branch(self, title, handler):
        if self.client:
            got = self._pick_ref(tr(f"브랜치 {title}"), tr("브랜치:"), "local")
            if got:
                handler(got[0].name)

    def _merge_pick(self):
        if self.client:
            got = self._pick_ref(tr("머지"), tr("현재 브랜치에 머지할 브랜치:"), "local", "remote")
            if got:
                self._merge_ref(got[1], tr(f"'{got[0].name}' 브랜치"))

    def _rebase_pick(self):
        if self.client:
            got = self._pick_ref(tr("리베이스"), tr("현재 브랜치를 이 위로 리베이스:"), "local", "remote")
            if got:
                self._rebase_onto(got[1], got[0].name)

    def _branch_for_upstream(self) -> str:
        """업스트림을 걸 수 있는 현재 브랜치. 분리된 HEAD 면 알리고 빈 문자열."""
        st = self._read(self.client.status)
        if st is None:
            return ""
        branch = st.branch
        if branch == "(detached)":
            QMessageBox.information(self, tr("업스트림"), tr("분리된 HEAD 에는 업스트림을 걸 수 없습니다. 브랜치를 먼저 체크아웃하세요."))
            return ""
        return branch

    def _set_upstream(self):
        if not self.client:
            return
        branch = self._branch_for_upstream()
        if not branch:
            return
        up = self._pick_ref(tr("업스트림 설정"), tr(f"'{branch}' 가 따라갈 원격 브랜치:"), "remote")
        if up:
            self._do(lambda: self.client.set_upstream(branch, up[1]))

    def _unset_upstream(self):
        if self.client:
            branch = self._branch_for_upstream()
            if branch:
                self._do(lambda: self.client.unset_upstream(branch))

    def _delete_tag(self):
        if self.client:
            got = self._pick_ref(tr("태그 삭제"), tr("삭제할 태그(로컬):"), "tag")
            name = got and got[0].name
            if name and QMessageBox.question(self, tr("태그 삭제"), tr(f"태그 '{name}' 을(를) 삭제할까요?")) == QMessageBox.Yes:
                self._do(lambda: self.client.delete_tag(name))

    def _push_tags(self):
        if not self.client:
            return
        remote = self._read(lambda: (self.client.need_remote(), self.client.default_remote())[1])
        if remote and QMessageBox.question(self, tr("태그 Push"), tr(f"모든 태그를 {remote} 에 Push 할까요?")) == QMessageBox.Yes:
            self._async(lambda on_progress=None: self.client.push_tags(remote, on_progress=on_progress), tr("태그 Push"))

    def _delete_remote_branch(self):
        if not self.client:
            return
        got = self._pick_ref(tr("원격 브랜치 삭제"), tr("삭제할 원격 브랜치:"), "remote")
        if got:
            self._delete_remote_ref(got[0].name)

    def _selected_worktree_paths(self):
        """작업 트리 탭에서 선택된 파일(스테이지 안 된 쪽 + 된 쪽)."""
        return (self.unstaged_model.paths(self._selected_rows(self.unstaged_view))
                + self.staged_model.paths(self._selected_rows(self.staged_view)))

    def _ignore_selected(self):
        if not self.client:
            return
        paths = self._selected_worktree_paths()
        text, ok = QInputDialog.getMultiLineText(self, tr(".gitignore에 추가"),
                                                 tr("추가할 패턴(한 줄에 하나):"), "\n".join(map(ignore_pattern, paths)))
        if ok and text.strip():
            self._ignore([line.strip() for line in text.splitlines() if line.strip()])

    def _untrack_selected(self):
        paths = self._selected_worktree_paths() if self.client else []
        if not self._has_picked(paths):
            return
        tracked = set(self._read(self.client.tracked_files) or [])
        paths = [p for p in paths if p in tracked]      # 추적 안 하는 파일을 넘기면 git 이 영어 오류를 낸다
        if not paths:
            QMessageBox.information(self, tr("추적 중지"), tr("고른 파일은 아직 git 이 추적하지 않습니다."))
            return
        unstaged = set(self.unstaged_model.paths(range(self.unstaged_model.rowCount())))
        staged = set(self.staged_model.paths(range(self.staged_model.rowCount())))
        partial = [p for p in paths if p in staged and p in unstaged]
        note = ("\n\n" + tr("다음 파일은 스테이지해 둔 내용이 사라집니다(디스크의 지금 내용은 남음):") + "\n"
                + self._names(partial)) if partial else ""
        if QMessageBox.question(self, tr("추적 중지"), tr("다음 파일을 git 추적에서 뺍니다(디스크 파일은 남음):\n")
                                + self._names(paths) + note) == QMessageBox.Yes:
            self._do(lambda: self.client.untrack(paths))

    def _clean_untracked(self):
        if not self.client:
            return
        ok, targets = run_blocking(self, self.client.clean_preview, tr("정리할 파일 찾는 중"))
        if not ok:
            show_message(self, tr("정리 실패"), targets)
            return
        if not targets:
            QMessageBox.information(self, tr("정리"), tr("지울 추적 안 되는 파일이 없습니다."))
            return
        if QMessageBox.warning(self, tr("추적 안 되는 파일 정리"),
                               tr("다음 파일/폴더를 디스크에서 영구 삭제합니다(휴지통으로 가지 않음):\n\n")
                               + "\n".join(targets[:40]) + ("\n…" if len(targets) > 40 else ""),
                               QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes \
                and self._really_delete(targets):
            self._do(lambda: self.client.clean(targets))

    def _undo_last_commit(self):
        if self.client and QMessageBox.question(
                self, tr("마지막 커밋 취소"),
                tr("마지막 커밋을 취소합니다. 변경 내용은 스테이지에 그대로 남습니다(reset --soft HEAD~1).\n"
                "이미 Push 한 커밋이면 원격과 어긋납니다. 계속할까요?")) == QMessageBox.Yes:
            msg = self._read(self.client.last_commit_message) or ""
            if self._do(self.client.undo_last_commit) and not self.commit_msg.toPlainText().strip():
                self.commit_msg.setPlainText(msg)

    def _pick_tracked_file(self, title, handler):
        if self.client:
            path = self._pick(title, tr("파일:"), self._read(self.client.tracked_files) or [])
            if path:
                handler(path)

    def _compare_refs(self):
        if not self.client:
            return
        refs = {name: r.full for name, r in self._ref_labels(self._read(self.client.refs) or []).items()}
        if refs:
            refs = {"HEAD": "HEAD", **refs}     # 커밋이 없으면 HEAD 도 비교할 수 없다
        names = list(refs)
        a = self._pick(tr("비교"), tr("기준(왼쪽):"), names)
        b = a and self._pick(tr("비교"), tr(f"'{a}' 와 비교할 대상(오른쪽):"), names)
        if not b:
            return
        ok, text = run_blocking(self, lambda: self.client.diff_refs(refs[a], refs[b]), tr(f"비교 — {a} ↔ {b}"))
        if not ok:
            show_message(self, tr("비교 실패"), text)
            return
        self._wt_diff = None
        self.diff_panel.show_text(text or tr(f"(차이 없음: {a} ↔ {b})"))
        self.statusBar().showMessage(tr(f"비교: {a} → {b}"), 5000)

    def _open_in_explorer(self):
        if self.client:   # 윈도우·맥·리눅스 공통(기본 파일 관리자로 연다)
            from PySide6.QtCore import QUrl
            from PySide6.QtGui import QDesktopServices
            QDesktopServices.openUrl(QUrl.fromLocalFile(self.client.workdir))

    def _open_terminal(self):
        if not self.client:
            return
        import subprocess
        wd = self.client.workdir
        if sys.platform == "win32":
            subprocess.Popen(["cmd.exe", "/K"], cwd=wd, creationflags=subprocess.CREATE_NEW_CONSOLE)
        elif sys.platform == "darwin":
            subprocess.Popen(["open", "-a", "Terminal", wd])
        else:   # 리눅스: 설치된 터미널 중 처음 찾은 것
            for t in ("x-terminal-emulator", "gnome-terminal", "konsole", "xfce4-terminal", "xterm"):
                if shutil.which(t):
                    subprocess.Popen([t], cwd=wd)
                    return
            QMessageBox.information(self, tr("터미널"), tr("실행할 수 있는 터미널 프로그램을 찾지 못했습니다."))

    def _run_report(self, title, fn):
        if not self.client:
            return
        ok, out = run_blocking(self, fn, title)   # gc·fsck 처럼 오래 걸리는 작업
        if not ok:
            show_message(self, tr(f"{title} 실패"), out)
            return
        TextDialog(self, title, (out or "").strip() or tr("문제 없음")).exec()

    def _toggle_untracked(self, on):
        GitClient.show_untracked = on
        self._set("show_untracked", on)
        self.refresh()

    # --------------------------------------------------------- log actions
    def _log_selection(self, *_):
        rows = self._selected_rows(self.log_view)
        if not rows:
            return
        c = self.log_model.commit_at(rows[0])
        if not c:
            return
        if not c.hash:
            # 가상 "작업 트리" 행 — 우측 패널을 스테이징 화면으로 전환한다.
            self._current_commit = None
            self.right_stack.setCurrentWidget(self.worktree_page)
            return
        self._enable_head_actions(c)
        self._current_commit = c.hash
        self._wt_diff = None
        self.right_stack.setCurrentWidget(self.commit_page)
        client = self.client    # 큰 커밋(머지 등)은 diff 가 오래 걸리므로 진행 팝업이 뜨는 백그라운드로 읽는다
        self._render_commit_detail(c, c.subject)
        ok, res = run_blocking(self, lambda: (client.commit_files(c.hash), client.commit_diff(c.hash),
                                              client.commit_message(c.hash)), tr("커밋 내용 읽는 중"))
        if client is not self.client or self._current_commit != c.hash:    # 기다리는 사이 다른 커밋·저장소를 골랐다
            return
        files, text, message = res if ok else ([], res, c.subject)
        self._render_commit_detail(c, message)
        self.commit_files_model.set_items(files)
        self._apply_commit_file_filter()
        self.diff_panel.show_text(text)

    def _render_commit_detail(self, c: Commit, message: str):
        """우측 상세 패널: 아바타 + (커밋/작성자/부모/자식을 회색 이름표와 값으로
        줄 맞춰 정렬) + 아래에 제목·본문 전체 메시지."""
        self.commit_avatar.setPixmap(avatar_pixmap(c.author_name, 56))
        muted = theme.c("text_muted")
        when = fmt_when(c.when) if c.when else "?"
        parents = ", ".join(
            f'<a href="{p}">{p[:9]}</a>' for p in c.parents) or tr("(없음 — 첫 커밋)")
        children = self._children_of(c.hash)
        kids = ", ".join(
            f'<a href="{ch.hash}">{tr("작업 트리") if not ch.hash else ch.short}</a>' for ch in children
        ) or tr("(없음)")
        rows = [
            (tr("커밋"), tr(f'<a href="copy:{c.hash}">{c.hash[:9]}</a>'
                     f' <span style="color:{muted}">(클릭하면 전체 해시 복사)</span>')),
            (tr("작성자"), f"<b>{html.escape(c.author_name)}</b> "
                      f'<span style="color:{muted}">&lt;{html.escape(c.author_email)}&gt;</span>'),
            (tr("날짜"), when),
            (tr("부모"), parents),
            (tr("자식"), kids),
        ]
        self.commit_detail_label.setText(
            '<table cellspacing="0" cellpadding="1">' + "".join(
                f'<tr><td align="right" style="color:{muted}; padding-right:8px">{k}</td>'
                f"<td>{v}</td></tr>" for k, v in rows) + "</table>")
        subject, _sep, body = message.partition("\n")
        self.commit_message_view.setHtml(
            f'<p style="font-weight:bold; font-size:11pt">{html.escape(subject)}</p>'
            f'<p style="white-space:pre-wrap">{html.escape(body.strip())}</p>')

    def _commit_detail_link(self, href: str):
        if href.startswith("copy:"):
            QApplication.clipboard().setText(href[5:])
            self.statusBar().showMessage(tr(f"커밋 해시를 복사했습니다: {href[5:]}"), 3000)
        else:
            self._goto_commit(href)

    def _children_of(self, commit_hash: str) -> list:
        return [c for c in (self.log_model.commit_at(r) for r in range(self.log_model.rowCount()))
               if c and commit_hash in c.parents]

    def _goto_commit(self, commit_hash: str, hint=QAbstractItemView.EnsureVisible):
        for row in range(self.log_model.rowCount()):
            c = self.log_model.commit_at(row)
            if c and c.hash == commit_hash:
                self.log_view.selectRow(row)
                self.log_view.scrollTo(self.log_model.index(row, 0), hint)
                return
        self.statusBar().showMessage(
            tr("그래프에 없는 커밋입니다(브랜치 필터 또는 표시 개수 제한)"), 4000)

    def _log_search_step(self, direction: int, from_top: bool = False):
        text = self.log_search.text().strip().lower()
        if not text:
            return
        n = self.log_model.rowCount()
        if n == 0:
            return
        rows = self._selected_rows(self.log_view)
        start = rows[0] if rows and not from_top else (-1 if direction > 0 else 0)    # 고른 행이 없으면 맨 위 또는 맨 아래부터
        for i in range(1, n + 1):
            row = (start + direction * i) % n
            c = self.log_model.commit_at(row)
            # 해시는 앞부분(짧은 해시)이든 전체 해시든 앞에서부터 일치하면 찾는다.
            if c and (text in c.subject.lower() or text in c.author_name.lower()
                      or (c.hash and c.hash.startswith(text))):
                self.log_view.selectRow(row)
                self.log_view.scrollTo(self.log_model.index(row, 0))
                return
        self.statusBar().showMessage(tr(f"'{text}' 검색 결과 없음"), 3000)

    def _show_commit_file_diff(self, view):
        rows = self._selected_rows(view)
        if not rows or not self._current_commit:
            return
        fc = view.model().item_at(rows[0])
        if not fc:
            return
        client, commit = self.client, self._current_commit
        self._diff_request += 1
        request = self._diff_request

        def read():
            return (client.commit_file_diff(commit, fc.path, fc.orig_path),
                    self._encoding_info(client, fc.path, commit=commit, orig_path=fc.orig_path))
        ok, res = run_blocking(self, read, tr("변경 내용 읽는 중"))
        if request != self._diff_request or client is not self.client:
            return
        text, info = res if ok else (res, None)
        self._wt_diff = None
        self.diff_panel.show_text(text)
        self._note_encoding(fc.path, lambda: self._show_commit_file_diff(view), info)

    @staticmethod
    def _encoding_info(client, path, **kw):
        """백그라운드에서 부른다. 파일을 읽지 못하면 None."""
        try:
            return client.encoding_info(path, **kw)
        except OSError:
            return None

    def _note_encoding(self, path, reshow, info):
        """파일의 글자가 깨질 것 같으면 비교 화면에 알리고 인코딩을 추천한다."""
        if not info:
            return
        chosen = self.client.encoding_override.get(path)
        old, new = info["old"], info["new"]
        changed = bool(old and new and old != new)
        if not (info["garbled"] or changed or chosen):
            return
        if chosen:
            note = tr(f"고른 인코딩 {encoding_name(chosen)} 로 보는 중입니다.")
        elif changed:
            note = tr(f"인코딩이 바뀐 파일이라 글자가 깨질 수 있습니다. 이전 {encoding_name(old)} → 지금 {encoding_name(new)}.")
        else:
            note = tr("인코딩이 달라 글자가 깨질 수 있습니다.")
        if info["best"] and info["best"] != chosen:
            note += " " + tr(f"추천: {encoding_name(info['best'])} — 오른쪽에서 고르세요.")

        def pick(name):
            if name:
                self.client.encoding_override[path] = name
            else:
                self.client.encoding_override.pop(path, None)
            reshow()

        self.diff_panel.set_encoding_note(note, chosen, pick)

    def _log_menu(self, pos):
        rows = self._selected_rows(self.log_view)
        if not rows or not self.client:
            return
        c = self.log_model.commit_at(rows[0])
        if not c or not c.hash:
            return
        self._enable_head_actions(c)
        menu = QMenu(self)
        for item in self._commit_actions:
            if item is None:
                menu.addSeparator()
                continue
            menu.addAction(item[0])
        # 이 커밋에 붙은 브랜치 삭제(브랜치마다 한 줄). 지금 체크아웃된 브랜치(HEAD)와
        # origin/HEAD 별칭은 지울 수 없으니 뺀다.
        branches = [(n, k) for n, k in _parse_refs(c.refs) if k in ("local", "remote")]
        if branches:
            menu.addSeparator()
            sub = menu.addMenu(tr("브랜치 삭제"))
            for n, k in branches:
                label = tr(f"{n} (로컬)…") if k == "local" else tr(f"{n} (원격)…")
                sub.addAction(amp(label), lambda n=n, k=k: self._delete_branch(n, k))
        menu.exec(self.log_view.viewport().mapToGlobal(pos))
        menu.deleteLater()

    def _enable_head_actions(self, c: Commit):
        """HEAD 커밋 전용 동작은 고른 커밋에 맞춰 켜고 끈다(단축키는 메뉴를 열지 않고도 눌린다)."""
        is_head = c.hash == self._head
        for item in self._commit_actions:
            if item and item[1]:
                item[0].setEnabled(is_head)

    def _build_commit_actions(self):
        """커밋(그래프 행) 작업 목록. 우클릭 메뉴와 단축키가 같은 QAction 을 공유한다
        (단축키는 그래프에 포커스가 있을 때만, 선택한 커밋 기준으로 동작)."""
        def on_commit(fn):
            def run():
                rows = self._selected_rows(self.log_view)
                c = self.log_model.commit_at(rows[0]) if rows and self.client else None
                if c and c.hash:
                    fn(c)
                else:
                    self.statusBar().showMessage(tr("그래프에서 커밋을 먼저 고르세요."), 4000)
            return run

        spec = [
            (tr("체크아웃…"), "Ctrl+G", self._checkout_at, False),
            (tr("브랜치 추가…"), "F7", lambda c: self._branch_at(c.hash), False),
            (tr("태그 추가…"), "Shift+F7", lambda c: self._tag_at(c.hash), False),
            None,
            (tr("현재 브랜치에 머지…"), "Ctrl+M", self._merge_commit, False),
            (tr("체리픽"), "Ctrl+Shift+M",
             lambda c: self._do(lambda: self.client.cherry_pick(c.hash)), False),
            (tr("되돌리기(revert)"), "Ctrl+Alt+M",
             lambda c: self._do(lambda: self.client.revert(c.hash)), False),
            (tr("현재 브랜치를 여기로 리베이스…"), "Ctrl+D", self._rebase_onto_commit, False),
            (tr("여기부터 인터랙티브 리베이스…"), None,
             lambda c: self._rebase_interactive_at(c.hash), False),
            None,
            (tr("현재 브랜치를 여기로 리셋…"), "Ctrl+R", self._reset_menu, False),
            None,
            (tr("커밋 메시지 수정…(HEAD 커밋만)"), "F2", self._edit_head_message, True),
            None,
            (tr("이 메시지로 새 커밋 작성"), "Ctrl+Shift+K", self._use_message, False),
            (tr("메시지 복사"), None,
             lambda c: self._copy(self._read(lambda: self.client.commit_message(c.hash)), tr("커밋 메시지")), False),
            (tr("해시 복사"), None, lambda c: self._copy(c.hash, tr("커밋 해시")), False),
            None,
            (tr("패치 파일로 저장…"), None, self._save_patch, False),
            (tr("빨리 감기 머지(fast-forward)"), None,
             lambda c: self._do(lambda: self.client.merge(c.hash, ff_only=True)), False),
        ]
        self._commit_actions = []
        for item in spec:
            if item is None:
                self._commit_actions.append(None)
                continue
            text, key, fn, only_head = item
            act = QAction(text, self.log_view)
            if key:
                act.setShortcut(QKeySequence(key))
                act.setShortcutContext(Qt.WidgetWithChildrenShortcut)
                act.setShortcutVisibleInContextMenu(True)
            act.triggered.connect(on_commit(fn))
            self.log_view.addAction(act)
            self._commit_actions.append((act, only_head))

    def _merge_commit(self, c: Commit):
        # 그 커밋에 브랜치가 있으면 브랜치 이름으로 머지(머지 커밋 메시지가 읽기 좋게)
        names = [n for n in _parse_refs(c.refs) if n[1] in ("local", "remote")]
        ref = next((r for r in self._refs if names and (r.name, r.kind) == names[0]), None)
        if ref:
            self._merge_ref(ref_arg(ref, self._refs), tr(f"'{ref.name}' 브랜치"))
        else:
            self._merge_ref(c.hash, tr(f"커밋 {c.short}"))

    def _merge_ref(self, ref: str, shown: str):
        """머지 방식 선택 창(브랜치 트리·커밋 메뉴 공용):
        머지 커밋 만들기 / 작업 트리에만 머지(커밋은 나중에) / 취소."""
        box = QMessageBox(self)
        box.setWindowTitle(tr("머지"))
        box.setIcon(QMessageBox.Question)
        box.setText(tr(f"<b>{html.escape(shown)}</b> 을(를) 현재 브랜치에 어떻게 머지할까요?"))
        box.setInformativeText(
            tr("충돌이 없으면 바로 머지 커밋을 만들 수 있습니다.\n"
            "또는 작업 트리에만 머지해 두고, 결과를 확인한 뒤 나중에 직접 커밋할 수 있습니다"
            "(커밋하면 머지 커밋이 됩니다).\n"
            "스쿼시는 상대쪽 커밋 여러 개를 한 덩어리 변경으로 스테이지에 올려,\n"
            "직접 커밋할 때 일반 커밋 하나로 남깁니다(머지 이력은 남지 않음)."))
        commit_btn = box.addButton(tr("머지 커밋 만들기"), QMessageBox.AcceptRole)
        wt_btn = box.addButton(tr("작업 트리에만 머지"), QMessageBox.ActionRole)
        squash_btn = box.addButton(tr("스쿼시(한 커밋으로 합치기)"), QMessageBox.ActionRole)
        box.addButton(tr("취소"), QMessageBox.RejectRole)
        box.setDefaultButton(commit_btn)
        box.exec()
        clicked = box.clickedButton()
        if clicked is commit_btn:
            self._do(lambda: self.client.merge(ref, no_ff=True))
        elif clicked is wt_btn:
            self._do(lambda: self.client.merge(ref, no_ff=True, no_commit=True))
        elif clicked is squash_btn:
            ok = self._do(lambda: self.client.merge(ref, squash=True))
            # 충돌이 나도 SQUASH_MSG 는 만들어지므로 메시지는 채워 둔다(충돌 해결 후 커밋)
            msg, left = self._read(lambda: (self.client.squash_message(), self.client.unmerged())) or ("", [])
            if msg and not self.commit_msg.toPlainText().strip():
                self.commit_msg.setPlainText(msg)
            if ok and not left:
                self.statusBar().showMessage(
                    tr("스쿼시: 변경을 스테이지에 올렸습니다 — 작업 트리 행에서 메시지 확인 후 커밋하세요"), 6000)

    def _rebase_onto_commit(self, c: Commit):
        self._rebase_onto(c.hash, c.short)

    def _reset_menu(self, c: Commit):
        modes = [tr("Mixed — 작업 파일 유지, 스테이지만 비움"), tr("Soft — 작업 파일·스테이지 유지"),
                 tr("Hard — 작업 파일 변경까지 모두 버림")]
        choice, ok = QInputDialog.getItem(self, tr("리셋"), tr(f"현재 브랜치를 {c.short} 로 리셋하는 방식:"),
                                          modes, 0, False)
        if ok:    # 번역 문구를 쪼개 읽지 않고 고른 순서로 방식을 정한다
            self._reset_to(c.hash, ("--mixed", "--soft", "--hard")[modes.index(choice)])

    def _edit_head_message(self, c: Commit):
        got = self._read(lambda: (self.client.head_hash(), self.client.check_amend(), self.client.commit_message(c.hash)))
        if got is None:
            return
        if c.hash != got[0]:
            self.statusBar().showMessage(tr("마지막 커밋(HEAD)의 메시지만 고칠 수 있습니다."), 4000)
            return
        self._ask_message(tr("커밋 메시지 수정"), tr("메시지:"), got[2],
                          lambda msg: self._do(lambda: self.client.amend_message(msg)))

    def _use_message(self, c: Commit):
        msg = self._read(lambda: self.client.commit_message(c.hash))
        if msg is None:
            return
        self.commit_msg.setPlainText(msg)
        self.statusBar().showMessage(tr("커밋 메시지 칸에 넣었습니다(작업 트리 행에서 커밋)"), 4000)

    def _copy(self, text: str, what: str):
        if text is None:        # 읽지 못했다(까닭은 이미 알렸다)
            return
        QApplication.clipboard().setText(text)
        self.statusBar().showMessage(tr(f"{what}를 복사했습니다"), 3000)

    def _save_patch(self, c: Commit):
        out_dir = QFileDialog.getExistingDirectory(self, tr("패치를 저장할 폴더"))
        if not out_dir:
            return
        ok, path = run_blocking(self, lambda: self.client.format_patch(c.hash, out_dir), tr("패치 저장"))
        if not ok:
            show_message(self, tr("패치 저장 실패"), path)
            return
        self.statusBar().showMessage(tr(f"패치 저장: {path}"), 5000)

    def _branch_at(self, rev):
        name, ok = QInputDialog.getText(self, tr("새 브랜치"), tr("이름:"))
        name = name.strip()
        if ok and name:
            self._do(lambda: self.client.checkout_new(name, rev))

    def _tag_at(self, rev):
        name, ok = QInputDialog.getText(self, tr("새 태그"), tr("이름:"))
        name = name.strip()
        if ok and name:
            self._do(lambda: self.client.tag(name, rev))

    def _rebase_interactive_at(self, base_hash):
        if not self.client:
            return
        commits = self._read(lambda: self.client.commits_between(base_hash))
        if commits is None:
            return
        if not commits:
            QMessageBox.information(self, tr("안내"), tr("이 커밋 이후 리베이스할 커밋이 없습니다."))
            return
        dlg = InteractiveRebaseDialog(self, commits)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        todo = dlg.build_todo()
        if not todo.strip():
            QMessageBox.information(self, tr("안내"), tr("모든 커밋을 삭제하면 리베이스할 내용이 없습니다."))
            return
        self._do(lambda: self.client.rebase_interactive(base_hash, todo), tr("인터랙티브 리베이스"))

    def _reset_to(self, rev, mode):
        warn = tr("\n\n작업트리 변경이 모두 사라집니다!") if mode == "--hard" else ""
        if QMessageBox.question(self, tr("리셋"),
                                tr(f"현재 브랜치를 {rev[:9]} 로 {mode} 리셋합니다.{warn}"),
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:   # 기본 버튼은 "아니오"
            self._do(lambda: self.client.reset(rev, mode))

    # --------------------------------------------------------- geometry
    def _restore_geometry(self):
        geo = self.settings.value("geometry")
        if geo:
            self.restoreGeometry(geo)

    def _layout_widgets(self) -> dict:
        """창 너비뿐 아니라 스플리터 구분선 위치·컬럼 너비도 기억해뒀다가
        껐다 켜도 그대로 고정되게 한다. QSplitter/QHeaderView 모두
        saveState()/restoreState() 로 직렬화되므로 한 딕셔너리로 같이 다룬다."""
        return {
            "top_bottom_splitter": self.top_bottom_splitter,
            "main_splitter": self.main_splitter,
            "left_splitter": self.left_splitter,
            "worktree_splitter": self.worktree_splitter,
            "worktree_files_splitter": self.worktree_files_splitter,
            "commit_splitter": self.commit_splitter,
            "log_header": self.log_view.horizontalHeader(),
            # 파일 목록은 "이름/상태/폴더" 3칸이 되면서 키를 바꿨다 — 예전 2칸 너비가
            # 새 칸에 엉뚱하게 덮어씌워지지 않게.
            "unstaged_header3": self.unstaged_view.horizontalHeader(),
            "staged_header3": self.staged_view.horizontalHeader(),
            "commit_files_header3": self.commit_files_view.horizontalHeader(),
        }

    def _restore_layout(self):
        for key, widget in self._layout_widgets().items():
            state = self.settings.value(f"layout/{key}")
            if state:
                widget.restoreState(state)
            if isinstance(widget, QSplitter):
                # 끌어도 패널이 통째로 사라지지 않게 한다. 저장된 상태에 접힘 허용 여부와
                # 폭 0 이 같이 들어 있으므로 복원한 뒤에 덮어쓴다.
                widget.setChildrenCollapsible(False)
                if 0 in widget.sizes():
                    widget.setSizes([max(s, 250) for s in widget.sizes()])

    def _save_layout(self):
        for key, widget in self._layout_widgets().items():
            self._set(f"layout/{key}", widget.saveState())

    def closeEvent(self, e):
        if busy(self) or QApplication.activeModalWidget():   # 끊으면 git 이 중간에 멈춘다. 끝나는 대로 닫는다
            self.statusBar().showMessage(tr("작업이 끝나면 닫습니다."))
            e.ignore()
            QTimer.singleShot(100, self.close)
            return
        self._set("geometry", self.saveGeometry())
        self._save_layout()
        super().closeEvent(e)
        if self._restarting:
            self._restarting = False
            self._relaunch()
