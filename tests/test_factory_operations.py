import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch, MagicMock
from urllib.error import HTTPError

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import factory_operations as o
import factory_modules as modules


def payload(status="DOWN", monitor=123, **extra):
    return {"nextLink":None,"data":[{"id":monitor,"status":status,"url":"private.example","httpPassword":"sensitive",**extra}]}


class OperationsTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base=Path(self.temp.name).resolve()
        self.root=self.base/"state"
        self.config={"schema":1,"checks":[
            {"id":"web","source":"uptimerobot","kind":"availability","repository":"owner/web","monitor_id":123},
            {"id":"log","source":"external","kind":"application_log","repository":"owner/web"}]}
        o.init(self.root,self.config)
        self.state=o.load(self.root)

    def poll(self, at, status="DOWN", p=None):
        return o.poll(self.root,self.state,"fake-key",at,lambda token,t: payload(status) if p is None else p)

    def test_detect_deduplicate_recover_and_reopen(self):
        for at in (1000,1300,1600):
            self.assertTrue(self.poll(at))
        self.assertEqual(len(self.state["incidents"]),1)
        self.assertEqual(len(o.report(self.state,1600)["repair_candidates"]),1)
        self.poll(1900,"UP")
        self.assertEqual(len(o.report(self.state,1900)["repair_candidates"]),1)
        self.poll(2200,"UP")
        self.assertEqual(o.report(self.state,2200)["repair_candidates"],[])
        self.assertEqual(self.state["incidents"][0]["closed_at"],2200)
        self.poll(2500);self.poll(2800)
        self.assertEqual([x["id"] for x in self.state["incidents"]],["ops-1","ops-2"])

    def test_unknown_never_closes_or_opens(self):
        self.poll(1000);self.poll(1300)
        self.poll(1600,"UP");self.assertFalse(self.poll(1900,"PAUSED"))
        self.poll(2200,"UP")
        self.assertEqual(len(o.report(self.state,2200)["repair_candidates"]),1)
        self.poll(2500,"UP")
        self.assertFalse(o.report(self.state,2500)["repair_candidates"])
        self.assertFalse(self.poll(2800,"LOOKS_DOWN"))
        self.assertFalse(self.poll(3100,"STARTED"))
        self.assertEqual(len(self.state["incidents"]),1)

    def test_missing_is_unknown_not_outage(self):
        self.assertFalse(self.poll(1000,p={"nextLink":None,"data":[]}))
        self.assertEqual(self.state["checks"]["web"]["reason"],"monitor_missing")
        self.assertFalse(self.poll(1300,p=payload(monitor=999)))
        self.assertEqual(len(self.state["incidents"]),0)

    def test_pagination_refused(self):
        self.assertFalse(self.poll(1000,p={"nextLink":"https://evil.invalid","data":[{"id":123,"status":"DOWN"}]}))
        self.assertEqual(self.state["poll_status"],"invalid_response")
        self.assertEqual(self.state["checks"]["web"]["status"],"unknown")

    def test_malformed_status_and_duplicate_monitor(self):
        for p in ({}, {"nextLink":None,"data":[{"id":1,"status":2}]},
                  {"nextLink":None,"data":[{"id":123,"status":"UP"},{"id":123,"status":"DOWN"}]}):
            with self.subTest(payload=p), self.assertRaises(o.PollError): o.normalize(p,{"web":123})
        self.assertEqual(o.normalize(payload("FUTURE_ENUM"),{"web":123})["web"][0],"unknown")

    def test_redaction_and_candidate_gate(self):
        self.poll(1000);self.poll(1300)
        report=o.report(self.state,1300)
        for secret in ("sensitive","private.example","fake-key","httpPassword"):
            self.assertNotIn(secret,(self.root/"state.json").read_text()+json.dumps(report))
        self.assertEqual(report["repair_candidates"][0]["state"],"unapproved")
        self.assertNotIn("gate1_evidence",report["repair_candidates"][0])
        self.assertEqual(report["repair_candidates"][0]["repository"],"owner/web")

    def test_cooldown_durable_before_network(self):
        def reader(token,t):
            self.assertEqual(o.load(self.root)["next_poll"],1300)
            self.assertEqual(o.load(self.root)["poll_status"],"poll_interrupted")
            return payload()
        o.poll(self.root,self.state,"fake-key",1000,reader)
        with self.assertRaises(o.FactoryError):
            o.poll(self.root,o.load(self.root),"fake-key",1299,lambda *a:self.fail("network"))

    def test_429_hold_no_fake_incident(self):
        def rate(*_): raise o.PollError("rate_limited",1200)
        self.assertFalse(o.poll(self.root,self.state,"fake-key",1000,rate))
        self.assertEqual(o.load(self.root)["next_poll"],2200)
        self.assertEqual(self.state["checks"]["web"]["status"],"unknown")
        with self.assertRaises(o.FactoryError): self.poll(2199)
        self.assertEqual(o.retry_delay("1200",1000),1200)
        self.assertEqual(o.retry_delay("invalid",1000),300)

    def test_outage_during_api_error_stays_open(self):
        self.poll(1000);self.poll(1300)
        def failure(*_): raise o.PollError("api_error")
        self.assertFalse(o.poll(self.root,self.state,"fake-key",1600,failure))
        self.assertEqual(o.report(self.state,1600)["repair_candidates"][0]["current_status"],"unknown")

    def test_interruption_breaks_streak(self):
        self.poll(1000)
        def interrupted(*_): raise KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt): o.poll(self.root,self.state,"fake-key",1300,interrupted)
        self.state=o.load(self.root)
        self.assertTrue(o.report(self.state,1300)["checks"][0]["stale"])
        self.poll(1600)
        self.assertFalse(self.state["incidents"])
        self.poll(1900)
        self.assertEqual(len(self.state["incidents"]),1)

    def test_stale_gap_breaks_streak(self):
        self.poll(1000)
        self.assertTrue(o.report(self.state,1901)["checks"][0]["stale"])
        self.poll(2200)
        self.assertFalse(self.state["incidents"])
        self.poll(2500)
        self.assertTrue(self.state["incidents"])

    def test_external_normalized_input_no_replay_or_raw_log(self):
        v={"check":"log","observed_at":1000,"status":"alert"}
        o.ingest(self.root,self.state,v,1000)
        for bad in (v,dict(v,observed_at=1601),dict(v,observed_at=800),
                    dict(v,observed_at=1300,raw="secret"),dict(v,check="web",observed_at=1300)):
            with self.subTest(bad=bad),self.assertRaises(o.FactoryError):o.ingest(self.root,self.state,bad,1300)
        o.ingest(self.root,self.state,dict(v,observed_at=1300),1300)
        self.assertEqual(o.report(self.state,1300)["repair_candidates"][0]["kind"],"application_log")

    def test_config_invalid_and_tamper(self):
        c=self.config["checks"][0]
        for bad in (dict(c,monitor_id=True),dict(c,repository="https://bad"),dict(c,source="custom"),
                    dict(c,kind="security"),dict(c,url="https://bad")):
            with self.subTest(bad=bad),self.assertRaises(o.FactoryError): o.config({"schema":1,"checks":[bad]})
        self.state["config"]["checks"][0]["monitor_id"]=456
        o.common.write_state(self.root,self.state)
        with self.assertRaises(o.FactoryError): o.load(self.root)

    def test_fixed_get_bearer_no_redirect_or_proxy(self):
        result=MagicMock()
        response=result.open.return_value.__enter__.return_value
        response.status=200
        response.read.return_value=json.dumps(payload()).encode()
        with patch.object(o,"build_opener",return_value=result) as builder:
            self.assertEqual(o.fetch("fake-key",1000)["data"][0]["id"],123)
        request=result.open.call_args.args[0]
        self.assertEqual(request.full_url,o.ENDPOINT)
        self.assertEqual(request.method,"GET")
        self.assertEqual(request.get_header("Authorization"),"Bearer fake-key")
        self.assertEqual(builder.call_args.args[0].proxies,{})
        self.assertIsNone(builder.call_args.args[1].redirect_request())

    def test_http_429_and_oversized_body(self):
        result=MagicMock()
        result.open.side_effect=HTTPError(o.ENDPOINT,429,"secret",{"Retry-After":"600"},io.BytesIO(b"secret"))
        with patch.object(o,"build_opener",return_value=result),self.assertRaises(o.PollError) as exc:
            o.fetch("fake-key",1000)
        self.assertEqual(exc.exception.delay,600)
        self.assertNotIn("secret",str(exc.exception))
        result.open.side_effect=None
        response=result.open.return_value.__enter__.return_value
        response.status=200
        response.read.return_value=b"x"*(o.MAX_RESPONSE+1)
        with patch.object(o,"build_opener",return_value=result),self.assertRaises(o.PollError):
            o.fetch("fake-key",1000)

    def test_module_independent_install(self):
        bundle=self.base/"bundle"
        modules.install(modules.SOURCE,bundle,modules.configuration("operations",[],[]))
        self.assertEqual(modules.verify(bundle)["enabled"],["core","operations_manager"])
        self.assertFalse((bundle/"scripts/factory_launcher.py").exists())
        out=subprocess.run([sys.executable,"-B",str(bundle/"scripts/factory_operations.py"),"--help"],capture_output=True)
        self.assertEqual(out.returncode,0,out.stderr)


if __name__=="__main__":
    unittest.main()
