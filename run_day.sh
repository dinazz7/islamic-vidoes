#!/bin/bash
# Finish the background loops (resumable), then produce the approved batch (resumable).
cd "$(dirname "$0")"
DAY=${1:-$(date +%F)}
while pgrep -f "studio.loops" >/dev/null; do sleep 20; done
python3 -m studio.loops shorts >> logs/loops.log 2>&1 || { echo "loops failed"; exit 1; }
python3 main.py quran produce --day "$DAY" 2>&1 | grep --line-buffered -vE " INFO |%$"
