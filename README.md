# GitGui

**개인용 Git UI** (Python + PySide6).
자주 바뀌는 상용 클라이언트 대신, 레이아웃과 동작을 고정해두고 혼자 로컬에서 쓰기 위한 도구.

## 설치 / 실행

```bash
pip install -r requirements.txt        # PySide6
python run.py [저장소_경로]
```

- 인자를 주지 않으면 마지막으로 열었던 저장소를 자동으로 연다.
- 시스템에 `git` 실행 파일이 PATH에 있어야 한다 (별도 바인딩 미사용, subprocess 호출).

### 운영체제별 설치·실행·종료 — 스크립트 하나에 번호 메뉴

운영체제마다 스크립트 **하나**를 열면 같은 번호 메뉴가 나온다. 메뉴 없이 앱만 바로 띄우려면 이름 뒤에 `--run`(윈도우는 `-Run`)을 붙인다.

| 번호 | 메뉴 | 동작 |
|---|---|---|
| 1 | 설치 | 처음 한 번. 윈도우·맥은 PC에 설치된 conda를 찾아 환경 목록을 보여줍니다. 기존 환경을 고르거나 새로 만들 수 있고(`n`), 시스템 파이썬 `.venv`(`v`)도 됩니다. 고른 환경에 pip 로 `requirements.txt` 설치. 우분투는 20.04 chroot 를 만들고 python·git·PySide6 설치 |
| 2 | 바탕화면 설정 | 바탕화면에 귀여운 아이콘을 만든다. **아이콘을 더블클릭하면 메뉴 없이 앱만 바로 실행**된다 |
| 3 | 앱 실행(GUI만) | 앱만 실행. 윈도우·맥은 "오류 로그를 보며 실행할까요?"를 묻는다. 우분투는 마운트 → 실행 → 끝나면 해제까지 자동 |
| 4 | 앱 종료 | 실행 중인 앱 종료(우분투는 마운트도 해제) |
| 5 | 패키지 갱신 | pip 로 PySide6 등 갱신 |
| 6 | 환경 정보 | 파이썬·PySide6·git 버전, 실행 상태 |
| 7 | 환경 삭제 | 설치한 환경 삭제 |

| 운영체제 | 스크립트 (메뉴) | 메뉴 없이 앱만 |
|---|---|---|
| 윈도우 | `setup\windows\gitgui.bat` 더블클릭 | `setup\windows\gitgui.bat -Run` |
| 맥 | `setup/mac/gitgui.command` 더블클릭 또는 `bash setup/mac/gitgui_mac.sh` | `bash setup/mac/gitgui_mac.sh --run` |
| 우분투 | `./setup/ubuntu/gitgui.sh` | `./setup/ubuntu/gitgui.sh --run` |

**윈도우** — 파이썬은 3.9~3.13. 시스템에 없으면 winget 으로 3.11 설치를 권한다. 고른 환경은 `setup/windows/.gitgui_env.json` 에 저장한다(저장소에는 올리지 않는다). git 이 PATH 에 있어야 한다(6번에서 확인).

**맥** — 처음 한 번 `chmod +x setup/mac/gitgui.command setup/mac/gitgui_mac.sh`. 파이썬이 없으면 `brew install python@3.11 git`. 2번은 바탕화면에 `GitGui.app` 을 만든다(처음 열 때 경고가 나오면 우클릭 → 열기). 도구 메뉴의 "탐색기에서 열기"는 Finder, "터미널 열기"는 Terminal 앱으로 열린다. **맥 실기에서는 아직 시험하지 못했다**(문법 검사와 함수 단위 점검만 함).

**우분투 14.04** — 14.04 는 glibc 2.19·Python 3.4 라서 PySide6 가 직접 설치되지 않는다. 20.04 파일 시스템을 chroot 로 만들어 그 안에서 돌린다(가상머신이 아니라 부담이 거의 없다: 디스크 약 2GB, 앱 메모리 약 400MB).
- **sudo 를 붙이지 않는다.** 스크립트가 필요한 순간에만(설치·마운트) 비밀번호를 묻는다. root 로 실행하면 거부한다.
- 이름 앞에 `./` 를 붙여야 한다(없으면 "명령을 찾을 수 없습니다"). 안 되면 `chmod +x setup/ubuntu/gitgui.sh`, 윈도우에서 복사해 `bad interpreter` 가 나오면 메뉴 2번이 줄바꿈을 고쳐 준다(또는 `sed -i 's/$//' setup/ubuntu/gitgui.sh`).
- 프록시는 `http_proxy`/`https_proxy` 를 export 한 뒤 1번을 한다.
- `/home`, `/tmp`, `/media`, `/mnt` 와 `/data`·`/work` 처럼 따로 만든 최상위 폴더는 자동으로 연결한다(심볼릭 링크가 그곳을 가리켜도 열린다). `/opt`, `/var` 처럼 시스템 폴더에 저장소가 있으면 `GITGUI_BINDS="/var/repos" ./setup/ubuntu/gitgui.sh` 처럼 더 연결한다.
- 연결 해제: 메뉴 4번 또는 `GITGUI_UMOUNT=1 ./setup/ubuntu/gitgui.sh` (재부팅해도 풀린다). 다른 앱 창이 떠 있으면 해제하지 않고 남긴다.
- 앱 안의 git 은 20.04 의 git 2.25 이다(14.04 의 1.9.1 이 아님).
- 도구 메뉴의 "탐색기에서 열기"는 기본 파일 관리자로, "터미널 열기"는 설치된 터미널 프로그램으로 열린다(없으면 안내 창).

**우분투 14.04 — deb 파일 하나로 설치** (chroot 방식과 다른 방법. 실행에 sudo 가 필요 없다)

```bash
sudo dpkg -i gitgui_1.0_amd64.deb   # 설치
gitgui [저장소_경로]                 # 실행 (메뉴의 GitGui 아이콘도 된다)
sudo dpkg -r gitgui                 # 삭제
```

- 다른 패키지를 설치하거나 업그레이드하지 않는다. python·Qt·git·C 라이브러리·글꼴(20.04 것)을 `/opt/gitgui` 안에 담는다. 64비트(amd64)용이다.
- 앱의 `.py` 원본은 담지 않고 컴파일한 `.pyc` 만 담는다.
- git 은 담아 간 2.25 를 쓰고, ssh·인증서·설정(`~/.gitconfig`)은 14.04 의 것을 쓴다.
- 만들기(윈도우): `setup\windows\build_deb.bat` 더블클릭 → `dist/gitgui_<버전>_amd64.deb`. WSL 우분투가 없으면 설치부터 한다(관리자 확인 창, 처음에는 재부팅이 필요할 수 있다).
- 만들기(우분투): `sudo bash tools/build_deb.sh`.
- 만들기(GitHub): `v` 태그를 올리면 Actions 가 윈도우 exe 와 함께 `.deb` 를 릴리즈에 올린다. 내 PC 에 WSL 이 없어도 된다.
- 깨끗한 14.04 chroot(커널은 WSL 의 것)에서 설치·실행·git 동작을 확인했다. 14.04 실기에서는 아직 시험하지 못했다.

## 저장소 열기

- **열기**로 폴더를 고르면 그 폴더와 **안쪽의 저장소(저장소 안의 저장소 포함, 8단계까지)** 를 모두 찾아 목록에 넣고 연다. 폴더가 크면 진행 창이 뜨고, 취소하면 고른 저장소만 연다.
- 폴더 소유자가 달라 git 이 거부하면 묻지 않고 그 폴더를 git 신뢰 목록(`safe.directory`)에 넣고 연다. 다른 사람이 만든 저장소의 설정은 git 명령을 실행할 수 있으니, 믿을 수 없는 폴더는 열지 않는다.

## 언어 (English / 한국어)

- **처음 실행하면** 테마(라이트/다크)와 언어(English/한국어)를 고르는 설정 창이 한 번 뜬다(1.6 이하에서 올라온 경우도 한 번). 창의 기본 선택은 영어다. 메뉴 막대 맨 오른쪽 **Language(언어)** 메뉴에서 English / 한국어를 고른다.
- 고른 언어는 저장되어 다음 실행부터 그대로 뜬다(`QSettings` 의 `language`). 고른 직후 "지금 다시 시작할까요?"에서 "예"를 누르면 바로 바뀐다.
- 번역은 `gitgui/i18n.py` 의 `tr("한국어 원문")` 과 영어 사전 `gitgui/i18n_en.py` 로 한다. 사전에 없는 문구는 한국어 그대로 나온다.
- 시험·자동화용: 환경변수 `GITGUI_LANG=ko` 또는 `en` 이 있으면 저장값보다 우선한다.
- 영어로 바꾸지 않는 것: 커밋 메시지·브랜치 이름·diff 같은 저장소 안의 데이터, 설치 스크립트(setup/) 메뉴.

## 화면 미리보기

보기 메뉴에서 라이트/다크 테마를 바꿀 수 있다(선택은 저장된다).

| 언어 | 라이트 | 다크 |
|---|---|---|
| English | ![라이트 영어](docs/images/ui_light_en.png) | ![다크 영어](docs/images/ui_dark_en.png) |
| 한국어 | ![라이트 한국어](docs/images/ui_light_ko.png) | ![다크 한국어](docs/images/ui_dark_ko.png) |

## 화면 구성

```
메뉴 / 아이콘 툴바 (열기 · 새로고침 | Fetch Pull▾ Sync Push▾ | 스테이지 언스테이지 되돌리기 | 스태시 저장 · 적용▾)
├─ 위(가로 3분할)
│  ├─ 좌: "저장소" 패널(상태 아이콘, 클릭으로 전환) / "브랜치" 패널(로컬·원격 브랜치,
│  │      태그, 스태시) — 세로 스플리터로 분리, 각자 크기 조절 가능
│  ├─ 중: 커밋 그래프 하나만 — 위에 필터 검색창, 작업은 전부 여기서 고른다
│  └─ 우: 그래프에서 고른 행에 따라 자동으로 바뀌는 패널
│     ├─ "작업 트리" 행 선택 시 → 변경됨 | 스테이지됨 → 커밋 메시지 · 커밋/amend
│     └─ 실제 커밋 행 선택 시   → 아바타 + 해시·작성자·날짜 + 부모/자식 커밋 링크(클릭 시 이동)
│                                → 변경 파일 목록
└─ 아래: diff 패널 하나(전체 폭, 그래프 밑에 고정) — 작업 트리든 과거 커밋이든
         파일을 고르면 항상 같은 자리에서 diff 를 보여준다
상태바: 현재 브랜치 · ahead/behind · 업스트림 없으면 "[로컬 전용 — 원격에 없음]" 강조 표시 ·
진행 중(merge/rebase) 배너
```

별도의 "작업 트리" 탭은 없다 — 그래프 맨 위의 "작업 트리 (N개 변경)" 가상 행을 고르면
우측 패널이 스테이징 화면으로 바뀐다. 지금 내가 있는 위치(HEAD 또는 작업 트리)는
해당 행에 왼쪽 초록 띠 + "현재 위치" 배지 + 옅은 초록 배경으로 표시된다. 좌측 "저장소"
패널과 "브랜치" 패널은 서로 다른 스플리터 영역이라 하나를 늘려도 다른 쪽 크기를 침범하지
않는다. diff 패널은 위/아래 구조의 아래쪽에 하나만 있어 작업 트리 파일 목록과 커밋 파일
목록이 같은 패널을 공유한다(둘 다 같은 자리, 같은 폭에서 diff 를 보여준다).

## 구현된 기능

### 브랜치 강조

![브랜치 목록에서 feature/login 을 골라 줄기가 강조된 그래프](docs/images/branch_highlight.png)

| 동작 | 결과 |
|---|---|
| 왼쪽 목록에서 브랜치 클릭 | 그 브랜치의 마지막 커밋으로 이동하고, 줄기를 굵은 분홍 선·큰 노드·굵은 글씨로 강조(다른 선은 흐리게) |
| 같은 브랜치 한 번 더 클릭 | 강조만 끔. 보고 있던 커밋·스크롤 위치는 그대로 |
| 체크박스 클릭 | 그래프에서 보이기·숨기기(저장소별로 기억, 처음에는 모두 체크) |

### Push·Pull 취소

| 언제 | 방법 | 결과 |
|---|---|---|
| 진행 중 | 진행 창의 **취소** | Pull·Sync 는 받기 전 상태로 돌아간다. Push 는 원격에 이미 올라갔는지 확인하고, 올라갔으면 되돌릴지 묻는다 |
| 끝난 뒤 | 원격 메뉴 또는 Pull▾·Push▾ 의 **마지막 Pull 취소**, **마지막 Push 취소** | 브랜치(원격 브랜치)를 그 전 위치로 돌린다. 커밋하지 않은 변경과 내 커밋은 남는다 |

- 앱을 켠 뒤 그 저장소에서 마지막으로 한 것만 취소할 수 있다.
- Pull 뒤에 새로 커밋했거나, Push 뒤에 다른 사람이 원격에 올렸으면 커밋이 사라지지 않게 취소를 거부한다.

## 실행 파일(exe) 만들기

`setup\windows\build_exe.bat` 을 더블클릭합니다. 파이썬 환경(아나콘다 환경 또는 내장 파이썬 venv)을 고르면 필요한 모듈을 확인하고 빌드합니다.

직접 실행하려면:

```powershell
python tools/build_exe.py
```

- 결과는 `dist/GitGui.exe` 파일 하나입니다(약 45MB). 이 파일만 옮겨서 씁니다. 실행할 때마다 압축을 풀어 시작이 몇 초 걸립니다.
- 만드는 PC 에는 PySide6 와 PyInstaller 가 있어야 합니다. 쓰는 PC 에는 git 만 있으면 됩니다.
- 코드를 고친 뒤에는 다시 만들어야 반영됩니다.

## 새 버전 배포(윈도우)

`setup\windows\release.bat` 을 더블클릭하고 새 버전(예: `1.1`)을 입력합니다. 먼저 바뀐 코드를 커밋해 두어야 합니다.

1. 버전 파일과 README 의 exe 이름을 바꿔 커밋합니다.
2. `v1.1` 태그를 만들어 `master` 와 함께 푸시합니다.
3. GitHub 가 exe 를 빌드해 Releases 에 exe 를 올립니다. 창에 진행 상태와 결과 주소가 나옵니다.

## 내려받아 쓰기(윈도우)

1. 이 저장소의 Releases 에서 `GitGui-v1.6-windows.exe` 를 받습니다. (v1.0 릴리즈는 zip 입니다. exe 하나짜리는 다음 버전부터입니다.)
2. 받은 exe 를 실행합니다. PC 에 git 이 설치돼 있어야 합니다.
3. 코드 서명이 없어 처음에 윈도우 경고가 뜰 수 있습니다. "추가 정보 → 실행"을 누릅니다.

## Code signing policy (코드 서명 정책)

현재 배포본은 **코드 서명이 되어 있지 않습니다.** SignPath Foundation 의 오픈소스 무료 서명을 신청할 예정이며, 승인되면 아래 문구를 적용합니다.

> Free code signing provided by [SignPath.io](https://about.signpath.io), certificate by [SignPath Foundation](https://signpath.org)

| 역할 | 담당 |
|---|---|
| Authors (작성자) | [temp-gitrepo](https://github.com/temp-gitrepo) |
| Reviewers (검토자) | [temp-gitrepo](https://github.com/temp-gitrepo) |
| Approvers (서명 승인자) | [temp-gitrepo](https://github.com/temp-gitrepo) |

## Privacy (개인정보)

This program will not transfer any information to other networked systems unless specifically requested by the user or the person installing or operating it.

이 프로그램은 사용자가 요청하지 않으면 어떤 정보도 다른 시스템으로 보내지 않습니다. 네트워크 통신은 사용자가 실행한 git 명령(fetch·pull·push·clone 등)이 사용자가 지정한 원격 저장소와 하는 것뿐입니다. 설정과 오류 기록은 사용자 PC 에만 저장합니다.

## 라이선스

[MIT](LICENSE). 실행 파일에 함께 들어가는 소프트웨어는 [docs/licenses](docs/licenses/THIRD_PARTY_NOTICES.txt) 를 봅니다.

## 아직 없는 것 (다음 단계 후보)

- (README 에 적어둔 후보는 모두 구현함)

## 구조

```
run.py                진입점
setup/ubuntu/         우분투 설치·실행·종료 메뉴(gitgui.sh 하나)
setup/windows/        윈도우 설치·실행·종료 메뉴(gitgui.bat → gitgui_win.ps1)
setup/mac/            맥 설치·실행·종료 메뉴(gitgui.command → gitgui_mac.sh)
gitgui/
  app.py              QApplication 부트스트랩 · 앱 아이콘 설정
  splash.py           시작 화면(아이콘·이름·진행률)
  assets/             앱 아이콘(icon*.png, icon.ico) — `tools/make_icon.py` 로 다시 만든다
  i18n.py             화면 문구 번역 tr() · 언어 저장/복원 (영어 사전은 i18n_en.py)
  gitclient.py        git subprocess 래퍼 + dataclass (GitClient / Commit / Ref / RepoStatus …)
  models.py           Qt 모델 + 커밋 그래프 레인 계산(build_graph)
  theme.py            디자인 기준값: 색·글꼴·강조 규칙·전체 스타일시트(색/글꼴은 여기서만 정한다)
  widgets.py          DiffPanel(나란히 보기 diff) · GraphDelegate(그래프 컬럼 페인팅)
  workers.py          fetch/pull/push 등 비동기 실행 헬퍼
  mainwindow.py       레이아웃 · 액션 · 이벤트 배선
tests/check_matrix.py 같은 작업을 조건만 바꿔 돌려 결과가 달라지는 조건을 찾는 시험
tests/check_exit.py   앱을 여러 시점에 닫아 프로그램이 제대로 끝나는지 보는 시험
```

`gitclient.py` 나 화면 코드를 고치면 커밋하기 전에 시험을 돌린다. 임시 폴더만 쓴다.

| 명령 | 확인하는 것 | 걸리는 시간 |
|---|---|---|
| `python tests/check_matrix.py code` | 화면을 멈추게 하는 git 호출, 영어 사전에 없는 문구 | 1초 |
| `python tests/check_exit.py` | 앱을 여러 시점에 닫거나 다시 시작할 때 제대로 끝나는지 | 1분 |
| `python tests/check_matrix.py names` | 이상한 파일·브랜치·폴더 이름, 이름이 같은 태그·브랜치 | 우분투 2분, 윈도우 1시간 |
| `python tests/check_matrix.py config` | 모든 git 설정을 하나씩 | 우분투 15분 |

git 명령 문자열은 전부 `gitclient.py` 안에만 있다. 동작을 바꾸고 싶으면 거기만 보면 된다.
