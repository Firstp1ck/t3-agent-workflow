#!/usr/bin/env bash
# Start the read-only T3 workflow monitor on 127.0.0.1. Arguments pass through to monitor.py.
set -euo pipefail
here="$(cd -- "$(dirname -- "$(readlink -f -- "${BASH_SOURCE[0]}")")" && pwd -P)"
cd -- "$here"
exec python3 -B monitor.py "$@"
