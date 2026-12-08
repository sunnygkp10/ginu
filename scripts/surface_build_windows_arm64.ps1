<#
Build the windows-arm64 NSIS installer on a local ARM64 Windows machine, the
same steps as .github/workflows/windows-arm64.yml minus the launch smoke
(which silent-installs into %LOCALAPPDATA%\vori and would collide with a
running vori) and minus vc_redist (the box already has the ARM64 CRT).

Prerequisites, proven on a Surface Pro (Snapdragon X, Windows 11 ARM64):
  * VS Build Tools with the ARM64 C++ workload + Windows SDK
  * Node 22, pnpm 11.22.0 (npm i -g --prefix C:\vb\tools pnpm@11.22.0)
  * rustup, default host aarch64-pc-windows-msvc
  * uv 0.12.5
  * ARM64 clang (ring 0.17 on Windows ARM64 compiles C with clang):
    clang+llvm-*-aarch64-pc-windows-msvc.tar.zst, unpacked to C:\vb\llvm.
    Windows' bsdtar cannot read it (window too large); stream it through
    Python's `zstandard` with max_window_size=2**31.
  * a `python3` on PATH (vori-types/generate.py is run as python3; Windows
    only ships the Store alias). C:\vb\tools\python3.cmd containing
    `@python %*` is enough.
  * the hosted wheels (windows-arm64-wheels artifact) in C:\vb\wheels
  * git safe.directory for the checkout if it was cloned from another token

Run it ELEVATED and always from the same integrity level as whatever made the
checkout. Mixing them breaks in three ways: git "dubious ownership", clang
"Access is denied" (files an elevated process wrote carry no Users ACE), and
"untrusted mount point" on pnpm's node_modules junctions. As a scheduled task:
  schtasks /create /tn vbbuild /sc once /st 23:59 /sd 01/01/2030 /rl HIGHEST /f `
    /tr "cmd /c powershell -NoProfile -ExecutionPolicy Bypass -File C:\vb\ginu\scripts\surface_build_windows_arm64.ps1 > C:\vb\build-out.log 2>&1"
  schtasks /run /tn vbbuild

-From N resumes at step N. Progress lands in C:\vb\build-progress.log.
#>
param(
  [int]$From = 1,
  [string]$Root = "C:\vb\ginu",
  [string]$Wheels = "C:\vb\wheels",
  [string]$Tools = "C:\vb"
)
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$env:PYTHONUTF8 = "1"
$env:PATH = "C:\Program Files\Git\cmd;$Tools\llvm\bin;$Tools\tools;$env:USERPROFILE\.cargo\bin;$env:USERPROFILE\.local\bin;$env:PATH"
Set-Location $Root
$env:VORI_GIT_COMMIT = (git rev-parse HEAD)
$log = Join-Path $Tools "build-progress.log"

function Step([int]$n, [string]$name, [scriptblock]$body) {
  if ($n -lt $From) { return }
  "[$(Get-Date -Format s)] STEP $n START $name" | Add-Content $log
  & $body
  "[$(Get-Date -Format s)] STEP $n OK $name" | Add-Content $log
}
function Check([string]$what) { if ($LASTEXITCODE -ne 0) { throw "$what failed ($LASTEXITCODE)" } }

try {
  Step 1 "place hosted wheels" {
    uv run --no-project --python 3.12 python scripts/hosted_wheels.py place --from $Wheels; Check "wheels place"
    uv run --no-project --python 3.12 python scripts/hosted_wheels.py verify; Check "wheels verify"
  }
  Step 2 "pnpm install and generated-file checks" {
    pnpm install --frozen-lockfile; Check "pnpm install"
    pnpm run generate:check; Check "generate:check"
    pnpm run version:check; Check "version:check"
  }
  Step 3 "build vori-web" { pnpm --filter vori-web build; Check "vori-web build" }
  Step 4 "bundled AEC3" {
    if (Test-Path build/aec3-venv) { cmd /c "rd /s /q build\aec3-venv" }
    uv venv --python 3.12 build/aec3-venv; Check "uv venv"
    $py = (Resolve-Path build/aec3-venv/Scripts/python.exe).Path
    & $py -c "import platform, sys; sys.exit(platform.machine() != 'ARM64')"; Check "build interpreter is ARM64"
    uv pip install --python $py "meson==1.11.2" "ninja==1.13.2" numpy; Check "pip meson/ninja/numpy"
    $env:PATH = "$(Split-Path $py);$env:PATH"
    $vs = & "${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer\vswhere.exe" -latest -products * -property installationPath
    cmd /c "call `"$vs\VC\Auxiliary\Build\vcvarsall.bat`" arm64 && meson setup build/aec3 native/aec3 --buildtype=release --wipe && meson compile -C build/aec3"; Check "native/aec3 build"
    $pyd = @(Get-ChildItem build/aec3 -Filter "_bundled*.pyd")
    if ($pyd.Count -ne 1) { throw "expected one _bundled*.pyd, found $($pyd.Count)" }
    & $py -m vori.platform._apm.selftest --module $pyd[0].FullName; Check "AEC3 self-test"
  }
  Step 5 "runtime tree" {
    $env:VORI_APM_MODULE = @(Get-ChildItem build/aec3 -Filter "_bundled*.pyd")[0].FullName
    $constraints = Join-Path $Tools "build-constraints.txt"
    Set-Content -Path $constraints -Value 'cython<3.3'
    $env:UV_BUILD_CONSTRAINT = $constraints
    uv run --no-project --python 3.12 python scripts/runtime_tree.py windows-arm64 --out build/runtime/windows-arm64; Check "runtime_tree.py"
  }
  Step 6 "tauri build (nsis)" {
    $overlay = (Resolve-Path build\runtime\windows-arm64\tauri.runtime.json).Path
    Push-Location vori-desktop
    pnpm tauri build --target aarch64-pc-windows-msvc --bundles nsis --config $overlay
    $rc = $LASTEXITCODE
    Pop-Location
    if ($rc -ne 0) { throw "tauri build failed ($rc)" }
    $exe = Get-ChildItem vori-desktop\src-tauri\target\aarch64-pc-windows-msvc\release\bundle\nsis -Filter *.exe | Select-Object -First 1
    "installer $($exe.FullName) $($exe.Length) $((Get-FileHash -Algorithm SHA256 $exe.FullName).Hash)" | Add-Content $log
  }
  "[$(Get-Date -Format s)] ALL DONE" | Add-Content $log
} catch {
  "[$(Get-Date -Format s)] FAILED: $_" | Add-Content $log
  exit 1
}
