import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import factory_modules
import factory_setup as setup


def ids(result):
    return {m["id"] for m in result["modules"]}


def text(result, key):
    return " ".join(t["task"] for t in result[key])


class SetupTest(unittest.TestCase):
    def test_every_module_is_described(self):
        self.assertEqual(set(setup.MODULES), set(factory_modules.CATALOG))

    def test_every_module_can_be_reached_and_dependencies_follow(self):
        result = setup.plan({"schema": 1, "delegate": "yes", "night": "yes", "assets": ["image"], "infra": "yes",
                             "monitor": "yes", "dashboard": "yes", "publish": ["web_server", "ios"]})
        self.assertEqual(ids(result), set(factory_modules.CATALOG))

    def test_no_answers_means_open_questions_not_defaults(self):
        result = setup.plan({"schema": 1})
        self.assertEqual(result["modules"], [])
        self.assertEqual(len(result["open_questions"]), len(setup.QUESTIONS) + len(setup.TEXTS))
        self.assertIn("未定", setup.markdown(result))

    def test_game_names_what_is_not_automatic(self):
        result = setup.plan({"schema": 1, "kinds": ["game"], "assets": ["image", "audio", "model3d"],
                             "generators": ["codex", "tripo"],
                             "subscriptions": ["claude"], "publish": ["ios"], "extra_cost": "zero"})
        self.assertIn("multimedia_manager", ids(result))
        self.assertIn("release_manager", ids(result))
        for part in ("Codex CLI", "Tripo を契約", "一覧", ):
            self.assertIn(part, text(result, "human_later"))
        self.assertNotIn("ComfyUI", text(result, "human_later"))
        self.assertIn("Apple Developer Program", text(result, "human_later"))
        self.assertNotIn("Google Play", text(result, "human_later"))
        manual, warnings = " ".join(result["always_human"]), " ".join(result["warnings"])
        self.assertIn("権利の確認", manual)
        self.assertNotIn("ファイルの保存", manual)
        self.assertIn("Tripo は使った分だけ", warnings)
        self.assertIn("ChatGPT の有料プランが必要", warnings)
        self.assertIn("登録料", warnings)

    def test_model3d_needs_something_that_can_make_it(self):
        result = setup.plan({"schema": 1, "assets": ["model3d"], "generators": ["codex"]})
        self.assertIn("multimedia_manager", ids(result))
        self.assertIn("3Dモデルを作るものが決まっていません", " ".join(result["warnings"]))
        ready = setup.plan({"schema": 1, "assets": ["model3d"], "generators": ["own_tool"]})
        self.assertNotIn("決まっていません", " ".join(ready["warnings"]))

    def test_worker_limits(self):
        mac = setup.plan({"schema": 1, "delegate": "yes", "machine": "macos", "docker": "no", "subscriptions": ["claude"]})
        warnings = " ".join(mac["warnings"])
        for part in ("Mac に対応していません", "Docker が必要", "Claude Code のワーカーは"):
            self.assertIn(part, warnings)
        ready = setup.plan({"schema": 1, "delegate": "yes", "machine": "windows_wsl2", "docker": "yes",
                            "subscriptions": ["claude", "chatgpt"]})
        self.assertEqual(ready["warnings"], [])

    def test_bad_answers_are_refused(self):
        for bad in ([], {}, {"schema": True}, {"schema": 2}, {"schema": 1, "color": "red"}, {"schema": 1, "kinds": "web"},
                    {"schema": 1, "kinds": []}, {"schema": 1, "kinds": ["web", "web"]}, {"schema": 1, "kinds": [["web"]]},
                    {"schema": 1, "assets": ["none", "image"]}, {"schema": 1, "docker": "maybe"}, {"schema": 1, "docker": ["yes"]},
                    {"schema": 1, "goal": ""}, {"schema": 1, "goal": "x" * 1001}, {"schema": 1, "goal": None}):
            with self.subTest(bad=bad), self.assertRaises(setup.SetupError):
                setup.plan(bad)

    def test_text_cannot_break_the_table(self):
        page = setup.markdown(setup.plan({"schema": 1, "goal": "a | b\n\n# <script>x"}))
        self.assertIn("a \\| b # &lt;script>x |", page)

    def test_cli_saves_once_and_updates_only_on_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp).resolve()
            answers = project / "answers.json"
            answers.write_text(json.dumps({"schema": 1, "goal": "予約", "kinds": ["web"]}))
            def run(*extra):
                return subprocess.run([sys.executable, "-B", str(ROOT / "scripts/factory_setup.py"), "plan",
                                       "--answers", str(answers), *extra], text=True, capture_output=True)
            self.assertIn("まだ保存していません", run().stdout)
            self.assertFalse((project / setup.PLAN_JSON).exists())
            self.assertEqual(run("--project", tmp).returncode, 0)
            saved = json.loads((project / setup.PLAN_JSON).read_text())
            self.assertEqual(saved["answers"]["kinds"], ["web"])
            self.assertIn("予約", (project / setup.PLAN_MD).read_text())
            answers.write_text(json.dumps({"schema": 1, "goal": "変更"}))
            again = run("--project", tmp)
            self.assertEqual(again.returncode, 1)
            self.assertIn("計画は完成していません", again.stderr)
            self.assertIn("予約", (project / setup.PLAN_MD).read_text())
            self.assertEqual(run("--project", tmp, "--update").returncode, 0)
            self.assertIn("変更", (project / setup.PLAN_MD).read_text())

    def test_links_are_refused(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as outside:
            (Path(tmp) / "docs").symlink_to(outside)
            with self.assertRaises(setup.SetupError):
                setup.save(tmp, setup.plan({"schema": 1}), True)
            self.assertEqual(list(Path(outside).iterdir()), [])

    def test_questions_cover_every_answer(self):
        listed = [q["id"] for group in setup.questions()["rounds"] for q in group]
        self.assertEqual(sorted(listed), sorted([*setup.QUESTIONS, *setup.TEXTS]))
        self.assertEqual(len(setup.questions()["rounds"]), 3)


if __name__ == "__main__":
    unittest.main()
