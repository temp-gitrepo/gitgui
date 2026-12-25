# -*- coding: utf-8 -*-
"""같은 작업을 조건만 바꿔 돌려, 결과가 기준과 달라지는 조건을 찾는다.

문제가 된 git 설정이나 이름을 하나씩 고치면 같은 종류의 문제가 다른 설정·이름에서 또 나온다.
그래서 조건을 모두 돌려 본다. gitclient.py 를 고치면 커밋하기 전에 돌린다.

    python tests/check_matrix.py code               화면을 멈추게 하는 git 호출, 영어 사전에 없는 문구 (바로 끝남)
    python tests/check_matrix.py names              이상한 파일·브랜치·폴더 이름, 겹치는 이름 (수 분)
    python tests/check_matrix.py config             모든 git 설정을 하나씩 (수십 분)
    python tests/check_matrix.py config "^diff"     이름이 맞는 조건만

임시 폴더와 임시 HOME 만 쓴다. 다른 결과가 있으면 종료 코드 1.
"""
import ast
import dataclasses
import os
import re
import shutil
import subprocess
import sys
import tempfile
from multiprocessing import Pool

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["GITGUI_LANG"] = "ko"

from gitgui.gitclient import GitClient, GitError, _remove_readonly, ref_arg  # noqa: E402
from gitgui.i18n_en import EN  # noqa: E402

WIN = os.name == "nt"
FILE, BRANCH = "a.txt", "feature"       # 이름을 바꿔 볼 파일과 브랜치

FILES = ["head", "a b.txt", "a[1].txt", "-rf.txt", "--cached", "#x.txt", "!x.txt", "한글 이름.txt", "a{b}.txt", "a'b.txt", "a&b%c.txt",
         "a;b$c.txt", "a b/c b/d.txt", "HEAD", "master", "~x.txt", "a^b.txt", "@", "e\u0301.txt", "(x),y=z.txt",
         "\u00a0x.txt", "x" * 150 + ".txt"]
FILES += [] if WIN else ["x -> y.txt", 'a"b.txt', "a\\b.txt", "a\tb.txt", "a\nb.txt", "a*b?.txt", ":x.txt", ":(top)x", "a<b>|.txt", "끝 공백 ",
                         os.fsdecode("한글.txt".encode("cp949"))]
BRANCHES = ["기능/한글", "a&b", "a'b", "a#b", "x;y", "$HOME", "a%PATH%b", "deadbeef", "1234567", "(x)", "a=b,c", "refs/heads/x",
            "heads/x", "origin/x", "tags/v1", "stash", "FETCH_HEAD", "a!b", "a{b}", "x@y", "v1", "remotes/origin/x"]
BRANCHES += [] if WIN else ['a"b', "a<b>c", "a|b"]
FOLDERS = ["한글 폴더", "a'b", "a&b", "a#b", "a%20b", "(x)", "a[b]", "$HOME", "a;b", "!a", "a@b", "a=b", "a,b", "a{b}", "~a", "a^b"]
FOLDERS += [] if WIN else ['a"b', "a\\b", "a:b", "a*b", "a?b", "a|b", "a\tb"]

# 참·거짓이 아닌 설정에 넣어 볼 값
VALUES = {
    "blame.coloring": ["repeatedLines"], "blame.date": ["relative"], "branch.autosetuprebase": ["always"],
    "branch.sort": ["-refname"], "checkout.defaultremote": ["zzz"], "clone.defaultremotename": ["up"],
    "color.branch": ["always"], "color.diff": ["always"], "color.status": ["always"], "color.ui": ["always"],
    "column.branch": ["always"], "column.status": ["always"], "column.tag": ["always"], "column.ui": ["always"],
    "commit.cleanup": ["strip", "scissors", "verbatim"], "commit.template": ["/none"], "commit.verbose": ["2"],
    "core.abbrev": ["5", "40"], "core.attributesfile": ["/none"], "core.autocrlf": ["true", "input"],
    "core.checkstat": ["minimal"], "core.commentchar": [";", "auto"], "core.compression": ["0"], "core.editor": ["false"],
    "core.eol": ["crlf"], "core.excludesfile": ["/none"], "core.hookspath": ["/none"], "core.logallrefupdates": ["false", "always"],
    "core.notesref": ["refs/notes/x"], "core.pager": ["false"], "core.safecrlf": ["warn"], "core.sharedrepository": ["group"],
    "core.whitespace": ["trailing-space,tab-in-indent"], "diff.algorithm": ["patience", "histogram"], "diff.colormoved": ["zebra"],
    "diff.context": ["0", "10"], "diff.dirstat": ["files"], "diff.dstprefix": ["Y/"], "diff.external": ["false"],
    "diff.ignoresubmodules": ["all", "dirty"], "diff.interhunkcontext": ["50"], "diff.orderfile": [os.devnull],
    "diff.renamelimit": ["1"], "diff.renames": ["false", "copies"], "diff.srcprefix": ["X/"], "diff.statgraphwidth": ["3"],
    "diff.submodule": ["log", "diff"], "diff.tool": ["x"], "diff.wordregex": ["."], "diff.wserrorhighlight": ["all"],
    "fetch.negotiationalgorithm": ["skipping"], "fetch.output": ["compact"], "fetch.recursesubmodules": ["true", "false"],
    "format.attach": ["x"], "format.coverletter": ["true"], "format.filenamemaxlength": ["64"], "format.pretty": ["oneline", "email"],
    "format.signature": ["s"], "format.subjectprefix": ["X"], "format.suffix": [".txt"], "gc.auto": ["1"], "help.autocorrect": ["1"],
    "i18n.commitencoding": ["cp949"], "i18n.logoutputencoding": ["cp949"], "index.version": ["4"], "init.defaultbranch": ["main"],
    "init.templatedir": ["/none"], "interactive.difffilter": ["false"], "log.date": ["iso", "relative", "format:%s"],
    "log.decorate": ["full", "no"], "log.diffmerges": ["off", "combined", "m"], "log.excludedecoration": ["refs/heads/*"],
    "log.graphcolors": ["red"], "log.initialdecorationset": ["all"], "merge.conflictstyle": ["diff3"],
    "merge.ff": ["no", "only", "false"], "merge.tool": ["x"], "notes.displayref": ["*"], "notes.rewriteref": ["refs/notes/*"],
    "protocol.version": ["0", "1", "2"], "pull.ff": ["only", "false"], "pull.octopus": ["x"], "pull.rebase": ["true", "merges"],
    "push.default": ["nothing", "matching", "current", "upstream", "simple"], "push.recursesubmodules": ["check", "on-demand"],
    "rebase.backend": ["apply", "merge"], "rebase.instructionformat": ["%an %s"], "rebase.missingcommitscheck": ["error"],
    "remote.pushdefault": ["origin"], "sequence.editor": ["false"], "status.showuntrackedfiles": ["no", "all"],
    "submodule.fetchjobs": ["4"], "tag.sort": ["-refname"], "trailer.ifexists": ["replace"], "apply.whitespace": ["error", "fix"],
    "apply.ignorewhitespace": ["change"], "am.threeway": ["true"], "alias.commit": ["!false"], "alias.stash": ["!false"],
    "core.createobject": ["link"], "format.coverfromdescription": ["subject"], "format.signaturefile": [os.devnull],
    "gc.reflogexpire": ["90.days"], "grep.patterntype": ["perl"], "lsrefs.unborn": ["advertise", "ignore"],
    "merge.suppressdest": ["main"], "pull.twohead": ["recursive"], "submodule.alternatelocation": ["no", "superproject"],
    "rerere.enabled": ["true"], "url./x/.insteadof": ["zzz"], "pretty.oneline": ["x"], "core.bigfilethreshold": ["10"],
}
# 통째로 백그라운드 스레드에서 도는 화면 코드의 함수
BACKGROUND = {"_collect_refresh", "_repo_status_dot", "_encoding_info"}
# 화면에 나오는 글과 상관없거나, 틀리면 git 자체를 쓸 수 없는 설정
SKIP = re.compile(r"^(user\.(name|email)|author\.|committer\.|core\.(bare|worktree|repositoryformat|sshcommand|gitproxy|alternate|"
                  r"askpass|virtual)|commit\.gpgsign|tag\.(gpgsign|forcesign)|push\.gpgsign|gpg|http|imap|sendemail|gui|gitcvs|gitweb|"
                  r"instaweb|browser|man|help\.(format|browser)|cvs|svn|trace2|uploadpack|uploadarchive|receive|credential|pager\.|"
                  r"completion|guitool|showbranch|fsck\.|include|difftool|mergetool|maintenance|bundle|scalar|repack|pack\.|safe\.)")
# 사용자가 그렇게 보거나 하겠다고 정한 것이라 달라져야 맞는 것: {설정: 달라져도 되는 단계. "." 은 모두}
CHOSEN = {
    "blame.": "blame", "branch.autosetupmerge": "remote co|new|refs|push", "branch.autosetuprebase": "pull",
    "core.abbrev": "blame|filelog|reflog|patch|diff|hunk|deleted", "core.bigfilethreshold": "diff|hunk|deleted",
    "core.ignorestat": ".", "core.fsmonitor": "fsck", "merge.verifysignatures": ".", "push.pushoption": ".",
    "diff.ignoresubmodules": "sub|gc|log", "status.showuntrackedfiles": "sub|gc|log", "diff.renamelimit": "rename|files",
    "log.excludedecoration": "log", "merge.conflictstyle": "conflict text", "merge.log": "message", "merge.suppressdest": "message|log",
    "core.logallrefupdates": "reflog|stash",
    "log.date": "cdiff", "diff.algorithm": "diff", "diff.context": "diff|hunk", "diff.interhunkcontext": "diff|hunk",
    "init.defaultbranch": "init", "연결된 워크트리": "worktree|reflog",
}


def git(folder, *args):
    return subprocess.run(["git", "-c", "commit.cleanup=whitespace", *args], cwd=folder, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          encoding="utf-8", errors="replace").stdout


def write(folder, name, text, mode="wb"):
    path = os.path.join(folder, name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, mode) as f:
        f.write(text if isinstance(text, bytes) else text.encode("utf-8"))


def lines(**changed):
    """30줄짜리 글에서 고른 줄만 바꾼 것. lines(l5="x")"""
    return "".join(changed.get(f"l{i}", f"줄 {i}") + "\n" for i in range(30))


def scenario(cfg=None, file=FILE, branch=BRANCH, folder="", twins=False, linked=False) -> dict:
    """작업 흐름을 처음부터 끝까지 돌리고 {단계: 결과} 를 돌려준다.
    linked=True: 저장소가 아니라 거기에 연결한 워크트리에서 돌린다.
    twins=True: 브랜치마다 이름이 같은 태그와 무시 파일을 두고, 원격 브랜치와 이름이 같은 로컬 브랜치를 둔다."""
    base = tempfile.mkdtemp(prefix=f"gitgui_matrix_{folder}_")
    home, r, o, other = (os.path.join(base, n) for n in ("home", "r", "o.git", "other"))
    os.makedirs(home)
    os.makedirs(r)
    os.environ.update(HOME=home, USERPROFILE=home, XDG_CONFIG_HOME=os.path.join(home, "x"), GIT_CONFIG_NOSYSTEM="1",
                      GIT_AUTHOR_DATE="1700000000 +0900", GIT_COMMITTER_DATE="1700000000 +0900")
    for key, value in (("user.name", "시험"), ("user.email", "t@t"), ("protocol.file.allow", "always")):
        git(home, "config", "--global", key, value)

    # ---- 준비: 원격, 브랜치 셋(master, branch, conf), 충돌할 변경
    git(base, "init", "--bare", "-q", o)
    git(r, "init", "-q")
    for d in (r, o):
        git(d, "symbolic-ref", "HEAD", "refs/heads/master")
    write(r, file, lines())
    write(r, "폴더/이름 b.txt", "x\ny\nz\n")
    write(r, "big.txt", "".join(f"내용 {i}\n" for i in range(50)))
    write(r, "bin.dat", b"\0\1\2")
    write(r, ".gitignore", "*.log\n")
    git(r, "add", ".")
    git(r, "commit", "-qm", "첫 커밋\n\n#1 본문")
    git(r, "remote", "add", "origin", o)
    git(r, "push", "-qu", "origin", "master")
    git(r, "tag", "v0")
    git(r, "checkout", "-qb", branch, "--")
    write(r, "f.txt", "기능\n")
    git(r, "add", ".")
    git(r, "commit", "-qm", "기능 1")
    write(r, "f.txt", "기능\n둘\n")
    git(r, "commit", "-qam", "#2 기능 2")
    git(r, "push", "-q", "origin", f"HEAD:refs/heads/{branch}")
    git(r, "fetch", "-q")
    git(r, "checkout", "-q", "master", "--")
    git(r, "checkout", "-qb", "conf")
    write(r, file, lines(l5="충돌 A"))
    git(r, "commit", "-qam", "충돌쪽")
    git(r, "checkout", "-q", "master", "--")
    write(r, file, lines(l5="마스터"))
    git(r, "commit", "-qam", "마스터 변경")
    git(r, "push", "-q", "origin", "HEAD:refs/heads/master")
    git(base, "clone", "-q", o, other)
    hidden = set()
    if twins:
        with open(os.path.join(r, ".git", "info", "exclude"), "a", encoding="utf-8") as f:
            f.write("/conf\n/master\n/origin\n/n1\n/t1\n")
        for name in ("conf", "master", "n1", "t1", "origin/master"):
            git(r, "tag", name, "v0")
            hidden.add(f"refs/tags/{name}")
        for name in ("origin/master", "origin/conf"):
            git(r, "branch", name, "v0")
            hidden.add(f"refs/heads/{name}")
        for name in ("conf", "master/x", "origin/master", "n1", "t1"):
            write(r, name, "이름이 같은 파일\n")
    if cfg:
        git(home, "config", "--global", *cfg)
    if linked:
        git(r, "checkout", "-q", "--detach")
        git(r, "worktree", "add", "-q", os.path.join(base, "linked"), "master")
        r = os.path.join(base, "linked")

    c = GitClient(r)
    quoted = file.replace("\\", "\\\\").replace('"', '\\"').replace("\t", "\\t").replace("\n", "\\n")

    def norm(v, key=""):
        """폴더·이름·해시를 기준과 같게 바꾼 글. 목록의 순서는 이름에 따라 달라지므로 보지 않는다."""
        if dataclasses.is_dataclass(v):
            v = {f.name: getattr(v, f.name) for f in dataclasses.fields(v)}
        if isinstance(v, dict):
            return repr({k: norm(x, k) for k, x in v.items()})
        if isinstance(v, (list, tuple, set)):
            return "[" + ", ".join(sorted(map(norm, v))) + "]"
        if not isinstance(v, str):
            return repr(v)
        for b in (base, base.replace("\\", "/"), os.path.realpath(base)):
            v = v.replace(b, "<B>")
        v = re.sub(r"(?m)^((---|\+\+\+) .*)\t$", r"\1", v)          # 이름에 빈칸이 있으면 git 이 탭을 붙인다
        shown = os.fsencode(file).decode("cp949") if re.search("[\udc80-\udcff]", file) else file
        for old, new in ((file, FILE), (quoted, FILE), (shown, FILE), (file.split("/")[0] + "/", FILE), (branch, BRANCH)):
            if v == old and (old != "master" or key == "path"):     # 브랜치 이름과 같은 파일
                v = new
            elif old.endswith("/"):
                continue
            elif old != new and re.fullmatch(r"[@\w]+", old):   # HEAD, stash 처럼 git 의 글에도 나오는 낱말
                place = r"(?<=[ab]/){0}(?=[ \n])" if new == FILE else r"(?<=refs/heads/){0}\b|(?<=origin/){0}\b|(?<='){0}(?=')"
                v = re.sub(place.format(old), new, v)
            elif old != new:
                for form in (f'"a/{old}"', f'"b/{old}"', f'"{old}"'):
                    v = v.replace(form, form.replace(old, new).strip('"'))
                v = v.replace(old, new)
        v = v.replace("'refs/heads/", "'")      # 이름이 겹쳐 전체 이름으로 합치면 머지 메시지에 그대로 나온다
        if v.startswith("diff --git "):         # 파일 순서는 이름에 따라 다르다
            v = "".join(sorted(re.split(r"(?m)^(?=diff --git )", v if v.endswith("\n") else v + "\n")))
        return re.sub(r"\b[0-9a-f]{7,40}\b", "<해시>", v)

    out, step = {}, [0]

    def do(name, fn, quiet=False):
        """한 단계. quiet: git 이 내는 글은 보지 않고 저장소 상태만 견준다."""
        step[0] += 1
        try:
            got = fn()
            got = "" if quiet else got
        except GitError as e:
            got = "오류: " + str(e)
        except Exception as e:
            got = f"예외 {type(e).__name__}: {e}"
        try:
            st = c.status()
            state = [st.branch, st.upstream, st.ahead, st.behind, st.staged, st.unstaged, st.conflicts, c.current_operation()]
        except GitError as e:
            state = f"상태 오류 {e}"
        out[f"{step[0]:03d} {name}"] = norm(got) + " | " + norm(state) + " | " + norm(c.notice)
        c.notice = ""

    def refs():
        return [(x.name, x.kind, x.upstream, x.ahead, x.behind, x.is_head) for x in c.refs() if x.full not in hidden]

    def log():
        rows = c.log(refs=[x.full for x in c.refs() if x.full not in hidden])
        return [(x.subject, [n for n in x.refs.split(", ") if n.replace("tag: ", "") not in hidden], len(x.parents), x.when,
                 x.author_name) for x in rows]

    def arg(name, kind="local"):
        """화면과 같은 방법으로 고른 이름."""
        every = c.refs()
        return ref_arg(next(x for x in every if x.name == name and x.kind == kind), every)

    def patch(text):
        return text[max(0, text.find("diff --git")):]       # 앞의 파일별 막대 그림은 이름 길이에 따라 달라진다

    # ---- 읽기
    do("refs", refs)
    do("log", log)
    do("log all", lambda: [x.subject for x in c.log()])
    do("worktree", c.worktree_list)
    do("remotes", lambda: (c.remotes(), c.remote_url("origin"), c.push_target(), c.default_remote()))
    head, first = c.head_hash(), git(r, "rev-list", "--max-parents=0", "HEAD", "--").strip()[:40]
    do("files", lambda: c.commit_files(head))
    do("files first", lambda: c.commit_files(first))
    do("cdiff", lambda: patch(c.commit_diff(head)))
    do("fdiff", lambda: c.commit_file_diff(head, file))
    do("fdiff first", lambda: c.commit_file_diff(first, "폴더/이름 b.txt"))
    do("blame", lambda: c.blame(file))
    do("filelog", lambda: c.file_log(file))
    do("reflog", lambda: len(c.reflog().splitlines()))
    do("message", lambda: c.commit_message(first))
    do("between", lambda: [x.subject for x in c.commits_between(first, f"refs/heads/{branch}")])
    do("diff refs", lambda: c.diff_refs("refs/heads/master", f"refs/heads/{branch}"))

    # ---- 작업 트리
    write(r, file, lines(l5="마스터", l2="바꿈", l20="또"))
    write(r, "new dir/n.txt", "새\n")
    write(r, "x.log", "무시")
    do("wt", lambda: None)
    do("wdiff", lambda: c.diff(file, False))
    do("udiff", lambda: c.diff("new dir/", False))
    do("clean", c.clean_preview)
    do("to delete", lambda: c.files_to_delete(["new dir/"]))
    do("encoding", lambda: c.encoding_info(file))

    def hunk():
        text = c.diff(file, False)
        top, rest = text.split("\n@@", 1)
        c.apply_patch(top + "\n@@" + rest.split("\n@@")[0] + "\n", cached=True, path=file)
        return c.diff(file, True), c.diff(file, False)
    do("hunk", hunk)
    do("stage", lambda: c.stage(["new dir/", file]))
    do("unstage", lambda: c.unstage([file]))
    do("commit paths", lambda: c.commit_paths("#3 고른 것", [file]), quiet=True)
    do("message", lambda: c.commit_message("HEAD"))
    do("commit", lambda: c.commit("#4 커밋\n\n# 본문"), quiet=True)
    do("message", lambda: c.commit_message("HEAD"))
    do("amend", lambda: (c.amend_message("#5 고침"), c.commit_message("HEAD"))[1])
    do("undo commit", c.undo_last_commit, quiet=True)
    do("commit", lambda: c.commit("다시"), quiet=True)
    git(r, "mv", "big.txt", "큰 파일.txt")
    write(r, "큰 파일.txt", "추가\n", "ab")
    shutil.copy(os.path.join(r, "bin.dat"), os.path.join(r, "사본.dat"))
    git(r, "add", "큰 파일.txt", "사본.dat")
    do("rename diff", lambda: c.diff("큰 파일.txt", True, orig_path="big.txt"))
    do("commit", lambda: c.commit("이름 변경"), quiet=True)
    do("files", lambda: c.commit_files("HEAD"))
    do("rename cdiff", lambda: c.commit_file_diff("HEAD", "큰 파일.txt", "big.txt"))
    do("rename filelog", lambda: c.file_log("큰 파일.txt"))
    write(r, file, "버림\n")
    write(r, "새.txt", "1\n")
    do("discard", lambda: c.discard([file, "새.txt"]))
    os.remove(os.path.join(r, file))
    do("deleted", lambda: c.diff(file, False))
    do("restore", lambda: c.discard([file]))
    do("untrack", lambda: c.untrack([file]), quiet=True)
    do("track again", lambda: c.stage([file]))
    write(r, "폴더/이름 b.txt", "보관\n")
    write(r, "새.txt", "1\n")
    do("stash", lambda: c.stash_push("설명"), quiet=True)
    do("stashes", lambda: (c.stashes(), len(c.stash_ids())))
    do("pop", lambda: c.stash_apply("stash@{0}", pop=True), quiet=True)

    # ---- 브랜치(커밋하지 않은 변경을 든 채)
    do("checkout", lambda: c.checkout(branch), quiet=True)
    do("new", lambda: c.checkout_new("n1"), quiet=True)
    do("back", lambda: c.checkout("master"), quiet=True)
    do("remote co", lambda: c.checkout_new("t1", "refs/remotes/origin/master"), quiet=True)
    do("back", lambda: c.checkout("master"), quiet=True)
    do("rename branch", lambda: (c.rename_branch(branch, "잠시"), c.rename_branch("잠시", branch)), quiet=True)
    do("delete branch", lambda: c.delete_branch("t1"), quiet=True)
    do("create", lambda: c.create_branch("n3"), quiet=True)
    do("upstream", lambda: c.set_upstream(branch, f"refs/remotes/origin/{branch}"), quiet=True)
    do("refs", refs)
    do("no upstream", lambda: c.unset_upstream(branch), quiet=True)

    # ---- 합치기
    do("merge", lambda: c.merge(arg(branch), no_ff=True), quiet=True)
    do("message", lambda: re.sub(f"'(refs/heads/)?{re.escape(branch)}'", "'<합친 것>'", c.commit_message("HEAD")))
    do("files", lambda: c.commit_files("HEAD"))
    do("cdiff", lambda: patch(c.commit_diff("HEAD")))
    do("discard", lambda: c.discard(["폴더/이름 b.txt", "새.txt"]))
    do("conflict", lambda: c.merge(arg("conf"), no_ff=True))
    do("sides", lambda: c.conflict_sides(file))
    do("conflict text", lambda: c.conflict_text(file).replace("refs/heads/", ""))
    do("conflict diff", lambda: len(c.diff(file, False, conflicted=True)) > 50)
    do("versions", lambda: c.conflict_versions(file))
    do("markers", lambda: len(c.left_markers([file])))
    do("resolve", lambda: c.resolve_conflict(
        file, re.sub(r"(?ms)^<<<<<<<.*?^>>>>>>>[^\n]*\n", "합침\n", c.conflict_text(file))))
    do("continue", lambda: c.operation_continue("merge"), quiet=True)
    do("message", lambda: c.commit_message("HEAD").split("\n")[0])
    do("reset", lambda: c.reset("HEAD~1", "--hard"), quiet=True)
    do("take side", lambda: (c.merge(arg("conf"), no_ff=True), c.take_side(file, "theirs")), quiet=True)
    do("abort", lambda: c.operation_abort("merge"), quiet=True)
    git(r, "checkout", "-q", "-b", "s", "refs/heads/n3", "--")
    write(r, "s1", "1\n")
    git(r, "add", "s1")
    git(r, "commit", "-qm", "#6 스쿼시")
    git(r, "checkout", "-q", "master", "--")
    do("squash", lambda: c.merge("s", squash=True), quiet=True)
    do("squash message", lambda: "#6 스쿼시" in c.squash_message())
    do("reset", lambda: c.reset("HEAD", "--hard"), quiet=True)
    do("no commit", lambda: c.merge(arg("conf"), no_ff=True, no_commit=True), quiet=True)
    do("abort", lambda: c.operation_abort("merge"), quiet=True)
    do("pick conflict", lambda: c.cherry_pick("refs/heads/conf"))
    do("abort", lambda: c.operation_abort("cherry-pick"), quiet=True)
    do("revert", lambda: c.revert("HEAD"), quiet=True)
    do("message", lambda: c.commit_message("HEAD").split("\n")[0])
    do("checkout", lambda: c.checkout(branch), quiet=True)
    write(r, "폴더/이름 b.txt", "들고\n")
    do("rebase", lambda: c.rebase(arg("master")), quiet=True)
    do("log", log)
    for i, subject in ((1, "#7 하나"), (2, "#8 둘")):
        write(r, f"i{i}", "1\n")
        git(r, "add", f"i{i}")
        git(r, "commit", "-qm", subject)

    def squash():
        start = c._rev("HEAD~2")
        c.rebase_interactive(start, "".join(f"{'s' if i else 'p'} {x.hash} {x.subject}\n"
                                            for i, x in enumerate(c.commits_between(start))))
        return c.commit_message("HEAD")
    do("squash i", squash)
    do("rebase conflict", lambda: c.rebase(arg("conf")), quiet=True)
    do("sides", lambda: c.conflict_sides(file))
    do("abort", lambda: c.current_operation() and c.operation_abort(c.current_operation()), quiet=True)
    do("discard", lambda: c.discard(["폴더/이름 b.txt"]))

    # ---- 원격
    do("push", lambda: c.push(set_upstream_branch=branch, force=True), quiet=True)
    do("target", c.push_target)
    do("checkout", lambda: c.checkout("master"), quiet=True)
    write(other, "남.txt", "남\n")
    git(other, "add", ".")
    git(other, "commit", "-qm", "남의 커밋")
    git(other, "push", "-q", "origin", "HEAD:refs/heads/master")
    write(r, "폴더/이름 b.txt", "들고\n")
    do("fetch", c.fetch, quiet=True)
    do("refs", refs)
    for mode in ("merge", "rebase"):
        do(f"pull {mode}", lambda: c.pull(mode), quiet=True)
        do("undo pull", c.undo_pull, quiet=True)
    do("pull", lambda: c.pull("rebase"), quiet=True)
    do("log", lambda: [x.subject for x in c.log(refs=["HEAD"])])
    do("push", c.push, quiet=True)
    do("undo push", c.undo_push, quiet=True)
    do("push again", c.push, quiet=True)
    do("pull ff", lambda: c.pull("ff"), quiet=True)
    do("push new", lambda: c.push(set_upstream_branch="n9"), quiet=True)
    do("undo push", c.undo_push, quiet=True)
    do("tag", lambda: c.tag("v2"), quiet=True)
    do("push tags", c.push_tags, quiet=True)
    do("delete remote", lambda: c.delete_remote_branch("origin", branch), quiet=True)
    do("remote state", lambda: [n for n in git(o, "for-each-ref", "--format=%(refname)").split("\n")
                                if n not in hidden])
    do("delete tag", lambda: c.delete_tag("v2"), quiet=True)

    # ---- 그 밖
    patches = os.path.join(base, "p")
    do("patch", lambda: re.sub(r"(?<=branch-).*(?=\.patch)|^[0-9a-f]+", "", os.path.basename(c.format_patch("HEAD", patches))))
    do("patch text", lambda: ["diff --git" in open(os.path.join(patches, f), encoding="utf-8").read() for f in os.listdir(patches)])
    do("clone", lambda: (GitClient.clone(o, os.path.join(base, "c2")), os.path.isdir(os.path.join(base, "c2", ".git")))[1])
    do("init", lambda: (GitClient.init_repo(os.path.join(base, "i")), os.path.isdir(os.path.join(base, "i", ".git")))[1])
    do("fsck", lambda: {line.split()[0] for line in c.fsck().splitlines()})
    do("worktree add", lambda: c.worktree_add(os.path.join(base, "wt"), "w1"), quiet=True)
    do("worktree list", lambda: [x[1] for x in c.worktree_list()])
    do("worktree remove", lambda: c.worktree_remove(os.path.join(base, "wt")), quiet=True)
    do("sub add", lambda: c.submodule_add(o, "sub"), quiet=True)
    do("subs", lambda: [x[:2] for x in c.submodules()])
    do("commit", lambda: c.commit("서브"), quiet=True)
    write(r, "sub/big.txt", "sub 변경\n")
    do("sub diff", lambda: c.diff("sub", False))
    do("sub update", c.submodule_update, quiet=True)
    do("gc", c.gc, quiet=True)
    do("log", log)
    shutil.rmtree(base, onerror=_remove_readonly)
    return out


def job(item):
    label, kw = item
    try:
        return label, scenario(**kw)
    except Exception as e:
        return label, {"준비 실패": repr(e)}


def conditions(kind) -> list:
    if kind == "names":
        return [(f"파일 {n!r}", {"file": n}) for n in FILES] + [(f"브랜치 {n!r}", {"branch": n}) for n in BRANCHES] + \
            [(f"폴더 {n!r}", {"folder": n}) for n in FOLDERS] + \
            [("이름이 같은 태그·브랜치·파일", {"twins": True}), ("상황 연결된 워크트리", {"linked": True})]
    known = subprocess.run(["git", "help", "-c"], stdout=subprocess.PIPE, encoding="utf-8").stdout.lower().split()
    keys = sorted({k for k in known if re.match(r"^[a-z0-9]+\.[a-z0-9.]+$", k) and not SKIP.match(k)} | set(VALUES))
    return [(f"설정 {k}={v}", {"cfg": (k, v)}) for k in keys
            for v in VALUES.get(k, ["red"] if k.startswith("color.") else ["true", "false"])]


def tree(name):
    with open(os.path.join(ROOT, "gitgui", name), encoding="utf-8") as f:
        return ast.parse(f.read())


def untranslated() -> list:
    """tr() 로 감쌌지만 영어 사전에 없거나 자리표시자 수가 다른 문구. 영어 화면에 한국어가 남는다."""
    found = [f"i18n_en.py 자리표시자 수가 다름: {k}" for k, v in EN.items() if k.count("{}") != v.count("{}")]
    for name in sorted(os.listdir(os.path.join(ROOT, "gitgui"))):
        for node in ast.walk(tree(name)) if name.endswith(".py") else ():
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "tr" and node.args:
                parts = getattr(node.args[0], "values", [node.args[0]])
                key = "".join(str(p.value) if isinstance(p, ast.Constant) else "{}" for p in parts)
                if re.search("[가-힣]", key) and key not in EN:
                    found.append(f"{name}:{node.lineno} 영어 없음: {key}")
    return found


def screen_calls() -> list:
    """화면 코드에서 git 을 부르는 GitClient 메서드를 곧바로(백그라운드에 넘기는 lambda·안쪽 함수 밖에서) 부르는 자리.
    그 자리는 git 이 끝날 때까지 화면이 멈춘다. ponytail: 안쪽 함수가 버튼에 바로 이어진 것은 찾지 못한다."""
    def names(node):
        return {n.func.attr for n in ast.walk(node) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
    client = next(n for n in tree("gitclient.py").body if isinstance(n, ast.ClassDef) and n.name == "GitClient")
    calls = {f.name: names(f) for f in client.body if isinstance(f, ast.FunctionDef)}
    runs = {"_exec", "_run_streaming"}
    while True:         # git 을 부르는 메서드를 부르는 메서드까지
        more = {f for f, used in calls.items() if used & runs} - runs
        if not more:
            break
        runs |= more
    found = []

    def visit(node, name, depth):
        for child in ast.iter_child_nodes(node):
            inner = isinstance(child, (ast.FunctionDef, ast.Lambda))
            if isinstance(child, ast.Call) and isinstance(child.func, ast.Attribute) and child.func.attr in runs and depth == 1 \
                    and ast.dump(child.func.value).count("lient'"):
                found.append(f"{name}:{child.lineno} {child.func.attr}")
            if not (isinstance(child, ast.FunctionDef) and child.name in BACKGROUND):
                visit(child, name, depth + inner)
    for name in ("mainwindow.py", "widgets.py", "firstrun.py", "app.py"):
        visit(tree(name), name, 0)
    return found


def main() -> int:
    if sys.argv[1] == "code":
        calls, texts = screen_calls(), untranslated()
        print("\n".join(calls + texts + [f"끝: 화면 스레드에서 git 을 부르는 자리 {len(calls)}곳, 빠진 영어 문구 {len(texts)}개"]))
        return 1 if calls or texts else 0
    kind, pattern = sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else ""
    jobs = [j for j in conditions(kind) if re.search(pattern, j[0].split(" ", 1)[1])]
    ref, again = scenario(), scenario()
    shaky = {k for k in ref if ref[k] != again[k]}
    print(f"단계 {len(ref)}개, 조건 {len(jobs)}개, 돌릴 때마다 달라 뺀 단계 {sorted(shaky)}", flush=True)
    wrong = [f"{k}: {v[:200]}" for k, v in ref.items() if "예외 " in v or "오류: " in v]
    print("\n".join(["기준에서 실패한 단계:"] + wrong) if wrong else "기준은 모든 단계 정상", flush=True)
    bad = invalid = 0
    with Pool(max(2, (os.cpu_count() or 4) // 2)) as pool:
        for label, res in pool.imap_unordered(job, jobs):
            allowed = next((v for k, v in CHOSEN.items() if label[3:].startswith(k)), None)
            diff = [k for k in ref if k not in shaky and res.get(k) != ref[k]
                    and not (allowed and re.search(allowed, k))]
            if diff and "git 이 읽지 못하는 값" in res.get(diff[0], ""):      # 이 git 이 모르는 값. 그렇게 안내한다
                invalid += 1
                continue
            if diff:
                bad += 1
                print(f"== {label}: 다른 단계 {len(diff)}개 {diff[:10]}")
                for k in diff[:2]:
                    a, b = ref[k], res.get(k, repr(res))
                    at = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
                    print(f"   {k}\n     기준 {a[max(0, at - 50):at + 120]!r}\n     지금 {b[max(0, at - 50):at + 200]!r}")
                sys.stdout.flush()
    print(f"끝: 다른 조건 {bad}개, git 이 거부한 값 {invalid}개")
    return 1 if bad or wrong else 0


if __name__ == "__main__":
    sys.exit(main())
