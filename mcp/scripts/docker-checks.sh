#!/usr/bin/env bash
# CI-only. Builds local images; the runtime tests publish no ports and have no network.
set -euo pipefail
cd "$(dirname "$0")/../.."
root=$PWD
scratch=$(mktemp -d)
fixture_user="$(id -u):$(id -g)"
containers=()
name="mate-pr01-$$"
base="${name}-base:local"
fork="${name}-fork:local"
companion="${name}-companion:local"
client_path=/fixture-tools/image-check-client.py
# One 3s MCP drain across server and lifespan + 3s Uvicorn connections + 3s SDK
# teardown + bounded 12s reap and at most 2s forced reap. 35s includes margin.
stop_grace=35
cleanup() {
  local i
  for ((i=${#containers[@]}-1; i>=0; i--)); do docker container rm -f "${containers[i]}" >/dev/null 2>&1 || true; done
  docker image rm "$base" "$fork" "$companion" >/dev/null 2>&1 || true
  rm -rf -- "$scratch"
}
trap cleanup EXIT

mkdir "$scratch/baseline"
git archive 291aab10e9b920a8d40c66800ea8f42a02366b71 | tar -x -C "$scratch/baseline"
docker build -t "$base" "$scratch/baseline"
docker build -t "$fork" -f mcp/Dockerfile .
docker build -t "$companion" -f mcp/scripts/acceptance.Dockerfile mcp/scripts
for image in "$base" "$fork"; do
  docker run --rm --network none --entrypoint python "$image" -m pip check
done
docker run --rm --network none --entrypoint python "$base" -c 'from importlib.metadata import version; from importlib.util import find_spec; assert version("uvicorn") == "0.30.0" and find_spec("mcp") is None'
docker run --rm --network none --entrypoint python "$fork" -c 'import mcp; from importlib.metadata import version; assert mcp.__file__ and version("mcp") == "1.30.0" and version("uvicorn") == "0.41.0"'

start() {
  local target=$1 image=$2 data=$3
  shift 3
  mkdir -p "$data"
  mkdir -p -m 700 "${data}-bearers"
  # Match the bind mount owner without widening permissions or adding capabilities.
  # Only the app and its exec clients see the separate read-only bearer mount.
  local -a mounts=(--network none --user "$fixture_user" --security-opt no-new-privileges --cap-drop ALL
    -v "$root/mcp/scripts/image-check-client.py:$client_path:ro"
    -v "$data:/data" -v "${data}-bearers:/fixture/bearers:ro")
  docker run --rm "${mounts[@]}" --entrypoint python "$image" "$client_path" mount-check
  # sitecustomize puts /fixture first while the provider installs the native poller client.
  docker run --rm "${mounts[@]}" --entrypoint python "$image" -c '
from importlib.machinery import PathFinder
client = PathFinder.find_spec("client", ["/fixture", "/app/poller"])
assert client and client.origin == "/app/poller/client.py", client
'
  containers+=("$target")
  docker run -d --name "$target" --stop-timeout "$stop_grace" "${mounts[@]}" \
    -e MATE_TEST_FIXTURE_ROOT=/fixture -e MATE_TEST_PROCESS_CONTROLS=/data -e MATE_TEST_IMAGE_FIXTURES=1 \
    -v "$root/mcp/tests/fakes/sitecustomize.py:/usr/local/lib/python3.12/site-packages/sitecustomize.py:ro" \
    -v "$root/tests/no_internet.py:/fixture/no_internet.py:ro" \
    -v "$root/mcp/tests/fakes/providers.py:/fixture/providers.py:ro" \
    "$@" "$image" >/dev/null
  test "$(docker inspect -f '{{.HostConfig.NetworkMode}}' "$target")" = none
}

in_app() { docker exec --user "$fixture_user" "$@"; }
client() { in_app "$1" python "$client_path" "$2"; }

offline() {
  local target=$1 data=$2 helper="$1-companion-${#containers[@]}"
  shift 2
  containers+=("$helper")
  docker run --rm --name "$helper" --network "container:$target" --security-opt no-new-privileges --cap-drop ALL \
    -v "$root/mcp/scripts/image-check-companion.py:/fixture/companion.py:ro" \
    -v "$data:/data:ro" "$companion" "$@"
}

require_fixtures() {
  local target=$1 web=$2 poller=$3
  docker logs "$target" 2>&1 | awk -v web="$web" -v poller="$poller" '
    /fixture-providers role=/ { markers[$(NF-1), $NF]=1 }
    /Started server process \[/ { key=$NF; gsub(/[][]/, "", key); webs["pid=" key]=1 }
    /poller started pid=/ { polls[$NF]=1 }
    /Poller PID: [0-9]+/ { polls["pid=" $NF]=1 }
    END {
      for (pid in webs) { ++w; if (!markers["role=web", pid]) bad=1 }
      for (pid in polls) { ++p; if (!markers["role=poller", pid]) bad=1 }
      exit !(w==web && p==poller && !bad)
    }
  '
}

wait_for() {
  local cutoff=$((SECONDS + 60)) log="$scratch/readiness.log"
  until "$@" >"$log" 2>&1; do
    if (( SECONDS >= cutoff )); then
      printf 'timeout: %s\n' "$*" >&2
      tail -n 40 "$log" >&2 || true
      if [[ $1 = client ]]; then
        docker inspect --format 'state={{.State.Status}} exit={{.State.ExitCode}} oom={{.State.OOMKilled}}' "$2" >&2 || true
        docker logs --tail 60 "$2" >&2 || true
      fi
      return 1
    fi
    sleep .25
  done
}

configure() {
  local target=$1 data=$2
  mkdir -p "$data/mcp"
  printf 'enabled = true\nallowed_hosts = ["127.0.0.1"]\n' > "$data/mcp/config.toml"
  (umask 077; in_app "$target" python -m mate_mcp.tokens create --agent docker-fixture --scopes read > "${data}-bearers/test-bearer")
}

check_revocation() {
  local target=$1 data=$2 token_id
  (umask 077; in_app "$target" python -m mate_mcp.tokens create --agent revoked-fixture --scopes read > "${data}-bearers/revoked-bearer")
  token_id=$(in_app "$target" python -m mate_mcp.tokens list | jq -er '.[] | select(.agent=="revoked-fixture") | .id')
  in_app "$target" python -m mate_mcp.tokens revoke "$token_id"
  client "$target" revoked
}

require_reap() {
  local target=$1 expected=$2
  local log=$scratch/$target.log
  docker logs "$target" > "$log" 2>&1
  awk -v expected="$expected" '
    /web started pid=/ { if (started!=reaped) invalid=1; active=$NF; started++; next }
    /fixture-providers role=web pid=/ { ready[$NF]=1; next }
    /MCP SDK cleanup completed/ { cleanup++; clean_line=NR; next }
    /web reaped pid=/ { if ($NF!="status=0" || $(NF-1)!=active || !ready[active] || clean_line <= last_reap) invalid=1; last_reap=NR; reaped++ }
    /relaunch requested after reap/ { if (reaped!=1 || last_reap==0) invalid=1 }
    /nongraceful/ { invalid=1 }
    END { exit !(started==expected && reaped==expected && cleanup==expected && !invalid) }
  ' "$log"
}

# Provider fixtures initialize Mate's API runtime and can mask startup import errors.
standalone="$name-standalone"
containers+=("$standalone")
docker run -d --name "$standalone" --network none --tmpfs /data -e MATE_DEMO=1 "$fork" >/dev/null
wait_for docker exec "$standalone" python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:4000/healthz', timeout=3)"
docker stop -t "$stop_grace" "$standalone" >/dev/null
test "$(docker inspect -f '{{.State.ExitCode}}' "$standalone")" = 0

for edition in standard fork; do
  if [[ "$edition" = standard ]]; then image=$base; else image=$fork; fi
  data="$scratch/$edition-browser"
  target="$name-$edition-browser"
  start "$target" "$image" "$data" -e MATE_AUTH_PASSWORD=isolated-fixture-password
  wait_for client "$target" browser
  offline "$target" "$data" python /fixture/companion.py setup-demo
  require_fixtures "$target" 2 1
  if [[ "$edition" = standard ]]; then
    docker logs "$target" 2>&1 | grep 'Relaunch requested (demo/account toggle)' >/dev/null
  else
    docker logs "$target" 2>&1 | grep 'web reaped pid=.* status=42' >/dev/null
  fi
  docker stop -t "$stop_grace" "$target" >/dev/null

  data="$scratch/$edition-ingress"
  target="$name-$edition-ingress"
  start "$target" "$image" "$data" -e SUPERVISOR_TOKEN=offline-fixture -e MATE_TEST_HA_INGRESS=1 \
    -e FORWARDED_ALLOW_IPS=127.0.0.2
  wait_for client "$target" browser
  offline "$target" "$data" python /fixture/companion.py ingress
  require_fixtures "$target" 1 1
  docker stop -t "$stop_grace" "$target" >/dev/null

  data="$scratch/$edition-automation"
  target="$name-$edition-automation"
  broker="$target-broker"
  mkdir -p "$data"
  touch "$data/broker-enabled"
  printf 'listener 18883 127.0.0.1\nallow_anonymous true\npersistence false\n' > "$data/mosquitto.conf"
  automation_env=(-e MATE_AUTH_PASSWORD=isolated-fixture-password -e LEAPMOTOR_USER=synthetic)
  if [[ "$edition" = fork ]]; then automation_env+=(-e MATE_TEST_MCP_MEMBERSHIP=1); fi
  start "$target" "$image" "$data" "${automation_env[@]}"
  containers+=("$broker")
  docker run -d --name "$broker" --network "container:$target" --security-opt no-new-privileges --cap-drop ALL \
    -v "$data/mosquitto.conf:/fixture/mosquitto.conf:ro" "$companion" mosquitto -c /fixture/mosquitto.conf >/dev/null
  wait_for client "$target" browser
  offline "$target" "$data" python /fixture/companion.py picker
  if [[ "$edition" = fork ]]; then
    configure "$target" "$data"
    client "$target" provider-policy
  fi
  touch "$data/ready-on"
  offline "$target" "$data" python /fixture/companion.py poller
  require_fixtures "$target" 1 1
  docker stop "$broker" >/dev/null
  docker stop -t "$stop_grace" "$target" >/dev/null
done

demo="$name-demo"
start "$demo" "$fork" "$scratch/demo" -e MATE_DEMO=1
wait_for client "$demo" browser
client "$demo" disabled
configure "$demo" "$scratch/demo"
check_revocation "$demo" "$scratch/demo"
client "$demo" demo
printf 'control_enabled = true\n' >> "$scratch/demo/mcp/config.toml"
(umask 077; in_app "$demo" python -m mate_mcp.tokens create --agent control-fixture --scopes read,control > "$scratch/demo-bearers/control-bearer")
client "$demo" commands
in_app -d "$demo" python "$client_path" stream
wait_for test -f "$scratch/demo/get-open"
started=$SECONDS
docker stop -t "$stop_grace" "$demo" >/dev/null
printf 'image external-stop: SDK cleanup and reap %ss\n' "$((SECONDS - started))"
(( SECONDS - started < 24 ))
test "$(docker inspect -f '{{.State.ExitCode}}' "$demo")" = 0
require_reap "$demo" 1
require_fixtures "$demo" 1 0

recreated="$name-recreated"
start "$recreated" "$fork" "$scratch/demo" -e MATE_DEMO=1
wait_for client "$recreated" browser
client "$recreated" demo
docker stop -t "$stop_grace" "$recreated" >/dev/null
require_reap "$recreated" 1
require_fixtures "$recreated" 1 0

for mode in poller-relaunch concurrent-stop; do
  target="$name-$mode"
  data="$scratch/$mode"
  start "$target" "$fork" "$data"
  wait_for client "$target" browser
  client "$target" disabled
  configure "$target" "$data"
  client "$target" waiting-setup
  in_app -d "$target" python "$client_path" stream
  wait_for test -f "$data/get-open"
  started=$SECONDS
  printf '%s\n' "$mode" > "$data/.poller-exit"
  mv "$data/.poller-exit" "$data/poller-exit"
  if [[ "$mode" = poller-relaunch ]]; then
    replaced() { [[ $(docker logs "$target" 2>&1 | grep -c 'Application startup complete.' || true) = 2 ]]; }
    wait_for replaced
    wait_for test -f "$data/get-closed"
    printf 'image poller-relaunch: SDK cleanup, reap and replacement %ss\n' "$((SECONDS - started))"
    (( SECONDS - started < 24 ))
    client "$target" browser
    docker stop -t "$stop_grace" "$target" >/dev/null
    require_reap "$target" 2
    require_fixtures "$target" 2 2
  else
    exited() { [[ $(docker inspect -f '{{.State.Status}}' "$target") = exited ]]; }
    wait_for exited
    test "$(docker inspect -f '{{.State.ExitCode}}' "$target")" = 0
    printf 'image concurrent-stop: SDK cleanup and reap %ss\n' "$((SECONDS - started))"
    (( SECONDS - started < 24 ))
    require_reap "$target" 1
    require_fixtures "$target" 1 1
  fi
done

# Disposable standard-mode Mate. Seed only the scratch mount and keep the real poller waiting for setup.
target="$name-admin"
data="$scratch/admin"
mkdir -p "$data/mcp"
docker run --rm --network none --user "$fixture_user" -v "$data:/data" --entrypoint sh "$fork" -ec '
  PYTHONPATH=/app/poller python /app/poller/seed_demo.py
  python -c "import sqlite3,os
with sqlite3.connect(os.environ[\"DB_PATH\"]) as db:
    db.executemany(\"DELETE FROM settings WHERE key=?\", [(k,) for k in (\"demo_mode\",\"leapmotor_user\",\"leapmotor_pass\",\"leapmotor_pin\")])
    db.execute(\"INSERT OR REPLACE INTO settings(key,value) VALUES (?,?)\", (\"setup_complete\",\"0\"))
    assert db.execute(\"SELECT count(*) FROM trips\").fetchone()[0] > 0"
'
printf 'enabled=true\ncontrol_enabled=true\nallowed_hosts=["127.0.0.1"]\n' > "$data/mcp/config.toml"
start "$target" "$fork" "$data"
wait_for client "$target" browser
(umask 077; in_app "$target" python -m mate_mcp.tokens create --agent admin-fixture --scopes read,admin > "$data-bearers/admin-bearer")
client "$target" admin-restore
wait_for client "$target" admin-check-restore
client "$target" admin-reset
wait_for client "$target" admin-check-reset
docker stop -t "$stop_grace" "$target" >/dev/null
docker logs "$target" > "$scratch/admin.log" 2>&1
test "$(grep -c 'web reaped pid=.* status=42' "$scratch/admin.log")" = 2
test "$(grep -c 'web reaped pid=.* status=0' "$scratch/admin.log")" = 1
require_fixtures "$target" 3 3
printf 'offline admin: restore and reset completed across exit 42, data verified, original bearer accepted\n'
