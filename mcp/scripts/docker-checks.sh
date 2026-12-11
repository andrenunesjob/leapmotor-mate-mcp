#!/usr/bin/env bash
# CI-only. Builds local images; the runtime tests publish no ports and have no network.
set -euo pipefail
cd "$(dirname "$0")/../.."
root=$PWD
scratch=$(mktemp -d)
containers=()
name="mate-pr01-$$"
base="${name}-base:local"
fork="${name}-fork:local"
# 3s MCP drain + 3s Uvicorn connections + 3s SDK teardown + bounded 12s reap
# and at most 2s forced reap. A forced exit is not graceful. 35s includes margin.
stop_grace=35
cleanup() {
  for container in "${containers[@]}"; do docker container rm -f "$container" >/dev/null 2>&1 || true; done
  rm -rf -- "$scratch"
}
trap cleanup EXIT

mkdir "$scratch/baseline"
git archive 291aab10e9b920a8d40c66800ea8f42a02366b71 | tar -x -C "$scratch/baseline"
docker build -t "$base" "$scratch/baseline"
docker build -t "$fork" -f mcp/Dockerfile .
for image in "$base" "$fork"; do
  docker run --rm --network none --entrypoint python "$image" -m pip check
done
docker run --rm --network none --entrypoint python "$base" -c 'from importlib.metadata import version; from importlib.util import find_spec; assert version("uvicorn") == "0.30.0" and find_spec("mcp") is None'
docker run --rm --network none --entrypoint python "$fork" -c 'import mcp; from importlib.metadata import version; assert mcp.__file__ and version("mcp") == "1.30.0" and version("uvicorn") == "0.41.0"'

start() {
  local target=$1 image=$2 data=$3
  shift 3
  mkdir -p "$data"
  containers+=("$target")
  docker run -d --name "$target" --network none --stop-timeout "$stop_grace" \
    --security-opt no-new-privileges --cap-drop ALL \
    -e MATE_TEST_FIXTURE_ROOT=/fixture -e MATE_TEST_PROCESS_CONTROLS=/data \
    -v "$root/mcp/tests/fakes/sitecustomize.py:/usr/local/lib/python3.12/site-packages/sitecustomize.py:ro" \
    -v "$root/tests/no_internet.py:/fixture/no_internet.py:ro" \
    -v "$root/mcp/scripts/image-check-client.py:/fixture/client.py:ro" \
    -v "$data:/data" "$@" "$image" >/dev/null
  test "$(docker inspect -f '{{.HostConfig.NetworkMode}}' "$target")" = none
}

client() { docker exec "$1" python /fixture/client.py "$2"; }

wait_for() {
  local cutoff=$((SECONDS + 60))
  until "$@" >/dev/null 2>&1; do
    if (( SECONDS >= cutoff )); then printf 'timeout: %s\n' "$1" >&2; return 1; fi
    sleep .25
  done
}

configure() {
  local target=$1 data=$2
  mkdir -p "$data/mcp"
  printf 'enabled = true\nallowed_hosts = ["127.0.0.1"]\n' > "$data/mcp/config.toml"
  (umask 077; docker exec "$target" python -m mate_mcp.tokens create --agent docker-fixture --scopes read > "$data/test-bearer")
}

require_reap() {
  local target=$1 expected=$2
  local log=$scratch/$target.log
  docker logs "$target" > "$log" 2>&1
  awk -v expected="$expected" '
    /web started pid=/ { pid=$NF; sub("pid=", "", pid); started++; next }
    /fixture-ready pid=/ { ready[$NF]=1; next }
    /MCP SDK cleanup completed/ { cleanup++; clean_line=NR; next }
    /web reaped pid=/ { if ($NF!="status=0" || !ready[$(NF-1)] || clean_line <= last_reap) invalid=1; last_reap=NR; reaped++ }
    /relaunch requested after reap/ { if (reaped!=1 || last_reap==0) invalid=1 }
    /nongraceful/ { invalid=1 }
    END { exit !(started==expected && reaped==expected && cleanup==expected && !invalid) }
  ' "$log"
}

standard="$name-standard"
start "$standard" "$base" "$scratch/standard"
wait_for client "$standard" browser
client "$standard" disabled
docker stop -t "$stop_grace" "$standard" >/dev/null

standard_demo="$name-standard-demo"
start "$standard_demo" "$base" "$scratch/standard-demo" -e MATE_DEMO=1
wait_for client "$standard_demo" browser
client "$standard_demo" disabled
docker stop -t "$stop_grace" "$standard_demo" >/dev/null

demo="$name-demo"
start "$demo" "$fork" "$scratch/demo" -e MATE_DEMO=1
wait_for client "$demo" browser
client "$demo" disabled
configure "$demo" "$scratch/demo"
client "$demo" demo
docker exec -d "$demo" python /fixture/client.py stream
wait_for test -f "$scratch/demo/get-open"
docker stop -t "$stop_grace" "$demo" >/dev/null
test "$(docker inspect -f '{{.State.ExitCode}}' "$demo")" = 0
require_reap "$demo" 1

recreated="$name-recreated"
start "$recreated" "$fork" "$scratch/demo" -e MATE_DEMO=1
wait_for client "$recreated" browser
client "$recreated" demo
docker stop -t "$stop_grace" "$recreated" >/dev/null
require_reap "$recreated" 1

for mode in poller-relaunch concurrent-stop; do
  target="$name-$mode"
  data="$scratch/$mode"
  start "$target" "$fork" "$data"
  wait_for client "$target" browser
  client "$target" disabled
  configure "$target" "$data"
  client "$target" waiting-setup
  docker exec -d "$target" python /fixture/client.py stream
  wait_for test -f "$data/get-open"
  printf '%s\n' "$mode" > "$data/.poller-exit"
  mv "$data/.poller-exit" "$data/poller-exit"
  if [[ "$mode" = poller-relaunch ]]; then
    replaced() { [[ $(docker logs "$target" 2>&1 | grep -c 'Application startup complete.' || true) = 2 ]]; }
    wait_for replaced
    client "$target" browser
    docker stop -t "$stop_grace" "$target" >/dev/null
    require_reap "$target" 2
  else
    test "$(timeout "$stop_grace" docker wait "$target")" = 0
    require_reap "$target" 1
  fi
done
