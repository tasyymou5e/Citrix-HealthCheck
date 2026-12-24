#!/bin/sh
# Some tests, with their own throwaway database server. Usage: sh tools/test.sh tests/test_x.py
# From Git Bash or Linux. Needs the image: docker build -t citrix-health-test .
export MSYS_NO_PATHCONV=1
root=$(cd "$(dirname "$0")/.." && (pwd -W 2>/dev/null || pwd))
net=chc-test-$$
clean() {
  docker rm -fv "$net-db" >/dev/null 2>&1
  docker network rm "$net" >/dev/null 2>&1
}
trap clean EXIT
trap 'exit 1' INT TERM
docker network create "$net" >/dev/null || exit 1
docker run -d --rm --name "$net-db" --network "$net" --tmpfs /var/lib/postgresql \
  -e POSTGRES_PASSWORD=test postgres:18-alpine -c fsync=off >/dev/null || exit 1
tries=0
until docker exec "$net-db" pg_isready -q -h 127.0.0.1 -U postgres; do
  tries=$((tries + 1))
  [ $tries -gt 60 ] && echo "The database did not start" && exit 1
  sleep 0.5
done
docker run --rm --network "$net" --tmpfs /tmp -v "$root:/src" \
  -e "TEST_DATABASE_URL=postgresql://postgres:test@$net-db:5432/postgres" \
  citrix-health-test pytest -q -p no:cacheprovider "$@"
