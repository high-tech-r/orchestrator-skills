import base64
import http.client
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import factory_control_center as c
import factory_modules as m


class ControlTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name).resolve()
        self.fixture={"version":1,"manifest":{"tasks":[{"id":"F-001","tier":"S","provider":"codex","prompt":"secret-prompt"},
                   {"id":"F-002","tier":"A","provider":"claude"}]},
                   "records":{"F-001":{"status":"pending","design_approval":None,"lease":"secret-lease"},
                              "F-002":{"status":"submitted","gate2_evidence":"private-evidence"}},
                   "repo":"/private/location"}
        self.state=self.write("tasks","state.json",self.fixture)
        self.config={"schema":1,"sources":[{"id":"project","kind":"tasks","file":str(self.state)}]}

    def write(self,folder,name,data):
        root=self.root/folder;root.mkdir(mode=0o700,exist_ok=True)
        path=root/name;path.write_text(json.dumps(data));path.chmod(0o600)
        return path

    def test_projection_excludes_secret_fields(self):
        x=c.dashboard(c.config(self.config))
        self.assertEqual(x["summary"]["tasks"],{"design_approval_required":1,"submitted":1})
        self.assertEqual(x["summary"]["approval_candidates"],2)
        raw=json.dumps(x)
        for secret in ("secret-lease","private-evidence","secret-prompt","/private/location",str(self.state)):
            self.assertNotIn(secret,raw)

    def test_unknown_source_is_not_success(self):
        self.state.unlink()
        x=c.dashboard(c.config(self.config))
        self.assertEqual(x["sources"][0]["status"],"unavailable")
        self.assertEqual(x["summary"]["sources_available"],0)
        self.assertEqual(x["summary"]["tasks"],{})

    def test_permissions_and_symlink_refused(self):
        self.state.chmod(0o644)
        self.assertEqual(c.dashboard(c.config(self.config))["sources"][0]["status"],"unavailable")
        self.state.chmod(0o600)
        other=self.root/"link";other.symlink_to(self.state.parent,target_is_directory=True)
        with self.assertRaises(c.ControlError): c.config({"schema":1,"sources":[{"id":"x","kind":"tasks","file":str(other/"state.json")}]})

    def test_config_rejects_paths_types_and_duplicate(self):
        for source in ({"id":"bad","kind":"tasks","file":"relative/state.json"},
                       {"id":"bad","kind":"worker","file":str(self.state)},
                       {"id":"bad","kind":"arbitrary","file":str(self.state)}):
            with self.assertRaises(c.ControlError):c.config({"schema":1,"sources":[source]})
        with self.assertRaises(c.ControlError):c.config({"schema":1,"sources":self.config["sources"]*2})

    def test_operations_stale_and_candidate(self):
        data={"schema":1,"config":{"checks":[{"id":"web","source":"uptimerobot"}]},
              "checks":{"web":{"observed_at":1000,"status":"alert","active":"ops-1"}},"poll_status":"observed"}
        self.assertEqual(c.project("operations",data,1100)[0]["status"],"alert")
        self.assertEqual(c.project("operations",data,1901)[0]["status"],"unknown")
        self.assertTrue(c.project("operations",data,1901)[0]["approval"])
        data["poll_status"]="poll_interrupted"
        self.assertEqual(c.project("operations",data,1100)[0]["status"],"unknown")

    def test_projection_across_modules(self):
        samples={
          "worker":({"run_id":"run-1","status":"running","tasks":{"F-001":"running"}},"running"),
          "nightly":({"night":"2026-12-29","status":"finished","tasks":[]},"finished"),
          "assets":({"version":1,"records":{"asset-1":{"status":"review_pending","prompt":"secret"}}},"review_pending"),
          "release":({"version":1,"releases":{"r1":{"state":"draft","plan":{"platform":"ios"}}}},"draft"),
          "deployment":({"schema":1,"plan":{"id":"d1"},"state":"workflow_succeeded"},"workflow_succeeded"),
          "infrastructure":({"schema":1,"plan":{"id":"i1"},"state":"planned"},"planned")}
        for kind,(data,status) in samples.items():
            with self.subTest(kind=kind):self.assertEqual(c.project(kind,data,1000)[0]["status"],status)

    def test_module_plan_matches_resolver(self):
        selected={"schema":1,"modules":["nightly_scheduler","operations_manager"],"disabled":[]}
        out=c.plan(selected)
        self.assertEqual(out["enabled"], m.resolve(selected)["enabled"])
        self.assertEqual(out["config"],selected)
        with self.assertRaises(m.ModuleError):c.plan(dict(selected,disabled=["worker_launcher"]))

    def test_selective_install_and_static_assets(self):
        bundle=self.root/"bundle"
        m.install(m.SOURCE,bundle,m.configuration("control_center",[],[]))
        self.assertEqual(m.verify(bundle)["enabled"],["core","control_center"])
        self.assertTrue((bundle/"web/factory/index.html").is_file())
        self.assertFalse((bundle/"scripts/factory_operations.py").exists())
        proc=subprocess.run([sys.executable,"-B",str(bundle/"scripts/factory_control_center.py"),"--help"],capture_output=True)
        self.assertEqual(proc.returncode,0,proc.stderr)

    def start(self):
        http,password=c.server(c.config(self.config),0)
        thread=threading.Thread(target=http.serve_forever,daemon=True);thread.start()
        self.addCleanup(http.server_close);self.addCleanup(thread.join,2);self.addCleanup(http.shutdown)
        return http.server_port,"Basic "+base64.b64encode(("factory:"+password).encode()).decode()

    def call(self,port,auth,method,path,body=None,extra=None):
        h={"Host":f"127.0.0.1:{port}"}
        if auth:h["Authorization"]=auth
        if extra:h.update(extra)
        conn=http.client.HTTPConnection("127.0.0.1",port,timeout=3)
        try:
            conn.request(method,path,body=body,headers=h)
            r=conn.getresponse()
            return r.status,r.read(),dict(r.getheaders())
        finally:conn.close()

    def test_http_auth_host_csp_fixed_routes(self):
        port,auth=self.start()
        self.assertEqual(self.call(port,None,"GET","/")[0],401)
        self.assertEqual(self.call(port,"Basic Zm9v","GET","/")[0],401)
        self.assertEqual(self.call(port,auth,"GET","/",extra={"Host":"evil.example"})[0],403)
        self.assertEqual(self.call(port,auth,"GET","/",extra={"Sec-Fetch-Site":"cross-site"})[0],403)
        status,html,headers=self.call(port,auth,"GET","/")
        self.assertEqual(status,200);self.assertIn(b"Factory Control Center",html)
        self.assertIn("frame-ancestors 'none'",headers["Content-Security-Policy"])
        self.assertEqual(headers["Cache-Control"],"no-store")
        self.assertEqual(self.call(port,auth,"GET","/app.js")[0],200)
        self.assertEqual(self.call(port,auth,"GET","/style.css")[0],200)
        self.assertEqual(self.call(port,auth,"GET","/api/dashboard")[0],200)
        self.assertNotIn(b"secret-lease",self.call(port,auth,"GET","/api/dashboard")[1])
        for path in ("/api/dashboard?path=/etc/passwd","/../state.json","/api/execute","/api/approve"):
            self.assertEqual(self.call(port,auth,"GET",path)[0],404)

    def test_http_plan_requires_origin_and_never_writes(self):
        port,auth=self.start()
        body=json.dumps({"schema":1,"modules":["operations_manager"],"disabled":[]})
        headers={"Content-Type":"application/json","Origin":f"http://127.0.0.1:{port}"}
        self.assertEqual(self.call(port,auth,"POST","/api/plan",body,{"Content-Type":"application/json"})[0],403)
        self.assertEqual(self.call(port,auth,"POST","/api/plan",body,dict(headers,Origin="http://evil.example"))[0],403)
        self.assertEqual(self.call(port,auth,"POST","/api/execute",body,headers)[0],404)
        before=self.state.read_bytes()
        status,data,_=self.call(port,auth,"POST","/api/plan",body,headers)
        self.assertEqual(status,200)
        self.assertEqual(json.loads(data)["enabled"],["core","operations_manager"])
        self.assertEqual(self.state.read_bytes(),before)
        self.assertEqual(self.call(port,auth,"POST","/api/plan",'{"path":"/etc/passwd"}',headers)[0],400)
        self.assertEqual(self.call(port,auth,"POST","/api/plan","x"*(c.MAX_BODY+1),headers)[0],400)


if __name__=="__main__":unittest.main()
