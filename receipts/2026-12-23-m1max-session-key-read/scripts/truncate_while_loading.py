"""truncate_while_loading.py SESSION_BIN ANEC OTHER_ANEC WORKDIR: LOADIDX a file that another thread keeps cutting short and restoring.

The key cache is filled first (--max-progs 2), so a key it does not know is refused before the loader. Only the hash ever
touches the changing file. A session that maps it dies with SIGBUS; one that reads it answers every command.

Exit 0 only if all loads are answered, some while the file was cut, and no signal ended the session. The session itself
exits 1 after a refused load."""
import os
import shutil
import subprocess
import sys
import tempfile
import threading

binary, src, other, work = sys.argv[1:5]
with tempfile.TemporaryDirectory(dir=work) as d:
    live = os.path.join(d, "live.anec")
    shutil.copy(src, live)
    whole = open(src, "rb").read()
    assert len(whole) > 65536, "file too small to be cut while it is hashed"
    assert whole != open(other, "rb").read(), "the two programs must differ"
    done = threading.Event()

    def churn():
        fd = os.open(live, os.O_RDWR)
        while not done.is_set():
            os.ftruncate(fd, 4096)
            os.pwrite(fd, whole, 0)
        os.close(fd)

    p = subprocess.Popen([binary, "--max-progs", "2", "--lock", "/var/tmp/ane-run.lock"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, text=True)

    def cmd(s):
        p.stdin.write(s + "\n")
        p.stdin.flush()
        return p.stdout.readline().strip()

    setup = [cmd(c) for c in ("LOCK", f"LOADIDX good {src} 0 0", f"LOADIDX other {other} 0 0", "FREE other")]
    assert all(r.startswith("OK") for r in setup), setup
    t = threading.Thread(target=churn)
    t.start()
    answers = {"hit": 0, "refused": 0}
    try:
        for n in range(3000):
            r = cmd(f"LOADIDX n{n} {live} 0 0")
            if not r:
                break
            if r.startswith("OK"):
                answers["hit"] += 1
                cmd(f"FREE n{n}")
            else:
                assert "key-cache-full" in r, r
                answers["refused"] += 1
    except BrokenPipeError:
        pass
    finally:
        done.set()
        t.join()
    try:
        p.stdin.close()
    except BrokenPipeError:
        pass
    code = p.wait(60)
    print(f"answers {answers}, exit {code} (-7 is SIGBUS)")
    sys.exit(not (sum(answers.values()) == 3000 and answers["refused"] and code in (0, 1)))
