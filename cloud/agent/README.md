# agent: M21 Edge Agent

The gateway's identity and its one outbound connection to Vivo Control. The agent makes its own key pair on the
gateway, enrolls it once with a one-time code, asks for a one-time ticket before every connection, keeps an Action
Cable connection open and sends the recorder's health report every 30 seconds.

## Status

Results: [`docs/M21_TEST_REPORT.md`](docs/M21_TEST_REPORT.md).

| Part | State |
|---|---|
| Connection, health report, reconnect, refusal | Work on the real gateway against the develop server (29 December 2026), with the simple test token |
| Key store and signing | Self-test passes on the real gateway |
| Enrollment, tickets, rotation | Written, tested on a PC against the mock server only. Vivo Control does not have them yet, and that work waits for approval |
| Internet cuts, reboots, wrong clock, update and rollback | Simulated on a PC. Still to do on a gateway |
| systemd service, user and folder set-up | Not written yet; waits for the fixed user id and the folder's mode |
| Index delivery, video relay, TPM key | Not part of this |

**Names that are still ours.** `edge_agent/protocol.py` has two parts: values the Rails side confirmed, and names we
had to choose so that something could be built (request and answer fields, the code for an unknown key). The second
part will change.

**Settings from the Rails side.** The channel is `Watch::GatewayChannel` and the health report goes to its action
`health`. Both are in `config.toml`. Action Cable picks the channel's method by the `action` field, so another kind of
message later needs another action name, not another connection.

**Test only: the simple token.** Vivo Control accepts a simpler token from an admin today
(`/cable?token=<gateway token>`). With `[test_token]` in `config.toml` the agent uses that in place of the key and the
tickets, so that the connection, the health report and the reconnects can be tried on the develop server. It is off by
default and will be removed; `edge_agent/simple_token.py` says how.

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
| `reconnect: false`, `key_revoked`, `gateway_disabled` | Logs "revoked or refused", keeps the key, tries again after 10, 20, 40, 60 minutes, or at once after a new enrollment |
| `clock_skew` | Logs the difference, status "clock wrong". Never changes the clock |
| Key missing, not enrolled | Reports it and looks again every 30 s, so a new enrollment is picked up without a restart |
| The recorder's health service does not answer | Stays connected and sends no health report until it is back; Vivo Control will show the gateway as offline after 90 s |
| State folder missing or open to others | Stops with an error |

The ticket is part of the connection address, so only the host and path are logged. No port is ever opened.

## Commands

Python 3.11 or newer. `status`, `self-test`, `sample` and `enroll` need only the `cryptography` package; `run` also
needs `websockets` in the pinned version (Ubuntu's own package is too old).

```bash
cp config.example.toml config.toml
python3 -m edge_agent enroll       # asks for the one-time code; it is never an option on the command line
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
`enroll`, `run`. In the first terminal type `drop`, `revoke`, `reinstate`, `disable`, `enable` or `state`.

## On a gateway without sudo

Use a folder of your own. Do not switch the branch of `/opt/vivo-cloud/Gateway-NVR`: the running uploader uses it.

```bash
mkdir -m 700 ~/m21-state
cd ~/m21-agent                     # a copy of this folder
sed "s|/data/vivo-agent|$HOME/m21-state|" config.example.toml > config.toml
python3 -m edge_agent self-test
```

### Against the develop server, with the simple token

Tell the group first: it is a new outbound connection. On the PC, in the root of the repository, get the packages for
the gateway (nothing is installed there) and copy both folders:

```bash
python -m pip install --target ../m21-packages --platform manylinux2014_x86_64 --python-version 3.12 --only-binary=:all: -r cloud/agent/requirements.txt
scp -r ../m21-packages haris@GATEWAY:
scp -r cloud/agent haris@GATEWAY:m21-agent
```

On the gateway, after the steps above. Put the token into the file with an editor, never on a command line:

```bash
cat >> config.toml <<X
[test_token]
file = "$HOME/m21-state/gateway.token"
gateway_id = "THE-GATEWAY-ID"
X
install -m 600 /dev/null ~/m21-state/gateway.token
nano ~/m21-state/gateway.token
export PYTHONPATH=~/m21-packages
python3 -m edge_agent run          # Ctrl+C stops it
```

Good: `event=connected`, and Vivo Control shows the gateway as online. Afterwards delete `gateway.token` and ask the
admin to cancel the token.

## Planned way to run

A systemd service as its own user (`vivo-agent`, no login, no sudo), not a container: the key folder needs one fixed
owner across updates, and the TPM is reached through a group of the host. `/data/vivo-agent` is agreed with Mohamed;
it has to be made by hand until the factory image has it. Still open: the fixed numeric user id, which must be the
same in every image, and the folder's mode (the agent insists on 700).

## Tests

```bash
pytest
```

They take a few minutes. The mock server checks signatures and key ids with other code than the agent's. The
power-cut test stops the program before every line that changes a key or the record (more than 400 times in a
rotation) and checks that the gateway gets a ticket after the restart.

Not proven by these tests: that a given disk keeps what was flushed, a real change of the system clock, and a real Mender
update and rollback. These are for the test gateway. What was tried on a real gateway is in the test report.
