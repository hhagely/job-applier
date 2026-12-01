#!/usr/bin/env bash
# Run electron-builder, retrying only when it failed downloading Electron or one
# of its helper binaries (appimage, fpm, nsis, winCodeSign) from GitHub Releases.
#
# app-builder makes one attempt per file: a failed redirect (seen as
# "cannot resolve <url>: status code 618") fails the whole build with
# ERR_ELECTRON_BUILDER_CANNOT_EXECUTE. Files that did download stay in
# ELECTRON_CACHE / ELECTRON_BUILDER_CACHE, so a retry fetches only what failed.
#
# Any other failure (a build error, signing, notarization) exits on the first
# attempt. On macOS a download failure is retried only if signing hadn't started:
# a retry must never re-sign or re-notarize.
#
# Usage: build_with_retry.sh <electron-builder args...>
set -uo pipefail

max_attempts="${BUILD_MAX_ATTEMPTS:-3}"
log="$(mktemp)"
trap 'rm -f "$log"' EXIT

# Prints the URL that failed when the log shows a download failure, else nothing.
download_failure() {
	local url
	url="$(grep -oE 'cannot resolve https?://[^ :]+' "$log" | head -n1 | sed 's/^cannot resolve //')"
	if [ -n "$url" ]; then
		printf '%s\n' "$url"
		return
	fi
	# Any other error from app-builder's download package (a DNS or connection
	# failure reads `⨯ Get "<url>": dial tcp: ...`). Name the URL on the error line.
	if grep -q 'app-builder/pkg/download' "$log"; then
		url="$(grep '⨯' "$log" | grep -oE 'https?://[^" ]+' | head -n1 | sed 's/:$//')"
		printf '%s\n' "${url:-a file}"
	fi
}

attempt=1
while :; do
	npx electron-builder "$@" 2>&1 | tee "$log"
	status=${PIPESTATUS[0]}
	[ "$status" -eq 0 ] && exit 0

	failed="$(download_failure)"
	if [ -z "$failed" ]; then
		exit "$status"
	fi
	if grep -qE '• signing ' "$log"; then
		echo "::error::Download of $failed failed after signing had started; not retrying (a retry would re-sign)"
		exit "$status"
	fi
	if [ "$attempt" -ge "$max_attempts" ]; then
		echo "::error::Download of $failed failed on all $max_attempts attempts"
		exit "$status"
	fi

	delay=$((15 * 3 ** (attempt - 1)))
	echo "::warning::Attempt $attempt of $max_attempts: download of $failed failed; retrying in ${delay}s"
	sleep "$delay"
	attempt=$((attempt + 1))
done
