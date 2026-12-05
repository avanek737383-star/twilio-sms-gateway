#!/bin/sh

child_pid=""

stop_child() {
    if [ -n "$child_pid" ]; then
        kill "$child_pid" 2>/dev/null
        wait "$child_pid" 2>/dev/null
    fi
    exit 0
}

trap stop_child TERM INT

cd /root/myserver || exit 1

while true; do
    /root/myserver/venv/bin/python /root/myserver/run_redacted.py /root/myserver/venv/bin/uvicorn servingcall:app --host 127.0.0.1 --port 8000 --no-proxy-headers --no-access-log &
    child_pid=$!
    wait "$child_pid"
    child_pid=""
    sleep 5
done
