"""Real Git asset lifecycle and mechanical fixture tests; no generation calls."""
import hashlib
import json
import os
from pathlib import Path
import struct
import sys
import unittest
import wave
import zlib
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import factory_assets as assets
import image_asset_check as png
import factory_launcher as launcher
import factory_scheduler as scheduler
import factory_worktree as wt
import test_factory_scheduler as fixtures

def chunk(name, data):
    return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data) & 0xffffffff)

def rgba(alpha=(0,255), method=0):
    # 2×1 RGBA, no protected art; filter=0 by default.
    pixels = bytes([10,20,30,alpha[0], 40,50,60,alpha[1]])
    if method == 1:
        pixels = pixels[:4] + bytes((pixels[i] - pixels[i-4]) & 255 for i in range(4,8))
    return png.SIGNATURE + chunk(b"IHDR", struct.pack(">IIBBBBB",2,1,8,6,0,0,0)) + chunk(b"IDAT", zlib.compress(bytes([method]) + pixels)) + chunk(b"IEND", b"")

class AssetTests(unittest.TestCase):
    setUp = fixtures.FactoryTests.setUp
    git = fixtures.FactoryTests.git
    task = fixtures.FactoryTests.task
    initialize = fixtures.FactoryTests.initialize
    claim = fixtures.FactoryTests.claim
    report = fixtures.FactoryTests.report

    def setup_assets(self, two=False, dependency=False, tier="B"):
        atask = self.task("F-001", ("art",), tier=tier, provider="chatgpt")
        atask["kind"] = "asset"
        tasks = [atask, self.task("F-002", ("src/a.txt",), deps=("F-001",) if dependency else ()),
                 self.task("F-003", ("src/b.txt",))]
        self.initialize(*tasks)
        image = {"id":"A-001","feature":"F-001","kind":"image","target":"art/test.png",
                 "prompt":"Original test symbol","rights_notes":"Original; inspect before use",
                 "references":[],"spec":{"width":2,"height":1,"alpha":"required"}}
        self.items = [image]
        if two:
            self.items.append({"id":"A-002","feature":"F-001","kind":"sfx","target":"art/effect.wav",
                "prompt":"Original game sound effect","rights_notes":"Original; listening review",
                "references":[],"spec":{"seconds_min":0.1,"seconds_max":0.5,"channels":2,"sample_rate":8000,
                                         "min_rms_dbfs":-60,"max_peak_dbfs":-1}})
        self.manifest = {"assets": self.items}
        assets.init(self.root, self.manifest)

    def fixture(self, data=None):
        p = self.home / "fixture.png"
        p.write_bytes(data if data is not None else rgba())
        return p

    def checked(self):
        assets.request(self.root,"A-001")
        return assets.ingest(self.root,"A-001",self.fixture(),"chatgpt_web","test-session",True)

    def approved(self):
        result = self.checked()
        return assets.review(self.root,"A-001",result["sha256"],"Visual and rights review",True)

    def test_png_integrity_alpha_filters_and_dimensions(self):
        p = self.fixture(rgba(method=1))
        result = png.check(p,width=2,height=1,alpha="required")
        self.assertEqual(result["status"],"checked")
        self.assertTrue(result["metrics"]["has_transparency"])
        self.assertEqual(png.check(p,width=3,height=1,alpha="required")["status"],"failed")
        self.assertEqual(png.check(self.fixture(rgba((255,255))),width=2,height=1,alpha="required")["status"],"failed")
        self.assertIn("fully_transparent",png.check(self.fixture(rgba((0,0))),width=2,height=1,alpha="required")["failures"])
        with self.assertRaises(ValueError):
            png.check(self.fixture(rgba()[:-2]),width=2,height=1,alpha="either")

    def test_malformed_png_crc_and_bomb_refused(self):
        bad=bytearray(rgba());bad[30]^=1
        with self.assertRaises(ValueError):
            png.check(self.fixture(bad),width=2,height=1,alpha="either")
        bomb=png.SIGNATURE+chunk(b"IHDR",struct.pack(">IIBBBBB",2,1,8,6,0,0,0))+chunk(b"IDAT",zlib.compress(b"x"*100000))+chunk(b"IEND",b"")
        with self.assertRaises(ValueError):
            png.check(self.fixture(bomb),width=2,height=1,alpha="either")

    def test_no_generation_or_publish_before_review(self):
        self.setup_assets()
        packet=assets.request(self.root,"A-001")
        self.assertEqual(packet["execution"],"operator_handoff_required")
        self.assertIn("$imagegen",packet["prompt"])
        self.assertEqual(assets.report(self.root)["assets"][0]["status"],"awaiting_generation")
        with self.assertRaises(wt.FactoryError):
            assets.publish(self.root,"F-001")
        with self.assertRaises(wt.FactoryError):
            assets.ingest(self.root,"A-001",self.fixture(),"chatgpt_web","test",False)

    def test_image_publish_real_commit_and_dependencies(self):
        self.setup_assets(dependency=True)
        result = self.approved()
        self.assertEqual(result["status"],"approved")
        self.assertEqual(self.report()["F-002"]["readiness"],"dependency_pending:F-001")
        receipt=assets.publish(self.root,"F-001")
        self.assertEqual(receipt["status"],"submitted")
        row=self.report()["F-001"]
        self.assertEqual(row["status"],"submitted")
        self.assertEqual(row["changes"],["art/test.png"])
        self.assertEqual(self.git(self.repo,"rev-parse","main"),self.base)
        self.assertEqual((Path(row["worktree"])/"art/test.png").read_bytes(),rgba())
        self.assertEqual(self.claim()["id"],"F-003")
        self.assertEqual(assets.publish(self.root,"F-001"),receipt)  # repeating changes nothing

    def test_asset_not_claimed_by_coding_launcher(self):
        self.setup_assets(dependency=True)
        self.assertEqual(self.claim()["id"],"F-003")
        with scheduler.locked(self.root) as state:
            task,_=scheduler.get_task(state,"F-001")
            item={k:task[k] for k in ("base","provider","paths","gate1_evidence")}
            item.update(instruction="generate",resume_evidence=None)
            plan={"batch_seconds":30,"worker_seconds":10,"max_starts":1,"max_pending_reviews":3,"tasks":{"F-001":item}}
            with self.assertRaises(wt.FactoryError):
                launcher.validate_plan(plan,state)
            with self.assertRaises(wt.FactoryError):
                scheduler.claim(self.root,state,"F-001")

    def test_tier_s_still_requires_design_approval(self):
        self.setup_assets(tier="S")
        self.approved()
        with self.assertRaises(wt.FactoryError):
            assets.publish(self.root,"F-001")
        self.assertEqual(self.report()["F-001"]["status"],"pending")

    def test_changed_candidate_rejected(self):
        self.setup_assets()
        res=self.checked()
        path=self.root/"assets/candidates/A-001/1/asset.png"
        path.write_bytes(rgba((1,255)))
        with self.assertRaises(wt.FactoryError):
            assets.review(self.root,"A-001",res["sha256"],"review",True)

    def test_approved_candidate_changed_no_publish(self):
        self.setup_assets()
        self.approved()
        (self.root/"assets/candidates/A-001/1/asset.png").write_bytes(rgba((1,255)))
        with self.assertRaises(wt.FactoryError):
            assets.publish(self.root,"F-001")
        self.assertEqual(self.report()["F-001"]["status"],"pending")

    def test_defer_and_failed_candidates_bounded(self):
        self.setup_assets()
        assets.request(self.root,"A-001")
        assets.defer(self.root,"A-001","Allowance reached")
        for n in range(3):
            assets.request(self.root,"A-001")
            r=assets.ingest(self.root,"A-001",self.fixture(b"fake"),"chatgpt_web","test",True)
            self.assertEqual(r["status"],"rejected")
        with self.assertRaises(wt.FactoryError):
            assets.request(self.root,"A-001")

    def test_audio_all_assets_required_and_actual_pcm_check(self):
        self.setup_assets(two=True)
        self.approved()
        with self.assertRaises(wt.FactoryError):
            assets.publish(self.root,"F-001")
        assets.request(self.root,"A-002")
        path=self.home/"fixture.wav"
        # Synthetic non-musical constant pulses for mechanical test only.
        with wave.open(str(path),"wb") as f:
            f.setnchannels(2);f.setsampwidth(2);f.setframerate(8000)
            f.writeframes(struct.pack("<hh",1000,-1000)*1600)
        with self.assertRaises(wt.FactoryError):
            assets.ingest(self.root,"A-002",path,"codex_interactive","test",True)
        r=assets.ingest(self.root,"A-002",path,"chatgpt_desktop","test",True)
        self.assertEqual(r["status"],"review_pending")
        assets.review(self.root,"A-002",r["sha256"],"Listening review and original rights",True)
        self.assertEqual(assets.publish(self.root,"F-001")["status"],"submitted")
        self.assertEqual(self.report()["F-001"]["changes"],["art/effect.wav","art/test.png"])

    def test_ref_drift_and_audio_refs_refused(self):
        self.setup_assets(two=True)
        p=self.fixture()
        m=json.loads(json.dumps(self.manifest))
        m["assets"][1]["references"]=[{"path":str(p),"sha256":hashlib.sha256(p.read_bytes()).hexdigest()}]
        with scheduler.locked(self.root) as state:
            with self.assertRaises(wt.FactoryError):
                assets.validate_manifest(m,state)
        with assets.locked(self.root) as (folder,data):
            data["manifest"]["assets"][0]["references"]=[{"path":str(p),"sha256":"a"*64}]
            assets.save(folder,data)
        with self.assertRaises(wt.FactoryError):
            assets.request(self.root,"A-001")

    def test_existing_target_never_overwritten(self):
        # Add existing binary to base before creating manifest.
        (self.repo/"art").mkdir()
        (self.repo/"art/test.png").write_bytes(rgba())
        self.git(self.repo,"add",".")
        self.git(self.repo,"commit","-m","existing asset")
        self.base=self.git(self.repo,"rev-parse","HEAD")
        self.setup_assets()
        self.approved()
        with self.assertRaisesRegex(wt.FactoryError,"already exists"):
            assets.publish(self.root,"F-001")

    def test_interrupted_import_can_be_abandoned(self):
        self.setup_assets()
        assets.request(self.root, "A-001")
        with self.assertRaises(wt.FactoryError):  # nothing was interrupted
            assets.abandon(self.root, "A-001", "operator")
        with patch.object(assets, "mechanical", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            assets.ingest(self.root, "A-001", self.fixture(), "chatgpt_web", "test-session", True)
        self.assertEqual(assets.report(self.root)["assets"][0]["status"], "ingesting")
        self.assertEqual(assets.abandon(self.root, "A-001", "operator saw the interruption")["status"], "abandoned")
        self.assertEqual(self.checked()["status"], "review_pending")


if __name__=="__main__":
    unittest.main()
