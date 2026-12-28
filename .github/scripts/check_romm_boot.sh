#!/usr/bin/env bash
# Starts romm:pr as the "romm" container, waits for its API through nginx, then
# for every s6 longrun to stay up for 15s straight, since s6 restarts a crashed
# service after a second.
# Usage: check_romm_boot.sh [extra docker run options...]

set -o errexit
set -o nounset
set -o pipefail

# Host networking reaches the PostgreSQL service on localhost. The image
# generates its own auth key and runs its own valkey when none is set.
# The watchers and push-pull are off by default; turning them on (and streaming in the
# config) means every longrun in the s6 tree is expected up.
docker run -d --name romm --network host "$@" \
	-e ROMM_DB_DRIVER=postgresql \
	-e DB_HOST=127.0.0.1 \
	-e DB_NAME=romm \
	-e DB_USER=romm \
	-e DB_PASSWD=passwd \
	-e ENABLE_RESCAN_ON_FILESYSTEM_CHANGE=true \
	-e ENABLE_SYNC_FOLDER_WATCHER=true \
	-e ENABLE_SYNC_PUSH_PULL=true \
	-v "${RUNNER_TEMP}/library:/romm/library" \
	-v "${RUNNER_TEMP}/config:/romm/config" \
	romm:pr

exit_if_stopped() {
	local state
	state="$(docker inspect -f '{{.State.Running}}' romm)"
	if [[ ${state} != "true" ]]; then
		echo "::error::The container exited"
		exit 1
	fi
}

# Startup runs the migrations first, so a green heartbeat also means the image
# migrated a fresh database.
wait_for_api() {
	for i in $(seq 1 120); do
		if curl -sf http://127.0.0.1:8080/api/heartbeat >/dev/null; then
			echo "API up after ${i}s"
			return
		fi
		exit_if_stopped
		sleep 1
	done
	echo "::error::The API did not answer within 120s"
	exit 1
}

wait_for_api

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
	steady=0
	# One exec per poll prints "<service> <up> <seconds>" for every longrun.
	while read -r s up secs; do
		if [[ ${up} == "true" && ${secs:-0} -ge 15 ]]; then
			steady=$((steady + 1))
		else
			pending+=("${s}")
		fi
	done < <(docker exec romm sh -c 'for s; do printf "%s " "$s"; /command/s6-svstat -o up,updownfor "/run/service/$s" || echo; done' _ "${services[@]}" || true)
	if ((steady == ${#services[@]})); then
		echo "All ${#services[@]} services up for 15s after ${i}s"
		exit 0
	fi
	exit_if_stopped
	sleep 1
done
for s in "${pending[@]}"; do
	printf '%s: ' "${s}"
	docker exec romm /command/s6-svstat "/run/service/${s}" 2>&1 || true
done
echo "::error::Services not steadily up within 90s: ${pending[*]}"
exit 1
