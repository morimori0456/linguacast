#!/usr/bin/env bash
set -euo pipefail

target="${1:-jetson}"
remote_root="${2:-/home/jetson/ml/work}"
if [[ "$target" == -* || ! "$target" =~ ^([A-Za-z0-9_.-]+@)?[A-Za-z0-9_.-]+$ ]]; then
  echo "Target must be an SSH alias or user@host" >&2
  exit 2
fi
if [[ ! "$remote_root" =~ ^/[A-Za-z0-9_./-]+$ || "$remote_root" == *..* ]]; then
  echo "Remote work directory must be a safe absolute path" >&2
  exit 2
fi

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
worker_tmp="$remote_root/linguacast/thor_transcribe.py.tmp-$$"
launcher_tmp="$remote_root/linguacast/run_worker.sh.tmp-$$"
ssh -o BatchMode=yes -o ConnectTimeout=10 "$target" \
  "mkdir -p -m 700 '$remote_root/linguacast' \"\$HOME/.local/lib/linguacast\" && chmod 700 '$remote_root/linguacast' \"\$HOME/.local/lib/linguacast\""
scp -q -o BatchMode=yes -o ConnectTimeout=10 "$script_dir/thor_transcribe.py" "$target:$worker_tmp"
scp -q -o BatchMode=yes -o ConnectTimeout=10 "$script_dir/scripts/thor_container_launcher.sh" "$target:$launcher_tmp"
ssh -o BatchMode=yes -o ConnectTimeout=10 "$target" \
  "install -m 644 '$worker_tmp' '$remote_root/linguacast/thor_transcribe.py' && install -m 755 '$launcher_tmp' \"\$HOME/.local/lib/linguacast/run_worker.sh\" && rm -f '$worker_tmp' '$launcher_tmp'"
echo "Installed the worker under $remote_root/linguacast and the launcher under ~/.local/lib/linguacast on $target"
