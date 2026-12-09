#!/usr/bin/env bash
# Check that a packaged Mac app's backend sidecar is built for the expected
# architecture and serves the API.
#
# The backend runs from the app bundle against a throwaway data dir, the same
# way backend.js spawns it. On an Apple Silicon runner an x86_64 backend runs under
# Rosetta, so this also proves the Intel build starts.
#
# Usage: smoke_mac_backend.sh <path/to/job-applier.app> <arm64|x86_64> <port>
set -euo pipefail

app="$1"
want_arch="$2"
port="$3"
backend="$app/Contents/Resources/backend/job-applier-backend"

if [ ! -x "$backend" ]; then
	echo "::error::No backend at $backend"
	exit 1
fi

kind="$(file -b "$backend")"
echo "$backend: $kind"
case "$kind" in
	*"$want_arch"*) ;;
	*)
		echo "::error::$backend is not $want_arch"
		exit 1
		;;
esac

data_dir="$(mktemp -d)"
log="$data_dir/backend.log"
JOB_APPLIER_API_PORT="$port" JOB_APPLIER_DATA_DIR="$data_dir" "$backend" > "$log" 2>&1 &
pid=$!
trap 'kill "$pid" 2>/dev/null || true; wait "$pid" 2>/dev/null || true; rm -rf "$data_dir"' EXIT

# A cold start under Rosetta translates the whole onedir first, so allow a while.
for _ in $(seq 1 90); do
	if curl -fsS "http://127.0.0.1:$port/api/health" > /dev/null 2>&1; then
		echo "$want_arch backend serves /api/health"
		exit 0
	fi
	if ! kill -0 "$pid" 2>/dev/null; then
		break
	fi
	sleep 1
done

cat "$log"
echo "::error::$want_arch backend in $app did not answer /api/health"
exit 1
