#!/bin/bash
# Temporary, start an app, wait for Qt and check that it stays alive.
export PYTHONUNBUFFERED=1 PYTHONFAULTHANDLER=1
"$@" > app.log 2>&1 &
pid=$!
for _ in $(seq 60); do grep -q "Qt 6.* via PySide6" app.log && break; kill -0 $pid 2>/dev/null || break; sleep 1; done
sleep 15
echo "--- output"; tail -80 app.log
echo "--- log file"; find ~ -name "DisplayCAL.log" -path "*logs*" -exec tail -40 {} \; 2>/dev/null
if ! kill -0 $pid 2>/dev/null; then wait $pid; echo "EXITED with $?"; exit 1; fi
echo "ALIVE"
kill -9 $pid
if grep -q "Traceback" app.log; then echo "TRACEBACK"; exit 1; fi
grep -q "Qt 6.* via PySide6" app.log || { echo "NO QT LINE"; exit 1; }
echo "PASSED"
