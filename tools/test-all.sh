#!/bin/sh
# Every test, in parallel parts, each with its own throwaway database server. Usage: sh tools/test-all.sh
export MSYS_NO_PATHCONV=1
cd "$(dirname "$0")/.." || exit 1
root=$(pwd -W 2>/dev/null || pwd)
logs=$(mktemp -d)
net=chc-tests-$$
clean() {
  docker ps -aq --filter "network=$net" | xargs -r docker rm -fv >/dev/null 2>&1
  docker network rm "$net" >/dev/null 2>&1
}
trap clean EXIT
trap 'exit 1' INT TERM
docker network create "$net" >/dev/null || exit 1

part() {
  name=$1
  shift
  docker run -d --rm --name "$net-$name" --network "$net" --tmpfs /var/lib/postgresql \
    -e POSTGRES_PASSWORD=test postgres:18-alpine -c fsync=off >/dev/null
  tries=0
  until docker exec "$net-$name" pg_isready -q -h 127.0.0.1 -U postgres; do
    tries=$((tries + 1))
    [ $tries -gt 60 ] && echo "The database did not start" >"$logs/$name" && return 1
    sleep 0.5
  done
  docker run --rm --network "$net" --tmpfs /tmp -v "$root:/src" \
    -e "TEST_DATABASE_URL=postgresql://postgres:test@$net-$name:5432/postgres" \
    citrix-health-test pytest -q -p no:cacheprovider --durations=3 "$@" >"$logs/$name" 2>&1
}

pids=
start() {
  name=$1
  part "$@" &
  pids="$pids $name:$!"
}
# The sample history takes long to make, so its tests are spread over three parts
start history tests/test_catalog.py -k "test_history and not incident and not ready"
start incidents tests/test_catalog.py -k "test_history and (incident or ready)"
start collections tests/test_catalog.py -k "collection and not test_history"
start catalog tests/test_catalog.py -k "not test_history and not collection"
start reports tests/test_reports*.py
start trends tests/test_monitor*.py
start runs tests/test_server_runs.py tests/test_server_try_out.py tests/test_server_logs*.py
start server $(ls tests/test_server*.py | grep -vE 'test_server_(runs|try_out|logs)')
start farm tests/test_machines*.py tests/test_infrastructure*.py tests/test_cloud*.py
start rest $(ls tests/test_*.py | grep -vE 'test_(catalog|reports|monitor|server|machines|infrastructure|cloud)')
failed=0
for item in $pids; do
  wait "${item#*:}" || failed=1
  echo "== ${item%%:*}: $(tail -1 "$logs/${item%%:*}")"
done
[ $failed = 0 ] || echo "Something failed. Full output: $logs"
exit $failed
