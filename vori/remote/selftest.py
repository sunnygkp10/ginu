"""A DTLS handshake run in a throwaway child process, before remote opens.
Why it exists: on a Windows ARM64
Surface, the first phone connection killed the whole vori process. ICE got
through, then `SSL_read` inside aiortc's DTLS handshake took an access
violation in native code, on the remote thread. Python cannot catch that.
The remote thread's "every failure sheds to local" rule only reaches
exceptions; a segfault takes the voice session down with it.

Moving the WebRTC stack into its own process would fix that properly, but
the remote controller shares audio, display and lifecycle state with the
session in-process, so that is a redesign, not a guard. This is the guard:
before the first `/remote` on a given runtime, a child interpreter runs the
same DTLS handshake aiortc runs (same context, same verify callback, same
`recv` call that crashed), both roles, over memory BIOs, then derives SRTP
keys and protects one packet. If the child dies natively or the handshake
fails, remote refuses with a sentence and the session carries on. If it
passes, the result is cached against the exact package versions and
interpreter, so a later open costs nothing and a runtime update re-tests.

Only evidence of a broken stack refuses: a native crash, or a handshake
that fails. A child that could not be started, timed out, or died of an
ordinary Python error is logged and let through, because refusing remote
for a reason unrelated to the stack would be a regression of its own
(degrade gracefully, never invent a failure).

The child half (everything above `preflight`) imports nothing from vori,
so CI can run this file directly against a freshly built wheel:
`python vori/remote/selftest.py --dtls-only` needs only cryptography and
pyOpenSSL installed.
"""
from __future__ import annotations

import json
import os
import platform
import subprocess
import sys
import time

# Child exit codes. Anything else non-zero that is not a native crash is
# "could not run the test" and is let through.
EXIT_OK = 0
EXIT_HANDSHAKE_FAILED = 3

# Mirrors aiortc 1.15.0 rtcdtlstransport.RTCCertificate._create_ssl_context;
# used only when aiortc is not importable (--dtls-only in the wheel build).
_CIPHERS = (b"ECDHE-ECDSA-AES128-GCM-SHA256:ECDHE-ECDSA-CHACHA20-POLY1305:"
            b"ECDHE-ECDSA-AES128-SHA:ECDHE-ECDSA-AES256-SHA")
_SRTP = b"SRTP_AEAD_AES_256_GCM:SRTP_AEAD_AES_128_GCM:SRTP_AES128_CM_SHA1_80"


def _mirror_context():
    import datetime

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from OpenSSL import SSL

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME,
                                         os.urandom(16).hex())])
    now = datetime.datetime.now(tz=datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=30))
            .sign(key, hashes.SHA256()))
    ctx = SSL.Context(SSL.DTLS_METHOD)
    ctx.set_verify(SSL.VERIFY_PEER | SSL.VERIFY_FAIL_IF_NO_PEER_CERT,
                   lambda *args: True)
    ctx.use_certificate(cert)
    ctx.use_privatekey(key)
    ctx.set_cipher_list(_CIPHERS)
    ctx.set_tlsext_use_srtp(_SRTP)
    return ctx


def _aiortc_context():
    """aiortc's own context, so the test cannot drift from what it runs."""
    from aiortc import rtcdtlstransport as dt

    cert = dt.RTCCertificate.generateCertificate()
    return cert._create_ssl_context(dt.SRTP_PROFILES)


def _handshake(make_context) -> tuple[bytes, bytes, bytes]:
    """Both roles over memory BIOs, the way aiortc drives one: `do_handshake`
    until WantRead, then `bio_write` the datagram and `recv(1500)` — the call
    that crashed. Returns (profile, client keying, server keying)."""
    from OpenSSL import SSL

    client = SSL.Connection(make_context(), None)
    client.set_connect_state()
    server = SSL.Connection(make_context(), None)
    server.set_accept_state()

    def drain(conn) -> list[bytes]:
        out = []
        while True:
            try:
                out.append(conn.bio_read(1500))
            except SSL.WantReadError:
                return out

    def step(conn) -> bool:
        try:
            conn.do_handshake()
            return True
        except SSL.WantReadError:
            return False

    def feed(conn, datagrams: list[bytes]) -> None:
        for d in datagrams:
            conn.bio_write(d)
            try:
                conn.recv(1500)
            except (SSL.WantReadError, SSL.ZeroReturnError):
                pass

    done_c = step(client)
    done_s = False
    for _ in range(50):
        feed(server, drain(client))
        done_s = step(server)
        feed(client, drain(server))
        done_c = step(client)
        if done_c and done_s:
            break
    else:
        raise RuntimeError("DTLS handshake did not complete")

    # Application data both ways: the record layer's AEAD, not just the
    # handshake's.
    client.send(b"ping")
    server.bio_write(b"".join(drain(client)))
    if server.recv(1500) != b"ping":
        raise RuntimeError("DTLS record from client did not round-trip")
    server.send(b"pong")
    client.bio_write(b"".join(drain(server)))
    if client.recv(1500) != b"pong":
        raise RuntimeError("DTLS record from server did not round-trip")

    profile = client.get_selected_srtp_profile()
    if not profile or profile != server.get_selected_srtp_profile():
        raise RuntimeError(f"no SRTP profile negotiated ({profile!r})")
    n = 2 * (32 + 12)
    ck = client.export_keying_material(b"EXTRACTOR-dtls_srtp", n)
    sk = server.export_keying_material(b"EXTRACTOR-dtls_srtp", n)
    if ck != sk:
        raise RuntimeError("the two ends exported different SRTP keys")
    return profile, ck, sk


def _srtp_round_trip(profile: bytes) -> None:
    """One packet through pylibsrtp with keys from the handshake — the next
    native library aiortc reaches for once DTLS is up."""
    from aiortc import rtcdtlstransport as dt
    from pylibsrtp import Policy, Session

    p = next(x for x in dt.SRTP_PROFILES if x.openssl_profile == profile)
    view = os.urandom(2 * (p.key_length + p.salt_length))
    key = p.get_key_and_salt(view, 0)
    tx = Session(Policy(key=key, ssrc_type=Policy.SSRC_ANY_OUTBOUND,
                        srtp_profile=p.libsrtp_profile))
    rx = Session(Policy(key=key, ssrc_type=Policy.SSRC_ANY_INBOUND,
                        srtp_profile=p.libsrtp_profile))
    rtp = bytes([0x80, 0x00, 0x00, 0x01, 0, 0, 0, 0, 0, 0, 0, 1]) + b"x" * 40
    if rx.unprotect(tx.protect(rtp)) != rtp:
        raise RuntimeError("SRTP round trip changed the packet")


def child_main(argv: list[str]) -> int:
    import faulthandler
    faulthandler.enable()        # a native crash leaves a trace on stderr
    dtls_only = "--dtls-only" in argv
    # Import outside the try: an ImportError is "could not run", not a
    # broken stack.
    from OpenSSL import SSL  # noqa: F401
    if dtls_only:
        make = _mirror_context
    else:
        # Pulls av, pylibsrtp and google-crc32c in natively too.
        from aiortc import rtcdtlstransport as dt
        make = (_aiortc_context
                if hasattr(dt.RTCCertificate, "_create_ssl_context")
                else _mirror_context)
    try:
        profile, _, _ = _handshake(make)
        if not dtls_only:
            _srtp_round_trip(profile)
    except Exception as e:
        print(f"handshake failed: {type(e).__name__}: {e}", file=sys.stderr)
        return EXIT_HANDSHAKE_FAILED
    from cryptography.hazmat.backends.openssl.backend import backend
    print(json.dumps({"ok": True, "profile": profile.decode(),
                      "openssl": backend.openssl_version_text(),
                      "context": make.__name__}))
    return EXIT_OK


# ---- parent side -----------------------------------------------------------

_PACKAGES = ("cryptography", "pyOpenSSL", "cffi", "aiortc", "pylibsrtp", "av")


def cache_key() -> dict:
    """What a cached verdict is valid for. Read from metadata, never by
    importing the natives in the session process."""
    from importlib import metadata

    versions = {}
    for name in _PACKAGES:
        try:
            versions[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            versions[name] = None
    return {"python": sys.executable, "version": sys.version,
            "machine": platform.machine(), "packages": versions}


def native_crash(returncode: int) -> str | None:
    """A child killed by native code, named; None for an ordinary exit."""
    if returncode < 0:                       # POSIX: killed by a signal
        try:
            import signal
            return f"crashed ({signal.Signals(-returncode).name})"
        except (ValueError, ImportError):
            return f"crashed (signal {-returncode})"
    if returncode >= 0xC0000000:             # Windows NTSTATUS exception
        names = {0xC0000005: "access violation",
                 0xC000001D: "illegal instruction",
                 0xC00000FD: "stack overflow",
                 0xC0000409: "stack buffer overrun"}
        return f"crashed ({names.get(returncode, hex(returncode))})"
    return None


def _tail(text: str, lines: int = 12) -> str:
    return "\n".join((text or "").strip().splitlines()[-lines:])


def preflight(cache_path: str, *, timeout_s: float = 60.0,
              run=subprocess.run, key=cache_key, event=None) -> str | None:
    """None if remote may proceed; otherwise the reason it may not, as a
    phrase. Never raises.

    `event(what, **fields)` is the remote log; injectable so tests need no
    file. Cached verdicts (pass or refuse) are reused only for the exact
    key they were made under.
    """
    if event is None:
        from . import log
        event = log.event
    try:
        k = key()
    except Exception as e:                           # pragma: no cover
        event("dtls_selftest_skipped", error=f"{type(e).__name__}: {e}")
        return None
    path = os.path.expanduser(cache_path)
    try:
        with open(path, encoding="utf-8") as fh:
            cached = json.load(fh)
        if cached.get("key") == k:
            return None if cached.get("ok") else cached.get("reason")
    except (OSError, ValueError, AttributeError):
        pass

    # The child must import the same vori this process did, not whichever
    # one the interpreter's site-packages happens to resolve first.
    root = os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))))
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        p for p in (root, env.get("PYTHONPATH")) if p)
    started = time.monotonic()
    try:
        proc = run([sys.executable, "-m", "vori.remote.selftest"],
                   capture_output=True, text=True, timeout=timeout_s,
                   stdin=subprocess.DEVNULL, env=env)
    except subprocess.TimeoutExpired:
        event("dtls_selftest_skipped", error=f"timed out after {timeout_s:.0f}s")
        return None
    except Exception as e:
        event("dtls_selftest_skipped", error=f"{type(e).__name__}: {e}")
        return None
    elapsed = round(time.monotonic() - started, 2)

    crash = native_crash(proc.returncode)
    if crash is not None:
        reason = f"its secure-connection library {crash} in a self-test"
    elif proc.returncode == EXIT_HANDSHAKE_FAILED:
        reason = ("its secure-connection library failed a self-test "
                  f"({_tail(proc.stderr, 1)})")
    elif proc.returncode == EXIT_OK:
        reason = None
    else:
        event("dtls_selftest_skipped", returncode=proc.returncode,
              stderr=_tail(proc.stderr), elapsed_s=elapsed)
        return None

    if reason is None:
        event("dtls_selftest_passed", elapsed_s=elapsed,
              result=_tail(proc.stdout, 1))
    else:
        event("dtls_selftest_failed", returncode=proc.returncode,
              stderr=_tail(proc.stderr), elapsed_s=elapsed)
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"key": k, "ok": reason is None, "reason": reason,
                       "at": time.time()}, fh)
        os.replace(tmp, path)
    except OSError:
        pass
    return reason


if __name__ == "__main__":
    sys.exit(child_main(sys.argv[1:]))
