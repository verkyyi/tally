#!/bin/bash
# Runs on the EC2 instance (as root, through SSM or first boot): pull code, refresh config, switch to the new code with no gap.
#   bash /opt/tally/app/infra/remote_deploy.sh [--restore-db]
set -euo pipefail
# Bash reads a script as it runs it, and this one is replaced by the git reset just below: deploys used to run half the old
# file and half the new. So the reset sits in one { } block (parsed whole before any of it runs), and once the code is new
# the script starts again from the new file (exec, guarded by TALLY_DEPLOY_FRESH), which nothing changes while it runs.
if [ -z "${TALLY_DEPLOY_FRESH:-}" ]; then {
  export HOME=/root
  APP=/opt/tally/app
  # One deploy at a time, and the watchdog never restarts the app while one runs (it takes the same lock, tally-watchdog.sh).
  # fd 9 holds the lock through the exec below, until the deploy ends.
  exec 9>/run/tally-deploy.lock
  flock -w 60 9 || { echo "deploy: another deploy is running" >&2; exit 1; }
  git config --global --add safe.directory "$APP"
  if [ -d "$APP/.git" ]; then git -C "$APP" fetch -q origin main && git -C "$APP" reset -q --hard origin/main
  else git clone -q https://github.com/verkyyi/tally.git "$APP"; fi
  TALLY_DEPLOY_FRESH=1 exec bash "$APP/infra/remote_deploy.sh" "$@"
}; fi
export HOME=/root
REGION=us-east-1
APP=/opt/tally/app
DATA=/opt/tally/data
ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
mkdir -p "$DATA"
[ -d "$APP/.venv" ] || python3.11 -m venv "$APP/.venv"
"$APP/.venv/bin/pip" install -q -r "$APP/requirements.txt"
# Secrets live in SSM Parameter Store (encrypted), never in the repo or the image.
umask 077
aws ssm get-parameter --region $REGION --name /tally/env --with-decryption --query Parameter.Value --output text > "$APP/.env"
echo "TALLY_DB=$DATA/tally.db" >> "$APP/.env"
mkdir -p "$DATA/prebuilt"
echo "TALLY_PREBUILT_DIR=$DATA/prebuilt" >> "$APP/.env"  # site-wide lists built by prebuild.py, read by the app
# Search Console's read-only credential (a service account key or the owner's read-only consent), when one is stored (growth.py). Readable by the app's user only.
if aws ssm get-parameter --region $REGION --name /tally/gsc-key --with-decryption --query Parameter.Value --output text > "$DATA/gsc-key.json" 2>/dev/null; then
  chown tally "$DATA/gsc-key.json"; chmod 600 "$DATA/gsc-key.json"; echo "TALLY_GSC_KEY=$DATA/gsc-key.json" >> "$APP/.env"
else rm -f "$DATA/gsc-key.json"; fi
# Keys for the agencies the US macro and state series come from (free_sources: BLS, BEA, EIA, Census), when stored in SSM.
# Read here into .env (readable by the app's user only, umask 077 above), never written into the repo.
for pair in BLS_API_KEY:bls-key BEA_API_KEY:bea-key EIA_API_KEY:eia-key CENSUS_API_KEY:census-key; do
  v=$(aws ssm get-parameter --region $REGION --name "/tally/${pair#*:}" --with-decryption --query Parameter.Value --output text 2>/dev/null) && [ -n "$v" ] && echo "${pair%%:*}=$v" >> "$APP/.env"
done
if [ ! -f "$DATA/tally.db" ] || [ "${1:-}" = "--restore-db" ]; then
  systemctl stop tally.service tally@8000.service tally@8001.service 2>/dev/null || true  # replacing the database: the site is down until the switch below
  rm -f "$DATA"/tally.db-wal "$DATA"/tally.db-shm
  aws s3 cp --quiet "s3://tally-data-$ACCOUNT/tally.db" "$DATA/tally.db"
fi
DOMAINS=$(grep '^TALLY_DOMAINS=' "$APP/.env" | cut -d= -f2-)
# Blue/green: two copies of the app, tally@8000 and tally@8001 (the two "colors"). Caddy sends visitors to the live one, whose
# port is in $LIVE_FILE; the other is stopped. A deploy starts the idle color on the new code, waits until it answers and is warm,
# points Caddy at it (a graceful reload: requests in flight finish where they started), and only then stops the old color.
# A restart used to leave the site answering 502 for ~40 s while the new process opened the database and warmed its caches.
# Each color may grow to MemoryMax, but both run only during the switch (a minute or two), and the prebuild is held off then.
LIVE_FILE=/etc/tally/live-port
mkdir -p /etc/tally
# Caddy's config for a given color. 127.0.0.1:8080 is the live color at a fixed local address, for what runs on the box
# (the request worker's TALLY_SITE): the colors' own ports change with every deploy.
caddyfile() {
cat <<CADDY
${DOMAINS:-:80} {
	encode gzip
	reverse_proxy 127.0.0.1:$1
}
http://127.0.0.1:8080 {
	bind 127.0.0.1
	reverse_proxy 127.0.0.1:$1
}
CADDY
}
cat > /etc/systemd/system/tally@.service <<UNIT
[Unit]
Description=Tally on port %i (blue/green: the live port is in $LIVE_FILE)
After=network-online.target
[Service]
User=tally
WorkingDirectory=$APP
ExecStart=$APP/.venv/bin/uvicorn main:app --host 127.0.0.1 --port %i
Restart=always
TimeoutStopSec=30
# glibc gives each of the 20 worker threads its own malloc arena; under a 60k-page-a-day crawl the app's size crept
# 2.2 -> 2.35 GB an hour (2026-11-30) without any cache growing. Two arenas keep freed memory reusable.
Environment=MALLOC_ARENA_MAX=2
# A crawl burst once grew the app until the whole machine was swapping and nothing answered, the watchdog included.
# Past this size the app is stopped and started again (seconds) instead. 2.8 GB of the 4 GB t4g.medium (since 2026-11-29; 1.1 GB on the 2 GB t4g.small ran out at 62,000 numbers).
MemoryMax=2800M
MemorySwapMax=256M
[Install]
WantedBy=multi-user.target
UNIT
cat > /etc/systemd/system/caddy.service <<UNIT
[Unit]
Description=Caddy
After=network-online.target
[Service]
ExecStart=/usr/local/bin/caddy run --config /etc/caddy/Caddyfile
ExecReload=/usr/local/bin/caddy reload --config /etc/caddy/Caddyfile
Environment=XDG_DATA_HOME=/var/lib/caddy XDG_CONFIG_HOME=/var/lib/caddy
Restart=always
AmbientCapabilities=CAP_NET_BIND_SERVICE
[Install]
WantedBy=multi-user.target
UNIT
# The instance has under 2 GB of memory: swap keeps a burst of crawling from killing the app.
if ! swapon --show | grep -q /swapfile; then
  [ -f /swapfile ] || { dd if=/dev/zero of=/swapfile bs=1M count=2048 status=none; chmod 600 /swapfile; mkswap -q /swapfile; }
  swapon /swapfile
  grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi
echo 'vm.swappiness = 10' > /etc/sysctl.d/90-tally-swap.conf
sysctl -q -p /etc/sysctl.d/90-tally-swap.conf
# Restart the app when it stops answering (it has hung under load without exiting, which systemd alone does not see).
cat > /usr/local/bin/tally-watchdog.sh <<'WATCH'
#!/bin/bash
# Restart Tally when it has stopped answering. Two failed checks 15 seconds apart, and never within two minutes of a start
# (a deploy or a restart is still warming up then). It watches the live color (/etc/tally/live-port, remote_deploy.sh), and
# stays out of the way while a deploy runs: the deploy holds this lock while it starts, checks and switches colors itself.
exec 9>/run/tally-deploy.lock
flock -n 9 || exit 0
port=$(cat /etc/tally/live-port 2>/dev/null || echo 8000)
ok() { curl -fsS -m 10 -o /dev/null "http://127.0.0.1:$port/robots.txt"; }
since=$(systemctl show "tally@$port" -p ActiveEnterTimestampMonotonic --value); now=$(awk '{print int($1*1000000)}' /proc/uptime)
[ -n "$since" ] && [ $(( (now - since) / 1000000 )) -lt 120 ] && exit 0
# Under a heavy crawl the app grows ~0.5 GB an hour (2026-11-30) toward MemoryMax, where systemd would kill it mid-request.
# Before that, switch to a fresh copy the zero-downtime way: the deploy's blue/green switch, on the code already live.
mem=$(systemctl show "tally@$port" -p MemoryCurrent --value)
if [ "${mem:-0}" -gt 2400000000 ] 2>/dev/null; then
  echo "tally-watchdog: tally@$port at $((mem / 1000000)) MB, switching to a fresh copy" | systemd-cat -t tally-watchdog -p warning
  exec 9>&-  # the deploy takes the same lock
  exec bash /opt/tally/app/infra/remote_deploy.sh
fi
ok && exit 0
sleep 15
ok && exit 0
# Slow is not stuck. Under a flood (2026-12-05 04:41: ~3,000 requests a minute) the check can wait past its 10 seconds
# while the app is still answering hundreds of others; a restart then costs half a minute of nothing and a cold start.
# Restart only when the app has also stopped finishing requests.
done30=$(journalctl -u "tally@$port" --since "-30s" --no-pager -o cat 2>/dev/null | grep -c 'HTTP/1.1" [0-9]')
if [ "${done30:-0}" -ge 30 ]; then
  echo "tally-watchdog: tally@$port slow to answer but finished $done30 requests in 30 s, not restarting" | systemd-cat -t tally-watchdog -p notice
  exit 0
fi
echo "tally-watchdog: no answer twice, restarting tally@$port" | systemd-cat -t tally-watchdog -p warning
systemctl restart "tally@$port"
WATCH
chmod 755 /usr/local/bin/tally-watchdog.sh
cat > /etc/systemd/system/tally-watchdog.service <<UNIT
[Unit]
Description=Restart Tally when it stops answering
[Service]
Type=oneshot
ExecStart=/usr/local/bin/tally-watchdog.sh
TimeoutStartSec=900
UNIT
cat > /etc/systemd/system/tally-watchdog.timer <<UNIT
[Unit]
Description=Check Tally every minute
[Timer]
OnBootSec=3min
OnUnitActiveSec=1min
AccuracySec=5s
[Install]
WantedBy=timers.target
UNIT
# The site-wide lists (rankings, likeness, the site map...) are built in a process of their own, at low priority, so the
# app never builds them while serving pages (prebuild.py). Every ten minutes; bounded in CPU and memory.
cat > /etc/systemd/system/tally-prebuild.service <<UNIT
[Unit]
Description=Build Tally's site-wide lists
[Service]
Type=oneshot
User=tally
WorkingDirectory=$APP
ExecStart=$APP/.venv/bin/python prebuild.py
Nice=15
IOSchedulingClass=idle
CPUQuota=60%
MemoryMax=1200M
TimeoutStartSec=20min
UNIT
cat > /etc/systemd/system/tally-prebuild.timer <<UNIT
[Unit]
Description=Build Tally's site-wide lists every ten minutes
[Timer]
OnBootSec=1min
OnUnitInactiveSec=10min
[Install]
WantedBy=timers.target
UNIT
# The request worker reaches the site through Caddy's fixed local address (above). Refreshed here when it is installed on this
# box, and restarted only when its unit changed (a restart cuts short the request it is researching).
REQUESTS_CHANGED=""
if [ -f /etc/systemd/system/tally-requests.service ] && ! cmp -s "$APP/infra/tally-requests.service" /etc/systemd/system/tally-requests.service; then
  cp "$APP/infra/tally-requests.service" /etc/systemd/system/tally-requests.service; REQUESTS_CHANGED=1
fi
chown -R tally:tally /opt/tally
systemctl daemon-reload
systemctl enable -q --now tally-watchdog.timer
systemctl enable -q tally-prebuild.timer  # started again after the switch
systemctl enable -q caddy

# ---- The switch ----
# Which color is live: the one named in $LIVE_FILE when it runs; before blue/green, the single tally.service on 8000;
# on first boot (or after --restore-db stopped everything) none, and the switch below just starts one.
LIVE=$(cat "$LIVE_FILE" 2>/dev/null || true)
OLD=""
if [[ "$LIVE" =~ ^800[01]$ ]] && systemctl is-active -q "tally@$LIVE"; then OLD="tally@$LIVE"
elif systemctl is-active -q tally.service; then LIVE=8000; OLD=tally.service
fi
NEW=$([ "$LIVE" = 8000 ] && echo 8001 || echo 8000)
# No prebuild while two colors are up (it may take 1.2 GB more): one in progress is stopped (each list is written whole, so
# none is left torn) and a fresh one starts after the switch, on the new code.
systemctl stop tally-prebuild.timer tally-prebuild.service
systemctl stop "tally@$NEW" 2>/dev/null || true  # left over from a deploy that failed
systemctl start "tally@$NEW"
# Ready means answering and warm: /api/me says 200, then the front page and one number page (the first linked from it)
# each come back whole in under 2 seconds. The first request of each builds caches (9 s for the front page at 62,000
# numbers): the deploy waits for that here, not a visitor.
UA="Mozilla/5.0 (tally deploy warm-up)"
warm() {
  local port=$1 end=$((SECONDS + 300)) page="" t1 t2
  until curl -fs -o /dev/null -m 5 "http://127.0.0.1:$port/api/me"; do
    [ $SECONDS -lt $end ] || return 1; sleep 2
  done
  while [ $SECONDS -lt $end ]; do
    t1=$(curl -fsL -o /tmp/tally-warm.html -m 60 -A "$UA" -w '%{time_total}' "http://127.0.0.1:$port/") || t1=99
    [ -n "$page" ] || page=$(grep -oE 'href="/c/[^"/]+/[^"/]+"' /tmp/tally-warm.html | head -1 | cut -d'"' -f2) || true
    [ -n "$page" ] || page=/c/openai/latest-valuation
    t2=$(curl -fsL -o /dev/null -m 60 -A "$UA" -w '%{time_total}' "http://127.0.0.1:$port$page") || t2=99
    if awk -v a="$t1" -v b="$t2" 'BEGIN { exit !(a < 2 && b < 2) }'; then
      echo "deploy: tally@$port warm (/ ${t1}s, $page ${t2}s)"; return 0
    fi
    sleep 1
  done
  return 1
}
if ! warm "$NEW"; then
  if [ -n "$OLD" ]; then  # the old color never stopped serving: leave it live, and the deploy fails
    echo "deploy: tally@$NEW did not come up warm within 5 minutes; $OLD still serves the old code" >&2
    journalctl -u "tally@$NEW" -n 20 --no-pager >&2 || true
    systemctl stop "tally@$NEW"
    systemctl start tally-prebuild.timer
    exit 1
  fi
  echo "deploy: tally@$NEW not warm yet, and nothing else serves: switching to it anyway" >&2
fi
# Point Caddy at the new color. A reload is graceful; a config Caddy refuses leaves the old one running, and the deploy fails
# with the old color still live. Caddy's admin API (localhost:2019, which `caddy reload` itself uses) confirms the switch.
[ -f /etc/caddy/Caddyfile ] && cp /etc/caddy/Caddyfile /etc/caddy/Caddyfile.prev
caddyfile "$NEW" > /etc/caddy/Caddyfile
if systemctl is-active -q caddy; then switched() { systemctl reload caddy; } else switched() { systemctl restart caddy; }; fi
if ! switched || ! { sleep 1; curl -fsS -m 5 http://localhost:2019/config/ | grep -q "127.0.0.1:$NEW"; }; then
  echo "deploy: Caddy did not switch to $NEW" >&2
  if [ -n "$OLD" ]; then
    [ -f /etc/caddy/Caddyfile.prev ] && cp /etc/caddy/Caddyfile.prev /etc/caddy/Caddyfile
    systemctl reload caddy 2>/dev/null || systemctl restart caddy
    systemctl stop "tally@$NEW"; systemctl start tally-prebuild.timer
  fi
  exit 1
fi
echo "$NEW" > "$LIVE_FILE"
systemctl enable -q "tally@$NEW"  # the live color is the one started at boot
[ -z "$OLD" ] || sleep 5  # requests Caddy handed to the old color before the reload finish there
# Then the old color stops, and is no longer started at boot (also when it was not live but crash-looping after a failure).
OTHER=$([ "$NEW" = 8000 ] && echo 8001 || echo 8000)
systemctl stop "tally@$OTHER" tally.service 2>/dev/null || true
systemctl disable -q "tally@$OTHER" 2>/dev/null || true
if [ -f /etc/systemd/system/tally.service ]; then  # the single unit from before blue/green, once: replaced by tally@<port>
  systemctl disable -q tally.service 2>/dev/null || true
  rm -f /etc/systemd/system/tally.service; systemctl daemon-reload
fi
[ -z "$REQUESTS_CHANGED" ] || systemctl try-restart tally-requests
systemctl start tally-prebuild.timer
systemctl start --no-block tally-prebuild.service  # fresh lists for the code just deployed
echo "deploy: live on $NEW${OLD:+, $OLD stopped}"
curl -s -o /dev/null -w "local app: %{http_code}\n" "http://127.0.0.1:$NEW/api/me"
rm -f /tmp/tally-warm.html
git -C "$APP" log --oneline | head -1
