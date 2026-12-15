# -*- coding: utf-8 -*-
"""Qt 모델 + 커밋 그래프 레인(lane) 계산."""
from __future__ import annotations

import datetime as _dt

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt

from .i18n import tr
from .theme import LANE_COLORS, LANE_FAR, lane_distance
from .widgets import _parse_refs, status_icon


# --------------------------------------------------------------------- graph
def build_graph(commits: list) -> int:
    """commits(list[Commit], 최신 -> 과거 순서)에 그래프 배치 정보를 채운다.

    각 Commit 에 추가되는 속성:
      lane          : 노드가 그려질 컬럼
      passthru      : 이 행을 세로로 통과하는 (노드와 무관한) 컬럼 목록
      child_lanes   : 위쪽(자식)에서 이 노드로 들어오는 컬럼 목록
      parent_lanes  : 이 노드에서 아래쪽(부모)으로 나가는 컬럼 목록
      color         : 노드의 색 번호. 새 줄기가 시작되거나 다른 브랜치가 가리키는 커밋부터 색을 바꾼다
      colors_in/out : 이 행 위쪽/아래쪽 선의 {컬럼: 색 번호}
    반환값: 전체에서 사용된 최대 컬럼 수(+1) — 그래프 폭 계산용.
    """
    lanes = []          # lanes[col] = 다음에 이 컬럼에서 만나길 기대하는 커밋 해시 (또는 None)
    colors = {}         # colors[col] = 그 컬럼을 지나는 선의 색 번호
    names = {}          # names[col] = 그 선에 속한 브랜치 이름(원격 이름 접두어는 뗀다)
    max_idx = 0
    unused = set(range(len(LANE_COLORS)))  # 아직 안 쓴 색. 다 쓰면 다시 채운다
    recent = []         # 최근에 나눠 준 색 10개

    wt_head = commits[0].parents[0] if commits and commits[0].hash == "" and commits[0].parents else ""

    def new_color():
        """안 쓴 색을 색표 순서대로 주되, 열려 있는 선·최근에 쓴 색과 비슷하면 건너뛴다."""
        if not unused:
            unused.update(range(len(LANE_COLORS)))
        # '작업 트리' 가상 행에서 HEAD 로 가는 선은 옅게 그려 색이 안 보이므로, 그 색은 쓰는 중으로 치지 않는다
        near = {colors[i] for i, v in enumerate(lanes) if v is not None and v != wt_head and i in colors}
        near.update(recent)
        gap = {i: min((lane_distance(i, n) for n in near), default=LANE_FAR) for i in sorted(unused)}
        pick = next((i for i, d in gap.items() if d >= LANE_FAR), None)
        if pick is None:                    # 모두 비슷하면 그중 가장 먼 색
            pick = max(gap, key=gap.get)
        unused.discard(pick)
        recent.append(pick)
        del recent[:-10]
        return pick

    def alloc():
        for idx, v in enumerate(lanes):
            if v is None:
                return idx
        lanes.append(None)
        return len(lanes) - 1

    for c in commits:
        # 1) 이 커밋이 앉을 컬럼
        my = [i for i, v in enumerate(lanes) if v == c.hash]
        node = my[0] if my else alloc()
        c.lane = node
        c.has_child = bool(my)   # 위에서 이어지는 자식이 없으면(맨 위 끝 커밋) 위쪽 선을 그리지 않는다
        c.child_lanes = [x for x in my if x != node]

        c.colors_in = dict(colors)
        # origin/master 와 master 는 같은 브랜치라서 선 색이 바뀌면 안 된다
        branches = {n.split("/", 1)[-1] if k == "remote" else n
                    for n, k in _parse_refs(c.refs) if k not in ("tag", "remote_head") and n != "HEAD"}
        line_names = names.get(node, set()) if my else set()
        if not c.hash:                          # '작업 트리' 가상 행은 색을 쓰지 않는다
            c.color = 0
        elif not my or (branches and not branches & line_names):
            c.color = new_color()
            line_names = branches
        else:
            c.color = colors[node]
            line_names = line_names | branches

        # 2) 노드와 무관하게 위→아래로 지나가는 레인
        c.passthru = [i for i, v in enumerate(lanes)
                      if v is not None and i != node and v != c.hash]

        # 3) 내 레인들을 비우고 부모로 채운다
        for i in my:
            lanes[i] = None
        if node < len(lanes):
            lanes[node] = None
        c.parent_lanes = []
        for pi, p in enumerate(c.parents):
            existing = [i for i, v in enumerate(lanes) if v == p]
            if existing:
                col = existing[0]
            elif pi == 0 and lanes[node] is None:
                col = node
                lanes[node] = p
                colors[node] = c.color
                names[node] = line_names
            else:
                col = alloc()
                lanes[col] = p
                colors[col] = c.color if pi == 0 else new_color()
                names[col] = line_names if pi == 0 else set()
            if col not in c.parent_lanes:
                c.parent_lanes.append(col)
        # 첫 번째 부모로 가는 선은 내 색, 병합해 온 부모로 가는 선은 그쪽 줄기의 색
        c.colors_out = {col: c.color if i == 0 else colors[col] for i, col in enumerate(c.parent_lanes)}

        while lanes and lanes[-1] is None:
            lanes.pop()
        row_max = max([node, len(lanes) - 1] + c.parent_lanes + c.passthru + c.child_lanes)
        max_idx = max(max_idx, row_max)

    # 커밋하지 않은 '작업 트리' 가상 행(hash 가 빈 첫 행)에서 HEAD 커밋까지 가는 선은 아직 반영되지 않았다는 뜻으로
    # 얇고 옅게 그리도록 표시한다(그리는 쪽: widgets.GraphDelegate.paint).
    if commits and commits[0].hash == "" and commits[0].parents and commits[0].parent_lanes:
        wt, col = commits[0], commits[0].parent_lanes[0]
        for c in commits[1:]:
            if c.hash == wt.parents[0]:
                c.faint_up = (c.lane == col)    # HEAD 커밋의 노드 위 절반 선
                break
            c.faint_lane = col                  # 사이 행들을 세로로 지나는 레인
    return max_idx + 1


def mark_branch(commits: list, tip: str) -> bool:
    """tip 에서 첫 번째 부모를 따라 내려가는 줄기를 각 Commit.hl 에 표시한다(build_graph 뒤에 부른다).

    hl 에 담는 조각: "node", "up"(노드 위 세로선), ("in", col), ("out", col), ("pass", col).
    반환값: tip 이 목록에 있는지.
    """
    want, col, found = tip, None, False
    for c in commits:
        c.hl = set()
        if want and c.hash == want:
            found = True
            c.hl.add("node")
            if col is not None:
                c.hl.add("up" if col == c.lane else ("in", col))
            want, col = (c.parents[0], c.parent_lanes[0]) if c.parents else ("", None)
            if col is not None:
                c.hl.add(("out", col))
        elif col is not None:
            c.hl.add(("pass", col))
    return found


# -------------------------------------------------------------- log model
def fmt_when(when) -> str:
    """커밋 시각. 1970년 전이거나 범위를 넘는 값은 윈도우에서 예외가 나므로 "?" 로 보여 준다."""
    try:
        return _dt.datetime.fromtimestamp(when).strftime("%Y-%m-%d %H:%M")
    except (OSError, OverflowError, ValueError):
        return "?"


class LogModel(QAbstractTableModel):
    COLS = [tr("그래프 / 메시지"), tr("작성자"), tr("날짜"), tr("커밋")]

    def __init__(self, parent=None):
        super().__init__(parent)
        self._commits: list = []
        self.graph_width = 1

    def set_commits(self, commits: list):
        self.beginResetModel()
        self._commits = commits
        self.graph_width = build_graph(commits)
        self.endResetModel()

    def commit_at(self, row: int):
        if 0 <= row < len(self._commits):
            return self._commits[row]
        return None

    # Qt API
    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self._commits)

    def columnCount(self, parent=QModelIndex()):
        return len(self.COLS)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role == Qt.DisplayRole and orientation == Qt.Horizontal:
            return self.COLS[section]
        return None

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        c = self._commits[index.row()]
        col = index.column()
        if role == Qt.DisplayRole:
            if col == 0:
                return c.subject
            if col == 1:
                return c.author_name
            if col == 2:
                return fmt_when(c.when)
            if col == 3:
                return c.short
        if role == Qt.UserRole:
            return c
        return None


# ----------------------------------------------------- file-change model
class FileChangeModel(QAbstractTableModel):
    COLS = [tr("이름"), tr("상태"), tr("폴더")]

    def __init__(self, parent=None):
        super().__init__(parent)
        self._items: list = []

    def set_items(self, items: list):
        self.beginResetModel()
        self._items = items
        self.endResetModel()

    def item_at(self, row: int):
        if 0 <= row < len(self._items):
            return self._items[row]
        return None

    def paths(self, rows):
        return [self._items[r].path for r in rows if 0 <= r < len(self._items)]

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self._items)

    def columnCount(self, parent=QModelIndex()):
        return len(self.COLS)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role == Qt.DisplayRole and orientation == Qt.Horizontal:
            return self.COLS[section]
        return None

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        fc = self._items[index.row()]
        col = index.column()
        folder, _sep, name = fc.path.rstrip("/").rpartition("/")
        if role == Qt.DisplayRole:
            if col == 0:
                return name
            if col == 1:
                return fc.display_status if not fc.orig_path else f"{fc.display_status} ← {fc.orig_path}"
            return folder
        if role == Qt.ToolTipRole:
            return fc.path if not fc.orig_path else f"{fc.orig_path} → {fc.path}"
        if role == Qt.DecorationRole and col == 0:
            return status_icon(fc.status_code)
        if role == Qt.UserRole:
            return fc
        return None
