#!/usr/bin/env bash
# Waits for a RomM container's API through nginx, then for every s6 longrun to
# stay up for 15s straight, since s6 restarts a crashed service after a second.
# Usage: check_romm_boot.sh <container>

set -o errexit
set -o nounset
set -o pipefail

container="$1"

exit_if_stopped() {
	local state
	state="$(docker inspect -f '{{.State.Running}}' "${container}")"
	if [[ ${state} != "true" ]]; then
		echo "::error::The container exited$1"
		exit 1
	fi
}

api_up=false
for i in $(seq 1 120); do
	if curl -sf http://127.0.0.1:8080/api/heartbeat >/dev/null; then
		echo "API up after ${i}s"
		api_up=true
		break
	fi
	exit_if_stopped " during startup"
	sleep 1
done
if [[ ${api_up} != "true" ]]; then
	echo "::error::The API did not answer within 120s"
	exit 1
fi

# Under pipefail, `curl | grep -q` fails when grep exits before curl finishes writing.
index_html="$(curl -sf http://127.0.0.1:8080/ || true)"
if [[ ${index_html} != *'<div id="app"'* ]]; then
	echo "::error::The frontend is not served"
	exit 1
fi

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
services=()
for type_file in "${repo_root}"/docker/s6-overlay/s6-rc.d/*/type; do
	read -r kind <"${type_file}"
	if [[ ${kind} == "longrun" ]]; then
		service_dir="${type_file%/type}"
		services+=("${service_dir##*/}")
	fi
done
echo "Longruns: ${services[*]}"
for i in $(seq 1 90); do
	pending=()
	for s in "${services[@]}"; do
		read -r up secs < <(docker exec "${container}" /command/s6-svstat -o up,updownfor "/run/service/${s}" || true) || true
		if [[ ${up} != "true" || ${secs:-0} -lt 15 ]]; then
			pending+=("${s}")
		fi
	done
	if ((${#pending[@]} == 0)); then
		echo "All ${#services[@]} services up for 15s after ${i}s"
		exit 0
	fi
	exit_if_stopped ""
	sleep 1
done
for s in "${pending[@]}"; do
	printf '%s: ' "${s}"
	docker exec "${container}" /command/s6-svstat "/run/service/${s}" 2>&1 || true
done
echo "::error::Services not steadily up within 90s: ${pending[*]}"
exit 1
