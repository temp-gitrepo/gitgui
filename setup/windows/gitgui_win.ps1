# GitGui 윈도우용 설치·실행·종료 메뉴.
# 더블클릭용은 setup\windows\gitgui.bat 이다. 파이썬은 아나콘다(conda) 환경 또는 내장(시스템) 파이썬의 venv 중 고른다.
# 선택한 환경은 setup\.gitgui_env.json 에 저장한다(저장소에는 올리지 않는다).
param([switch]$Run, [switch]$Build, [switch]$Release, [string[]]$AppArgs = @())   # -Run: 앱만 실행(바탕화면 바로가기), -Build: exe 빌드(build_exe.bat), -Release: 새 버전 배포(release.bat)
$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$Root = Split-Path -Parent (Split-Path -Parent $Here)
$Cfg = Join-Path $Here ".gitgui_env.json"
$PidFile = Join-Path $Here ".gitgui.pid"
$Req = Join-Path $Root "requirements.txt"
$VenvDir = Join-Path $Root ".venv"
$PyMin = [version]"3.9"; $PyMax = [version]"3.13"

function Say($m, $c = "Gray") { Write-Host $m -ForegroundColor $c }
# 바로가기는 검은 창을 최소화해 열므로 글이 보이지 않는다. 그때는 알림 창으로 알린다
function Tell($m) { if ($Run) { (New-Object -ComObject WScript.Shell).Popup($m, 0, "GitGui", 48) | Out-Null } else { Say $m Yellow } }
function Pause-Key { Read-Host "계속하려면 Enter" | Out-Null }

# ---------- 환경 찾기 ----------
# 설치 위치는 PC 마다 다르다: PATH·레지스트리·conda 의 환경 기록·드라이브별 흔한 폴더를 모두 모은다.
function Find-CondaRoots {
    $c = @()
    if ($env:CONDA_EXE) { $c += Split-Path -Parent (Split-Path -Parent $env:CONDA_EXE) }
    foreach ($g in (Get-Command conda -All -CommandType Application -ErrorAction SilentlyContinue)) { $c += Split-Path -Parent (Split-Path -Parent $g.Source) }
    foreach ($k in (Get-ItemProperty "HKCU:\Software\Python\ContinuumAnalytics\*\InstallPath", "HKLM:\Software\Python\ContinuumAnalytics\*\InstallPath" -ErrorAction SilentlyContinue)) { $c += $k.'(default)' }
    $f = "$env:USERPROFILE\.conda\environments.txt"
    if (Test-Path $f) { $c += Get-Content $f -Encoding UTF8 }
    $bases = @($env:USERPROFILE, $env:LOCALAPPDATA, $env:ProgramData)
    foreach ($d in (Get-PSDrive -PSProvider FileSystem)) { $bases += $d.Root; $bases += "$($d.Root)ProgramData" }
    foreach ($b in $bases) { foreach ($n in "anaconda3", "miniconda3", "miniforge3", "mambaforge") { $c += "$b\$n" } }
    $c | Where-Object { $_ -and (Test-Path "$($_.TrimEnd('\'))\Scripts\conda.exe" -ErrorAction SilentlyContinue) } |
        ForEach-Object { $_.TrimEnd('\') -replace '\\{2,}', '\' } | Sort-Object -Unique
}

# 설치 위치의 base, 그 아래 envs, 그리고 다른 폴더에 만든 환경(environments.txt)까지 모은다.
function Find-CondaEnvs($roots) {
    $dirs = @($roots)
    foreach ($r in (@($roots | ForEach-Object { "$_\envs" }) + "$env:USERPROFILE\.conda\envs")) {
        $dirs += @(Get-ChildItem $r -Directory -ErrorAction SilentlyContinue | ForEach-Object { $_.FullName })
    }
    $f = "$env:USERPROFILE\.conda\environments.txt"
    if (Test-Path $f) { $dirs += Get-Content $f -Encoding UTF8 }
    $dirs | Where-Object { $_ -and (Test-Path "$_\python.exe" -ErrorAction SilentlyContinue) -and (Test-Path "$_\conda-meta") } |
        ForEach-Object { $_.TrimEnd('\') } | Sort-Object -Unique
}

function Test-CondaBase($dir) { Test-Path "$dir\Scripts\conda.exe" }

# activate 없이 환경의 python.exe 를 직접 부르면 DLL(SSL 등)을 못 찾아 pip 가 실패할 수 있다.
function Use-CondaPath($python) {
    $d = Split-Path -Parent $python
    if (Test-Path "$d\conda-meta") { $env:PATH = "$d;$d\Library\bin;$d\Scripts;$env:PATH" }
}

function Py-Version($exe) {
    try { $v = & $exe -c "import sys;print('%d.%d.%d'%sys.version_info[:3])" 2>$null; return [version]$v } catch { return $null }
}

function Find-SystemPythons {
    $found = @{}
    $cands = @()
    $py = Get-Command py.exe -ErrorAction SilentlyContinue
    $ErrorActionPreference = "Continue"      # Stop 이면 경고 한 줄(표준 오류)만 나와도 멈춘다
    if ($py) { foreach ($l in (& py -0p 2>$null)) { if ($l -match "([A-Za-z]:\\.*python\.exe)") { $cands += $Matches[1] } } }
    foreach ($n in (Get-Command python.exe -All -ErrorAction SilentlyContinue)) { $cands += $n.Source }
    foreach ($e in $cands) {
        if ($e -like "*\WindowsApps\*") { continue }     # 스토어 가짜 실행 파일
        if (-not (Test-Path $e) -or $found.ContainsKey($e)) { continue }
        $v = Py-Version $e
        if ($v -and $v -ge $PyMin -and $v -lt ([version]"$($PyMax.Major).$($PyMax.Minor + 1)")) { $found[$e] = $v }
    }
    return $found
}

function Load-Cfg { if (Test-Path $Cfg) { return Get-Content $Cfg -Raw -Encoding UTF8 | ConvertFrom-Json } return $null }
function Save-Cfg($kind, $python, $conda, $name) {
    @{ kind = $kind; python = $python; conda = $conda; name = $name } | ConvertTo-Json | Set-Content $Cfg -Encoding UTF8
}

function Need-Env {
    $c = Load-Cfg
    if (-not $c -or -not (Test-Path $c.python)) { Tell "설치된 환경이 없습니다. setup\windows\gitgui.bat 를 열어 1번(설치)을 먼저 하세요."; return $null }
    Use-CondaPath $c.python
    return $c
}

# ---------- 1. 설치 ----------
function New-Venv {
    $list = Find-SystemPythons
    if ($list.Count -eq 0) {
        Say "쓸 수 있는 파이썬($PyMin ~ $PyMax)을 못 찾았습니다." Yellow
        Say "  - python.org 에서 3.11 을 설치하거나, 아나콘다/Miniconda 를 설치하세요." Yellow
        $w = Get-Command winget.exe -ErrorAction SilentlyContinue
        if ($w -and (Read-Host "winget 으로 Python 3.11 을 설치할까요? (y/N)") -eq "y") {
            & winget install -e --id Python.Python.3.11 | Out-Host
            Say "설치가 끝나면 이 메뉴를 다시 열고 1번을 다시 하세요." Yellow
        }
        return $null
    }
    $keys = @($list.Keys); $i = 0
    foreach ($e in $keys) { $i++; Say (" {0}  {1}  ({2})" -f $i, $e, $list[$e]) }
    $n = (Read-Host "사용할 파이썬 번호") -as [int]
    if ($n -lt 1 -or $n -gt $keys.Count) { Say "취소했습니다." Yellow; return $null }
    if (Test-Path $VenvDir) { Say ".venv 가 이미 있어 다시 만들지 않고 패키지만 갱신합니다." Yellow }
    else { Say "venv 만드는 중..."; & $keys[$n - 1] -m venv $VenvDir | Out-Host; if ($LASTEXITCODE) { throw "venv 생성 실패" } }
    return Join-Path $VenvDir "Scripts\python.exe"
}

function New-CondaEnv($roots) {
    $root = $roots[0]
    if ($roots.Count -gt 1) {
        Say "`n어느 아나콘다에 만들까요?"
        $i = 0; foreach ($r in $roots) { $i++; Say (" {0}  {1}" -f $i, $r) }
        $n = (Read-Host "번호 [1]") -as [int]
        if ($n -ge 1 -and $n -le $roots.Count) { $root = $roots[$n - 1] }
    }
    $name = Read-Host "환경 이름 [gitgui]"; if (-not $name) { $name = "gitgui" }
    $before = @(Find-CondaEnvs $roots)
    $same = @($before | Where-Object { (Split-Path -Leaf $_) -eq $name })
    if ($same) { Say "환경 '$name' 이 이미 있어 그대로 씁니다: $($same[0])" Yellow; return "$($same[0])\python.exe" }
    $ver = Read-Host "파이썬 버전 [3.11]"; if (-not $ver) { $ver = "3.11" }
    Say "conda 환경 만드는 중(몇 분 걸림)..."
    & "$root\Scripts\conda.exe" create -n $name "python=$ver" -y | Out-Host
    if ($LASTEXITCODE) { throw "conda create 실패" }
    # 설치 폴더에 쓰기 권한이 없으면 다른 곳에 만들어지므로 다시 찾는다.
    $made = @(Find-CondaEnvs $roots | Where-Object { (Split-Path -Leaf $_) -eq $name })
    if (-not $made) { throw "만든 환경 '$name' 을 찾지 못했습니다." }
    return "$($made[0])\python.exe"
}

function Install-Env {
    $s = Select-Python "설치"
    if (-not $s) { return }
    Save-Cfg $s.kind $s.python $s.conda $s.name
    Use-CondaPath $s.python
    Pip-Install $s.python
}

# 아나콘다 환경 / 새 환경 / 내장 파이썬 venv 중 하나를 고르게 한다(설치와 exe 빌드가 같이 쓴다).
function Select-Python($title) {
    Say "`n[$title] 아나콘다를 찾는 중..." Cyan
    $roots = @(Find-CondaRoots)
    $envs = @()
    if ($roots) {
        foreach ($r in $roots) { Say "아나콘다: $r" }
        $envs = @(Find-CondaEnvs $roots)
        Say "`n사용할 환경을 고르세요." Cyan
        $i = 0
        foreach ($d in $envs) {
            $i++
            $label = if (Test-CondaBase $d) { "base" } else { Split-Path -Leaf $d }
            $v = Py-Version "$d\python.exe"
            $note = if ($v -and $v -ge $PyMin -and $v.Minor -le $PyMax.Minor) { "" } else { "  [권장 버전 아님]" }
            Say (" {0}  {1}  (파이썬 {2}){3}  {4}" -f $i, $label, $v, $note, $d)
        }
        Say " n  conda 새 환경 만들기"
    } else {
        Say "아나콘다를 찾지 못했습니다." Yellow
        Say " m  Miniconda 설치(winget)"
    }
    Say " v  내장(시스템) 파이썬으로 .venv 만들기"
    Say " 0  취소"
    # base 말고 만들어 둔 환경이 없으면 새로 만드는 것이 기본값이다.
    $def = if ($roots -and -not ($envs | Where-Object { -not (Test-CondaBase $_) })) { "n" } else { "" }
    $k = Read-Host $(if ($def) { "선택 [Enter=n 새로 만들기]" } else { "선택" })
    if (-not $k) { $k = $def }
    $python = $null; $kind = "conda"
    $n = $k -as [int]
    if ($n -ge 1 -and $n -le $envs.Count) {
        $python = "$($envs[$n - 1])\python.exe"
        $v = Py-Version $python
        if (-not $v -or $v -lt $PyMin -or $v.Minor -gt $PyMax.Minor) {
            if ((Read-Host "권장 버전($PyMin ~ $PyMax)이 아니라 설치가 실패할 수 있습니다. 계속할까요? (y/N)") -ne "y") { return }
        }
    }
    elseif ($k -eq "n" -and $roots) { $python = New-CondaEnv $roots }
    elseif ($k -eq "v") { $python = New-Venv; $kind = "venv" }
    elseif ($k -eq "m" -and -not $roots) {
        & winget install -e --id Anaconda.Miniconda3 | Out-Host
        Say "설치가 끝나면 1번을 다시 하세요." Yellow
        return
    }
    if (-not $python) { return }
    $conda = $null; $name = $null
    if ($kind -eq "conda") {
        $name = Split-Path -Leaf (Split-Path -Parent $python)
        $own = @($roots | Where-Object { $python.StartsWith("$_\", [StringComparison]::OrdinalIgnoreCase) })
        $conda = if ($own) { $own[0] } else { $roots[0] }
    }
    return @{ kind = $kind; python = $python; conda = $conda; name = $name }
}

# ---------- exe 빌드 (setup\windows\build_exe.bat) ----------
function Build-Exe {
    $python = $null
    $c = Load-Cfg
    if ($c -and (Test-Path $c.python)) {
        Say "`n지금 앱이 쓰는 환경: $($c.python) (파이썬 $(Py-Version $c.python))"
        if ((Read-Host "이 환경으로 빌드할까요? (Y=예 / n=다른 환경 고르기)") -ne "n") { $python = $c.python }
    }
    if (-not $python) { $s = Select-Python "빌드"; if (-not $s) { return }; $python = $s.python }
    Use-CondaPath $python

    Say "`n[모듈 확인]" Cyan
    $need = @(
        @{ module = "PySide6"; pip = @("-r", $Req) },
        @{ module = "PyInstaller"; pip = @("pyinstaller==6.21.0") })
    $missing = @()
    foreach ($m in $need) {
        & $python -c "import importlib.util,sys;sys.exit(0 if importlib.util.find_spec('$($m.module)') else 1)"
        if ($LASTEXITCODE) { Say "  $($m.module): 없음" Yellow; $missing += $m } else { Say "  $($m.module): 있음" Green }
    }
    foreach ($m in $missing) {
        if ((Read-Host "$($m.module) 을(를) 이 환경에 설치할까요? (y/N)") -ne "y") { Say "모듈이 없어 빌드를 멈춥니다." Yellow; return }
        $a = @("-m", "pip", "install") + $m.pip
        & $python @a | Out-Host
        if ($LASTEXITCODE) { Say "설치에 실패했습니다. 위 오류를 확인하세요." Red; return }
    }

    $exe = Join-Path $Root "dist\GitGui.exe"
    if (@(Get-Process GitGui -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $exe })) {
        Say "빌드한 GitGui.exe 가 실행 중입니다. 창을 닫고 다시 하세요." Yellow; return
    }
    Say "`n[빌드] 1~3분 걸립니다..." Cyan
    & $python (Join-Path $Root "tools\build_exe.py") | Out-Host
    if ($LASTEXITCODE -or -not (Test-Path $exe)) { Say "빌드에 실패했습니다. 위 오류를 확인하세요." Red; return }
    Say "`n빌드 완료: $exe" Green
    Say "옮길 때는 이 exe 파일 하나만 옮기면 됩니다."
}

# ---------- 새 버전 배포 (setup\windows\release.bat) ----------
# 버전을 올려 커밋하고 v 태그를 푸시한다. exe 빌드와 릴리스 게시는 GitHub(.github\workflows\build.yml)가 한다.
function Publish-Release {
    Set-Location $Root
    if ((& git rev-parse --abbrev-ref HEAD) -ne "master") { Say "master 브랜치에서만 배포합니다." Yellow; return }
    $dirty = @(& git status --porcelain)
    if ($dirty) { Say "커밋하지 않은 파일이 있습니다. 먼저 커밋하세요:`n$($dirty -join "`n")" Yellow; return }

    $remote = @(& git ls-remote --tags origin)
    if ($LASTEXITCODE) { Say "원격 저장소에 연결하지 못했습니다." Red; return }
    $published = @($remote | ForEach-Object { ($_ -split "refs/tags/")[1] -replace '\^\{\}$', '' })
    $pending = @(& git tag -l "v*" --sort=-v:refname | Where-Object { $published -notcontains $_ })   # 만들고 아직 안 올린 태그

    $utf8 = New-Object System.Text.UTF8Encoding($false)
    $init = Join-Path $Root "gitgui\__init__.py"
    $readme = Join-Path $Root "README.md"
    $text = [IO.File]::ReadAllText($init)
    $cur = [regex]::Match($text, '__version__ = "([^"]+)"').Groups[1].Value
    Say "`n[배포] 지금 버전: $cur   배포한 태그: $($published -join ', ')" Cyan
    $def = if ($pending) { $pending[0].TrimStart('v') } else { "" }
    $ver = (Read-Host $(if ($def) { "새 버전 [Enter=$def]" } else { "새 버전 (예: 1.1)" })).Trim().TrimStart('v')
    if (-not $ver) { $ver = $def }
    if ($ver -notmatch '^\d+(\.\d+){1,2}$') { Say "버전은 1.1 또는 1.1.2 처럼 숫자로 입력하세요." Yellow; return }
    $tag = "v$ver"
    if ($published -contains $tag) { Say "$tag 는 이미 배포했습니다. 다른 버전을 입력하세요." Yellow; return }
    if ((Read-Host "$tag 를 GitHub 에 올려 공개합니다. 계속할까요? (y/N)") -ne "y") { Say "취소했습니다." Yellow; return }

    [IO.File]::WriteAllText($init, ($text -replace '__version__ = "[^"]+"', "__version__ = `"$ver`""), $utf8)
    [IO.File]::WriteAllText($readme, ([IO.File]::ReadAllText($readme) -replace 'GitGui-v[\d.]+-windows\.exe', "GitGui-$tag-windows.exe"), $utf8)
    & git add -- gitgui/__init__.py README.md
    if (@(& git diff --cached --name-only)) {
        & git commit -m "버전 $ver" | Out-Host
        if ($LASTEXITCODE) { Say "커밋에 실패했습니다." Red; return }
    }
    & git tag -f $tag | Out-Host
    & git push --atomic origin master $tag | Out-Host
    if ($LASTEXITCODE) { Say "푸시에 실패했습니다. 위 오류를 고친 뒤 다시 실행해 같은 버전을 입력하세요." Red; return }

    if ((& git remote get-url origin) -notmatch 'github\.com[:/](.+?)(\.git)?$') { Say "푸시했습니다." Green; return }
    $repo = $Matches[1]
    Wait-Release $repo $tag (& git rev-parse HEAD)
}

function Wait-Release($repo, $tag, $sha) {
    $api = "https://api.github.com/repos/$repo"; $h = @{ "User-Agent" = "client" }
    Say "`nGitHub 가 빌드하는 중입니다(보통 몇 분). 창을 닫아도 빌드는 계속됩니다." Cyan
    foreach ($i in 1..40) {
        Start-Sleep -Seconds 30
        try { $run = @((Invoke-RestMethod "$api/actions/runs?head_sha=$sha&event=push" -Headers $h).workflow_runs | Where-Object { $_.head_branch -eq $tag })[0] }
        catch { continue }
        Say "  $($i * 30)초: $(if ($run) { $run.status } else { '대기' })"
        if ($run.status -ne "completed") { continue }
        if ($run.conclusion -eq "success") { Say "`n배포 완료: https://github.com/$repo/releases/tag/$tag" Green }
        else { Say "`n빌드가 실패했습니다: $($run.html_url)" Red }
        return
    }
    Say "20분이 지나 확인을 멈춥니다: https://github.com/$repo/actions" Yellow
}

function Pip-Install($python) {
    Say "`npip 와 패키지 설치 중..." Cyan
    # 프록시 옵션은 pip 자체를 올릴 때도 써야 한다(먼저 묻지 않으면 프록시 PC 에서 첫 명령이 멈춘다)
    $extra = Read-Host "pip 추가 옵션(프록시·저장소 등, 없으면 Enter. 예: --proxy http://주소:포트)"
    $opts = if ($extra) { @($extra -split "\s+") } else { @() }
    $up = @("-m", "pip", "install", "--upgrade", "pip") + $opts
    & $python @up
    $a = @("-m", "pip", "install", "-r", $Req) + $opts
    & $python @a
    if ($LASTEXITCODE) { Say "패키지 설치에 실패했습니다. 위 오류를 확인하세요." Red; return }
    & $python -c "import PySide6;print('PySide6', PySide6.__version__, '설치됨')"
    Say "설치 완료." Green
}

# ---------- 2·3. 실행 ----------
function Start-App([bool]$Wait) {
    $c = Need-Env; if (-not $c) { return }
    if (Get-AppProcs) { Tell "이미 실행 중입니다. 창이 안 보이면 메뉴 4번(종료)을 한 뒤 다시 여세요."; return }
    $a = @((Join-Path $Root "run.py")) + $AppArgs
    if ($Wait) {
        Say "실행 중... (창을 닫으면 메뉴로 돌아옵니다)" Cyan
        & $c.python @a
    } else {
        $p = Start-Process -FilePath $c.python -ArgumentList ($a | ForEach-Object { '"' + $_ + '"' }) -WorkingDirectory $Root -WindowStyle Hidden -PassThru
        $null = $p.Handle      # 미리 잡아 두어야 끝난 뒤에 종료 코드를 읽을 수 있다
        if ($p.WaitForExit(3000) -and $p.ExitCode) { Tell "앱이 시작하자마자 끝났습니다. 메뉴 3번에서 오류 로그를 보며 실행해 원인을 확인하세요."; return }
        $p.Id | Set-Content $PidFile
        Say "백그라운드로 실행했습니다(PID $($p.Id))." Green
    }
}

# ---------- 4. 종료 ----------
function Get-AppProcs {
    $c = Load-Cfg; if (-not $c) { return @() }
    $run = (Join-Path $Root "run.py").ToLower()
    @(Get-CimInstance Win32_Process -Filter "Name like 'python%'" | Where-Object { $_.CommandLine -and $_.CommandLine.ToLower().Contains($run) })
}
function Stop-App {
    $ps = Get-AppProcs
    if (-not $ps) { Say "실행 중인 GitGui 가 없습니다." Yellow }
    foreach ($p in $ps) { Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue; Say "종료했습니다(PID $($p.ProcessId))." Green }
    Remove-Item $PidFile -ErrorAction SilentlyContinue
}

# ---------- 기타 ----------
function Show-Info {
    $c = Load-Cfg
    if (-not $c) { Say "설정 없음(아직 설치 전)." Yellow; return }
    Say "종류: $($c.kind)`n파이썬: $($c.python)`n버전: $(Py-Version $c.python)`n실행 중: $(@(Get-AppProcs).Count) 개"
    $ErrorActionPreference = "Continue"      # Stop 이면 pip 의 경고 한 줄에도 멈춘다
    if (Test-Path $c.python) { & $c.python -m pip list 2>$null | Select-String "PySide6|pip " }
    $g = Get-Command git.exe -ErrorAction SilentlyContinue
    Say ("git: " + $(if ($g) { & git --version } else { "없음 — GitGui 는 git 이 PATH 에 있어야 합니다." }))
}
# 만들기와 짝: 목록에서 골라 지운다. 다른 용도의 환경도 보이므로 이름을 그대로 입력해야 지운다.
function Remove-Env {
    $c = Load-Cfg
    $roots = @(Find-CondaRoots)
    $dirs = @()
    if ($roots) { $dirs = @(Find-CondaEnvs $roots | Where-Object { -not (Test-CondaBase $_) }) }
    if (Test-Path $VenvDir) { $dirs += $VenvDir }
    if (-not $dirs) { Say "삭제할 환경이 없습니다(base 는 삭제할 수 없습니다)." Yellow; return }
    Say "`n[삭제] 지울 환경을 고르세요." Cyan
    $i = 0
    foreach ($d in $dirs) {
        $i++
        $used = if ($c -and $c.python.StartsWith("$d\", [StringComparison]::OrdinalIgnoreCase)) { "  [GitGui 사용 중]" } else { "" }
        Say (" {0}  {1}  {2}{3}" -f $i, (Split-Path -Leaf $d), $d, $used)
    }
    Say " 0  취소"
    $n = (Read-Host "번호") -as [int]
    if ($n -lt 1 -or $n -gt $dirs.Count) { Say "취소했습니다." Yellow; return }
    $dir = $dirs[$n - 1]; $name = Split-Path -Leaf $dir
    Say "'$dir' 를 설치된 패키지까지 모두 지웁니다. 되돌릴 수 없습니다." Red
    if ((Read-Host "지우려면 환경 이름 '$name' 을 그대로 입력") -cne $name) { Say "취소했습니다." Yellow; return }
    $inUse = $c -and $c.python.StartsWith("$dir\", [StringComparison]::OrdinalIgnoreCase)
    if ($inUse) { Stop-App }
    if ($dir -eq $VenvDir) { Remove-Item $VenvDir -Recurse -Force }
    else {
        $own = @($roots | Where-Object { $dir.StartsWith("$_\", [StringComparison]::OrdinalIgnoreCase) })
        $root = if ($own) { $own[0] } else { $roots[0] }
        & "$root\Scripts\conda.exe" env remove -p $dir -y | Out-Host
        if ($LASTEXITCODE) { Say "삭제에 실패했습니다. 위 오류를 확인하세요." Red; return }
    }
    if ($inUse) { Remove-Item $Cfg -ErrorAction SilentlyContinue }
    Say "삭제했습니다." Green
}

# ---------- 2. 바탕화면 바로가기 ----------
function New-Shortcut {
    $bat = Join-Path $Here "gitgui.bat"
    $icon = Join-Path $Root "gitgui\assets\icon.ico"
    $desk = [Environment]::GetFolderPath("Desktop")
    $lnk = Join-Path $desk "GitGui.lnk"
    $s = (New-Object -ComObject WScript.Shell).CreateShortcut($lnk)
    $s.TargetPath = $bat
    $s.Arguments = "-Run"          # 메뉴 없이 앱만 바로 실행
    $s.WorkingDirectory = $Root
    $s.WindowStyle = 7             # 검은 창은 최소화
    $s.IconLocation = "$icon,0"
    $s.Description = "GitGui"
    $s.Save()
    Say "만들었습니다: $lnk" Green
    Say "더블클릭하면 메뉴 없이 앱만 실행됩니다. 폴더를 옮기면 이 메뉴에서 2번을 다시 하세요."
}

# ---------- 시작 ----------
if ($env:GITGUI_WIN_NOMENU) { return }   # 시험용: 함수만 불러오고 메뉴는 열지 않는다
if ($Build) {
    try { Build-Exe } catch { Say "오류: $_" Red }
    Pause-Key
    return
}
if ($Release) {
    try { Publish-Release } catch { Say "오류: $_" Red }
    Pause-Key
    return
}
if ($Run) {                               # 메뉴 없이 앱만 실행
    Start-App $false
    return
}
while ($true) {
    Clear-Host
    Say "=== GitGui (윈도우) ===" Cyan
    $c = Load-Cfg
    if ($c) { Say "환경: $($c.kind)  $($c.python)" } else { Say "환경: (설치 전)" Yellow }
    Say "실행 상태: $(if (@(Get-AppProcs).Count) { '실행 중' } else { '꺼짐' })"
    Say ""
    Say " 1  설치 (처음 한 번: 파이썬 선택 + pip 설치)"
    Say " 2  바탕화면에 바로가기(아이콘) 만들기 (아이콘 = 앱만 바로 실행)"
    Say " 3  앱 실행 (GUI만)"
    Say " 4  실행 중인 앱 종료"
    Say " 5  패키지 갱신 (pip install -r requirements.txt)"
    Say " 6  환경 정보"
    Say " 7  환경 삭제 (목록에서 고르기)"
    Say " 0  나가기 (실행 중인 앱은 그대로 둠)"
    $m = Read-Host "`n번호"
    $pause = $true
    try {
        switch ($m) {
            "1" { Install-Env }
            "2" { New-Shortcut }
            "3" {
                $log = (Read-Host "오류 로그를 보며 실행할까요? (y/N)") -eq "y"
                Start-App $log
                if ($log) { $pause = $false }
            }
            "4" { Stop-App }
            "5" { $e = Need-Env; if ($e) { Pip-Install $e.python } }
            "6" { Show-Info }
            "7" { Remove-Env }
            "0" { return }
            default { Say "0~7 중에서 고르세요." Yellow }
        }
    } catch { Say "오류: $($_.Exception.Message)" Red }
    if ($pause) { Pause-Key }
}
