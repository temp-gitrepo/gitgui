# -*- coding: utf-8 -*-
"""GitGui 를 실행 파일로 빌드한다(PyInstaller 필요). 지금 쓰는 운영체제용으로만 만들어진다.

    python tools/build_exe.py

결과: dist/GitGui.exe 파일 하나. 이 파일만 옮겨서 쓴다. 쓰는 PC 에도 git 은 있어야 한다.
실행할 때마다 임시 폴더에 압축을 풀기 때문에 폴더 방식보다 시작이 조금 느리다.
"""
import os
import shutil
import sys

import PyInstaller.__main__
from PyInstaller.building import build_main

# 아나콘다 환경을 활성화하지 않고 실행하면 ffi.dll 같은 DLL 을 못 찾아 exe 가 시작하자마자 죽는다.
_dll_dir = os.path.join(sys.prefix, "Library", "bin")
if os.path.isdir(_dll_dir):
    os.environ["PATH"] = _dll_dir + os.pathsep + os.environ.get("PATH", "")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ASSETS = os.path.join(ROOT, "gitgui", "assets")

sys.path.insert(0, ROOT)
from gitgui import __version__   # noqa: E402

# 윈도우 파일 속성 > 자세히 탭에 보일 버전 정보
_num = tuple(([int(x) for x in __version__.split(".")] + [0, 0, 0, 0])[:4])
_version_file = os.path.join(ROOT, "build", "version_info.txt")
os.makedirs(os.path.dirname(_version_file), exist_ok=True)
_strings = {"ProductName": "GitGui", "FileDescription": "GitGui", "FileVersion": __version__,
            "ProductVersion": __version__, "OriginalFilename": "GitGui.exe"}
with open(_version_file, "w", encoding="utf-8") as f:
    f.write("VSVersionInfo(ffi=FixedFileInfo(filevers=%r, prodvers=%r), kids=["
            "StringFileInfo([StringTable('040904B0', [%s])]), VarFileInfo([VarStruct('Translation', [1033, 1200])])])"
            % (_num, _num, ", ".join("StringStruct(%r, %r)" % kv for kv in _strings.items())))

# exe 맨 바깥의 MSVCP140.dll 은 뺀다. 끼어든 보안 프로그램 DLL 이 이것을 잡고 있으면 끌 때
# "Failed to remove temporary directory" 경고가 뜬다. Qt 는 PySide6·shiboken6 폴더의 것을 쓴다.
_assemble = build_main.Analysis.assemble


def _assemble_without_root_msvcp(self):
    _assemble(self)
    self.binaries[:] = [b for b in self.binaries if b[0].lower() != "msvcp140.dll"]


build_main.Analysis.assemble = _assemble_without_root_msvcp

PyInstaller.__main__.run([
    "--version-file", _version_file,
    os.path.join(ROOT, "run.py"),
    "--name", "GitGui",
    "--onefile",                                    # exe 하나로 (딸린 _internal 폴더 없음)
    "--windowed",                                   # 검은 콘솔 창 없이
    "--noconfirm",
    "--icon", os.path.join(ASSETS, "icon.ico"),
    "--add-data", ASSETS + os.pathsep + "gitgui/assets",
    # 함께 배포해야 하는 라이선스 문서도 exe 안에 넣는다
    "--add-data", os.path.join(ROOT, "LICENSE") + os.pathsep + ".",
    "--add-data", os.path.join(ROOT, "docs", "licenses") + os.pathsep + "licenses",
    "--distpath", os.path.join(ROOT, "dist"),
    "--workpath", os.path.join(ROOT, "build"),
    "--specpath", os.path.join(ROOT, "build"),
])

# 예전 폴더 방식의 결과(dist/GitGui)가 남아 있으면 헷갈리므로 지운다
shutil.rmtree(os.path.join(ROOT, "dist", "GitGui"), ignore_errors=True)

# build 는 빌드 중간 파일(여기의 exe 는 실행되지 않는다). 성공하면 지우고, 실패하면 위에서 멈춰 원인 확인용으로 남는다.
shutil.rmtree(os.path.join(ROOT, "build"), ignore_errors=True)
