# Ginu on Linux

**Untested.** Nobody has followed these steps from this repository on a Linux
PC yet. They come from the build scripts in `.github/workflows/` and from
reading the code. If you try them, please open an issue saying what happened.

The commands are for Ubuntu or Debian on 64-bit Intel or AMD.

## Run it from source

1. Install the system packages:

   ```sh
   sudo apt install git tmux libportaudio2 pulseaudio-utils
   ```

   You also need:
   - PipeWire or PulseAudio for sound, which most desktops already have
   - GNOME Keyring or KWallet, where Ginu keeps saved tokens
   - [uv](https://docs.astral.sh/uv/getting-started/installation/),
     [Node.js](https://nodejs.org/) 22 and
     [pnpm](https://pnpm.io/installation) 11
   - Claude Code, Codex CLI or Gemini CLI, signed in

2. In the repository folder:

   ```sh
   uv sync
   pnpm install
   pnpm --filter vori-web build
   uv run ginu -C path/to/project
   ```

3. Open <http://127.0.0.1:8765>.

Ginu is less able on Linux than on a Mac: the model that judges whether you are
talking to Ginu or to someone else runs only on Macs.

## Build an installer

This makes a `.deb` and an AppImage.

1. Install the build packages, and [Rust](https://rustup.rs/):

   ```sh
   sudo apt install libwebkit2gtk-4.1-dev libayatana-appindicator3-dev \
     librsvg2-dev patchelf file build-essential libssl-dev libgtk-3-dev \
     libxdo-dev libportaudio2 libasound2-dev curl wget libfuse2
   ```

   The project builds on Ubuntu 22.04. On Ubuntu 24.04, `libfuse2` is called
   `libfuse2t64`.

2. Build PortAudio, the sound library that goes inside the app:

   ```sh
   mkdir -p build/portaudio
   cd build/portaudio
   curl -fsSLO http://files.portaudio.com/archives/pa_stable_v190700_20210406.tgz
   echo "47efbf42c77c19a05d22e627d42873e991ec0c1357219c0d74ce6a2948cb2def  pa_stable_v190700_20210406.tgz" | sha256sum -c -
   tar xzf pa_stable_v190700_20210406.tgz
   cd portaudio
   ./configure --without-jack --enable-shared --disable-static --prefix="$PWD/../out"
   make -j"$(nproc)" && make install
   cd ../../..
   ```

   The download isn't encrypted, so don't skip the `sha256sum` line.

3. Build the app:

   ```sh
   pnpm install --frozen-lockfile
   pnpm --filter vori-web build

   export VORI_ALLOW_MISSING_APM=1
   export VORI_PORTAUDIO_SO="$PWD/build/portaudio/out/lib/libportaudio.so.2"
   uv run --no-project --python 3.12 python scripts/runtime_tree.py linux --out build/runtime/linux-x64

   export APPIMAGE_EXTRACT_AND_RUN=1 NO_STRIP=1
   pnpm --filter vori-desktop exec tauri build --bundles deb,appimage \
     --config ../build/runtime/linux-x64/tauri.runtime.json
   ```

The results should appear in `vori-desktop/src-tauri/target/release/bundle/`.
The project's own build also removes the GLib libraries from the AppImage so it
runs on newer systems. See the step named "Strip the glib family" in
`.github/workflows/linux-x64.yml`.

You can also run the **linux-x64** workflow on GitHub Actions in your fork, and
download both files from the run.

There is no build for ARM Linux yet.

## Signing

You don't need a certificate. Nothing in the Linux build is signed.

A source build doesn't update itself. Build again to get a newer version.
