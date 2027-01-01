#!/bin/bash
# Prova sul Mac virtuale: appunti e avvio dell'app compilata
set -euo pipefail
cd "$(dirname "$0")/.."
printf 'prova' > /tmp/airshare_a.txt
printf 'prova' > /tmp/airshare_b.txt
python3 - <<'PY'
import subprocess, windows_extra as w
assert w.copy_text("ciao è ok"), "testo negli appunti"
assert subprocess.run(["pbpaste"], capture_output=True, env={"LANG": "en_US.UTF-8"}).stdout.decode() == "ciao è ok"
assert w.copy_files(["/tmp/airshare_a.txt", "/tmp/airshare_b.txt"]), "file negli appunti"
print("appunti OK")
PY
dist/AirShare.app/Contents/MacOS/AirShare > app.log 2>&1 &
PID=$!
for i in $(seq 1 60); do
  if curl -fs -m 2 http://127.0.0.1:53317/info; then echo " <- l'app risponde"; kill $PID; cat app.log; exit 0; fi
  sleep 2
done
echo "l'app non risponde"; cat app.log; kill $PID || true; exit 1
