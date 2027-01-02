# Change log

## Unreleased (M21)

- Key store behind a small interface, key generation, key id, ES256 signing with raw r and s, config, crash-safe
  identity record. Commands `status`, `self-test` and `sample`.
- Enrollment, tickets, Action Cable connection, health report every 30 seconds (channel and action are settings),
  reconnect, revocation, wrong clock and crash-safe key rotation. Commands `enroll` and `run`. Tested against the mock
  server in `tools/`; the names that the Rails side has not confirmed are marked in `edge_agent/protocol.py`.
- Test only, to be removed: `[test_token]` connects with the simple token that Vivo Control also accepts.
- First run on the real gateway against the develop server, 29 December: connection, health report, reconnect and refusal
  pass. `docs/M21_TEST_REPORT.md`. The code is not changed.
- Enrollment and tickets in the form that Vivo Control has since 30 December: `enroll` needs `--gateway-id` and sends
  `gateway_id` and `algorithm` too; the answer is the key id, which must be ours; a ticket request is `{"jws": ...}`;
  errors have a `code` and a `correlation_id`, which is logged. `key_retiring` is tried again slowly, like the other
  403 answers. A code that was pasted badly is refused before anything is sent. The rotation still has our own names.
- `vivocontrol-n150` enrolled at the develop server on 30 December and connected with real tickets.
- `server_time` of a `clock_skew` answer is read as ISO 8601 text, the form that the Rails side confirmed. Before, the
  difference would have been logged as "unknown". `unknown_key` has its own status, "key unknown", and is not treated
  like the 403 answers. Neither has been seen from the real server yet.
- Key rotation in the form that Vivo Control has since 30 December: `algorithm`, `public_key`, `old_jws` and `new_jws`,
  with no key in the signed message. No name in `edge_agent/protocol.py` is our own any more. `key_retiring` as the answer
  to a rotation no longer stops the tickets with the old key. Tested against the mock server only.
- `deploy/`: the systemd service, an install script, one file with everything for a gateway, and a test under a real
  systemd in a container. Not installed on a gateway yet.
- After a rotation, or a new enrollment while the service runs, the agent connects again at once with the new key. Before,
  it stayed on the old key's connection, which Vivo Control closes at the next health report (`gateway_key_revoked`), and
  then waited 10 minutes. The mock server now treats replaced keys as the Rails side described on 1 January.
- A new key that is lost in the middle of a rotation: the log and `status` say that the gateway has to be registered again.
- Service: group `tss` and access to `/dev/tpmrm0` for the later TPM key, no other device; not started without the data
  partition. User and group id 850.
- The service reads its settings from its own folder, `/etc/vivo-agent`. Before, the install script put them in the shared
  `/etc/vivo` and opened that folder to every user (mode 755 in place of 750). It does not touch `/etc/vivo` any more, and
  the test compares owner and mode of everything that was there before. Found by Mohamed before any installation.
