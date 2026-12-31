import copy
import contextlib
import io
import itertools
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from post_fanout import (Plan, PlanError, Ledger, Simulator, OfficialAdapters,
                         PreflightError, UncertainDelivery, NoRedirect, Transport,
                         fanout, load_plan, main)

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "launch.json"


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.raw = json.loads(EXAMPLE.read_text())
        self.plan = Plan.parse(self.raw)

    def test_approval_hash_is_exact_and_effective(self):
        raw = copy.deepcopy(self.raw)
        raw["targets"][1]["text"] = "changed"
        self.assertNotEqual(self.plan.digest, Plan.parse(raw).digest)
        raw = copy.deepcopy(self.raw)
        raw["targets"][0]["base_url"] = "https://different.example"
        self.assertNotEqual(self.plan.digest, Plan.parse(raw).digest)
        raw = copy.deepcopy(self.raw)
        raw["targets"][1]["text"] = raw["text"]
        self.assertEqual(self.plan.digest, Plan.parse(raw).digest)

    def test_duplicate_and_unknown_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "invalid.json"
            path.write_text('{"campaign":"a","campaign":"b"}')
            with self.assertRaisesRegex(PlanError, "duplicate field"):
                load_plan(path)
            path.write_text('{"targets":[{"text":"a","te\\u0078t":"b"}]}')
            with self.assertRaisesRegex(PlanError, "duplicate field"):
                load_plan(path)
        self.raw["surprise"] = True
        with self.assertRaises(PlanError):
            Plan.parse(self.raw)

    def test_repeated_account_and_label(self):
        for replacement in (self.raw["targets"][0],
                            {**self.raw["targets"][0],"label":"other"}):
            raw = copy.deepcopy(self.raw)
            raw["targets"].append(replacement)
            with self.subTest(replacement=replacement), self.assertRaises(PlanError):
                Plan.parse(raw)

    def test_reject_insecure_origins_and_unexpected_target(self):
        for url in ("http://example.org", "https://user:pass@example.org", "https://example.org/path",
                    "https://example.org?secret=1", "https://example.org:9999", "https://exam\nple.org"):
            raw = copy.deepcopy(self.raw)
            raw["targets"][0]["base_url"] = url
            with self.subTest(url=url), self.assertRaises(PlanError):
                Plan.parse(raw)
        self.raw["targets"][0]["platform"] = "not-supported"
        with self.assertRaises(PlanError):
            Plan.parse(self.raw)

    def test_unicode_and_budget(self):
        for text in (" ", "x"*301, "\ud800"):
            raw = copy.deepcopy(self.raw)
            raw["targets"][1]["text"] = text
            with self.subTest(text=repr(text)), self.assertRaises(PlanError):
                Plan.parse(raw)
        self.raw["targets"][1]["text"] = "🐕"*300
        self.assertEqual(len(Plan.parse(self.raw).targets[1].text), 300)

    def test_bad_timestamp(self):
        self.raw["created_at"] = "2026-02-30T12:00:00Z"
        with self.assertRaises(PlanError):
            Plan.parse(self.raw)


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.plan = load_plan(EXAMPLE)
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "ledger.sqlite"
        self.ledger = Ledger(self.path)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.ledger.close)

    def test_approval_fails_before_any_call(self):
        adapter = Simulator()
        with self.assertRaises(PlanError):
            fanout(self.plan, self.ledger, adapter, "bad")
        self.assertEqual(adapter.remote_writes, [])
        self.assertEqual(self.ledger.db.execute("SELECT count(*) FROM campaigns").fetchone(), (0,))

    def test_partial_success_lost_response_does_not_duplicate(self):
        adapter = Simulator("atproto")
        first = fanout(self.plan, self.ledger, adapter, self.plan.digest)
        self.assertEqual([row["state"] for row in first], ["unknown", "published"])
        other_process = Ledger(self.path)
        try:
            self.assertEqual(first, fanout(self.plan, other_process, adapter, self.plan.digest))
        finally:
            other_process.close()
        self.assertEqual(adapter.remote_writes, ["fediverse", "atproto"])

    def test_campaign_change_and_interrupted_send_are_held(self):
        self.ledger.prepare(self.plan)
        self.assertTrue(self.ledger.claim(self.plan, self.plan.targets[0]))
        other = Ledger(self.path)
        try:
            self.assertFalse(other.claim(self.plan, self.plan.targets[0]))
            raw = json.loads(EXAMPLE.read_text())
            raw["text"] = "Different variant"
            changed = Plan.parse(raw)
            with self.assertRaisesRegex(PlanError, "pinned"):
                fanout(changed, other, Simulator(), changed.digest)
            adapter = Simulator()
            report = fanout(self.plan, other, adapter, self.plan.digest)
            self.assertEqual(adapter.remote_writes, ["atproto"])
            self.assertEqual({row["target"]:row["state"] for row in report},
                             {"atproto":"published","fediverse":"sending"})
        finally:
            other.close()

    def test_preflight_failure_is_recoverable_only_for_failed_destination(self):
        adapter = Simulator()
        preflight = adapter.preflight
        adapter.preflight = lambda target: (_ for _ in ()).throw(PreflightError()) if target.label=="atproto" else preflight(target)
        first = fanout(self.plan, self.ledger, adapter, self.plan.digest)
        self.assertEqual([row["state"] for row in first], ["blocked","published"])
        adapter.preflight = preflight
        second = fanout(self.plan, self.ledger, adapter, self.plan.digest)
        self.assertEqual([row["state"] for row in second], ["published","published"])
        self.assertEqual(adapter.remote_writes, ["fediverse","atproto"])

    def test_live_requires_explicit_flag(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
            main(["publish",str(EXAMPLE),"--ledger",str(self.path),"--approve",self.plan.digest])
        self.assertEqual(raised.exception.code, 2)
        self.assertFalse(self.ledger.db.execute("SELECT count(*) FROM campaigns").fetchone()[0])


    def test_two_concurrent_publishers_claim_each_destination_once(self):
        self.ledger.prepare(self.plan)
        pool = ThreadPoolExecutor(max_workers=2)
        self.addCleanup(pool.shutdown)
        start = threading.Barrier(2, timeout=5)
        remote = []
        lock = threading.Lock()

        class ConcurrentSimulator(Simulator):
            def send(self, plan, target, token):
                with lock:
                    remote.append(target.label)
                return "synthetic:" + target.label

        def run():
            client = Ledger(self.path)
            try:
                start.wait()
                return fanout(self.plan, client, ConcurrentSimulator(), self.plan.digest)
            finally:
                client.close()

        a, b = pool.submit(run), pool.submit(run)
        a.result(timeout=10)
        b.result(timeout=10)
        self.assertCountEqual(remote, ["fediverse","atproto"])
        self.assertTrue(all(row["state"] == "published" for row in self.ledger.report(self.plan)))

    def test_process_exit_after_claim_holds_destination_on_reopen(self):
        # A real subprocess is killed after committing a claim but before a receipt.
        script = """
import os, sys
from post_fanout import Ledger, load_plan
plan = load_plan(sys.argv[1]); ledger = Ledger(sys.argv[2])
ledger.prepare(plan)
assert ledger.claim(plan, plan.targets[0])
os._exit(17)
"""
        run = subprocess.run([sys.executable,"-B","-c",script,str(EXAMPLE),str(self.path)],
                             cwd=EXAMPLE.parent.parent,timeout=10)
        self.assertEqual(run.returncode,17)
        model = Simulator()
        report = fanout(self.plan,self.ledger,model,self.plan.digest)
        self.assertEqual(model.remote_writes,["atproto"])
        self.assertEqual([row["state"] for row in report],["published","sending"])

    def test_cli_propagates_partial_result_and_status_without_writing(self):
        adapter = Simulator("atproto")
        output = io.StringIO()
        with patch("post_fanout.OfficialAdapters",return_value=adapter), contextlib.redirect_stdout(output):
            code = main(["publish",str(EXAMPLE),"--ledger",str(self.path),"--approve",self.plan.digest,"--live"])
        self.assertEqual(code,3)
        first = json.loads(output.getvalue())
        self.assertEqual([r["state"] for r in first],["unknown","published"])
        before = self.path.read_bytes()
        output = io.StringIO()
        with contextlib.redirect_stdout(output), patch("post_fanout.OfficialAdapters") as mocked:
            self.assertEqual(main(["status",str(EXAMPLE),"--ledger",str(self.path)]),0)
        mocked.assert_not_called()
        self.assertEqual(json.loads(output.getvalue()),first)
        self.assertEqual(before,self.path.read_bytes())

    def test_all_two_destination_failure_combinations(self):
        labels = [target.label for target in self.plan.targets]
        outcomes = ("success","blocked","lost")
        for first_outcomes in itertools.product(outcomes, repeat=2):
            with self.subTest(outcomes=first_outcomes):
                conditions = dict(zip(labels, first_outcomes))
                counts = dict.fromkeys(labels,0)
                class Scenario:
                    def preflight(self, target):
                        if conditions[target.label] == "blocked":
                            raise PreflightError()
                        return "fake"
                    def send(self, plan, target, token):
                        counts[target.label] += 1
                        if conditions[target.label] == "lost":
                            raise UncertainDelivery()
                        return "synthetic:" + target.label
                ledger = Ledger(":memory:")
                try:
                    scenario = Scenario()
                    report = fanout(self.plan,ledger,scenario,self.plan.digest)
                    actual = {r["target"]:r["state"] for r in report}
                    expected = {label:{"success":"published","blocked":"blocked","lost":"unknown"}[mode]
                                for label,mode in conditions.items()}
                    self.assertEqual(actual,expected)
                    conditions = dict.fromkeys(labels,"success")
                    report = fanout(self.plan,ledger,scenario,self.plan.digest)
                    self.assertEqual(counts,dict.fromkeys(labels,1))
                    self.assertEqual({r["target"]:r["state"] for r in report},
                                     {label:"unknown" if state=="unknown" else "published"
                                      for label,state in expected.items()})
                finally:
                    ledger.close()

    def test_preview_and_simulation_never_instantiate_live_adapter(self):
        with patch("post_fanout.OfficialAdapters") as mocked, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(["preview",str(EXAMPLE)]),0)
            self.assertEqual(main(["simulate",str(EXAMPLE),"--lose-response","atproto"]),0)
        mocked.assert_not_called()


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.plan = load_plan(EXAMPLE)
        self.transport = Mock()
        self.config = {}
        for target in self.plan.targets:
            self.config[target.origin_variable] = target.base_url
            self.config[target.token_variable] = "synthetic-token"
        self.adapters = OfficialAdapters(self.transport, self.config.get)

    def test_wrong_account_no_write_and_untrusted_origin_no_lookup(self):
        target = self.plan.targets[0]
        self.transport.json.return_value = {"id":"99999"}
        with self.assertRaises(PreflightError):
            self.adapters.preflight(target)
        self.transport.json.assert_called_once_with("GET",target.base_url+"/api/v1/accounts/verify_credentials","synthetic-token")
        self.transport.reset_mock()
        self.config[target.origin_variable] = "https://other.example"
        with self.assertRaises(PreflightError):
            self.adapters.preflight(target)
        self.transport.json.assert_not_called()

    def test_mastodon_official_payload_and_idempotency_header(self):
        target = self.plan.targets[0]
        self.transport.json.side_effect = [{"id":target.account},{"id":"789"}]
        token = self.adapters.preflight(target)
        self.assertEqual(self.adapters.send(self.plan,target,token),"789")
        method, url, token, body, headers = self.transport.json.call_args.args
        self.assertEqual((method,url),("POST",target.base_url+"/api/v1/statuses"))
        self.assertEqual(body,{"status":target.text,"visibility":"public"})
        self.assertRegex(headers["Idempotency-Key"],r"^[0-9a-f]{64}$")

    def test_bluesky_official_payload_and_receipt(self):
        target = self.plan.targets[1]
        uri = f"at://{target.account}/app.bsky.feed.post/abc"
        self.transport.json.side_effect = [{"did":target.account},{"uri":uri}]
        self.assertEqual(self.adapters.send(self.plan,target,self.adapters.preflight(target)),uri)
        self.assertEqual(self.transport.json.call_args.args[3],
            {"repo":target.account,"collection":"app.bsky.feed.post","record":{
                "$type":"app.bsky.feed.post","text":target.text,"createdAt":self.plan.created_at}})

    def test_errors_and_unexpected_receipts_are_ambiguous(self):
        for result in ({"id":None},{"id":"https://unexpected.example"},TimeoutError("secret detail")):
            self.transport.json.side_effect = [result]
            with self.subTest(result=result), self.assertRaisesRegex(UncertainDelivery,"outcome unknown"):
                self.adapters.send(self.plan,self.plan.targets[0],"synthetic-token")

    def test_transport_builds_json_request_without_real_network(self):
        transport = Transport()
        response = Mock()
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        response.read.return_value = b'{"id":"100"}'
        with patch.object(transport.opener,"open",return_value=response) as opener:
            self.assertEqual(transport.json("POST","https://network.example/api/v1/statuses",
                "synthetic-token",{"status":"Hi"},{"Idempotency-Key":"synthetic-key"}),{"id":"100"})
        req = opener.call_args.args[0]
        self.assertEqual(req.get_method(),"POST")
        self.assertEqual(req.get_header("Authorization"),"Bearer synthetic-token")
        self.assertEqual(req.get_header("Idempotency-key"),"synthetic-key")
        self.assertEqual(json.loads(req.data),{"status":"Hi"})

    def test_no_redirect_and_invalid_token_rejected_without_network(self):
        self.assertIsNone(NoRedirect().redirect_request(None,None,307,"",{},"https://other.example"))
        transport = Transport()
        with patch.object(transport.opener, "open") as open_mock:
            with self.assertRaises(ValueError):
                transport.json("GET","https://example.org","abc\r\nheader")
            open_mock.assert_not_called()


if __name__ == "__main__":
    unittest.main()
