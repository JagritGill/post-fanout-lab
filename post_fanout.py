"""Compose once, approve exact payloads, and publish independently per destination."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class PlanError(ValueError):
    pass


class PreflightError(Exception):
    pass


class UncertainDelivery(Exception):
    pass


def unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise PlanError(f"duplicate field: {key}")
        result[key] = value
    return result


def load_plan(path):
    with open(path, "rb") as source:
        data = source.read(131_073)
    if len(data) > 131_072:
        raise PlanError("manifest exceeds 128 KiB")
    try:
        return Plan.parse(json.loads(data, object_pairs_hook=unique_pairs))
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise PlanError("invalid JSON") from exc


def require_obj(value, required, optional=()):
    if not isinstance(value, dict) or not set(required) <= value.keys() or not value.keys() <= set(required) | set(optional):
        raise PlanError("unexpected or missing manifest fields")


def require_string(value, label, pattern=None):
    if not isinstance(value, str) or not value.strip():
        raise PlanError(f"{label} must be nonempty text")
    if pattern and not re.fullmatch(pattern, value):
        raise PlanError(f"invalid {label}")
    try:
        value.encode("utf-8")
    except UnicodeError as exc:
        raise PlanError(f"invalid Unicode in {label}") from exc
    return value


def origin(value):
    require_string(value, "base_url")
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError as exc:
        raise PlanError("invalid HTTPS origin") from exc
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
            or parsed.password is not None or parsed.path not in ("", "/")
            or parsed.query or parsed.fragment or port not in (None, 443)
            or not re.fullmatch(r"[a-zA-Z0-9.-]+", parsed.hostname)
            or any(c.isspace() for c in value)):
        raise PlanError("base_url must be an HTTPS origin without credentials, path or custom port")
    return "https://" + parsed.hostname.lower()


@dataclass(frozen=True)
class Target:
    label: str
    platform: str
    account: str
    base_url: str
    text: str

    @property
    def token_variable(self):
        return "POST_FANOUT_TOKEN_" + self.label.upper()

    @property
    def origin_variable(self):
        return "POST_FANOUT_ORIGIN_" + self.label.upper()


@dataclass(frozen=True)
class Plan:
    campaign: str
    created_at: str
    targets: tuple[Target, ...]

    @classmethod
    def parse(cls, raw):
        require_obj(raw, ("campaign", "created_at", "text", "targets"))
        campaign = require_string(raw["campaign"], "campaign", r"[a-zA-Z0-9_-]{1,80}")
        created_at = require_string(raw["created_at"], "created_at", r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
        try:
            datetime.fromisoformat(created_at.replace("Z", "+00:00"))
        except ValueError as exc:
            raise PlanError("invalid created_at") from exc
        common = require_string(raw["text"], "text")
        items = raw["targets"]
        if not isinstance(items, list) or not 1 <= len(items) <= 20:
            raise PlanError("supply 1–20 targets")
        targets, labels, identities = [], set(), set()
        for item in items:
            require_obj(item, ("label", "platform", "account", "base_url"), ("text",))
            label = require_string(item["label"], "label", r"[a-z][a-z0-9_]{0,23}")
            platform = require_string(item["platform"], "platform")
            if platform not in ("mastodon", "bluesky"):
                raise PlanError("supported text targets: mastodon, bluesky")
            account = require_string(item["account"], "account",
                r"[0-9]{1,40}" if platform == "mastodon" else r"did:[a-z0-9]+:[A-Za-z0-9._:%-]+")
            base = origin(item["base_url"])
            text = require_string(item.get("text", common), "target text")
            # Conservative offline text-only limits, not a replacement for server validation.
            if len(text) > (500 if platform == "mastodon" else 300) or len(text.encode("utf-8")) > 3000:
                raise PlanError(f"{label}: exceeds conservative text budget")
            identity = (platform, base if platform == "mastodon" else "", account)
            if label in labels or identity in identities:
                raise PlanError("duplicate destination label or account")
            labels.add(label)
            identities.add(identity)
            targets.append(Target(label, platform, account, base, text))
        return cls(campaign, created_at, tuple(targets))

    def preview(self):
        return {"protocol_version": 1, "visibility": "public", "campaign": self.campaign,
                "created_at": self.created_at, "targets": [vars(target) for target in self.targets]}

    @property
    def digest(self):
        encoded = json.dumps(self.preview(), ensure_ascii=False, sort_keys=True,
                             separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()


class Ledger:
    """A single local database coordinates claims; a crash leaves sending held."""
    def __init__(self, path, *, read_only=False):
        connection = Path(path).resolve().as_uri() + "?mode=ro" if read_only else path
        self.db = sqlite3.connect(connection, timeout=15, uri=read_only)
        self.db.execute("PRAGMA foreign_keys = ON")
        if read_only:
            return
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS campaigns (
          campaign TEXT PRIMARY KEY, digest TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS delivery (
          campaign TEXT NOT NULL REFERENCES campaigns(campaign),
          label TEXT NOT NULL, state TEXT NOT NULL,
          receipt TEXT, note TEXT,
          PRIMARY KEY(campaign,label)
        );
        """)

    def close(self):
        self.db.close()

    def prepare(self, plan):
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO campaigns VALUES (?,?)", (plan.campaign, plan.digest))
            digest = self.db.execute("SELECT digest FROM campaigns WHERE campaign=?", (plan.campaign,)).fetchone()[0]
            if digest != plan.digest:
                raise PlanError("campaign already pinned to a different manifest; no delivery attempted")
            self.db.executemany("INSERT OR IGNORE INTO delivery VALUES (?,?,'pending',NULL,NULL)",
                                [(plan.campaign, t.label) for t in plan.targets])

    def claim(self, plan, target):
        with self.db:
            return self.db.execute(
                "UPDATE delivery SET state='sending', note=NULL WHERE campaign=? AND label=? AND state IN ('pending','blocked')",
                (plan.campaign, target.label)).rowcount == 1

    def block(self, plan, target):
        with self.db:
            self.db.execute("UPDATE delivery SET state='blocked',note='preflight_failed' WHERE campaign=? AND label=? AND state IN ('pending','blocked')",
                            (plan.campaign, target.label))

    def finish(self, plan, target, state, receipt=None):
        if state not in ("published", "unknown"):
            raise RuntimeError("invalid completion")
        with self.db:
            changed = self.db.execute(
                "UPDATE delivery SET state=?,receipt=?,note=? WHERE campaign=? AND label=? AND state='sending'",
                (state, receipt, "inspect_manually_do_not_retry" if state == "unknown" else None,
                 plan.campaign, target.label)).rowcount
            if changed != 1:
                raise RuntimeError("lost delivery claim")

    def state(self, plan, target):
        return self.db.execute("SELECT state FROM delivery WHERE campaign=? AND label=?",
                               (plan.campaign, target.label)).fetchone()[0]

    def report(self, plan):
        values = self.db.execute("SELECT label,state,receipt,note FROM delivery WHERE campaign=? ORDER BY label",
                                 (plan.campaign,)).fetchall()
        return [{"target": label, "state": state, "receipt": receipt,
                 "note": note or ("held_inflight_or_interrupted_do_not_retry" if state == "sending" else None)}
                for label,state,receipt,note in values]


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Transport:
    """HTTPS only (plan validates origin); never forwards tokens on redirects."""
    def __init__(self):
        self.opener = build_opener(NoRedirect)

    def json(self, method, url, token, body=None, headers=None):
        if not isinstance(token, str) or not token or len(token) > 8192 or not token.isascii() or any(c.isspace() for c in token):
            raise ValueError("invalid bearer token")
        req = Request(url, method=method,
                      data=None if body is None else json.dumps(body).encode("utf-8"),
                      headers={"Authorization": "Bearer " + token, "Accept": "application/json",
                               "Content-Type": "application/json", **(headers or {})})
        with self.opener.open(req, timeout=15) as response:
            data = response.read(1_048_577)
            if len(data) > 1_048_576:
                raise ValueError("response too large")
            return json.loads(data, object_pairs_hook=unique_pairs)


class OfficialAdapters:
    def __init__(self, transport=None, token_lookup=None):
        self.transport = transport or Transport()
        self.token_lookup = token_lookup or os.environ.get

    def preflight(self, target):
        try:
            configured_origin = self.token_lookup(target.origin_variable)
            if configured_origin != target.base_url:
                raise ValueError("destination origin not independently configured")
            token = self.token_lookup(target.token_variable)
            if not token:
                raise ValueError("missing token")
            endpoint = ("/api/v1/accounts/verify_credentials" if target.platform == "mastodon"
                        else "/xrpc/com.atproto.server.getSession")
            result = self.transport.json("GET", target.base_url + endpoint, token)
            actual = result["id" if target.platform == "mastodon" else "did"]
            if actual != target.account:
                raise ValueError("account mismatch")
            return token
        except Exception:
            # Never persist tokens, raw remote errors, or arbitrary response content.
            raise PreflightError("read-only account verification failed") from None

    def send(self, plan, target, token):
        try:
            if target.platform == "mastodon":
                result = self.transport.json("POST", target.base_url + "/api/v1/statuses", token,
                    {"status": target.text, "visibility": "public"},
                    {"Idempotency-Key": hashlib.sha256((plan.digest + ":" + target.label).encode()).hexdigest()})
                receipt = result["id"]
                if not isinstance(receipt, str) or not re.fullmatch(r"[0-9]{1,40}", receipt):
                    raise ValueError("invalid receipt")
            else:
                result = self.transport.json("POST", target.base_url + "/xrpc/com.atproto.repo.createRecord", token,
                    {"repo": target.account, "collection": "app.bsky.feed.post",
                     "record": {"$type": "app.bsky.feed.post", "text": target.text, "createdAt": plan.created_at}})
                receipt = result["uri"]
                prefix = f"at://{target.account}/app.bsky.feed.post/"
                if not isinstance(receipt, str) or not receipt.startswith(prefix) or not re.fullmatch(r"[A-Za-z0-9._~-]{1,512}", receipt[len(prefix):]):
                    raise ValueError("invalid receipt")
            return receipt
        except Exception:
            # A server error or lost/malformed response is not proof the write failed.
            raise UncertainDelivery("write outcome unknown; inspect before any retry") from None


def fanout(plan, ledger, adapters, approval):
    if approval != plan.digest:
        raise PlanError("approval digest does not match exact preview")
    ledger.prepare(plan)
    for target in plan.targets:
        if ledger.state(plan, target) not in ("pending", "blocked"):
            continue
        try:
            token = adapters.preflight(target)
        except PreflightError:
            ledger.block(plan, target)
            continue
        if not ledger.claim(plan, target):
            continue
        try:
            receipt = adapters.send(plan, target, token)
        except UncertainDelivery:
            ledger.finish(plan, target, "unknown")
        else:
            ledger.finish(plan, target, "published", receipt)
    return ledger.report(plan)


class Simulator:
    """Synthetic adapter demonstrates a successful write with a lost response."""
    def __init__(self, failure_label=None):
        self.failure_label = failure_label
        self.remote_writes = []

    def preflight(self, target):
        return "synthetic"

    def send(self, plan, target, token):
        self.remote_writes.append(target.label)
        if target.label == self.failure_label:
            raise UncertainDelivery("simulated lost response after remote write")
        return "synthetic:" + target.label


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("preview", "simulate", "publish", "status"):
        cmd = commands.add_parser(name)
        cmd.add_argument("manifest")
        if name == "simulate":
            cmd.add_argument("--lose-response", metavar="LABEL")
        elif name in ("publish", "status"):
            cmd.add_argument("--ledger", required=True, help="stable local SQLite ledger; do not delete or replace")
            if name == "publish":
                cmd.add_argument("--approve", required=True, help="exact digest from preview")
                cmd.add_argument("--live", action="store_true", required=True, help="explicitly enable public network writes")
    args = parser.parse_args(argv)
    ledger = None
    try:
        plan = load_plan(args.manifest)
        if args.command == "preview":
            result = {"approval_sha256": plan.digest, **plan.preview(),
                      "mode": "PREVIEW ONLY; no network called"}
        elif args.command == "simulate":
            if args.lose_response and args.lose_response not in {t.label for t in plan.targets}:
                raise PlanError("unknown simulation target")
            ledger = Ledger(":memory:")
            model = Simulator(args.lose_response)
            first = fanout(plan, ledger, model, plan.digest)
            second = fanout(plan, ledger, model, plan.digest)
            result = {"mode": "SIMULATION ONLY", "first": first, "repeat": second,
                      "synthetic_remote_writes": model.remote_writes}
        else:
            if args.command == "publish" and args.approve != plan.digest:
                raise PlanError("approval digest does not match exact preview")
            if args.command == "status" and not Path(args.ledger).is_file():
                raise PlanError("ledger not found")
            ledger = Ledger(args.ledger, read_only=args.command == "status")
            if args.command == "publish":
                result = fanout(plan, ledger, OfficialAdapters(), args.approve)
            else:
                # Status does not initiate a new campaign.
                known = ledger.db.execute("SELECT digest FROM campaigns WHERE campaign=?", (plan.campaign,)).fetchone()
                if known != (plan.digest,):
                    raise PlanError("campaign not found or manifest changed")
                result = ledger.report(plan)
        print(json.dumps(result, indent=2, ensure_ascii=False))
        if args.command == "publish" and any(row["state"] != "published" for row in result):
            return 3
        return 0
    except (PlanError, OSError, sqlite3.Error) as exc:
        print(f"error: {exc}" if isinstance(exc, PlanError) else "error: file or ledger operation failed", file=sys.stderr)
        return 2
    finally:
        if ledger:
            ledger.close()


if __name__ == "__main__":
    raise SystemExit(main())
