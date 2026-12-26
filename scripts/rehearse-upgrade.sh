#!/usr/bin/env bash
# Rehearse an upgrade on a throwaway copy of a RomM database.
#
#   scripts/rehearse-upgrade.sh romm.sql [mariadb:10.11|mysql:8.4|postgres:17]
#
# Loads the dump into a temporary database server, upgrades it with this checkout,
# and prints row counts before and after. Your own server is never contacted, and
# nothing leaves this machine. --keep leaves the upgraded copy running on :8998.

set -o errexit -o nounset -o pipefail

keep=false
args=()
for arg in "$@"; do
	if [[ ${arg} == "--keep" ]]; then keep=true; else args+=("${arg}"); fi
done
dump="${args[0]:-}"
server="${args[1]:-mariadb:10.11}"
if [[ ! -f ${dump} ]]; then
	echo "Usage: $0 <dump.sql | dump.sql.gz> [server image] [--keep]" >&2
	exit 2
fi

root="$(cd "$(dirname "$0")/.." && pwd)"
name="romm-rehearsal-$$"
image="romm-rehearsal"
base="${ROMM_REHEARSAL_BASE:-rommapp/romm:nightly}"

cleanup() {
	docker rm -f -v "${name}-app" "${name}-db" >/dev/null 2>&1 || true
	docker network rm "${name}" >/dev/null 2>&1 || true
}
trap cleanup EXIT

reader=(cat)
if [[ ${dump} == *.gz ]]; then reader=(gzip -dc); fi

# MariaDB writes the database's own name into the views it dumps.
database="$("${reader[@]}" "${dump}" 2>/dev/null | head -n 40 | sed -n 's/^-- Host: .*Database: *\([^ ]*\).*/\1/p' || true)"
database="${database:-romm}"

echo "Building this checkout on top of ${base}"
docker build --quiet --tag "${image}" --file - "${root}" >/dev/null <<DOCKERFILE
FROM ${base}
COPY backend /backend
COPY docker/s6-overlay/ /etc/s6-overlay/
DOCKERFILE

case "${server}" in
*postgres*)
	driver=postgresql port=5432 user=postgres
	server_env=(-e POSTGRES_PASSWORD=rehearsal -e "POSTGRES_DB=${database}")
	client=(psql -q -v ON_ERROR_STOP=1 -U postgres -d "${database}")
	query=(psql -At -F ' ' -U postgres -d "${database}" -c)
	ready=(pg_isready -h 127.0.0.1 -U postgres -d "${database}")
	;;
*mysql*)
	driver=mysql port=3306 user=root
	server_env=(-e MYSQL_ROOT_PASSWORD=rehearsal -e "MYSQL_DATABASE=${database}")
	client=(mysql -uroot -prehearsal "${database}")
	query=(mysql -uroot -prehearsal "${database}" -N -e)
	ready=(mysqladmin ping -h 127.0.0.1 -uroot -prehearsal --silent)
	;;
*)
	driver=mariadb port=3306 user=root
	server_env=(-e MARIADB_ROOT_PASSWORD=rehearsal -e "MARIADB_DATABASE=${database}")
	client=(mariadb -uroot -prehearsal "${database}")
	query=(mariadb -uroot -prehearsal "${database}" -N -e)
	ready=(healthcheck.sh --connect --innodb_initialized)
	;;
esac

echo "Starting a temporary ${server}"
docker network create "${name}" >/dev/null
docker run -d --name "${name}-db" --network "${name}" "${server_env[@]}" "${server}" >/dev/null
for _ in $(seq 120); do
	if docker exec "${name}-db" "${ready[@]}" >/dev/null 2>&1; then break; fi
	sleep 1
done
sleep 2

echo "Loading ${dump}"
# The copy has none of the original accounts, so owners and definers can't resolve.
if [[ ${driver} == "postgresql" ]]; then
	accounts=(sed -E '/^ALTER .* OWNER TO .*;$/d; /^(GRANT|REVOKE|ALTER DEFAULT PRIVILEGES) .*;$/d')
else
	# shellcheck disable=SC2016
	accounts=(sed -E '/^(\/\*!|CREATE )/ s/DEFINER=`[^`]*`@`[^`]*`//')
fi
"${reader[@]}" "${dump}" | "${accounts[@]}" | docker exec -i "${name}-db" "${client[@]}"

counts() {
	local table rows
	for table in users platforms roms saves states screenshots collections; do
		rows="$(docker exec "${name}-db" "${query[@]}" "SELECT COUNT(*) FROM ${table}" 2>/dev/null || echo "none")"
		printf '  %-12s %s\n' "${table}" "${rows}"
	done
	rows="$(docker exec "${name}-db" "${query[@]}" "SELECT version_num FROM alembic_version" 2>/dev/null || echo "none")"
	printf '  %-12s %s\n' "revision" "${rows}"
}

app_env=(
	-e "ROMM_DB_DRIVER=${driver}" -e "DB_HOST=${name}-db" -e "DB_PORT=${port}"
	-e "DB_USER=${user}" -e DB_PASSWD=rehearsal -e "DB_NAME=${database}"
	-e ROMM_AUTH_SECRET_KEY=rehearsal-only
)

echo "Before:"
counts
echo "Upgrading"
result=0
docker run --name "${name}-app" --network "${name}" "${app_env[@]}" "${image}" \
	python3 -m upgrade || result=$?
echo "After:"
counts
docker rm -v "${name}-app" >/dev/null

if ((result != 0)); then
	echo "FAILED: the upgrade did not go through. The lines above say why."
	exit 1
fi
echo "PASSED: the copy was upgraded."

if [[ ${keep} == "true" ]]; then
	docker run -d --name "${name}-app" --network "${name}" -p 127.0.0.1:8998:8080 \
		"${app_env[@]}" "${image}" >/dev/null
	echo "Open http://127.0.0.1:8998 to look around, then press Enter to remove the copy."
	read -r
fi
