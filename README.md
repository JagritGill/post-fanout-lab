# Post Fanout Lab

**Write one post, review each destination, then deliver deliberately.** A small local-first open-source cross-posting experiment built for developers and AI-assisted workflows.

A local HTML composer lets you enter your message once, override the copy for each network, preview the text and export a JSON publishing manifest. The CLI validates that manifest, prints the exact destination accounts and payloads with an approval fingerprint, and can simulate a publish before you connect anything.

## Try it in 60 seconds (no accounts, tokens or network)

Requires Python 3.13+; no runtime packages. Node.js 22+ is only needed for the composer tests.

1. Open `composer.html` in your browser (double-click it). Edit the common text, select destinations, review variants and download `manifest.json`. The composer catches common invalid account IDs, campaign IDs, origins and export sizes before download; the CLI remains authoritative.
2. From this repository, try the bundled synthetic manifest:

```sh
python3 post_fanout.py preview examples/launch.json
python3 post_fanout.py simulate examples/launch.json --lose-response atproto
```

The first simulated attempt shows Mastodon as published and Bluesky as unknown because the fake service wrote the post but lost its response. Repeating the same action produces exactly **two total synthetic remote writes**, rather than posting to both accounts twice. No social account is contacted.

Then use your downloaded file with `preview` and `simulate`; its target labels are `mastodon` and `bluesky`.

## Supported destinations

| Network | Local compose / preview | Experimental API adapter | Live verification |
|---|---|---|---|
| Mastodon | Text | Official account verification + status creation | Mock tested only |
| Bluesky | Text | Official session verification + AT record creation | Mock tested only |
| Instagram, Facebook, LinkedIn, Threads, TikTok, YouTube, X and others | Not implemented | Not implemented | None |

The first version intentionally supports plain text only (no images, media, polls, mentions/facets, link cards, scheduling, analytics, or generated copy). It does not promise simultaneous or universal delivery. Each network is independent. The local text budget is conservative, not a complete server validation or a native visual preview. The actual server may apply different rules.

## Experimental live publishing (optional)

Do **not** run the live command on the bundled example. Create a separate manifest containing your own authorized account IDs and trusted HTTPS origins, not a third-party proxy. Set the following environment variables for each target label (uppercase label). Use an existing, appropriately scoped bearer token obtained through the provider's documented authorization flow; this project deliberately does not create accounts, request permissions, obtain credentials or refresh sessions.

| For a target labeled `mastodon` | Your own local configuration |
|---|---|
| `POST_FANOUT_ORIGIN_MASTODON` | Exact normalized trusted HTTPS instance origin |
| `POST_FANOUT_TOKEN_MASTODON` | Existing Mastodon user token with account-read and status-write permissions |

For `bluesky`, use `POST_FANOUT_ORIGIN_BLUESKY` and `POST_FANOUT_TOKEN_BLUESKY`: your own trusted PDS origin and compatible existing short-lived session access token. A DPoP-bound OAuth token may require a different client; this version supports only bearer-compatible authorization. See official guides below. Set these privately in the environment outside this project; do not put tokens in JSON, source, command history, commit history or screenshots.

```sh
python3 post_fanout.py preview my-manifest.json
# Inspect every effective target, identity, origin, text and public visibility.
# Replace APPROVED_SHA256 with the exact 64-character digest shown by preview.
python3 post_fanout.py publish my-manifest.json --ledger campaign.sqlite --approve APPROVED_SHA256 --live
python3 post_fanout.py status my-manifest.json --ledger campaign.sqlite
```

The live command attempts one **public** text publication for each destination. Hold the same manifest and same local ledger for all retries. A changed effective payload requires a new inspection and intentionally new campaign; do not create a new campaign merely to get around an ambiguous outcome. No tokens are written to the database. The manifest contains your post and account IDs; keep it and the ledger private. The application never redirects bearer requests to another host and requires the origin independently configured in the environment before sending a token. Account identity is then checked by a read-only API request before the write.

- `published`: provider returned a syntactically valid post receipt (Mastodon status ID or AT URI). It does not prove visibility to every viewer.
- `blocked`: account verification or local credential configuration failed before attempting publication. Fix it and rerun the exact approved manifest with the same ledger.
- `unknown`: a write was attempted but the outcome could not be confirmed (including timeout or malformed/error response). **Check the account manually; do not retry blindly.**
- `sending`: another process claimed publication, or a process stopped before recording a result. **Hold it; do not clear the ledger or republish blindly.**
- `pending`: no claim yet.

Exit 0 means valid preview/simulation/status, or every target acknowledged in a live run. Exit 2 means invalid input or local error. Exit 3 means at least one live destination is not acknowledged. This intentionally sacrifices automatic recovery when a remote write may have happened. It does not guarantee exactly-once delivery across separate ledgers, changed campaigns, other publishers, provider-side failures, or a modified local database.

## Architecture

```text
Offline composer / AI-produced manifest
              |
      strict input validation
              |
   effective preview + SHA-256 approval
              |
   SQLite immutable campaign / atomic claims
          /                  \
  Mastodon adapter       Bluesky adapter
       |                        |
    receipt                receipt or hold
```

The core is dependency-free Python and SQLite; the browser composer is standalone HTML with no remote dependencies. Credentials and real publishing are separate from the composer and simulation. SQLite atomically claims a destination before the network write; the remote service and SQLite cannot participate in a common transaction. Once a write is attempted without a trustworthy receipt, the conservative state machine never automatically sends that target again. Two users/operators with different databases can still duplicate a post. The approval hash detects changes but is not a signature or a substitute for a genuine human review.

## Build and test

```sh
python3 -B -m unittest discover -s tests -v
node --test tests/composer.test.cjs
python3 -B post_fanout.py preview examples/launch.json
python3 -B post_fanout.py simulate examples/launch.json --lose-response atproto
python3 -B scripts/check_release.py
git diff --check
```

Python tests use synthetic manifests, a temporary SQLite database and mock API transports. The Node tests exercise the composer script in a minimal DOM fixture, not a real browser. See [research and limitations](RESEARCH.md) for related tools and provider rules.

MIT licensed. Contributions welcome: prioritize explicit approval, account ownership, provider terms, honest unknown states and testable independent adapters over expanding platform count.
