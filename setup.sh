#!/usr/bin/env bash
# Run from the user's project, or pass --project explicitly.
set -euo pipefail
setup_root="$(cd -- "$(dirname -- "$(readlink -f -- "${BASH_SOURCE[0]}")")" && pwd -P)"
setup_args=(--project "$PWD")
for setup_arg in "$@"; do
  if [[ "$setup_arg" == --stop ]]; then setup_args=(); fi
done
if [[ -x "$HOME/.local/bin/t3-build" ]]; then
  exec "$HOME/.local/bin/t3-build" python3 -B "$setup_root/t3-workflow-monitor/cli.py" setup "${setup_args[@]}" "$@"
fi
exec python3 -B "$setup_root/t3-workflow-monitor/cli.py" setup "${setup_args[@]}" "$@"
