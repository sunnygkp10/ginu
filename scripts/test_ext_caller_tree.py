#!/usr/bin/env python3
"""The exact production process tree, built with real processes: the Ginu
process (this test) has TWO engine children at once — the main session's
`claude` and a lane's `claude` — and each runs its taskctl call a few
shells deep. The verb socket must stamp the first `session` and the second
`lane:<label>`; an engine the pool no longer holds, or the user's own
terminal (a sibling of Ginu, not a child), must be `lane:?` (D26).

Run:  python scripts/test_ext_caller_tree.py
"""
from __future__ import annotations

import json, os, subprocess, sys, tempfile, time
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
FAILED = 0


def check(name, ok, detail=""):
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    FAILED += 0 if ok else 1


CALL = r"""
import json, socket, sys
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM); s.settimeout(30)
s.connect(sys.argv[1]); s.sendall((sys.argv[2] + "\n").encode())
print(s.makefile("r").readline().strip())
"""
# engine -> sh -> python (two hops, like claude -> bash -> python -m taskctl)
ENGINE = r"""
import subprocess, sys
sys.stdin.readline()
out = subprocess.run(["/bin/sh", "-c", '"$0" -c "$1" "$2" "$3"', sys.executable,
                      sys.argv[1], sys.argv[2], sys.argv[3]],
                     capture_output=True, text=True, timeout=60)
sys.stdout.write(out.stdout or ("ERR " + out.stderr))
"""


def spawn_engine(sock, payload):
    return subprocess.Popen([sys.executable, "-c", ENGINE, CALL, sock, json.dumps(payload)],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True)


def main() -> int:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        os.environ["VORI_HOME"] = tmp
        sock = os.path.join(tempfile.mkdtemp(prefix="vct-", dir="/tmp"), "s.sock")
        from vori import workers
        workers.SOCKET_PATH = sock
        seen = []
        pool = SimpleNamespace(workers={})
        session_pids: set[int] = set()
        server = workers.VerbServer(pool, on_ext=lambda r: (seen.append(dict(r)), {"ok": True})[1])
        server.session_pids = lambda: set(session_pids)
        server.start()
        for _ in range(100):
            if os.path.exists(sock):
                break
            time.sleep(0.02)
        try:
            payload = {"verb": "ext", "action": "list", "caller": "session"}
            sess = spawn_engine(sock, payload)   # both are children of THIS process
            lane = spawn_engine(sock, payload)
            orphan = spawn_engine(sock, payload)  # pool dropped it
            session_pids.add(sess.pid)
            pool.workers["lanex"] = SimpleNamespace(
                rec=SimpleNamespace(label="lanex", pid=lane.pid),
                bridge=SimpleNamespace(proc=SimpleNamespace(pid=lane.pid)))
            for p in (sess, lane, orphan):
                check("engines share one parent (this process)",
                      __import__("psutil").Process(p.pid).ppid() == os.getpid())
            # run them concurrently-ish; collect what the server saw per engine
            def run(p):
                seen.clear()
                out, _ = p.communicate("go\n", timeout=60)
                return seen[-1].get("caller") if seen else None, out
            r_sess = run(sess)
            check("main session's call (claude -> sh -> python) is stamped session",
                  r_sess[0] == "session", r_sess)
            r_lane = run(lane)
            check("a lane's call, same parent, is stamped lane:lanex",
                  r_lane[0] == "lane:lanex", r_lane)
            r_orph = run(orphan)
            check("an engine the pool does not hold is lane:?", r_orph[0] == "lane:?", r_orph)
            # the user's own terminal: a process that is not under any engine
            seen.clear()
            subprocess.run([sys.executable, "-c", CALL, sock, json.dumps(payload)],
                           capture_output=True, text=True, timeout=60)
            check("a process outside both engines (user terminal) is lane:?",
                  seen and seen[-1].get("caller") == "lane:?", seen[-1:])
            # restart: bridge replaced -> new pid is read fresh
            sess2 = spawn_engine(sock, payload)
            session_pids.clear(); session_pids.add(sess2.pid)
            r2 = run(sess2)
            check("after a bridge restart the new engine pid is the session",
                  r2[0] == "session", r2)
        finally:
            server.stop()
    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
