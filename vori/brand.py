"""The product's public names, in one place.
The Names sheet of the vori → Ginu rename. Anything a person can read, type or
be sent — the name, a host, a mail address, the URL scheme, an app identifier —
comes from here, not from a literal. The same values live in
`vori-web/src/brand.ts` and in vori-server's `packages/protocol/src/brand.ts`;
change all three together. `scripts/test_brand.py` checks the two in this repo agree.

What deliberately keeps the old name (this package, VORI_* env vars,
~/.vori, CSS classes, theme ids, stack and table names) is listed in
scripts/brand-allowlist.txt, which `scripts/brand_leaks.sh` reads.

Leaf module: imports nothing from the package, so anything can import it.
"""

from __future__ import annotations

# The name in prose, UI and logo. Always "Ginu": never "GINU", never "ginu" in
# a sentence.
NAME = "Ginu"

SITE_HOST = "ginu.ai"
SITE_ORIGIN = f"https://{SITE_HOST}"

INSTALL_HOST = "get.ginu.ai"
INSTALL_ORIGIN = f"https://{INSTALL_HOST}"

# Relay and TURN.
RELAY_HOST = "remote.ginu.ai"
RELAY_ORIGIN = f"https://{RELAY_HOST}"

API_HOST = "api.ginu.ai"
API_ORIGIN = f"https://{API_HOST}"
# The same API reached through the site. The desktop's API_BASE_URL is the
# site origin and appends /api itself.
API_VIA_SITE = f"{SITE_ORIGIN}/api"

RELEASES_BASE_URL = SITE_ORIGIN
UPDATE_FEED = f"{SITE_ORIGIN}/releases/latest/tauri.json"

OAUTH_CALLBACKS = {
    provider: f"{SITE_ORIGIN}/api/auth/callback/{provider}"
    for provider in ("google", "apple", "github")
}

MAIL_SUPPORT = "support@ginu.ai"
MAIL_SECURITY = "security@ginu.ai"
MAIL_HELLO = "hello@ginu.ai"
MAIL_NOREPLY = "noreply@ginu.ai"
# SES custom MAIL FROM domain.
MAIL_FROM_DOMAIN = "mail.ginu.ai"

# Stable and unhashed, so mail already sent keeps its logo.
EMAIL_MARK_URL = f"{SITE_ORIGIN}/brand/ginu-mark.png"

DESKTOP_PRODUCT_NAME = "Ginu"
DESKTOP_APP_BUNDLE = "Ginu.app"
DESKTOP_MAIN_BINARY = "ginu-desktop"
DESKTOP_WINDOWS_EXE = "ginu-desktop.exe"
# Folder under %LOCALAPPDATA%.
DESKTOP_WINDOWS_INSTALL_DIR = "Ginu"
DESKTOP_BUNDLE_ID = "ai.ginu.app"
IOS_BUNDLE_ID = "ai.ginu.ios"
ANDROID_APPLICATION_ID = "ai.ginu.android"

URL_SCHEME = "ginu"
URL_PREFIX = f"{URL_SCHEME}://"

AUTOSTART_LABEL = "ai.ginu.autostart"
# Labels an older install may have left registered. Startup removes them, or
# two sessions race for the mic.
LEGACY_AUTOSTART_LABELS = ("dev.vori.autostart",)

KEYCHAIN_SERVICE_PREFIX = "ginu/"

TOKEN_ISSUER = "ginu.ai"
TOKEN_AUDIENCE = RELAY_HOST

# Console command. The old `vori` entry point stays while the package keeps
# its name.
CLI_COMMAND = "ginu"

WAKE_WORD = "Ginu"
# What the recogniser actually wrote for "Ginu" (transcript). No
# "vori" alias.
WAKE_ALIASES = ("genu", "jino", "gino", "geno")
# The Whisper initial prompt opens with this.
WAKE_PROMPT_OPENING = "Ginu here"

DMG_PREFIX = "Ginu"
VOLUME_PREFIX = "Ginu"

VSCODE_NAME = "ginu"
VSCODE_DISPLAY_NAME = "Ginu"
VSCODE_PUBLISHER = "ginu"
# Command and setting ids: ginu.start, ginu.launchCommand, ...
VSCODE_ID_PREFIX = "ginu."


def dmg_name(version: str, arch: str) -> str:
    """`Ginu-{version}-{arch}.dmg`."""
    return f"{DMG_PREFIX}-{version}-{arch}.dmg"


def dmg_volume_name(version: str) -> str:
    """`Ginu {version}`."""
    return f"{VOLUME_PREFIX} {version}"
