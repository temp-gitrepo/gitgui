@echo off
chcp 65001 >nul
rem 우분투 14.04 용 deb 빌드. 더블클릭 한 번으로 끝낸다.
rem WSL 우분투가 없으면 설치하고, 그 안에서 tools/build_deb.sh 를 돌려 dist 에 만든다.
rem 나머지 도구(debootstrap 등)는 build_deb.sh 가 알아서 설치한다.
set "WSL_UTF8=1"

call :find_ubuntu
if defined DISTRO goto build

echo WSL 우분투가 없습니다. 지금 설치합니다. 관리자 권한을 묻는 창이 뜨면 "예"를 누르세요.
powershell -NoProfile -Command "Start-Process wsl.exe -ArgumentList '--install','-d','Ubuntu-22.04','--no-launch' -Verb RunAs -Wait"
call :find_ubuntu
if defined DISTRO goto build

rem 내려받기만 되고 등록이 안 된 경우(사용자 이름 입력 없이 root 로 등록한다)
where ubuntu2204.exe >nul 2>&1 && ubuntu2204.exe install --root
call :find_ubuntu
if defined DISTRO goto build

echo.
echo 아직 WSL 우분투를 쓸 수 없습니다.
echo  1. PC 를 재부팅한 뒤 이 파일을 다시 실행하세요. (처음 설치하면 대부분 필요합니다)
echo  2. 그래도 안 되면 BIOS 에서 가상화(VT-x / SVM)를 켜세요.
pause
exit /b 1

:build
echo %DISTRO% 에서 deb 를 빌드합니다. 처음 한 번은 20.04 환경을 내려받아 몇 분 걸립니다.
wsl.exe -d %DISTRO% -u root --cd "%~dp0..\.." -- bash tools/build_deb.sh
if errorlevel 1 (
    echo.
    echo 빌드에 실패했습니다. 위의 마지막 줄들을 확인하세요.
    pause
    exit /b 1
)
echo.
echo 빌드 완료: dist 폴더의 gitgui_버전_amd64.deb
pause
exit /b 0

:find_ubuntu
rem 이름이 Ubuntu 로 시작하는 첫 배포판을 고른다.
set "DISTRO="
for /f "tokens=1" %%d in ('wsl.exe -l -q 2^>nul ^| findstr /b /i "Ubuntu"') do if not defined DISTRO set "DISTRO=%%d"
exit /b 0
