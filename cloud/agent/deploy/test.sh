#!/usr/bin/env bash
# On a PC with Docker: installs a bundle under a real systemd (Ubuntu 24.04, like the gateway), against the mock server.
#   deploy/test.sh vivo-agent-<commit>.tar.gz
# Not proven here: a reboot of a real gateway, a Mender update, and Vivo Control itself.
set -euo pipefail
export MSYS_NO_PATHCONV=1                       # Git Bash on Windows would change the paths inside the container
bundle=$(cd "$(dirname "$1")" && pwd)/$(basename "$1")
cd "$(dirname "$0")/.."
image=vivo-agent-service-test gw=vivo-agent-test-gw mock=vivo-agent-test-mock failed=0
clean() { docker rm -f $gw $mock >/dev/null 2>&1 || true; }
trap clean EXIT
clean

check() { if [[ $2 == "$3" ]]; then echo "PASS  $1"; else echo "FAIL  $1: expected '$3', got '$2'"; failed=1; fi; }
on() { docker exec $gw bash -c "$1" 2>&1; }
until_true() { for _ in $(seq 60); do if eval "$1" >/dev/null 2>&1; then echo yes; return; fi; sleep 0.5; done; echo no; }
server() { docker exec $mock bash -c 'n=$(wc -l < /tmp/out); echo state >> /tmp/in; for _ in $(seq 50); do sleep 0.1; [ $(wc -l < /tmp/out) -gt $n ] && break; done; tail -n 1 /tmp/out'; }
connected() { [[ $(server) == *connected=True* ]]; }
# Owner and mode of everything that an installation could change by mistake
snapshot() { on "find /etc /opt /usr /data /var -path /var/tmp -prune -o -printf '%p %U:%G %m\n'; cksum /etc/vivo/*" | LC_ALL=C sort; }
active() { [[ $(on 'systemctl is-active vivo-agent') == active ]]; }

docker build -q -t $image -f - . >/dev/null <<'D'
FROM ubuntu:24.04
RUN apt-get update -q && DEBIAN_FRONTEND=noninteractive apt-get install -qy --no-install-recommends \
    systemd systemd-sysv python3 python3-venv iproute2 ca-certificates >/dev/null && rm -rf /var/lib/apt/lists/* \
 && systemctl mask getty.target console-getty.service systemd-logind.service >/dev/null 2>&1
COPY requirements.txt requirements-dev.txt /mock/
RUN python3 -m venv /v && /v/bin/pip install -q --disable-pip-version-check -r /mock/requirements-dev.txt
STOPSIGNAL SIGRTMIN+3
CMD ["/sbin/init"]
D
# The mock server keeps running while the "gateway" reboots; both share one network, so its address is 127.0.0.1.
docker run -d --name $mock $image sleep infinity >/dev/null
tar -c edge_agent tools | docker exec -i $mock sh -c 'tar -x --no-same-owner -C /mock; touch /tmp/in /tmp/out'
docker exec -d $mock sh -c 'cd /mock; tail -f /tmp/in | /v/bin/python -u -m tools.mock_server 8099 > /tmp/out 2>&1'
code=$(docker exec $mock sh -c 'until grep -q "One-time code" /tmp/out; do sleep 0.2; done; sed -n "s/^One-time code.*: //p" /tmp/out')
docker run -d --name $gw --privileged --cgroupns private --network container:$mock --tmpfs /run --tmpfs /tmp $image >/dev/null
docker exec -i $gw sh -c 'mkdir /bundle; tar -xz --strip-components 1 -C /bundle' < "$bundle"
check "systemd runs" "$(until_true "on 'systemctl is-system-running' | grep -E 'running|degraded'")" yes

install="bash /bundle/deploy/install.sh"
check "refused without the user" "$(on "$install" | grep -c 'no user vivo-agent')" 1
on 'groupadd --system --gid 850 vivo-agent; useradd --system --uid 850 --gid vivo-agent --no-create-home --home-dir /data/vivo-agent --shell /usr/sbin/nologin vivo-agent'
check "refused without the group of the TPM" "$(on "$install" | grep -c 'no group tss')" 1
devices() { on 'groupadd -f --system --gid 108 tss; rm -f /dev/tpmrm0 /dev/other; mknod -m 660 /dev/tpmrm0 c 10 229; chgrp tss /dev/tpmrm0; mknod -m 666 /dev/other c 10 237'; }
devices                                         # a stand-in for the TPM, and a device that is open to every user
check "refused without the folder" "$(on "$install" | grep -c 'no folder /data/vivo-agent')" 1
on 'mkdir /data; install -d -m 755 -o vivo-agent -g vivo-agent /data/vivo-agent'
check "refused when others can open the folder" "$(on "$install" | grep -c 'with mode 700')" 1
check "nothing installed so far" "$(on 'ls -d /opt/vivo-agent* /etc/vivo-agent /etc/systemd/system/vivo-agent.service 2>/dev/null | wc -l')" 0
# The shared folder as the factory image has it, with made-up content
on 'chmod 700 /data/vivo-agent; mkdir -m 750 /etc/vivo; echo SITE=test > /etc/vivo/site.env; echo FAKE=1 > /etc/vivo/secrets.env; chmod 600 /etc/vivo/secrets.env'
before=$(snapshot)
on "$install"
check "changes nothing that was there before" "$(LC_ALL=C comm -23 <(echo "$before") <(snapshot))" ""
check "its settings are in its own folder" "$(on 'stat -c "%U:%G %a" /etc/vivo-agent /etc/vivo-agent/agent.toml' | tr '\n' ' ')" "root:root 755 root:root 644 "
on 'sed -i "s|https://develop.vivocontrol.com|http://127.0.0.1:8099|; s|^url = \"http://127.0.0.1:9101/health\"|url = \"http://127.0.0.1:8099/fake-health\"|" /etc/vivo-agent/agent.toml; systemctl restart vivo-agent'
check "the service file has no mistake" "$(on 'systemd-analyze verify vivo-agent.service' | grep -c vivo-agent || true)" 0
check "installed and not enrolled" "$(on 'vivo-agent status' | grep -c '^status: *not enrolled')" 1
check "self-test" "$(on 'vivo-agent self-test' | tail -n 1)" "RESULT: PASS"
check "enrolled while the service runs" "$(echo "$code" | docker exec -i $gw vivo-agent enroll --gateway-id mock-gw-1 | tail -n 1)" "enrolled as mock-gw-1"
check "connects without a restart" "$(until_true connected)" yes
key=$(on 'vivo-agent status' | sed -n 's/^key id: *//p')

pid=$(on 'systemctl show -p MainPID --value vivo-agent')
check "its own user" "$(on "stat -c %U /proc/$pid")" vivo-agent
check "no rights" "$(on "grep CapEff /proc/$pid/status | cut -f 2")" 0000000000000000
check "no listening port" "$(on "ss -Hltunp | grep -c 'pid=$pid,' || true")" 0
check "key file is for its user only" "$(on 'stat -c "%U %a" /data/vivo-agent/key-*')" "vivo-agent 600"
boxed() {                                       # some Python with the user and the limits of the real service
  docker exec -i $gw sh -c 'cat > /opt/boxed.py' <<< "$1"
  on "sed 's|^ExecStart=.*|ExecStart=/usr/bin/python3 /opt/boxed.py|; s|^Restart=.*|Type=oneshot|; s|^SyslogId.*|SyslogIdentifier=boxed|' \
    /etc/systemd/system/vivo-agent.service > /run/systemd/system/boxed.service
    systemctl daemon-reload; systemctl start boxed; sleep 0.5; journalctl -t boxed -n 1 -o cat"
}
check "cannot open a port" "$(boxed "import socket; socket.create_server(('127.0.0.1', 9999))" | grep -c '^PermissionError')" 1
check "cannot change the clock" "$(boxed "import time; time.clock_settime(time.CLOCK_REALTIME, 0)" | grep -c '^PermissionError')" 1
check "can open the TPM device" "$(boxed "import os; os.close(os.open('/dev/tpmrm0', os.O_RDWR)); print('opened')" | grep -c '^opened')" 1
check "cannot open another device" "$(boxed "import os; os.open('/dev/other', os.O_RDWR)" | grep -c '^PermissionError')" 1
check "names and https work" "$(boxed "import urllib.request as u; print('status', u.urlopen('https://pypi.org/simple/pip/', timeout=20).status)" | grep -c '^status 200')" 1
sandbox="nsenter -t $pid -m setpriv --reuid vivo-agent --regid vivo-agent --clear-groups"
check "cannot write anywhere else" "$(on "for d in /opt/vivo-agent /etc/vivo-agent /etc/vivo /var /data; do $sandbox touch \$d/x 2>/dev/null && echo \$d; done; $sandbox touch /data/vivo-agent/x && rm /data/vivo-agent/x && echo own-folder")" own-folder
check "cannot read the shared settings" "$(on "$sandbox cat /etc/vivo/site.env" | grep -o 'Permission denied')" "Permission denied"

on "kill -9 $pid"
check "started again after a crash" "$(until_true "[[ \$(on 'systemctl show -p MainPID --value vivo-agent') != @(0|$pid) ]] && connected")" yes
for i in 1 2 3 4 5; do
  if ((i % 2)); then docker restart -t 20 $gw >/dev/null; how=reboot; else docker kill $gw >/dev/null; docker start $gw >/dev/null; how="power cut"; fi
  check "$how $i: connected by itself" "$(until_true "active && connected")" yes
done
on 'mv /data/vivo-agent /data/away; systemctl restart vivo-agent; sleep 1'
check "folder missing: says so, does not make it" "$(on 'journalctl -u vivo-agent -n 20 -o cat | grep -c "does not exist. The agent does not create it"; ls /data' | tr '\n' ' ')" "1 away "
on 'mv /data/away /data/vivo-agent'
check "folder back: connected by itself" "$(until_true "active && connected")" yes
on "echo '# my note' >> /etc/vivo-agent/agent.toml; $install" >/dev/null
check "update keeps the settings and the version before" "$(on 'grep -c "my note" /etc/vivo-agent/agent.toml; ls -d /opt/vivo-agent.old' | tr '\n' ' ')" "1 /opt/vivo-agent.old "
check "the shared folder is still as it was" "$(on 'stat -c "%U:%G %a" /etc/vivo /etc/vivo/site.env /etc/vivo/secrets.env' | tr '\n' ' ')" "root:root 750 root:root 644 root:root 600 "
check "connected after the update" "$(until_true connected)" yes
on 'mv /opt/vivo-agent /opt/vivo-agent.bad && mv /opt/vivo-agent.old /opt/vivo-agent; systemctl restart vivo-agent'
check "connected after going back to the version before" "$(until_true "active && connected")" yes
check "the same key all the time" "$(on 'vivo-agent status' | sed -n 's/^key id: *//p')" "$key"
check "no ticket and no code in the log" "$(on "journalctl -u vivo-agent -o cat | grep -c -e vgt_ -e token= -e '$code' || true")" 0
echo "systemd's own rating: $(on 'systemd-analyze security --no-pager vivo-agent.service' | tail -n 1)"
echo "memory: $(on 'systemctl show -p MemoryCurrent --value vivo-agent' | awk '{printf "%.0f MB", $1/1e6}')"
((failed)) && { on 'journalctl -u vivo-agent --no-pager -n 40'; echo "RESULT: FAIL"; exit 1; }
echo "RESULT: PASS"
