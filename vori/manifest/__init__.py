"""The bundle manifest schema (v2) and its validator — platform-independence T3.1.

Temporary home: design.md §5 places this at `vori/inference/manifest.schema.json`
beside `weights.py`. `vori/inference/` is owned elsewhere
(T3.2 replaces `weights.py`'s body), so this package lives at
`vori/manifest/` until a later change moves it into `vori/inference/`.
`weights.py` should import `validate_manifest`/`load_manifest` from here
once that move happens — nothing about this module's API assumes its own
location.
"""

from .validate import ManifestError, load_manifest, validate_manifest

__all__ = ["ManifestError", "load_manifest", "validate_manifest"]
