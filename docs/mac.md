# Ginu on a Mac

For Macs with Apple silicon, running macOS 14 or newer.

Each step is marked:

- **Proven:** somebody ran these commands from this repository and they worked
  (December 2026).
- **Untested:** they should work, but nobody has checked.

The times come from a Mac that already had most packages downloaded. Yours
will be longer the first time.

## Run it from source

**Proven**, as far as the agreement screen. The screens after it, and live
speech, weren't part of the check.

```sh
brew install uv node pnpm          # untested; any way of installing these is fine
uv sync                            # 1.3 GB
pnpm install                       # 4 seconds
pnpm --filter vori-web build       # 32 seconds
uv run ginu -C path/to/project
```

The web page at <http://127.0.0.1:8765> answered in about 2 seconds. The rest
took a minute or two, including a 313 MB download. That was in text mode;
speaking downloads another model of over 1 GB.

The more careful start in the [README](../README.md#read-this-first) is
**proven** this far: Ginu starts in Ask mode, the home folder is not passed to
Claude Code, and Ginu's permission check stops file writes, edits and commands
that change things. It also confirmed that reading files, even in your home
folder, does not ask.

If the installed Ginu app is open, quit it first. Both use port 8765 and the
`~/.vori` folder.

### Using loudspeakers

**Build proven, sound untested.** Ginu needs a small helper so it doesn't hear
itself. Build it once, which needs Apple's command line tools:

```sh
xcode-select --install                      # if you don't have them
uv run python scripts/build_helper.py
```

Then start Ginu with `--speaker`.

## Build the app

**Proven** to build. Opening the built app is **untested**.

You need [Rust](https://rustup.rs/), Apple's command line tools, and about
8 GB of free disk space.

```sh
pnpm install
pnpm --filter vori-web build

# Collect Python and its packages to go inside the app: 1.2 GB, 1 minute
uv run python scripts/runtime_tree.py darwin --out build/runtime/darwin

# Build the app: about 1 minute, longer the first time
pnpm --filter vori-desktop exec tauri build --bundles app \
  --config ../build/runtime/darwin/tauri.runtime.json

# Add the echo-cancelling helper
uv run python scripts/bundle_helper.py \
  vori-desktop/src-tauri/target/release/bundle/macos/Ginu.app
```

You get `vori-desktop/src-tauri/target/release/bundle/macos/Ginu.app`, about
1.4 GB. It uses the same app ID, data folder and port as the downloaded Ginu,
so don't run both.

### Updates

An app you build yourself never replaces itself with the official release. It
does still look at ginu.ai once a day, and may show that a newer version
exists. Pressing update then fails. Pull the new source and build again
instead.

If you publish your own version, put your own update address and public key in
`vori-desktop/src-tauri/tauri.updater.conf.json`.

## Signing

| You want to | Apple certificate needed? |
|---|---|
| Run it from source | No |
| Build the app and use it yourself | No |
| Give the app to other people | Not strictly, but their Mac will block it at first |
| Give it to others with no warning | Yes: a Developer ID certificate, and Apple's notarisation |

Without a certificate the app is signed "ad hoc", which ties it to nobody.
macOS may ask for microphone access again after every build.

To build with a certificate of your own:

```sh
export APPLE_SIGNING_IDENTITY="Developer ID Application: Your Name (TEAMID)"
```

**Untested.** `bundle_helper.py` replaces that signature with an ad hoc one,
so sign the app again after running it. `scripts/release.py` is how the project
makes its own releases. It signs, notarises and uploads, and expects the
project's own accounts, so treat it as an example to adapt. It needs
`minisign`.

## Work on the desktop app

**Untested.** Quit any installed Ginu first.

```sh
uv run ginu dev link                # once: tells the app to use this copy
pnpm --filter vori-web dev          # terminal 1, leave running
pnpm --filter vori-desktop dev      # terminal 2
```

If terminal 2 says it could not connect to `http://localhost:5173`, terminal 1
isn't running. `uv run ginu dev unlink` undoes the first step.
