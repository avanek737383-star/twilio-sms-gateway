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

while true; do
    /usr/bin/ssh -NT \
        -L 127.0.0.1:12340:127.0.0.1:1234 \
        -L 127.0.0.1:8020:127.0.0.1:8020 \
        -o BatchMode=yes \
        -o ExitOnForwardFailure=yes \
        -o ServerAliveInterval=30 \
        -o ServerAliveCountMax=3 \
        model-pc &
    child_pid=$!
    wait "$child_pid"
    child_pid=""
    sleep 5
done
