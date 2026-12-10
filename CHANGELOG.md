# Changelog

User-visible changes to Ginu, newest first.

`scripts/release_notes.py` lifts a version's section out of this file word for
word. The same text becomes the release notes in the update manifest and at
`/releases/<version>/notes.md`.

The format is [Keep a Changelog 1.1.0](https://keepachangelog.com/en/1.1.0/)
and versions follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html).
Write one line per change, for the person using Ginu. Use these categories,
in this order, and only when they have entries:

- **Added**: a capability that was not there before
- **Changed**: behaviour that is different now
- **Deprecated**: still works, going away, and when
- **Removed**: gone
- **Fixed**: it was broken, now it is not
- **Security**: a vulnerability closed, and whether the user needs to act

The release command refuses a version that has no `## [x.y.z] — YYYY-MM-DD`
heading, or whose section is empty.

Changes collect under `## [Unreleased]`. Cutting a release renames that
heading to the version and date and opens a new empty `Unreleased` above it.

---

## [Unreleased]

### Added

- Guides to running Ginu from source and building an installer on Mac, Windows
  and Linux.

### Changed

- Ginu's source is now licensed under the Apache License 2.0.
- An app built from source no longer updates itself to the official release.
- A Mac app can be built without a signing certificate.
- A browser tab now connects only after Ginu has opened the page itself, once,
  in your default browser.
- An installed extension pack's triggers and integrations start switched off,
  and the install screen lists every command it contains.

### Security

- Other programs and other users on your computer can no longer control Ginu
  through its local port.
- A read command with options that could run a program or write a file no
  longer counts as a read.
- Android: the session screen opens only the paired address or Ginu's own.
