#!/bin/bash
# Wait until every check run of a commit has finished, then print the ones that did not pass.
# Run it in the background: tools/autopilot/lean/waitci.sh <sha>. From spectio-org/spectio.
sha=$1; repo=${DEPICTIO_AUTOPILOT_REPO:-depictio/depictio}
q() { gh api "repos/$repo/commits/$sha/check-runs?per_page=100" --jq "$1" 2>/dev/null; }
until n=$(q '[.check_runs[]|select(.status!="completed")]|length') && [ "$n" = 0 ] && [ "$(q .total_count)" -gt 0 ]; do sleep 60; done
q '.check_runs[]|"\(.name) \(.conclusion)"' | sort | grep -v -E " (success|skipped|neutral)$"; echo "SHA=$sha done"
