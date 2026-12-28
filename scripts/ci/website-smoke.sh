#!/usr/bin/env bash
# Run from website/ after the production build.
set -euo pipefail
node_modules/.bin/vite preview --host 127.0.0.1 --port 4173 --strictPort &
server=$!
trap 'kill "$server" 2>/dev/null || true' EXIT
curl -fsS --retry 10 --retry-delay 1 --retry-connrefused http://127.0.0.1:4173/ >/dev/null
node ../scripts/ci/website-smoke.cjs
