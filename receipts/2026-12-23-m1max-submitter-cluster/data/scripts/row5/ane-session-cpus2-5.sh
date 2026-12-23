#!/bin/sh
# Start this morning's ane-session confined to cpus 2-5: the mask the branch applies by default on the M1 Max.
exec taskset -c 2-5 /home/joshuawarren/src/omarchy-ane-g3d/tools/ane-session "$@"
