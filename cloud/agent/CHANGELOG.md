# Change log

## Unreleased (M21)

- Key store behind a small interface, key generation, key id, ES256 signing with raw r and s, config, crash-safe
  identity record. Commands `status`, `self-test` and `sample`.
- Enrollment, tickets, Action Cable connection, health report every 30 seconds (channel and action are settings),
  reconnect, revocation, wrong clock and crash-safe key rotation. Commands `enroll` and `run`. Tested against the mock
  server in `tools/`; the names that the Rails side has not confirmed are marked in `edge_agent/protocol.py`.
- Test only, to be removed: `[test_token]` connects with the simple token that Vivo Control accepts today.
- First run on the real gateway against the develop server, 29 December: connection, health report, reconnect and refusal
  pass. `docs/M21_TEST_REPORT.md`. The code is not changed.
