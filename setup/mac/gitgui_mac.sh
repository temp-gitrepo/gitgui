#!/usr/bin/env bash
# GitGui 맥(macOS)용 설치·실행·종료 메뉴. 더블클릭용은 setup/mac/gitgui.command.
# 파이썬은 시스템/Homebrew 의 python3 로 만드는 .venv, 또는 conda(Miniforge·Anaconda) 환경 중 고른다.
#   gitgui_mac.sh [저장소_경로]        번호 메뉴
#   gitgui_mac.sh --run [저장소_경로]  메뉴 없이 앱만 실행
# 고른 환경은 setup/mac/.gitgui_env 에 저장한다(저장소에는 올리지 않는다). 맥 기본 bash 3.2 에서도 돈다.
set -u

HERE="$(cd "$(dirname "$0")" && pwd -P)"
ROOT="$(cd "$HERE/../.." && pwd -P)"
CFG="$HERE/.gitgui_env"
REQ="$ROOT/requirements.txt"
VENV="$ROOT/.venv"
# 바탕화면 앱으로 열면 PATH 에 Homebrew 가 없어 git·git-lfs 를 못 찾는다
for d in /usr/local/bin /opt/homebrew/bin; do
    case ":$PATH:" in *":$d:"*) ;; *) [ -d "$d" ] && PATH="$d:$PATH" ;; esac
done
export PATH
RUN_ONLY=0
APP_ARGS=()
for a in "$@"; do
    if [ "$a" = "--run" ]; then RUN_ONLY=1; else APP_ARGS+=("$a"); fi   # --run: 메뉴 없이 앱만 실행(바탕화면 앱이 쓴다)
done

say()  { printf '%s\n' "$*"; }
warn() { printf '\033[33m%s\033[0m\n' "$*"; }
ok()   { printf '\033[32m%s\033[0m\n' "$*"; }
err()  { printf '\033[31m%s\033[0m\n' "$*"; }
# 바탕화면 앱은 터미널 없이 돌아 글이 보이지 않는다. 그때는 알림 창으로 알린다
tell() {
    if [ ! -t 1 ] && command -v osascript >/dev/null 2>&1; then osascript -e "display alert \"GitGui\" message \"$1\"" >/dev/null
    else warn "$1"; fi
}
pause() { read -r -p "계속하려면 Enter " _; }

# ---------- 환경 찾기 ----------
# 설치 위치는 맥마다 다르다: PATH·conda 의 환경 기록·흔한 폴더를 모두 모은다(줄마다 경로 하나).
ENV_TXT="$HOME/.conda/environments.txt"
find_conda_roots() {
    {
        [ -n "${CONDA_EXE:-}" ] && dirname "$(dirname "$CONDA_EXE")"
        local c; c="$(type -P conda 2>/dev/null)"; [ -n "$c" ] && dirname "$(dirname "$c")"
        [ -f "$ENV_TXT" ] && cat "$ENV_TXT"
        local b n
        for b in "$HOME" /opt /usr/local; do
            for n in miniforge3 mambaforge miniconda3 anaconda3; do echo "$b/$n"; done
        done
        echo /opt/homebrew/Caskroom/miniforge/base
        echo /opt/homebrew/anaconda3
    } | while IFS= read -r d; do [ -x "$d/bin/conda" ] && echo "${d%/}"; done | sort -u
}
# $1 = find_conda_roots 결과. base, 그 아래 envs, 다른 폴더에 만든 환경까지.
find_conda_envs() {
    {
        local r d
        while IFS= read -r r; do
            echo "$r"
            for d in "$r"/envs/*; do echo "$d"; done
        done <<< "$1"
        for d in "$HOME"/.conda/envs/*; do echo "$d"; done
        [ -f "$ENV_TXT" ] && cat "$ENV_TXT"
    } | while IFS= read -r d; do [ -x "$d/bin/python" ] && [ -d "$d/conda-meta" ] && echo "${d%/}"; done | sort -u
}

py_ver() { "$1" -c 'import sys;print("%d.%d"%sys.version_info[:2])' 2>/dev/null; }

# 3.9~3.13 인 python3 후보 목록(줄마다 "경로 버전")
find_pythons() {
    local seen="" p v
    for p in /opt/homebrew/bin/python3* /usr/local/bin/python3* /usr/bin/python3 "$(command -v python3 2>/dev/null)"; do
        [ -x "$p" ] || continue
        case "$p" in *-config) continue ;; esac
        case "$seen" in *"|$p|"*) continue ;; esac
        v="$(py_ver "$p")" || continue
        [ -n "$v" ] || continue
        local minor="${v#3.}"
        [ "${v%%.*}" = "3" ] && [ "$minor" -ge 9 ] 2>/dev/null && [ "$minor" -le 13 ] && { seen="$seen|$p|"; echo "$p $v"; }
    done
}

# ---------- 설정 저장/읽기 (KEY=값 한 줄씩) ----------
save_cfg() { { echo "KIND=$1"; echo "PYTHON=$2"; echo "CONDA=$3"; echo "NAME=$4"; } > "$CFG"; }
KIND=""; PYTHON=""; CONDA=""; NAME=""
load_cfg() {
    KIND=""; PYTHON=""; CONDA=""; NAME=""
    [ -f "$CFG" ] || return 1
    while IFS='=' read -r k v; do
        case "$k" in KIND) KIND="$v" ;; PYTHON) PYTHON="$v" ;; CONDA) CONDA="$v" ;; NAME) NAME="$v" ;; esac
    done < "$CFG"
    [ -n "$PYTHON" ]
}
need_env() {
    load_cfg && [ -x "$PYTHON" ] && return 0
    tell "설치된 환경이 없습니다. 먼저 1번(설치)을 하세요."; return 1
}

# ---------- 1. 설치 ----------
PY=""   # new_venv / new_conda_env 가 고른 파이썬 경로
new_venv() {
    local list; list="$(find_pythons)"
    if [ -z "$list" ]; then
        warn "쓸 수 있는 파이썬(3.9~3.13)을 못 찾았습니다."
        if command -v brew >/dev/null 2>&1; then
            read -r -p "Homebrew 로 python@3.11 을 설치할까요? (y/N) " a
            [ "$a" = "y" ] && brew install python@3.11 && warn "끝나면 1번을 다시 하세요."
        else
            warn "  - Homebrew(https://brew.sh) 설치 뒤 'brew install python@3.11 git' 을 하거나, conda 를 설치하세요."
        fi
        return 1
    fi
    local i=0 line
    while IFS= read -r line; do i=$((i+1)); say " $i  $line"; done <<< "$list"
    read -r -p "사용할 파이썬 번호: " n
    local base=""; case "$n" in ''|*[!0-9]*) ;; *) base="$(sed -n "${n}p" <<< "$list" | cut -d' ' -f1)" ;; esac
    [ -n "$base" ] || { warn "취소했습니다."; return 1; }
    if [ -x "$VENV/bin/python" ]; then warn ".venv 가 이미 있어 다시 만들지 않고 패키지만 갱신합니다."
    else say "venv 만드는 중..."; "$base" -m venv "$VENV" || { err "venv 생성 실패"; return 1; }; fi
    PY="$VENV/bin/python"
}

new_conda_env() {   # $1 = find_conda_roots 결과
    local root name ver found n
    root="$(sed -n 1p <<< "$1")"
    if [ "$(wc -l <<< "$1")" -gt 1 ]; then
        say; say "어느 conda 에 만들까요?"; nl -w2 -s'  ' <<< "$1"
        read -r -p "번호 [1]: " n
        case "$n" in ''|*[!0-9]*) ;; *) found="$(sed -n "${n}p" <<< "$1")"; [ -n "$found" ] && root="$found" ;; esac
    fi
    read -r -p "환경 이름 [gitgui]: " name; name="${name:-gitgui}"
    found="$(find_conda_envs "$1" | awk -F/ -v n="$name" '$NF==n' | sed -n 1p)"
    if [ -n "$found" ]; then warn "환경 '$name' 이 이미 있어 그대로 씁니다: $found"
    else
        read -r -p "파이썬 버전 [3.11]: " ver; ver="${ver:-3.11}"
        say "conda 환경 만드는 중(몇 분 걸림)..."
        "$root/bin/conda" create -n "$name" "python=$ver" -y || { err "conda create 실패"; return 1; }
        found="$(find_conda_envs "$1" | awk -F/ -v n="$name" '$NF==n' | sed -n 1p)"
        [ -n "$found" ] || { err "만든 환경 '$name' 을 찾지 못했습니다."; return 1; }
    fi
    PY="$found/bin/python"
}

install_env() {
    say; say "[설치] conda(Anaconda·Miniforge)를 찾는 중..."
    local roots envs="" d label i=0 def="" k kind="conda" conda="" name=""
    roots="$(find_conda_roots)"
    if [ -n "$roots" ]; then
        while IFS= read -r d; do say "conda: $d"; done <<< "$roots"
        envs="$(find_conda_envs "$roots")"
        say; say "사용할 환경을 고르세요."
        def="n"   # base 말고 만들어 둔 환경이 없으면 새로 만드는 것이 기본값
        while IFS= read -r d; do
            [ -n "$d" ] || continue
            i=$((i+1))
            if [ -x "$d/bin/conda" ]; then label="base"; else label="$(basename "$d")"; def=""; fi
            say " $i  $label  (파이썬 $(py_ver "$d/bin/python"))  $d"
        done <<< "$envs"
        say " n  conda 새 환경 만들기"
    else
        warn "conda 를 찾지 못했습니다."
        command -v brew >/dev/null 2>&1 && say " m  Miniforge 설치(Homebrew)"
    fi
    say " v  시스템/Homebrew 파이썬으로 .venv 만들기 (권장 파이썬 3.9~3.13)"
    say " 0  취소"
    if [ -n "$def" ]; then read -r -p "선택 [Enter=n 새로 만들기]: " k; else read -r -p "선택: " k; fi
    k="${k:-$def}"
    PY=""
    case "$k" in
        n) [ -n "$roots" ] && new_conda_env "$roots" ;;
        v) new_venv; kind="venv" ;;
        m) [ -z "$roots" ] && brew install --cask miniforge && warn "끝나면 1번을 다시 하세요."; return ;;
        ''|0|*[!0-9]*) return ;;
        *) d="$(sed -n "${k}p" <<< "$envs")"; [ -n "$d" ] && PY="$d/bin/python" ;;
    esac
    [ -n "$PY" ] || return
    if [ "$kind" = "conda" ]; then
        name="$(basename "$(dirname "$(dirname "$PY")")")"
        conda="$(sed -n 1p <<< "$roots")"
        while IFS= read -r d; do case "$PY" in "$d"/*) conda="$d" ;; esac; done <<< "$roots"
    fi
    save_cfg "$kind" "$PY" "$conda" "$name"
    pip_install "$PY"
}

pip_install() {
    say; say "pip 와 패키지 설치 중..."
    # 프록시 옵션은 pip 자체를 올릴 때도 써야 한다(먼저 묻지 않으면 프록시 PC 에서 첫 명령이 멈춘다)
    read -r -p "pip 추가 옵션(프록시·저장소 등, 없으면 Enter): " extra
    # shellcheck disable=SC2086
    "$1" -m pip install --upgrade pip $extra
    # shellcheck disable=SC2086
    "$1" -m pip install -r "$REQ" $extra || { err "패키지 설치에 실패했습니다. 위 오류를 확인하세요."; return; }
    "$1" -c 'import PySide6;print("PySide6", PySide6.__version__, "설치됨")'
    ok "설치 완료."
}

# ---------- 실행 / 종료 ----------
# pgrep 은 정규식으로 찾는다. 경로에 + ( ) 같은 글자가 있어도 맞게 한다
app_pids() { pgrep -f "$(printf '%s' "$ROOT/run.py" | sed 's/[][\.*^$+?(){}|]/\\&/g')" 2>/dev/null; }

start_app() {   # $1 = wait 이면 끝날 때까지 기다림
    need_env || return
    [ -n "$(app_pids)" ] && { tell "이미 실행 중입니다. 창이 안 보이면 메뉴 4번(종료)을 한 뒤 다시 여세요."; return; }
    if [ "${1:-}" = "wait" ]; then
        say "실행 중... (창을 닫으면 메뉴로 돌아옵니다)"
        "$PYTHON" "$ROOT/run.py" "${APP_ARGS[@]+"${APP_ARGS[@]}"}"
    else
        nohup "$PYTHON" "$ROOT/run.py" "${APP_ARGS[@]+"${APP_ARGS[@]}"}" >/dev/null 2>&1 &
        ok "백그라운드로 실행했습니다(PID $!)."
    fi
}

stop_app() {
    local p; p="$(app_pids)"
    [ -z "$p" ] && { warn "실행 중인 GitGui 가 없습니다."; return; }
    for x in $p; do kill "$x" 2>/dev/null && ok "종료했습니다(PID $x)."; done
}

# ---------- 기타 ----------
show_info() {
    load_cfg || { warn "설정 없음(아직 설치 전)."; return; }
    say "종류: $KIND"; say "파이썬: $PYTHON"; say "버전: $(py_ver "$PYTHON")"
    say "실행 중: $(app_pids | wc -l | tr -d ' ') 개"
    [ -x "$PYTHON" ] && "$PYTHON" -m pip list 2>/dev/null | grep -E "^(PySide6|pip) "
    if command -v git >/dev/null 2>&1; then say "git: $(git --version)"
    else warn "git: 없음 — 'xcode-select --install' 또는 'brew install git' 을 하세요."; fi
}
# 만들기와 짝: 목록에서 골라 지운다. 다른 용도의 환경도 보이므로 이름을 그대로 입력해야 지운다.
remove_env() {
    load_cfg
    local roots dirs="" d i=0 n name used root inuse=0 a
    roots="$(find_conda_roots)"
    [ -n "$roots" ] && dirs="$(find_conda_envs "$roots" | while IFS= read -r d; do [ -x "$d/bin/conda" ] || echo "$d"; done)"
    [ -d "$VENV" ] && dirs="${dirs:+$dirs
}$VENV"
    [ -n "$dirs" ] || { warn "삭제할 환경이 없습니다(base 는 삭제할 수 없습니다)."; return; }
    say; say "[삭제] 지울 환경을 고르세요."
    while IFS= read -r d; do
        i=$((i+1)); used=""
        case "$PYTHON" in "$d"/*) used="  [GitGui 사용 중]" ;; esac
        say " $i  $(basename "$d")  $d$used"
    done <<< "$dirs"
    say " 0  취소"
    read -r -p "번호: " n
    d=""; case "$n" in ''|0|*[!0-9]*) ;; *) d="$(sed -n "${n}p" <<< "$dirs")" ;; esac
    [ -n "$d" ] || { warn "취소했습니다."; return; }
    name="$(basename "$d")"
    err "'$d' 를 설치된 패키지까지 모두 지웁니다. 되돌릴 수 없습니다."
    read -r -p "지우려면 환경 이름 '$name' 을 그대로 입력: " a
    [ "$a" = "$name" ] || { warn "취소했습니다."; return; }
    case "$PYTHON" in "$d"/*) inuse=1; stop_app ;; esac
    if [ "$d" = "$VENV" ]; then rm -rf "$VENV"
    else
        root="$(sed -n 1p <<< "$roots")"
        while IFS= read -r a; do case "$d" in "$a"/*) root="$a" ;; esac; done <<< "$roots"
        "$root/bin/conda" env remove -p "$d" -y || { err "삭제에 실패했습니다."; return; }
    fi
    [ "$inuse" = "1" ] && rm -f "$CFG"
    ok "삭제했습니다."
}

# ---------- 2. 바탕화면 앱(아이콘) ----------
# 더블클릭하면 메뉴 없이 앱만 실행되는 GitGui.app 을 바탕화면에 만든다(맥 기본 도구 sips·iconutil 사용).
make_desktop_app() {
    need_env || return
    local app="$HOME/Desktop/GitGui.app" icon="$ROOT/gitgui/assets/icon.png"
    rm -rf "$app"; mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources"
    cat > "$app/Contents/MacOS/gitgui" <<EOF
#!/usr/bin/env bash
exec bash "$HERE/gitgui_mac.sh" --run
EOF
    chmod +x "$app/Contents/MacOS/gitgui"
    cat > "$app/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleName</key><string>GitGui</string>
<key>CFBundleExecutable</key><string>gitgui</string>
<key>CFBundleIdentifier</key><string>local.gitgui.launcher</string>
<key>CFBundleIconFile</key><string>icon</string>
<key>CFBundlePackageType</key><string>APPL</string>
</dict></plist>
EOF
    if command -v sips >/dev/null && command -v iconutil >/dev/null && [ -f "$icon" ]; then
        local set; set="$(mktemp -d)/icon.iconset"; mkdir -p "$set"
        local s
        for s in 16 32 64 128 256; do sips -z $s $s "$icon" --out "$set/icon_${s}x${s}.png" >/dev/null 2>&1; done
        iconutil -c icns "$set" -o "$app/Contents/Resources/icon.icns" 2>/dev/null || warn "아이콘 변환에 실패했습니다(아이콘 없이 만듭니다)."
    fi
    ok "만들었습니다: $app"
    say "더블클릭하면 메뉴 없이 앱만 실행됩니다. 처음 열 때 '확인되지 않은 개발자' 경고가 나오면 우클릭 → 열기."
    say "폴더를 옮기면 이 메뉴에서 2번을 다시 하세요."
}

# ---------- 시작 ----------
[ -n "${GITGUI_MAC_NOMENU:-}" ] && return 0 2>/dev/null   # 시험용: 함수만 불러오고 메뉴는 열지 않는다
if [ "$RUN_ONLY" -eq 1 ]; then need_env && start_app; exit $?; fi
while true; do
    clear
    ok "=== GitGui (맥) ==="
    if load_cfg; then say "환경: $KIND  $PYTHON"; else warn "환경: (설치 전)"; fi
    say "실행 상태: $([ -n "$(app_pids)" ] && echo 실행\ 중 || echo 꺼짐)"
    say
    say " 1  설치 (처음 한 번: 파이썬 선택 + pip 설치)"
    say " 2  바탕화면에 앱(아이콘) 만들기 (아이콘 = 앱만 바로 실행)"
    say " 3  앱 실행 (GUI만)"
    say " 4  실행 중인 앱 종료"
    say " 5  패키지 갱신 (pip install -r requirements.txt)"
    say " 6  환경 정보"
    say " 7  환경 삭제 (목록에서 고르기)"
    say " 0  나가기 (실행 중인 앱은 그대로 둠)"
    read -r -p $'\n번호: ' m || exit 0
    nopause=0
    case "$m" in
        1) install_env ;;
        2) make_desktop_app ;;
        3) read -r -p "오류 로그를 보며 실행할까요? (y/N) " l
           if [ "$l" = "y" ]; then start_app wait; nopause=1; else start_app; fi ;;
        4) stop_app ;;
        5) need_env && pip_install "$PYTHON" ;;
        6) show_info ;;
        7) remove_env ;;
        0) exit 0 ;;
        *) warn "0~7 중에서 고르세요." ;;
    esac
    [ "$nopause" = "1" ] || pause
done
