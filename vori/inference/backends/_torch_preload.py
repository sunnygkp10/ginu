"""Pre-import torch and transformers to avoid deadlock in multi-threaded boot.
Every heavy load at boot -- Kokoro on the voice thread, sentence-transformers
behind the vault's embed warm, the owner encoder -- imports the same two
packages, and two threads importing them in opposite order trip Python's
import-deadlock breaker: one side is handed a half-built `transformers`, and
kokoro's `from transformers import AlbertModel` fails as though the class did
not exist (every `vori start` once the embed warm raced the voice
load). With both already in `sys.modules` there is nothing left to race.
A broken install is not reported here: the loader that needs the package
raises its own, more useful, error.
"""


def preload_model_stack() -> None:
    """Import torch and transformers once, ensuring they are in sys.modules."""
    try:
        import torch  # noqa: F401
        import transformers  # noqa: F401
    except Exception:  # noqa: BLE001
        pass
