# Agent handoff

Purpose: local-first plain-text crossposting lab, offline by default. This is not a deployed social management service.

- `composer.html`: standalone local form, previews and JSON export; no authentication or network calls.
- `post_fanout.py`: strict manifest, normalized effective payload/digest, SQLite claims, simulator, official Mastodon/Bluesky adapter, CLI.
- `examples/launch.json`: synthetic/non-routable example only.
- `tests/`: unittest and Node DOM-fixture regression tests; no external services.
- `RESEARCH.md`, `README.md`: prior art, scope, API assumptions, user commands.
- `scripts/check_release.py`: explicit tracked-file and credential-pattern gate.

Verified commands from repo root:

```sh
python3 -B -m unittest discover -s tests -v
node --test tests/composer.test.cjs
python3 -B post_fanout.py preview examples/launch.json
python3 -B post_fanout.py simulate examples/launch.json --lose-response atproto
python3 -B scripts/check_release.py
git diff --check
```

Invariants: no real token or network call in tests/demo, exact digest approval before write, independent trusted origin before bearer use, verified identity, no redirect, claim persisted before write, no auto-retry of unknown/sending/published, stable campaign digest and same ledger. Do not weaken these to make a demo pass. Provider receipts are not global visibility/atomicity guarantees. Treat provider errors as ambiguous after a send attempt and never persist raw errors/tokens. Do not add account connections, credential collection, scraping or paid integrations without explicit authorization; do not test live using an owner's account without approval of exact content/targets. Keep the first version plain text and research current API terms before adding adapters. No lint/typecheck dependencies; Python and Node tests are the actual checks.
