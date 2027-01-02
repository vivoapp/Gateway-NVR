#!/usr/bin/env bash
# Installs or updates the Edge Agent service, from the unpacked bundle: sudo bash deploy/install.sh
#
# It does not make the user or the key folder (deploy/README.md, step 1), never touches what is in the key folder,
# and keeps an existing /etc/vivo-agent/agent.toml. The version before stays in /opt/vivo-agent.old.
# /etc/vivo holds the gateway's shared settings (mode 750): the agent has no part in it, and nothing here may touch it.
set -euo pipefail
die() { echo "error: $*. Nothing was changed." >&2; exit 1; }

from=$(cd "$(dirname "$0")/.." && pwd)
app=/opt/vivo-agent state=/data/vivo-agent config=/etc/vivo-agent/agent.toml

[[ $EUID == 0 ]] || die "run this with sudo"
[[ -d $from/edge_agent && -d $from/packages ]] || die "$from is not an unpacked bundle (deploy/bundle.sh makes one)"
[[ $(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])') == 3.12 ]] || die "the packages are for Python 3.12"
id -u vivo-agent >/dev/null 2>&1 || die "there is no user vivo-agent (deploy/README.md, step 1)"
getent group tss >/dev/null || die "there is no group tss, which may use the TPM; the service cannot start without it"
[[ -d $state ]] || die "there is no folder $state (deploy/README.md, step 1)"
[[ $(stat -c '%U:%G %a' "$state") == "vivo-agent:vivo-agent 700" ]] \
  || die "$state must belong to vivo-agent:vivo-agent with mode 700, but it is $(stat -c '%U:%G %a' "$state")"

rm -rf "$app.new"
install -d -m 755 "$app.new"
cp -r "$from/edge_agent" "$from/packages" "$app.new/"
chown -R root:root "$app.new"
chmod -R u=rwX,go=rX "$app.new"
# Does this version start here, as this user? Asked before anything is replaced.
(cd "$app.new" && runuser -u vivo-agent -- env PYTHONPATH="$app.new/packages" PYTHONDONTWRITEBYTECODE=1 \
  /usr/bin/python3 -c 'import edge_agent.__main__, edge_agent.agent') || { rm -rf "$app.new"; die "this version does not start"; }

if [[ -d $app ]]; then
  rm -rf "$app.old"
  mv "$app" "$app.old"
fi
mv "$app.new" "$app"
[[ -d ${config%/*} ]] || install -d -m 755 "${config%/*}"
[[ -f $config ]] || install -m 644 "$from/config.example.toml" "$config"
install -m 755 "$from/deploy/vivo-agent" /usr/local/bin/vivo-agent
install -m 644 "$from/deploy/vivo-agent.service" /etc/systemd/system/vivo-agent.service
systemctl daemon-reload
systemctl enable --quiet vivo-agent
systemctl restart vivo-agent
sleep 2
systemctl is-active --quiet vivo-agent || { echo "error: the service does not run: journalctl -u vivo-agent -n 50" >&2; exit 1; }
echo "installed, the service runs. Now:"
vivo-agent status || true                   # "not enrolled" is an error code, and normal after the first installation
