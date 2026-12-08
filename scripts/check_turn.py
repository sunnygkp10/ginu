"""One STUN binding request against the TURN server — the smoke test.

Proves, from wherever it runs: UDP 3478 reaches coturn through the
security group, coturn answers, and the XOR-MAPPED-ADDRESS it returns is
our public address as the relay saw it. No credentials needed — STUN
binding is the unauthenticated half of TURN.

    python scripts/check_turn.py [host]
"""

from __future__ import annotations

import os
import socket
import struct
import sys


def main() -> int:
    host = sys.argv[1] if len(sys.argv) > 1 else "remote.vori.dev"
    txid = os.urandom(12)
    # STUN binding request: type 0x0001, length 0, magic cookie, txid
    req = struct.pack(">HHI", 0x0001, 0, 0x2112A442) + txid
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(5)
    try:
        s.sendto(req, (host, 3478))
        data, _ = s.recvfrom(2048)
    except socket.timeout:
        print(f"NO ANSWER from {host}:3478/udp — port blocked or coturn down")
        return 1
    finally:
        s.close()
    mtype, mlen, cookie = struct.unpack(">HHI", data[:8])
    if mtype != 0x0101 or data[8:20] != txid:
        print(f"unexpected response type 0x{mtype:04x}")
        return 1
    # walk attributes for XOR-MAPPED-ADDRESS (0x0020)
    off = 20
    while off + 4 <= 20 + mlen:
        atype, alen = struct.unpack(">HH", data[off:off + 4])
        if atype == 0x0020 and alen >= 8:
            port = struct.unpack(">H", data[off + 6:off + 8])[0] ^ 0x2112
            ip = bytes(b ^ m for b, m in
                       zip(data[off + 8:off + 12],
                           struct.pack(">I", 0x2112A442)))
            print(f"TURN ALIVE at {host}:3478 — it sees us as "
                  f"{'.'.join(map(str, ip))}:{port}")
            return 0
        off += 4 + alen + ((4 - alen % 4) % 4)
    print("binding success but no XOR-MAPPED-ADDRESS — odd, but alive")
    return 0


if __name__ == "__main__":
    sys.exit(main())
