#!/bin/bash
# 우분투 14.04 용 gitgui .deb 를 만든다. 결과: dist/gitgui_<버전>_amd64.deb
#
#   sudo bash tools/build_deb.sh        (우분투 또는 WSL 우분투에서)
#
# 이 .deb 는 다른 패키지에 의존하지 않는다. python, git, Qt, glibc, 글꼴까지 20.04 것을
# /opt/gitgui 안에 담는다. 14.04 의 기존 패키지는 설치·업그레이드하지 않는다.
#
# 빌드는 20.04 chroot(기본 /var/tmp/gitgui-deb/focal) 안에서 한다. 지우면 다음에 다시 받는다.
set -e

if [ "$1" != "--inside" ]; then
    # ---------- 바깥: 20.04 chroot 를 준비하고 그 안에서 이 스크립트를 다시 부른다 ----------
    [ "$(id -u)" -eq 0 ] || { echo "sudo 로 실행하세요: sudo bash $0" >&2; exit 1; }
    SRC="$(cd "$(dirname "$0")/.." && pwd -P)"
    ROOT="${GITGUI_DEB_ROOT:-/var/tmp/gitgui-deb}/focal"
    MIRROR="${GITGUI_MIRROR:-http://archive.ubuntu.com/ubuntu}"
    command -v debootstrap >/dev/null || { apt-get update; apt-get install -y debootstrap; }
    # 받다가 끊기면 debootstrap 폴더가 남는다. 다시 받는다
    { [ -x "$ROOT/usr/bin/apt-get" ] && [ ! -d "$ROOT/debootstrap" ]; } || debootstrap --variant=minbase focal "$ROOT" "$MIRROR"
    printf 'deb %s focal main universe\ndeb %s focal-updates main universe\ndeb %s focal-security main universe\n' \
        "$MIRROR" "$MIRROR" "$MIRROR" > "$ROOT/etc/apt/sources.list"
    cp /etc/resolv.conf "$ROOT/etc/resolv.conf"
    rm -rf "$ROOT/src" "$ROOT/out" && mkdir -p "$ROOT/src" "$ROOT/out"
    cp -r "$SRC/gitgui" "$SRC/run.py" "$SRC/LICENSE" "$SRC/docs" "$SRC/tools" "$ROOT/src/"
    trap 'umount "$ROOT/dev/pts" "$ROOT/dev" "$ROOT/proc" 2>/dev/null || true' EXIT
    for d in proc dev dev/pts; do mountpoint -q "$ROOT/$d" || mount --bind "/$d" "$ROOT/$d"; done
    chroot "$ROOT" /usr/bin/env -i PATH=/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin HOME=/root LC_ALL=C.UTF-8 \
        http_proxy="$http_proxy" https_proxy="$https_proxy" bash /src/tools/build_deb.sh --inside
    mkdir -p "$SRC/dist"
    cp "$ROOT"/out/*.deb "$SRC/dist/"
    ls -lh "$SRC"/dist/*.deb
    exit 0
fi

# ---------- 안: 20.04 chroot ----------
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y --no-install-recommends \
    python3 python3-pip git ca-certificates binutils xz-utils fonts-nanum fonts-dejavu-core \
    libgl1 libegl1 libglib2.0-0 libdbus-1-3 libfontconfig1 libfreetype6 libxkbcommon0 libxkbcommon-x11-0 \
    libxcb-cursor0 libxcb-icccm4 libxcb-image0 libxcb-keysyms1 libxcb-randr0 libx11-xcb1 \
    libxcb-render-util0 libxcb-shape0 libxcb-xinerama0 libxcb-xkb1 libxcb-sync1 libxcb-xfixes0
python3 -m pip install -q --upgrade 'pip<25' patchelf    # 20.04 기본 pip 는 최신 wheel 태그를 모른다

PREFIX=/opt/gitgui
PKG=/tmp/pkg
APP=$PKG$PREFIX
DEST=$APP/usr/lib/python3/dist-packages    # 담아 간 python 이 환경 변수 없이 찾는 위치
rm -rf "$PKG" && mkdir -p "$APP"/usr/bin "$APP"/usr/lib "$APP"/usr/share "$APP"/lib "$APP"/fonts "$DEST" "$APP"/app

echo "== 앱, python, git 복사"
cp -r /src/gitgui /src/run.py "$APP/app/"
cp -r /src/LICENSE /src/docs/licenses "$APP/"
find "$APP/app" -name __pycache__ -prune -exec rm -rf {} +
# 원본 .py 는 담지 않는다. 주석·설명 문자열을 뺀 .pyc 만 남긴다(-OO).
python3 -OO -m compileall -q -b -d "$PREFIX/app" "$APP/app"
find "$APP/app" -name '*.py' -delete
cp /usr/bin/python3.8 /usr/bin/git "$APP/usr/bin/"
cp -a /usr/lib/python3.8 "$APP/usr/lib/"
rm -rf "$APP"/usr/lib/python3.8/{test,config-3.8-*,tkinter,idlelib,ensurepip,lib2to3,pydoc_data}
find "$APP/usr/lib/python3.8" -name __pycache__ -prune -exec rm -rf {} +
# 패키지 밖을 가리키는 링크(sitecustomize 등)는 실제 파일로 바꾼다.
find "$APP/usr/lib/python3.8" -type l | while read -r l; do
    t=$(readlink -f "$l"); rm "$l"; [ -f "$t" ] && cp "$t" "$l"
done
cp -a /usr/lib/git-core "$APP/usr/lib/"
cp -a /usr/share/git-core "$APP/usr/share/"
# git-core 안의 git 복사본은 usr/bin/git 하나를 가리키게 한다.
for f in "$APP"/usr/lib/git-core/*; do
    if [ -f "$f" ] && [ ! -L "$f" ] && cmp -s "$f" /usr/bin/git; then ln -sf ../../bin/git "$f"; fi
done

echo "== PySide6"
python3 -m pip install -q --target "$DEST" 'PySide6-Essentials>=6.6,<6.8'
rm -rf "$DEST"/bin
# 앱은 Core/Gui/Widgets 만 쓴다. 나머지 Qt 모듈과 개발 도구는 뺀다.
Q=$DEST/PySide6
find "$Q" -maxdepth 1 -name 'Qt*.abi3.so' ! -name 'QtCore*' ! -name 'QtGui*' ! -name 'QtWidgets*' -delete
find "$Q" -maxdepth 1 -type f -executable ! -name '*.so*' -delete
find "$Q" -maxdepth 1 -name '*.pyi' -delete
rm -rf "$Q"/{include,typesystems,glue,scripts,support,QtAsyncio} "$Q"/Qt/{qml,libexec,metatypes,modules,sbom}
find "$Q/Qt/translations" -mindepth 1 ! -name qtbase_ko.qm -delete    # 창의 기본 버튼 한국어
find "$Q/Qt/lib" -name 'libQt6*' ! -name 'libQt6Core.*' ! -name 'libQt6Gui.*' ! -name 'libQt6Widgets.*' \
    ! -name 'libQt6DBus.*' ! -name 'libQt6XcbQpa.*' ! -name 'libQt6OpenGL.*' -delete
find "$Q/Qt/plugins" -mindepth 1 -maxdepth 1 ! -name platforms ! -name imageformats ! -name platforminputcontexts -exec rm -rf {} +
find "$Q/Qt/plugins/platforms" -type f ! -name libqxcb.so ! -name libqoffscreen.so -delete
rm -f "$Q"/libpyside6qml* "$Q"/Qt/plugins/imageformats/{libqpdf,libqsvg}.so "$Q"/Qt/plugins/platforminputcontexts/libqtvirtualkeyboardplugin.so
# 14.04 커널(3.13)에서 Qt 를 못 읽게 만드는 최소 커널 표시를 지운다.
strip --remove-section=.note.ABI-tag "$Q"/Qt/lib/libQt6Core.so.6

echo "== 공유 라이브러리 수집"
is_elf() { [ "$(head -c4 "$1" 2>/dev/null | tail -c3)" = "ELF" ]; }
elfs() { find "$APP" -type f | while read -r f; do if is_elf "$f"; then echo "$f"; fi; done; }
SYS=/usr/lib/x86_64-linux-gnu
# dlopen 으로만 불려서 ldd 에 안 잡히는 것: 사용자/주소 조회(NSS), gcc 런타임
for f in libnss_files.so.2 libnss_dns.so.2 libnss_compat.so.2 libresolv.so.2 libgcc_s.so.1; do
    cp -L "/lib/x86_64-linux-gnu/$f" "$APP/lib/"
done
elfs | while read -r f; do
    LD_LIBRARY_PATH="$Q/Qt/lib:$Q:$DEST/shiboken6" ldd "$f" 2>/dev/null || true
done > /tmp/ldd.txt
if grep -q 'not found' /tmp/ldd.txt; then echo "없는 라이브러리:"; grep 'not found' /tmp/ldd.txt | sort -u; exit 1; fi
awk '$2 == "=>" && $3 ~ /^\// {print $3}' /tmp/ldd.txt | sort -u | while read -r so; do
    case "$so" in "$APP"/*) ;; *) cp -L "$so" "$APP/lib/$(basename "$so")";; esac
done
cp -L /lib64/ld-linux-x86-64.so.2 "$APP/lib/"

echo "== 실행 파일과 라이브러리가 /opt/gitgui/lib 를 먼저 보게 바꾸기"
GLIBC='^(ld-linux.*|libc|libm|libdl|libpthread|librt|libutil|libresolv|libnss_.*)\.so'
elfs | while read -r f; do
    if basename "$f" | grep -qE "$GLIBC"; then continue; fi
    old=$(patchelf --print-rpath "$f")
    # DT_RPATH 로 넣는다(RUNPATH 는 간접 의존에 적용되지 않아 14.04 의 옛 라이브러리가 섞인다).
    patchelf --force-rpath --set-rpath "${old:+$old:}$PREFIX/lib" "$f"
    if readelf -l "$f" | grep -q INTERP; then patchelf --set-interpreter "$PREFIX/lib/ld-linux-x86-64.so.2" "$f"; fi
done

echo "== 인증서, 글꼴"
cp /etc/ssl/certs/ca-certificates.crt "$APP/ca.crt"    # 14.04 에 인증서 파일이 없을 때만 쓴다
cp -L /usr/share/fonts/truetype/nanum/*.ttf /usr/share/fonts/truetype/dejavu/*.ttf "$APP/fonts/"
cat > "$APP/fonts.conf" <<EOF
<?xml version="1.0"?>
<!DOCTYPE fontconfig SYSTEM "fonts.dtd">
<fontconfig>
  <dir>$PREFIX/fonts</dir>
  <dir>/usr/share/fonts</dir>
  <dir>/usr/local/share/fonts</dir>
  <dir>~/.fonts</dir>
  <include ignore_missing="yes">/etc/fonts/conf.d</include>
  <cachedir>~/.cache/gitgui-fontconfig</cachedir>
  <alias><family>sans-serif</family><prefer><family>NanumGothic</family><family>DejaVu Sans</family></prefer></alias>
  <alias><family>monospace</family><prefer><family>DejaVu Sans Mono</family><family>NanumGothicCoding</family></prefer></alias>
</fontconfig>
EOF

echo "== 실행 명령, 메뉴 아이콘, 패키지"
mkdir -p "$PKG/usr/bin" "$PKG/usr/share/applications" "$PKG/usr/share/icons/hicolor/256x256/apps" "$PKG/DEBIAN"
cat > "$PKG/usr/bin/gitgui" <<EOF
#!/bin/sh
# GitGui 실행. 필요한 것은 모두 $PREFIX 안의 것을 쓴다.
# 여기서 정한 환경 변수는 git 훅·ssh 같은 14.04 의 원래 프로그램에도 전해진다.
# LOCPATH, GCONV_PATH, LD_LIBRARY_PATH 처럼 그 프로그램을 죽일 수 있는 것은 넣지 않는다.
P=$PREFIX
unset PYTHONHOME PYTHONPATH QT_PLUGIN_PATH QT_QPA_PLATFORMTHEME QT_STYLE_OVERRIDE
export PYTHONUTF8=1
export PATH="\$P/usr/bin:\$PATH"
export GIT_EXEC_PATH="\$P/usr/lib/git-core" GIT_TEMPLATE_DIR="\$P/usr/share/git-core/templates"
export LC_ALL=C.UTF-8
[ -n "\$GIT_SSL_CAINFO" ] || [ -e /etc/ssl/certs/ca-certificates.crt ] || export GIT_SSL_CAINFO="\$P/ca.crt"
export FONTCONFIG_FILE="\$P/fonts.conf" QT_XCB_GL_INTEGRATION=none
exec "\$P/usr/bin/python3.8" -s "\$P/app/run.pyc" "\$@"
EOF
chmod 755 "$PKG/usr/bin/gitgui"
cp "$APP/app/gitgui/assets/icon.png" "$PKG/usr/share/icons/hicolor/256x256/apps/gitgui.png"
cat > "$PKG/usr/share/applications/gitgui.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=GitGui
Comment=Git UI
Exec=gitgui %f
Icon=gitgui
Terminal=false
Categories=Development;
EOF
VERSION=$(sed -n 's/^__version__ *= *"\([^"]*\)".*/\1/p' /src/gitgui/__init__.py)
chmod -R u=rwX,go=rX "$PKG"
cat > "$PKG/DEBIAN/control" <<EOF
Package: gitgui
Version: $VERSION
Architecture: amd64
Maintainer: gitgui <noreply@localhost>
Installed-Size: $(du -sk "$APP" | cut -f1)
Section: devel
Priority: optional
Description: Git UI (self-contained build for Ubuntu 14.04 and later)
 Bundles its own Python, Qt, git and C library under /opt/gitgui.
EOF
# 14.04 의 dpkg 는 설치 정보(control.tar)는 gzip, 내용(data.tar)은 xz 까지만 푼다.
dpkg-deb -Zxz --no-uniform-compression --build "$PKG" "/out/gitgui_${VERSION}_amd64.deb"
