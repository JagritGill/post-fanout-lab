# Prior art and scope

Reviewed December 30, 2026 before implementation. There are already capable open-source social publishers. This project is independently implemented, not a fork or claim of first invention. No competitor source code was copied.

| Closest alternative | Material overlap | Our narrower emphasis |
|---|---|---|
| [Mixpost](https://github.com/inovector/mixpost) | Open-source self-hosted multi-account composing, customization, scheduling, publishing. [Issue #205](https://github.com/inovector/mixpost/issues/205) describes partial delivery and duplicate retry risk. | A small reproducible developer lab intentionally demonstrates lost acknowledgments plus independently pinned exact payloads; not a scheduler replacement. |
| [OpenPost](https://github.com/getopenpost/openpost) | Composer, per-channel preview, multiple integrations, scheduling. | No hosted service, media editors, or calendar; offline manifest and test-focused state model. |
| [Postsider](https://github.com/lumizone/postsider) | Audit outcomes, approval, destination status, previews, APIs/MCP. | Small dependency-free experiment whose core can be exercised before connecting any account. |
| [Clawnify OpenPost](https://github.com/clawnify/OpenPost) and [Laravel Social Poster](https://github.com/Pr4w/Laravel-Social-Poster) | Partial success, idempotence and duplicate suppression. | Explicitly retain an unresolvable unknown state rather than advertising exactly-once delivery; show the synthetic remote-write counter across retries. |
| [Crossposter](https://github.com/dyne/crossposter) | Compose once and distribute to many platforms. | Official APIs only; no browser login or private endpoints. |

The differentiation is a practical, portable *developer exercise and manifest contract*, not absolute novelty or a feature advantage over complete social management software.

## Official provider references

- [Mastodon statuses](https://docs.joinmastodon.org/methods/statuses/): status create endpoint, user scope and idempotency header. Documented server idempotency retention is up to one hour; the lab's local hold lasts until the database is deliberately replaced or modified. [Account verification](https://docs.joinmastodon.org/methods/accounts/#verify_credentials).
- [Bluesky post API guide](https://bsky.network/docs/bluesky-api/) and [post schema guide](https://github.com/bluesky-social/bsky-docs/blob/main/docs/tutorials/creating-a-post.mdx): basic text record with createdAt, official createRecord endpoint, AT URI receipt. No assumption that a failed response is proof of non-delivery.
- [X Developer Platform](https://developer.x.com/): currently usage-based API charges; not implemented or paid for.
- [TikTok Content Posting API](https://developers.tiktok.com/docs/en/content-posting-api-overview) and [sharing guidelines](https://developers.tiktok.com/docs/en/content-sharing-guidelines): approved scopes, audit before public posting, required export/consent choices and intended-use restrictions. Not implemented; this local utility is not assumed eligible.
- Other networks require their own current official APIs, account permissions, media requirements, and potentially app review. Do not imply universal publishing or add a browser workaround.

All sample posts/account IDs/origins and test responses are synthetic. Provider documentation informs interface assumptions only. No production accounts, credentials, private work or actual social posts were accessed; live compatibility is unverified. Runtime is Python standard library and browser built-ins. CI uses pinned GitHub Actions checkout and setup-python, attributed to their respective maintainers ([checkout](https://github.com/actions/checkout), [setup-python](https://github.com/actions/setup-python)).
