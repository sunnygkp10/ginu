import zlib

_KEY = b"vori\x9e\x31\xc7\x52"


def _xor(data: bytes) -> bytes:
    return bytes(b ^ _KEY[i % len(_KEY)] for i, b in enumerate(data))


def veil(text: str) -> bytes:
    return _xor(zlib.compress(text.encode("utf-8"), 9))


def unveil(data: bytes) -> str:
    return zlib.decompress(_xor(data)).decode("utf-8")
