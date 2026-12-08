<#
Build the Windows ARM64 installer on a developer machine. Mirrors
.github/workflows/windows-arm64.yml step for step; the differences are the
local-only fixes below ("Windows ARM64
build fixes"). See docs/windows-arm64-local-build.md.

  pwsh scripts/build_windows_arm64_local.ps1 -Wheels C:\path\to\wheels [-LlvmDir C:\llvm] [-From 1]

Steps: 1 wheels, 2 pnpm install, 3 web build, 4 AEC3, 5 runtime tree, 6 tauri.
#>
param(
  [Parameter(Mandatory)][string]$Wheels,
  [string]$LlvmDir = "$env:USERPROFILE\llvm",
  [int]$From = 1
)
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$env:PYTHONUTF8 = "1"
$repo = (Resolve-Path "$PSScriptRoot\..").Path
Set-Location $repo
$env:TARGET_TRIPLE = "aarch64-pc-windows-msvc"

# ring 0.17 does not build on aarch64-pc-windows-msvc without clang: the tauri
# build fails in its build script otherwise. An LLVM ARM64 toolchain
# (https://github.com/llvm/llvm-project/releases, clang+llvm-*-aarch64-pc-windows-msvc)
# unpacked at -LlvmDir supplies clang-cl.
$clang = Join-Path $LlvmDir "bin\clang-cl.exe"
if (-not (Test-Path $clang)) { throw "clang-cl not found at $clang -- unpack an LLVM ARM64 toolchain there or pass -LlvmDir (ring needs it)" }
$env:PATH = "$LlvmDir\bin;$env:USERPROFILE\.cargo\bin;$env:PATH"
$env:CC_aarch64_pc_windows_msvc = $clang

# The web build stamps the commit. It reads it from git, which a minimal PATH
# does not have; VORI_GIT_COMMIT is the documented fallback.
if (-not $env:VORI_GIT_COMMIT) {
  $env:VORI_GIT_COMMIT = (git -C $repo rev-parse HEAD)
  if ($LASTEXITCODE -ne 0 -or -not $env:VORI_GIT_COMMIT) { throw "set VORI_GIT_COMMIT, or put git on PATH" }
}

function Step($n, $name, [scriptblock]$body) {
  if ($n -lt $From) { return }
  Write-Host "== STEP $n $name"
  & $body
}
function Chk($what) { if ($LASTEXITCODE -ne 0) { throw "$what failed ($LASTEXITCODE)" } }

Step 1 "wheels place" {
  uv run --no-project --python 3.12 python scripts/hosted_wheels.py place --from $Wheels; Chk place
  uv run --no-project --python 3.12 python scripts/hosted_wheels.py verify; Chk verify
}
Step 2 "pnpm install + checks" {
  # Stale node_modules junctions (a previous run, another checkout) break
  # @tauri-apps/cli: start from nothing.
  Get-ChildItem -Path $repo -Filter node_modules -Directory -Recurse -Depth 2 -Force -ErrorAction SilentlyContinue |
    ForEach-Object { cmd /c rmdir /s /q "`"$($_.FullName)`"" }
  pnpm install --frozen-lockfile; Chk "pnpm install"
  pnpm run generate:check; Chk generate:check
  pnpm run version:check; Chk version:check
}
Step 3 "vori-web build" { pnpm --filter vori-web build; Chk "web build" }
Step 4 "aec3" {
  # --clear: a venv left by an earlier run makes plain `uv venv` exit 2.
  uv venv --clear --python 3.12 build/aec3-venv; Chk "uv venv"
  $py = (Resolve-Path build/aec3-venv/Scripts/python.exe).Path
  & $py -c "import platform, sys; sys.exit(platform.machine() != 'ARM64')"; Chk "arm64 python"
  uv pip install --python $py "meson==1.11.2" "ninja==1.13.2" numpy; Chk "pip meson"
  $env:PATH = "$(Split-Path $py);$env:PATH"
  $vs = & "${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer\vswhere.exe" -latest -products * -property installationPath
  cmd /c "call `"$vs\VC\Auxiliary\Build\vcvarsall.bat`" arm64 && meson setup build/aec3 native/aec3 --buildtype=release --wipe && meson compile -C build/aec3"; Chk "aec3 build"
  $pyd = @(Get-ChildItem build/aec3 -Filter "_bundled*.pyd")
  if ($pyd.Count -ne 1) { throw "expected one _bundled*.pyd, found $($pyd.Count)" }
  & $py -m vori.platform._apm.selftest --module $pyd[0].FullName; Chk "aec3 selftest"
}
Step 5 "runtime tree" {
  $pyd = @(Get-ChildItem build/aec3 -Filter "_bundled*.pyd")[0]
  $env:VORI_APM_MODULE = $pyd.FullName
  # Cython 3.3 crashes compiling curated-tokenizers' sdist (_bbpe.pyx).
  $constraints = Join-Path $env:TEMP "vori-build-constraints.txt"
  Set-Content -Path $constraints -Value 'cython<3.3'
  $env:UV_BUILD_CONSTRAINT = $constraints
  uv run --no-project --python 3.12 python scripts/runtime_tree.py windows-arm64 --out build/runtime/windows-arm64; Chk runtime_tree
}
Step 6 "tauri build" {
  $overlay = (Resolve-Path build\runtime\windows-arm64\tauri.runtime.json).Path
  Push-Location vori-desktop
  pnpm tauri build --target aarch64-pc-windows-msvc --bundles nsis --config $overlay
  $rc = $LASTEXITCODE
  Pop-Location
  if ($rc -ne 0) { throw "tauri build failed ($rc)" }
  $exe = Get-ChildItem vori-desktop\src-tauri\target\aarch64-pc-windows-msvc\release\bundle\nsis -Filter *.exe -Recurse | Select-Object -First 1
  if (-not $exe) { throw "tauri build reached no NSIS installer" }
  Write-Host "installer $($exe.FullName) sha256=$((Get-FileHash -Algorithm SHA256 $exe.FullName).Hash)"
}
