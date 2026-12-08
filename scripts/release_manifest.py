#!/usr/bin/env python3
"""The two manifests, built from one structure (design §3, §10.1 step 12).

`manifest.json` is read by three consumers — the app's daily version check,
the website's release page and the website's download buttons — and
`latest/tauri.json` is read by Tauri's updater plugin, which insists on its
own shape. Two files that say the same thing is two files that can drift,
so neither is ever written by hand: `build()` returns both, derived from
one in-memory release entry, and `scripts/release_gate.py` check 8
re-asserts that they agree before either leaves the Mac.

Three things are decided here that the design decides elsewhere and this
module only obeys:

- **URLs in `manifest.json` are site-relative** (§3.2) so the same file
  works from `vori.dev` and from a `file://` preview during a rehearsal.
  Tauri's updater cannot resolve a relative URL, so `tauri.json` carries
  the absolute form of the same path. The gate compares them after
  resolving, which is why `PUBLIC_BASE` lives here and not in two places.
- **`unavailable` sits inside each release** (§3.1), not at the top level,
  because availability is a property of a release. Every platform vori has
  claimed it will eventually support and that this release does not carry
  gets a sentence the website can render, so "Mac only for now" is data.
- **Retention is five** (FR-24, §11). The sixth-oldest release loses its
  binaries and its entry flips to `retained: false`, keeping `notes` and
  `notes_url` forever so the release page's history stays complete (FR-14)
  and a user who skipped four versions can still read what they skipped.

Open question 6 is not decided: `channel` is `"stable"` and no object path
carries a channel segment. A second channel would be a second file.
"""

from __future__ import annotations

import copy
import dataclasses
import datetime as dt
from typing import Iterable
from urllib.parse import urljoin

SCHEMA = 1
CHANNEL = "stable"
PUBLIC_BASE = "https://ginu.ai"
RETAIN = 5

#: Every platform key the product has a position on. A key in neither
#: `platforms` nor `unavailable` is one vori has never claimed at all.
KNOWN_PLATFORMS = ("darwin-aarch64", "darwin-x86_64", "windows-x86_64",
                   "windows-aarch64", "linux-x86_64")


@dataclasses.dataclass(frozen=True)
class PlatformKind:
    """What a platform's artefacts look like, declared once.

    `installer_is_update` is the Windows fact that shapes everything
    downstream: Tauri v2's updater takes the NSIS setup `.exe` itself as
    the update (tauri-plugin-updater 2.11 `extract_exe`, run with
    `/UPDATE`), so one immutable object is both the download and the
    update, and the manifest records the same url/sha256/size twice. On a
    Mac the two differ — a DMG to install, an `.app.tar.gz` to update.

    `built` is the seam for a platform that has no release build yet:
    `merge_platform` refuses it by name rather than letting a hand-made
    entry through. Linux flips this when its build lane lands.
    Linux ships three entries (L15, D2, D5): the
    x64 AppImage under Tauri's own updater key `linux-x86_64` (the only
    format Tauri self-updates), and a `.deb` for each architecture, which
    has `installer_is_update=False` and so carries no `update` block and
    never enters `latest/tauri.json` -- the install command is its update.
    """
    installer_format: str
    installer_is_update: bool
    min_os: str
    built: bool = True


PLATFORM_KINDS: dict[str, PlatformKind] = {
    "darwin-aarch64": PlatformKind("dmg", installer_is_update=False, min_os="14.0"),
    # 10.0.17763 (Windows 10 1809) is the floor the schema-2 bundle
    # manifest fixture carries (scripts/test_manifest_schema.py); nothing
    # else in the tree pins a Windows minimum yet.
    "windows-x86_64": PlatformKind("nsis", installer_is_update=True, min_os="10.0.17763"),
    # Windows 11 (10.0.22000) is the first Windows that runs arm64 apps
    # natively with x64 emulation for the rest. The arm64 installer lane
    # (.github/workflows/windows-arm64.yml) built and published 0.3.2.
    "windows-aarch64": PlatformKind("nsis", installer_is_update=True, min_os="10.0.22000"),
    "linux-x86_64": PlatformKind("appimage", installer_is_update=True, min_os=""),
    # Not in KNOWN_PLATFORMS or UNAVAILABLE_SENTENCES on purpose: they are
    # additional downloads of Linux, not separate products, and the page's
    # "unavailable" map must keep saying one thing about Linux.
    "linux-x86_64-deb": PlatformKind("deb", installer_is_update=False, min_os=""),
    "linux-aarch64-deb": PlatformKind("deb", installer_is_update=False, min_os="", built=False),
}

#: Design §3.2's sentences, verbatim. The website renders these; they are
#: user-facing copy, so they change here and nowhere else.
UNAVAILABLE_SENTENCES = {
    "darwin-x86_64": "Intel Macs are not supported yet.",
    "windows-x86_64": "Windows is not available yet — it arrives with the cross-platform release.",
    "windows-aarch64": "Windows on ARM is not available yet — the native build is still being made.",
    "linux-x86_64": "Linux is not available yet — it arrives with the cross-platform release.",
    "darwin-aarch64": "Apple silicon Macs are not covered by this release.",
}


class ManifestError(RuntimeError):
    """The manifest cannot be built, and why."""


@dataclasses.dataclass(frozen=True)
class Installer:
    url: str
    sha256: str
    size: int
    format: str

    def to_dict(self) -> dict:
        return {"url": self.url, "format": self.format,
                "sha256": self.sha256, "size": self.size}


@dataclasses.dataclass(frozen=True)
class Update:
    url: str
    sha256: str
    size: int
    signature: str

    def to_dict(self) -> dict:
        return {"url": self.url, "sha256": self.sha256,
                "size": self.size, "signature": self.signature}


@dataclasses.dataclass(frozen=True)
class Platform:
    min_os: str
    installer: Installer
    #: None for an artefact the updater never replaces (a `.deb`).
    update: Update | None = None

    def to_dict(self) -> dict:
        out = {"min_os": self.min_os, "installer": self.installer.to_dict()}
        if self.update is not None:
            out["update"] = self.update.to_dict()
        return out


def release_prefix(version: str) -> str:
    return f"/releases/{version}"


def absolute(url: str, base: str = PUBLIC_BASE) -> str:
    """A site-relative manifest URL as the updater plugin needs to see it."""
    if url.startswith(("http://", "https://")):
        return url
    return urljoin(base.rstrip("/") + "/", url.lstrip("/"))


def utc_now() -> str:
    """RFC 3339, second precision, always Z. The manifest's `pub_date`."""
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def build_release_entry(version: str, notes: str, platforms: dict[str, Platform],
                        *, pub_date: str | None = None) -> dict:
    """One `releases[]` entry — the structure both manifests come from."""
    if not platforms:
        raise ManifestError(
            f"{version} has no platforms. A release with no artefact is not "
            f"a release; nothing would be downloadable.")
    if not notes.strip():
        raise ManifestError(
            f"{version} has empty release notes. They are lifted verbatim "
            f"from CHANGELOG.md — see scripts/release_notes.py (FR-13).")

    prefix = release_prefix(version)
    unavailable = {
        key: UNAVAILABLE_SENTENCES[key]
        for key in KNOWN_PLATFORMS
        if key not in platforms and key in UNAVAILABLE_SENTENCES
    }
    return {
        "version": version,
        "pub_date": pub_date or utc_now(),
        "retained": True,
        "notes": notes,
        "notes_url": f"{prefix}/notes.md",
        "checksums_url": f"{prefix}/SHA256SUMS",
        "checksums_sig_url": f"{prefix}/SHA256SUMS.minisig",
        "platforms": {k: v.to_dict() for k, v in platforms.items()},
        "unavailable": unavailable,
    }


def unretain(entry: dict) -> dict:
    """Strip a release's binaries, keep what history needs (FR-14 + FR-24).

    `notes` and `notes_url` survive forever — they are what a user who
    skipped four versions reads. `platforms`, the checksum URLs and
    `unavailable` all describe files that are about to stop existing, and a
    URL that 404s is worse on a release page than an absent one.
    """
    kept = {
        "version": entry["version"],
        "pub_date": entry.get("pub_date"),
        "retained": False,
        "notes": entry.get("notes", ""),
        "notes_url": entry.get("notes_url"),
    }
    return kept


def apply_retention(releases: list[dict], retain: int = RETAIN) -> tuple[list[dict], list[str]]:
    """Returns (releases, versions whose binaries should now be deleted).

    Counts retained entries from the top of the array, which is newest
    first. Entries already flipped are left alone and are not counted
    against the limit — they have no binaries to prune twice.
    """
    out: list[dict] = []
    pruned: list[str] = []
    live = 0
    for entry in releases:
        entry = copy.deepcopy(entry)
        if not entry.get("retained", True):
            out.append(entry)
            continue
        live += 1
        if live > retain:
            pruned.append(entry["version"])
            out.append(unretain(entry))
        else:
            out.append(entry)
    return out, pruned


def _sorted_newest_first(releases: Iterable[dict]) -> list[dict]:
    import release_notes as notes_mod
    def key(entry: dict):
        version = entry.get("version", "")
        return notes_mod.semver_key(version) if notes_mod.is_semver(version) else (0, 0, 0, 0, ())
    return sorted(releases, key=key, reverse=True)


def build(version: str, notes: str, platforms: dict[str, Platform],
          *, previous: dict | None = None, pub_date: str | None = None,
          retain: int = RETAIN, public_base: str = PUBLIC_BASE,
          ) -> tuple[dict, dict, list[str]]:
    """Both manifests and the list of versions to prune, from one entry.

    `previous` is the manifest currently live; None on the first release.
    """
    entry = build_release_entry(version, notes, platforms, pub_date=pub_date)

    history = list((previous or {}).get("releases", []))
    if any(r.get("version") == version for r in history):
        raise ManifestError(
            f"the live manifest already carries {version}. A released "
            f"version is never re-published — pick the next version.")
    releases = _sorted_newest_first([entry, *history])
    releases, pruned = apply_retention(releases, retain)

    manifest = {
        "schema": SCHEMA,
        "channel": CHANNEL,
        "latest": version,
        "releases": releases,
    }
    return manifest, tauri_from_entry(entry, public_base), pruned


def tauri_from_entry(entry: dict, public_base: str = PUBLIC_BASE) -> dict:
    """`latest/tauri.json`, derived from the latest release entry and
    nothing else.

    Only the **latest** release's platforms are ever in it. Tauri's static
    JSON has one `version` for every platform, so carrying an older
    release's Windows installer forward under a newer version would tell a
    Windows install it is behind, hand it the build it already runs, and
    offer it again after the restart — forever. A platform the latest
    release does not carry is simply absent, and the updater reports
    "no update for this target", which is the truth.
    """
    return {
        "version": entry["version"],
        "pub_date": entry["pub_date"],
        "notes": entry["notes"],
        "platforms": {
            key: {
                "url": absolute(plat["update"]["url"], public_base),
                "signature": plat["update"]["signature"],
            }
            for key, plat in entry["platforms"].items()
            if plat.get("update")
        },
    }


def merge_platform(live: dict, version: str, key: str, platform: Platform, *,
                   live_tauri: dict | None = None,
                   checksums: tuple[str, str] | None = None,
                   public_base: str = PUBLIC_BASE) -> tuple[dict, dict]:
    """Add one platform to the release that is already live.

    Returns `(manifest, tauri)`, both whole files ready to publish. The
    live manifest is the input and every byte of it that is not this one
    platform survives: other platforms of the same release, every older
    release, retention flags, `pub_date`. Nothing is rebuilt from scratch,
    so a Windows publish can never drop the Mac entry it did not build.

    `checksums` is `(sums_url, sig_url)` for this platform's own
    `SHA256SUMS-<key>` pair. The release's shared `SHA256SUMS` was
    published with the release and lives under the one-year immutable
    cache, so a platform arriving later gets its own pair and says where
    it is, rather than rewriting an object nobody would re-fetch.

    Refuses, in words, everything that would publish a lie:
    - a version that is not `latest` — `tauri.json` only speaks for the
      latest release, so a platform added to an older one would be
      offered to nobody by the updater and to everybody by the page;
    - a platform the release already carries — published artefacts are
      immutable, and a second signature for the same URL is a forgery
      from the client's point of view;
    - a platform with no release build (`PlatformKind.built`);
    - URLs outside `/releases/<version>/`;
    - a live `tauri.json` that already disagrees with the live manifest —
      merging into a pair that has drifted would bless the drift.
    """
    kind = PLATFORM_KINDS.get(key)
    if kind is None:
        raise ManifestError(
            f"{key!r} is not a platform Ginu knows how to publish "
            f"({', '.join(PLATFORM_KINDS)}).")
    if not kind.built:
        raise ManifestError(
            f"{key} has no release build yet, so there is nothing real to "
            f"merge. Flip PlatformKind.built when its build lane lands.")
    if live.get("schema") != SCHEMA:
        raise ManifestError(
            f"the live manifest says schema {live.get('schema')!r}; this "
            f"command writes schema {SCHEMA}. Refusing to merge across schemas.")
    if live.get("latest") != version:
        raise ManifestError(
            f"the live manifest's latest is {live.get('latest')!r}, not "
            f"{version}. A platform is only ever added to the latest release — "
            f"tauri.json speaks for that release alone.")

    releases = copy.deepcopy(live.get("releases") or [])
    index = next((i for i, r in enumerate(releases) if r.get("version") == version), None)
    if index is None:
        raise ManifestError(
            f"the live manifest names {version} as latest but carries no "
            f"entry for it. Refusing to invent one.")
    entry = releases[index]
    if not entry.get("retained", True):
        raise ManifestError(f"{version} is no longer retained; its binaries are gone.")
    if key in (entry.get("platforms") or {}):
        raise ManifestError(
            f"{version} already carries {key}. Published artefacts are "
            f"immutable — cut the next version instead.")

    prefix = release_prefix(version) + "/"
    for label, url in (("installer", platform.installer.url),
                       *((("update", platform.update.url),) if platform.update else ()),
                       *((("checksums", c) for c in checksums) if checksums else ())):
        if not url.startswith(prefix):
            raise ManifestError(
                f"{key}'s {label} URL {url!r} is not under {prefix}. Every "
                f"artefact of a release lives under that release's prefix.")
    if kind.installer_is_update and platform.update is None:
        raise ManifestError(f"{key} is updated by its installer but the entry has no update block.")
    if not kind.installer_is_update and platform.update is not None:
        raise ManifestError(
            f"{key} is not self-updating ({kind.installer_format}); an update block would "
            f"put it in tauri.json, where the updater would replace it with the wrong file.")
    if platform.update is not None and not platform.update.signature.strip():
        raise ManifestError(f"{key}'s update has no signature. Nothing unsigned is published.")

    if live_tauri is not None:
        expected = tauri_from_entry(entry, public_base)
        if live_tauri != expected:
            raise ManifestError(
                "the live tauri.json does not match what the live manifest "
                "says it should be. The two have drifted; fix that first — "
                "merging would publish the drift under a new signature.")

    entry.setdefault("platforms", {})[key] = platform.to_dict()
    if checksums:
        entry["platforms"][key]["checksums_url"] = checksums[0]
        entry["platforms"][key]["checksums_sig_url"] = checksums[1]
    unavailable = dict(entry.get("unavailable") or {})
    unavailable.pop(key, None)
    entry["unavailable"] = unavailable
    releases[index] = entry

    manifest = copy.deepcopy(live)
    manifest["releases"] = releases
    return manifest, tauri_from_entry(entry, public_base)
