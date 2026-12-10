# Ginu on Windows

**Untested.** Nobody has followed these steps from this repository on a Windows
PC yet. They come from the build scripts in `.github/workflows/` and from
reading the code. If you try them, please open an issue saying what happened.

To just use Ginu, get the app from [ginu.ai/download](https://ginu.ai/download).

## Run it from source (64-bit Intel or AMD)

1. Install:
   - [Git](https://git-scm.com/download/win)
   - [uv](https://docs.astral.sh/uv/getting-started/installation/)
   - [Node.js](https://nodejs.org/) 22 and [pnpm](https://pnpm.io/installation)
     11
   - the [Visual C++ redistributable](https://aka.ms/vs/17/release/vc_redist.x64.exe)
   - Claude Code, Codex CLI or Gemini CLI, signed in

2. Turn on long file paths. In PowerShell, run as administrator:

   ```powershell
   New-ItemProperty -Path "HKLM:\SYSTEM\CurrentControlSet\Control\FileSystem" -Name LongPathsEnabled -Value 1 -PropertyType DWord -Force
   ```

3. In the repository folder:

   ```powershell
   uv sync
   pnpm install
   pnpm --filter vori-web build
   uv run ginu -C C:\path\to\project
   ```

4. Open <http://127.0.0.1:8765>.

For the more careful start described in the [README](../README.md#read-this-first):

```powershell
$env:VORI_PERMISSION_MODE = "ask"
$env:VORI_EXTRA_DIRS = ""
uv run ginu
```

Setting a variable to nothing in PowerShell removes it in older versions, so
this may not limit the folders. Give a harmless folder instead, such as
`$env:VORI_EXTRA_DIRS = "C:\Temp"`.

Two things to expect:

- The Shell area needs `tmux`, which Windows doesn't have.
- Some `pnpm` scripts, such as `pnpm generate`, call `python3`. If Windows
  can't find it, run the script directly, for example
  `uv run python vori-types/generate.py`.

## Build an installer (64-bit Intel or AMD)

You also need [Rust](https://rustup.rs/) and the Visual Studio "Desktop
development with C++" tools.

```powershell
pnpm install --frozen-lockfile
pnpm --filter vori-web build

$env:PYTHONUTF8 = "1"
$env:VORI_ALLOW_MISSING_APM = "1"
$env:VORI_SMOKE_ALLOW_AVICAP32_GAP = "1"
uv run --no-project --python 3.12 python scripts/runtime_tree.py windows --out build/runtime/windows-x64

$overlay = (Resolve-Path build\runtime\windows-x64\tauri.runtime.json).Path
cd vori-desktop
pnpm tauri build --bundles nsis --config $overlay
```

The installer should appear in
`vori-desktop\src-tauri\target\release\bundle\nsis\`.

`VORI_ALLOW_MISSING_APM` builds without the bundled echo canceller, as the
project's own build does. The other variable is only needed on machines with
no video-capture library, such as Windows Server.

You can also run the **windows-x64** workflow on GitHub Actions in your fork,
and download the installer from the run.

## Windows on ARM

Building this from outside the project probably won't work yet. Three Python
packages have no ready-made Windows ARM version, so the build uses copies the
project made itself and checks their fingerprints. Your own copies won't match
until you record them: run the **windows-arm64-wheels** workflow, then follow
the steps at the top of `scripts/hosted_wheels.py`.

## Signing

| You want to | Certificate needed? |
|---|---|
| Run it from source | No |
| Build and use an installer yourself | No. Windows SmartScreen will warn you |
| Give others an installer without that warning | Yes, a code-signing certificate. This repository has no step for using one |

A source build doesn't update itself. Build again to get a newer version.
