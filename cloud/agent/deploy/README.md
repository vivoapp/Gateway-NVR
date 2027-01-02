# deploy/ : the Edge Agent as a service

`vivo-agent.service` starts the agent at every boot, as its own user `vivo-agent`, and again after a crash. It has no
rights, opens no port and can write only to `/data/vivo-agent`. sudo is needed to install it, not to run it.

**First on `vivocontrol-n150-2`.** Not on `vivocontrol-n150` before it has worked there.

| On the gateway | What | After a Mender image update |
|---|---|---|
| `/data/vivo-agent` | The gateway's key and identity | Stays. Never delete or copy it |
| `/opt/vivo-agent` | The program and its Python packages | Replaced: the new image must have it, or step 2 is done again |
| `/etc/vivo-agent/agent.toml` | Settings, no secrets | The same |
| `/etc/systemd/system/vivo-agent.service`, `/usr/local/bin/vivo-agent` | The service, and the command for people | The same |
| User and group `vivo-agent`, both with the id 850 | Owner of the key | In the next factory image. **The id must never change**, or the agent cannot read its key |

The shared folder `/etc/vivo` (mode 750) is not used and not changed: the agent cannot read it, and does not need to.

The service is in the group `tss` and may open `/dev/tpmrm0`, for a later version that keeps its key in the TPM. This
version does not use the TPM: the key is a file in `/data/vivo-agent`.

If the data partition cannot be mounted, the service is not started. When it is there again:
`sudo systemctl start vivo-agent`.

## Make the file for the gateway (on a PC)

```bash
bash cloud/agent/deploy/bundle.sh        # makes vivo-agent-<commit>.tar.gz and prints its checksum
```

## 1. User and folder (once)

Done on `vivocontrol-n150-2` on 1 January 2027. On a gateway without them:

```bash
sudo groupadd --system --gid 850 vivo-agent
sudo useradd --system --uid 850 --gid vivo-agent --no-create-home --home-dir /data/vivo-agent --shell /usr/sbin/nologin vivo-agent
sudo install -d -o vivo-agent -g vivo-agent -m 700 /data/vivo-agent
```

## 2. Install, or update to a newer file

```bash
sha256sum vivo-agent-COMMIT.tar.gz       # must be the checksum that came with the file
tar -xzf vivo-agent-COMMIT.tar.gz
sudo bash vivo-agent-COMMIT/deploy/install.sh
```

Good: `installed, the service runs`, then `status: not enrolled` the first time. The script stops before it changes
anything if the user, the group `tss`, the folder or its mode is wrong. An update keeps the key and the settings.

## 3. Register the gateway (once)

Needs a one-time code for this gateway from the admin of Vivo Control. It works once, within 24 hours. The two times must
agree within a few seconds:

```bash
date -u; curl -sI https://develop.vivocontrol.com | grep -i ^date
sudo vivo-agent self-test
sudo vivo-agent enroll --gateway-id vivocontrol-n150-2      # asks for the code and does not show it
```

Good: `enrolled as vivocontrol-n150-2`. The service notices it within 30 seconds; no restart is needed. If it fails, do
not run it again before reading the message: the code may be used up.

## 4. Check

```bash
sudo vivo-agent status                   # connection: connected since ...
sudo journalctl -u vivo-agent -n 30
curl -s http://127.0.0.1:9101/health | head -c 200          # the recorder's health report, which the agent sends on
```

If the last command gives nothing, the agent stays connected, but Vivo Control shows the gateway as offline.

## Go back, or remove

```bash
sudo mv /opt/vivo-agent /opt/vivo-agent.bad && sudo mv /opt/vivo-agent.old /opt/vivo-agent    # the version before
sudo systemctl restart vivo-agent

sudo systemctl disable --now vivo-agent                     # stop it for good; the key stays
```

## Test it on a PC

Needs Docker. Installs the file under a real systemd on Ubuntu 24.04, against the mock server: wrong user or folder,
enrollment, the limits of the service, a crash, five restarts of the "gateway", a missing folder, an update.

```bash
bash cloud/agent/deploy/test.sh vivo-agent-COMMIT.tar.gz    # about 2 minutes
```
