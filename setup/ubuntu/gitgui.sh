#!/bin/bash
# GitGui 우분투(14.04 등 구형) 설치·실행·종료 메뉴 — 이 파일 하나로 모두 한다.
# 우분투 14.04 는 파이썬이 2.7 뿐이라, 20.04(focal) chroot 를 만들어 그 안에서 앱을 돌린다.
#
#   ./setup/ubuntu/gitgui.sh [저장소_경로]          번호 메뉴를 연다 (sudo 를 붙이지 않는다. 필요한 곳은 스크립트가 알아서 sudo 를 쓴다)
#   ./setup/ubuntu/gitgui.sh --run [저장소_경로]    메뉴 없이 앱만 실행(마운트 → 실행 → 종료 시 해제). 바탕화면 아이콘이 쓰는 방식
#
# 환경 변수
#   GITGUI_ROOT   chroot 위치 (기본 /opt/gitgui-root)
#   GITGUI_BINDS  /opt /var 처럼 자동으로 연결하지 않는 곳에 저장소가 있을 때 같이 연결할 폴더들 (공백 구분)
#   GITGUI_MIRROR 우분투 미러 주소 (기본 http://archive.ubuntu.com/ubuntu)
#   GITGUI_UMOUNT=1  메뉴 없이 마운트를 해제하고 끝낸다
# 프록시는 http_proxy / https_proxy 를 export 해 두면 설치 때 그대로 쓴다.

ROOT="${GITGUI_ROOT:-/opt/gitgui-root}"
SUITE=focal
MIRROR="${GITGUI_MIRROR:-http://archive.ubuntu.com/ubuntu}"
# 같은 경로로 연결할 호스트 폴더. 저장소와 이 프로그램이 이 안에 있어야 한다.
# /data /work 처럼 따로 만든 최상위 폴더도 연결한다. 연결하지 않으면 그곳을 가리키는 심볼릭 링크가 안에서 끊겨 저장소가 안 열린다.
# 시스템 폴더는 뺀다(/opt 는 chroot 자신이 있어 연결하면 안 된다).
extra_dirs() {
    local d
    for d in /*; do
        case "$d" in
            /bin|/boot|/cdrom|/dev|/etc|/home|/lib*|/lost+found|/media|/mnt|/opt|/proc|/root|/run|/sbin|/snap|/sys|/tmp|/usr|/var) ;;
            *) [ -d "$d" ] && printf '%s ' "$d" ;;
        esac
    done
}
BINDS="/home /tmp /media /mnt $(extra_dirs)$GITGUI_BINDS"
# ssh 에이전트(암호를 건 ssh 키)와 화면 인증 파일이 여기 있다
[ -d "/run/user/$(id -u)" ] && BINDS="$BINDS /run/user/$(id -u)"
HERE="$(cd "$(dirname "$0")/../.." && pwd -P)"
PYSIDE_SPEC='PySide6-Essentials>=6.6,<6.8'      # 6.7 까지가 focal 의 Python 3.8 을 지원한다. 앱은 Core/Gui/Widgets 만 쓴다.

say()  { printf '%s\n' "$*"; }
warn() { printf '\033[33m%s\033[0m\n' "$*"; }
ok()   { printf '\033[32m%s\033[0m\n' "$*"; }
err()  { printf '\033[31m%s\033[0m\n' "$*" >&2; }

if [ "$(id -u)" -eq 0 ]; then
    err "sudo 없이 일반 사용자로 실행하세요: bash $0"
    exit 1
fi

# 옵션과 저장소 경로 나누기. 심볼릭 링크를 풀어 실제 경로로 맞춘다(링크가 가리키는 곳도 연결 대상 안에 있어야 한다).
RUN_ONLY=0
ARGS=()
for a in "$@"; do
    if [ "$a" = "--run" ]; then RUN_ONLY=1
    elif [ -d "$a" ]; then ARGS+=("$(cd "$a" && pwd -P)")
    else ARGS+=("$a"); fi
done

installed() { [ -x "$ROOT/bin/bash" ]; }
need_installed() { installed || { warn "chroot 환경이 없습니다. 먼저 메뉴 1번(설치)을 하세요."; return 1; }; }

# 이 chroot 에서 앱이 실행 중인지 본다(다른 창이 떠 있으면 마운트를 해제하면 안 된다).
# pgrep 은 정규식으로 찾는다. 경로에 + ( ) 같은 글자가 있어도 맞게 한다
literal() { printf '%s' "$1" | sed 's/[][\.*^$+?(){}|]/\\&/g'; }
app_pids() { pgrep -f "$(literal "$HERE/run.py")" 2>/dev/null; }
app_running() { pgrep -f "chroot $(literal "$ROOT") /usr/bin/setpriv" >/dev/null 2>&1; }
mounts_under() { awk -v r="$ROOT" 'index($2, r "/") == 1 {print $2}' /proc/mounts; }

# ---------- 마운트 ----------
check_bound() {
    local b
    for b in $BINDS; do case "$1/" in "$b"/*) return 0;; esac; done
    err "경고: $1 는 chroot 에 연결되지 않습니다. GITGUI_BINDS=\"$1\" 를 앞에 붙여 다시 실행하세요."
    return 1
}

# 아직 연결되지 않은 것만 연결한다(sudo 한 번). --rbind: /mnt/hdd_data 처럼 그 아래 따로 마운트된 디스크도 보이게 한다.
mount_all() {
    check_bound "$HERE" || return 1
    local a
    for a in "${ARGS[@]}"; do [ -d "$a" ] && { check_bound "$a" || return 1; }; done
    sudo bash -c '
    ROOT="$1"; PW="$2"; GR="$3"; shift 3
    # ssh 는 사용자 번호가 계정 목록에 없으면 "No user exists for uid" 로 끝난다. 지금 사용자를 안쪽 목록에 넣는다
    n=$(echo "$PW" | cut -d: -f3); [ -z "$n" ] || cut -d: -f3 "$ROOT/etc/passwd" | grep -qx "$n" || echo "$PW" >> "$ROOT/etc/passwd"
    n=$(echo "$GR" | cut -d: -f3); [ -z "$n" ] || cut -d: -f3 "$ROOT/etc/group" | grep -qx "$n" || echo "$GR" >> "$ROOT/etc/group"
    for d in proc sys dev dev/pts; do mountpoint -q "$ROOT/$d" || mount --bind "/$d" "$ROOT/$d"; done
    for b in "$@"; do
        [ -d "$b" ] || continue
        mkdir -p "$ROOT$b"
        # rslave: 이것이 없으면 여기서 해제할 때 호스트의 원래 디스크(/mnt/hdd 등)까지 해제된다(16.04 이후)
        mountpoint -q "$ROOT$b" || { mount --rbind "$b" "$ROOT$b" && mount --make-rslave "$ROOT$b"; }
    done
    cp /etc/hosts "$ROOT/etc/hosts"      # 여기에만 적어 둔 사내 서버 이름도 찾게 한다
    cp /etc/resolv.conf "$ROOT/etc/resolv.conf"
    ' _ "$ROOT" "$(getent passwd "$(id -u)")" "$(getent group "$(id -g)")" $BINDS || return 1
    say "마운트했습니다."
}

# chroot 아래에 연결된 것을 모두 찾아 안쪽(깊은 경로)부터 해제한다.
umount_all() {
    if app_running; then
        warn "실행 중인 앱이 있어 마운트를 해제하지 않습니다. 앱을 모두 끈 뒤 다시 하세요."
        return 0
    fi
    sudo bash -c '
    awk -v r="$1" "index(\$2, r \"/\") == 1 {print \$2}" /proc/mounts | sort -r | while read -r m; do
        m=$(printf "%b" "$m")      # 이름에 공백이 있는 디스크는 \040 으로 적혀 있다
        umount "$m" 2>/dev/null || umount -l "$m"
    done
    ' _ "$ROOT"
    say "마운트를 해제했습니다."
}

# ---------- 1. 설치 (최초 1회) ----------
# 아래 내용은 root 권한으로 돈다. 설치 중에만 sudo 를 쓴다.
INSTALL_BODY='
set -e
echo "== 1/5 debootstrap 준비"
command -v debootstrap >/dev/null || { apt-get update && apt-get install -y debootstrap; }
# 14.04 의 debootstrap 은 focal 스크립트가 없다. gutsy 스크립트를 가리키게 한다(공식 우회 방법).
[ -e "/usr/share/debootstrap/scripts/$SUITE" ] || ln -s gutsy "/usr/share/debootstrap/scripts/$SUITE"

echo "== 2/5 기본 시스템 내려받기 ($ROOT, 약 300MB)"
if [ -x "$ROOT/bin/bash" ] && [ ! -d "$ROOT/debootstrap" ]; then      # 받다가 끊기면 debootstrap 폴더가 남는다. 다시 받는다
    echo "이미 있습니다. 건너뜁니다."
else
    # 14.04 의 키링에 focal 서명 키가 없을 수 있다. 검증 실패 시에만 검증 없이 다시 시도한다.
    if ! debootstrap --variant=minbase "$SUITE" "$ROOT" "$MIRROR"; then
        echo "경고: 서명 검증이 실패했습니다. 공식 미러($MIRROR)에서 검증 없이 다시 받습니다." >&2
        debootstrap --no-check-gpg --variant=minbase "$SUITE" "$ROOT" "$MIRROR"
    fi
fi

echo "== 3/5 설치용 임시 마운트"
for d in proc sys dev dev/pts; do mountpoint -q "$ROOT/$d" || mount --bind "/$d" "$ROOT/$d"; done
cp /etc/resolv.conf "$ROOT/etc/resolv.conf"
trap "umount \"$ROOT/dev/pts\" \"$ROOT/dev\" \"$ROOT/sys\" \"$ROOT/proc\" 2>/dev/null || true" EXIT

echo "== 4/5 패키지 설치 (python3, git, Qt 실행용 라이브러리, 한글 글꼴)"
cat > "$ROOT/etc/apt/sources.list" <<EOF
deb $MIRROR $SUITE main universe
deb $MIRROR $SUITE-updates main universe
deb $MIRROR $SUITE-security main universe
EOF
chroot "$ROOT" /bin/bash -e <<EOS
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y --no-install-recommends \
    python3 python3-pip python3-venv git openssh-client ca-certificates locales \
    fonts-nanum fontconfig \
    libgl1 libegl1 libglib2.0-0 libdbus-1-3 libfontconfig1 libxkbcommon0 libxkbcommon-x11-0 \
    libxcb-cursor0 libxcb-icccm4 libxcb-image0 libxcb-keysyms1 libxcb-randr0 \
    libxcb-render-util0 libxcb-shape0 libxcb-xinerama0 libxcb-xkb1 libxcb-sync1 libxcb-xfixes0
locale-gen ko_KR.UTF-8
fc-cache -f
apt-get clean
EOS

echo "== 5/5 PySide6 설치 (pip, 약 300MB)"
chroot "$ROOT" /bin/bash -e -c "python3 -m pip install --upgrade pip && python3 -m pip install --no-cache-dir \"$PYSIDE_SPEC\""
echo "설치 끝."
'

do_install() {
    if installed; then
        warn "이미 설치되어 있습니다($ROOT). 패키지만 갱신하려면 5번을 쓰세요."
        read -r -p "그래도 설치 과정을 다시 돌릴까요? (y/N) " a; [ "$a" = "y" ] || return 0
    fi
    say "설치에는 root 권한(sudo 비밀번호)과 인터넷이 필요하고 10~30분 걸립니다."
    sudo env "ROOT=$ROOT" "SUITE=$SUITE" "MIRROR=$MIRROR" "PYSIDE_SPEC=$PYSIDE_SPEC" \
        ${http_proxy:+"http_proxy=$http_proxy"} ${https_proxy:+"https_proxy=$https_proxy"} \
        bash -c "$INSTALL_BODY" || { err "설치에 실패했습니다. 위 오류를 확인하세요."; return 1; }
    ok "설치 완료. 이제 3번(앱 실행)을 쓰세요."
}

# ---------- 2. 바탕화면/메뉴 아이콘 ----------
make_desktop() {   # $1 = 만들 .desktop 경로
    cat > "$1" <<EOF
[Desktop Entry]
Type=Application
Name=GitGui
Comment=개인용 Git UI
Exec=bash "$HERE/setup/ubuntu/gitgui.sh" --run
Icon=$HERE/gitgui/assets/icon.png
Terminal=true
Categories=Development;
EOF
    chmod +x "$1"
    say "만들었습니다: $1"
}

do_desktop() {
    chmod +x "$HERE"/setup/ubuntu/*.sh 2>/dev/null
    sed -i 's/\r$//' "$HERE"/setup/ubuntu/*.sh 2>/dev/null   # 윈도우에서 복사하며 생긴 CRLF 제거
    mkdir -p "$HOME/.local/share/applications"
    make_desktop "$HOME/.local/share/applications/gitgui.desktop"
    local d
    for d in "$HOME/바탕화면" "$HOME/Desktop"; do
        [ -d "$d" ] && { make_desktop "$d/GitGui.desktop"; break; }
    done
    say "아이콘을 더블클릭하면 메뉴 없이 앱만 실행됩니다(터미널이 열려 sudo 비밀번호를 묻습니다)."
    say "바탕화면 아이콘이 '실행 허용' 을 물으면 허용하세요(우클릭 → 속성 → 권한)."
}

# ---------- 3. 앱 실행 ----------
# 일반 사용자 권한으로 chroot 안에서 실행한다. 화면(X11)·ssh 키·git 설정은 홈 폴더로 그대로 쓴다.
# 14.04 의 chroot 는 --userspec 를 쓰면 20.04 의 libnss 를 잘못 불러 멈춘다.
# 그래서 root 로 들어간 뒤, 안쪽 20.04 의 setpriv 가 숫자 ID 로 권한을 낮춘다.
run_app() {
    sudo chroot "$ROOT" /usr/bin/setpriv \
        --reuid="$(id -u)" --regid="$(id -g)" --groups="$(id -G | tr ' ' ',')" \
        /usr/bin/env \
        HOME="$HOME" USER="$(id -un)" \
        DISPLAY="$DISPLAY" XAUTHORITY="${XAUTHORITY:-$HOME/.Xauthority}" \
        SSH_AUTH_SOCK="$SSH_AUTH_SOCK" \
        LANG=ko_KR.UTF-8 LC_ALL=ko_KR.UTF-8 \
        QT_QPA_PLATFORM=xcb QT_XCB_GL_INTEGRATION=none GITGUI_RESTART_EXIT=1 \
        PATH=/usr/local/bin:/usr/bin:/bin \
        python3 "$HERE/run.py" "${ARGS[@]}" \
        2> >(grep --line-buffered -v 'OpenType support missing' >&2)   # 글꼴 경고(동작에 영향 없음)만 거른다
}

do_run() {   # 마운트 → 실행 → (앱이 끝나면) 마운트 해제
    need_installed || return 1
    mount_all || return 1
    local rc=0
    # 종료 코드 75 = 앱이 "언어 변경 후 다시 시작"을 요청함. 마운트를 유지한 채 다시 띄운다.
    while :; do
        rc=0
        run_app || rc=$?
        [ "$rc" -eq 75 ] || break
    done
    [ "$rc" -eq 0 ] || warn "프로그램이 오류 코드 $rc 로 끝났습니다."
    umount_all
    return "$rc"
}

# ---------- 4. 앱 종료 ----------
do_stop() {
    local p; p="$(app_pids)"
    if [ -z "$p" ]; then warn "실행 중인 GitGui 가 없습니다."
    else for x in $p; do kill "$x" 2>/dev/null && ok "종료했습니다(PID $x)."; done; sleep 1; fi
    installed && umount_all
}

# ---------- 5. 패키지 갱신 ----------
do_update() {
    need_installed || return 1
    mount_all || return 1
    sudo chroot "$ROOT" /bin/bash -c "python3 -m pip install --upgrade pip && python3 -m pip install --upgrade \"$PYSIDE_SPEC\"" \
        && ok "패키지를 갱신했습니다." || err "패키지 갱신에 실패했습니다."
    umount_all
}

# ---------- 6. 환경 정보 ----------
do_info() {
    say "chroot 위치: $ROOT ($(installed && echo 설치됨 || echo 없음))"
    say "앱 폴더: $HERE"
    say "실행 중: $(app_pids | wc -l) 개   마운트: $(mounts_under | wc -l) 개"
    command -v git >/dev/null && say "호스트 git: $(git --version)"
    if installed; then
        say "chroot 크기: $(sudo du -sh "$ROOT" 2>/dev/null | cut -f1)"
        sudo chroot "$ROOT" /bin/bash -c 'python3 --version; python3 -m pip list 2>/dev/null | grep -E "^(PySide6|pip) "; git --version' 2>/dev/null
    fi
}

# ---------- 7. 환경 삭제 ----------
do_remove() {
    need_installed || return 1
    do_stop
    if [ -n "$(mounts_under)" ]; then
        err "마운트가 남아 있어 삭제하지 않습니다(삭제하면 /home 등 실제 파일이 지워질 수 있습니다). 앱을 모두 끈 뒤 다시 하세요."
        return 1
    fi
    read -r -p "'$ROOT' 를 통째로 삭제합니다. 되돌릴 수 없습니다. 삭제할까요? (y/N) " a
    [ "$a" = "y" ] || return 0
    sudo rm -rf --one-file-system "$ROOT" && ok "삭제했습니다."
}

# ---------- 시작 ----------
[ -n "$GITGUI_UMOUNT" ] && { umount_all; exit 0; }
if [ "$RUN_ONLY" -eq 1 ]; then
    do_run; rc=$?
    # 아이콘으로 열면 끝나자마자 터미널이 닫혀 오류를 읽을 수 없다
    [ "$rc" -ne 0 ] && [ -t 0 ] && read -r -p "실패했습니다. Enter 를 누르면 닫습니다. " _
    exit "$rc"
fi
[ -n "$GITGUI_UBUNTU_NOMENU" ] && return 0 2>/dev/null   # 시험용: 함수만 불러오고 메뉴는 열지 않는다

while true; do
    echo
    ok "===== GitGui (우분투 chroot) ====="
    say "chroot: $(installed && echo 설치됨 || echo '(설치 전)')   실행 상태: $([ -n "$(app_pids)" ] && echo '실행 중' || echo 꺼짐)"
    say " 1) 설치 (처음 한 번: 20.04 chroot + python + PySide6)"
    say " 2) 바탕화면/메뉴 아이콘 만들기 (아이콘 = 앱만 바로 실행)"
    say " 3) 앱 실행 (GUI만 — 마운트 → 실행 → 끝나면 해제)"
    say " 4) 실행 중인 앱 종료"
    say " 5) 패키지 갱신 (chroot 안 pip)"
    say " 6) 환경 정보"
    say " 7) 환경 삭제"
    say " 0) 나가기"
    read -r -p "번호를 고르세요: " n || exit 0
    case "$n" in
        1) do_install ;;
        2) do_desktop ;;
        3) do_run ;;
        4) do_stop ;;
        5) do_update ;;
        6) do_info ;;
        7) do_remove ;;
        0) exit 0 ;;
        *) warn "0~7 중에서 고르세요." ;;
    esac
done
