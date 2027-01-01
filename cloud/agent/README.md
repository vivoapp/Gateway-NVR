# agent: M21 Edge Agent

The gateway's identity and its one outbound connection to Vivo Control. The agent makes its own key pair on the
gateway, enrolls it once with a one-time code, asks for a one-time ticket before every connection, keeps an Action
Cable connection open and sends the recorder's health report every 30 seconds.

## Status

Results: [`docs/M21_TEST_REPORT.md`](docs/M21_TEST_REPORT.md).

| Part | State |
|---|---|
| Enrollment, tickets, connection with a ticket, health report | Work on the real gateway against the develop server (30 December 2026) |
| Reconnect, refusal | Work on the real gateway against the develop server (29 December 2026), with the simple test token |
| Error answers (`clock_skew`, `unknown_key`, `replayed`, the 403 answers, `ticket_invalid`) | Built as the Rails side described them, tested against the mock server only |
| Key store and signing | Self-test passes on the real gateway; Vivo Control accepts our key id and signatures |
| Key rotation | Sends the request that the Rails side described on 30 December 2026. Tested on a PC against the mock server only, **not against Vivo Control yet** |
| Internet cuts, reboots, wrong clock, update and rollback | Simulated on a PC. Still to do on a gateway |
| systemd service | Written and tested on a PC, under a real systemd in a container ([`deploy/`](deploy/README.md)). Not on a gateway yet; `vivocontrol-n150-2` is prepared for it |
| Index delivery, video relay, TPM key | Not part of this |

**Key rotation.** The request has `algorithm`, `public_key` (the new key), `old_jws` and `new_jws`: one message with the
purpose `rotate`, signed once with each key. The new key is not in the signed message. Keep `rotation_days` at 90 outside
the first test against the develop server: a key is replaced that long after it came into use.

What Vivo Control does with the old key (described by the Rails side on 1 January 2027):

- After a rotation the old key is "retiring" until the first ticket with the new key, or for 24 hours at most. It still
  gets tickets, but another rotation with it gets `key_retiring`. After that, everything it signs gets `key_revoked`.
- The open connection is not closed at once. The key is checked with every health report: once the old key has ended, its
  connection is closed with `gateway_key_revoked`. So the agent connects again with the new key right after a rotation.
- If the new key is lost after Vivo Control accepted it, the gateway needs a new enrollment code. An enrollment revokes
  the keys before it.

**Settings from the Rails side.** The channel is `Watch::GatewayChannel` and the health report goes to its action
`health`. Both are in `config.toml`. Action Cable picks the channel's method by the `action` field, so another kind of
message later needs another action name, not another connection.

**Test only: the simple token.** Vivo Control also accepts a simpler token from an admin
(`/cable?token=<gateway token>`). With `[test_token]` in `config.toml` the agent uses that in place of the key and the
tickets. It was needed before Vivo Control had tickets. It is off by default and will be removed;
`edge_agent/simple_token.py` says how. Vivo Control uses the same kind of token for `/api/cam/v1` (events, clips, audit),
which this agent does not call.

## Files

| File | What it does |
|---|---|
| `edge_agent/protocol.py` | Everything that has to match the Rails side, and all waiting times |
| `edge_agent/config.py` | Reads `config.toml`; refuses unknown settings and unencrypted addresses |
| `edge_agent/state.py` | Checks the state folder; writes a file so that a power cut leaves the old or the new content |
| `edge_agent/jws.py` | Key id (`kid`), signature conversion (DER to raw r and s), signed messages |
| `edge_agent/keystore.py` | The `KeyStore` and `Signer` interface, and the version that keeps keys in files. A TPM version replaces only this |
| `edge_agent/identity.py` | Which key is in use, and the rules for making a new one |
| `edge_agent/api.py` | The three requests: enroll, ticket, rotate |
| `edge_agent/tickets.py` | Which key gets the next ticket, and the change to a new key |
| `edge_agent/simple_token.py` | Test only: the simple token in place of tickets |
| `edge_agent/cable.py` | One Action Cable connection |
| `edge_agent/agent.py` | The service: connect, report, wait, try again |
| `tools/mock_server.py` | Stand-in for Vivo Control, for tests |
| `deploy/` | The systemd service: install, update, test on a PC |

## Rules for the key

- Made on the gateway when a person enrolls it, and by a rotation. Looking at the status never makes a key.
- Stored in `state_dir` as `key-<kid>.pem`, readable by the agent's user only. `identity.json` says which key is in use.
- If the record is there but the key is missing, unreadable, damaged or a different one, the status is **key missing**.
  No new key is made: an admin has to register the gateway again (`enroll --register-again`). A damaged record is
  treated the same way.
- When registering again and in a rotation, the old key stays in use until the new one is confirmed. It is deleted
  only after a ticket with the new key has worked.
- The state folder is never created by the agent. If the data partition is not mounted, it stops with an error.

## What it does when something goes wrong

| What happens | What the agent does |
|---|---|
| No internet, server down, connection closed, no ping for 9 s | New ticket and new try after 1, 2, 4 ... 60 s, plus up to 20% |
| Connected for 60 s or longer before that | The waiting starts at 1 s again |
| `ticket_invalid` | The same: get a new ticket |
| Its own key has changed, by a rotation or a new enrollment | Connects again at once with the new key |
| `gateway_key_revoked` on the connection: its key has ended | One quick try, because there may be a newer key. Without one, the answer is `key_revoked` (next line) |
| `reconnect: false` for another reason, `key_revoked`, `key_retiring`, `gateway_disabled` | Logs "revoked or refused", keeps the key, tries again after 10, 20, 40, 60 minutes, or at once after a new enrollment |
| `unknown_key`: Vivo Control does not have this key | Status "key unknown", keeps the key, normal waiting times up to 60 s. An admin has to register the gateway again (`enroll --register-again`) |
| `key_retiring` as the answer to a rotation: the new key is lost | Stays connected with the old key. Logs `new_key_lost`, and `status` says that an admin has to register the gateway again (`enroll --register-again`) within 24 hours |
| `clock_skew` | Logs the difference, status "clock wrong". Never changes the clock |
| Key missing, not enrolled | Reports it and looks again every 30 s, so a new enrollment is picked up without a restart |
| The recorder's health service does not answer | Stays connected and sends no health report until it is back. After 90 s Vivo Control shows the gateway as offline and its cameras as unknown. This is intended (confirmed by the Rails side) |
| State folder missing or open to others | Stops with an error |

The ticket is part of the connection address, so only the host and path are logged. No port is ever opened.

## Commands

Python 3.11 or newer. `status`, `self-test`, `sample` and `enroll` need only the `cryptography` package; `run` also
needs `websockets` in the pinned version (Ubuntu's own package is too old).

```bash
cp config.example.toml config.toml
python3 -m edge_agent enroll --gateway-id THE-GATEWAY-ID       # asks for the one-time code, never on the command line
python3 -m edge_agent run          # the service
python3 -m edge_agent status       # exit code 0, 1 = key missing or identity unreadable, 2 = other error
python3 -m edge_agent self-test    # the whole key path on the real disk, with a throw-away key
python3 -m edge_agent sample       # a throw-away public key and a signed message, for the Rails side to check
```

## Try everything on one machine

```bash
pip install -r requirements-dev.txt
python -m tools.mock_server        # prints the settings for config.toml and a one-time code
```

In a second terminal: put the printed settings into `config.toml` with a `state_dir` of your own (mode 700), then
`enroll --gateway-id mock-gw-1`, `run`. In the first terminal type `drop`, `revoke`, `reinstate`, `disable`, `enable` or
`state`.

## On a gateway without sudo

Use a folder of your own. Do not switch the branch of `/opt/vivo-cloud/Gateway-NVR`: the running uploader uses it.

On the PC, in the root of the repository, get the packages for the gateway (nothing is installed there) and copy both
folders:

```bash
python -m pip install --target ../m21-packages --platform manylinux2014_x86_64 --python-version 3.12 --only-binary=:all: -r cloud/agent/requirements.txt
scp -r ../m21-packages haris@GATEWAY:
scp -r cloud/agent haris@GATEWAY:m21-agent
```

On the gateway:

```bash
mkdir -m 700 ~/m21-state
cd ~/m21-agent
sed "s|/data/vivo-agent|$HOME/m21-state|" config.example.toml > config.toml
export PYTHONPATH=~/m21-packages
python3 -m edge_agent self-test
python3 -m edge_agent status
date -u; curl -sI https://develop.vivocontrol.com | grep -i ^date      # the two times must agree
```

### Enroll

Needs a one-time code from the admin (24 hours, works once). Only when the self-test passed and the status is
`not enrolled`:

```bash
python3 -m edge_agent enroll --gateway-id THE-GATEWAY-ID
python3 -m edge_agent run          # Ctrl+C stops it
```

Good: `enrolled as ...`, then `event=connected`. If `enroll` fails, do not run it again before reading the message: the
code may be used up. The error holds a `correlation_id`, with which the Rails side can find the request.

From then on `~/m21-state` holds the gateway's key. If it is deleted, the gateway has to be registered again with a new
code. `vivocontrol-n150` is enrolled this way since 30 December 2026.

## As a service

A systemd service as its own user (`vivo-agent`, no login, no sudo), not a container: the key folder needs one fixed
owner across updates, and the TPM is reached through a group of the host. How to install it:
[`deploy/README.md`](deploy/README.md). Agreed with Mohamed: user and group `vivo-agent` with the id 850 in every image,
and `/data/vivo-agent` with mode 700. Both exist on `vivocontrol-n150-2`, and the next factory image will have them.

## Tests

```bash
pytest
```

They take a few minutes. The mock server checks signatures and key ids with other code than the agent's. The
power-cut test stops the program before every line that changes a key or the record (more than 400 times in a
rotation) and checks that the gateway gets a ticket after the restart.

Not proven by these tests: that a given disk keeps what was flushed, a real change of the system clock, and a real Mender
update and rollback. These are for the test gateway. What was tried on a real gateway is in the test report.
