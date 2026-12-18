"""Open each given resident debugfs file once and close it. A refused open (ESHUTDOWN while the engine is out of service) changes no
driver state. usage: sudo python3 open-probe.py /sys/kernel/debug/ane/resident /sys/kernel/debug/ane1/resident"""
import errno
import os
import sys

for path in sys.argv[1:]:
    try:
        fd = os.open(path, os.O_RDWR)
    except OSError as exc:
        print(path, "open refused errno", exc.errno, errno.errorcode.get(exc.errno or 0, "?"))
        continue
    os.close(fd)
    print(path, "open ok, closed")
