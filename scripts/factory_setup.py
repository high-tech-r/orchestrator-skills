#!/usr/bin/env python3
"""First-use interview: questions, and a setup plan computed from the answers.

Writes only the two plan files. Installs nothing, logs in nowhere, uses no
network, starts no worker and approves nothing. Unknown answers stay open
questions; they are never guessed.
"""
import argparse
import json
import os
from pathlib import Path
import sys
import tempfile

import factory_modules

SCHEMA = 1
UNKNOWN = "unknown"
MAX_TEXT = 1000
PLAN_JSON = Path(".orchestrator/setup.json")
PLAN_MD = Path("docs/setup-plan.md")

# id: (round, multiple answers?, question, {value: label})
QUESTIONS = {
    "kinds": (1, True, "何を作りますか？", {
        "web": "Web サイト・Web サービス", "mobile": "スマホアプリ", "game": "ゲーム",
        "client_work": "受託開発（顧客に納品する）", "tool": "社内ツール・自動化", "other": "そのほか"}),
    "stage": (1, False, "今はどの段階ですか？", {
        "idea": "これから作る", "existing": "すでにコードがある", "running": "すでに公開している"}),
    "experience": (1, False, "開発の経験はどのくらいありますか？", {
        "beginner": "ほとんどない", "some": "少しある", "expert": "仕事にしている"}),
    "assets": (1, True, "絵、音、3Dモデルは必要ですか？", {
        "image": "絵・画像", "audio": "音楽・効果音・ナレーション", "model3d": "3Dモデル", "none": "いらない"}),
    "generators": (2, True, "絵、音、3Dモデルを作るのに、使えるもの・使いたいものはどれですか？", {
        "codex": "Codex（ChatGPT の有料プラン。絵と音）", "comfyui": "自分の PC の ComfyUI（GPU が必要。絵・音・3D）",
        "tripo": "Tripo の API（3D。使った分だけ料金がかかる）", "own_tool": "ほかのツールや API をつなぐ",
        "files": "自分で作った素材を渡す", "none": "素材は使わない"}),
    "subscriptions": (2, True, "契約している AI の定額プランはどれですか？", {
        "claude": "Claude（Pro / Max）", "chatgpt": "ChatGPT の有料プラン", "none": "まだない"}),
    "extra_cost": (2, False, "定額プランのほかに、毎月かかるお金はどうしますか？", {
        "zero": "かけたくない", "small": "上限を決めて少しなら", "ok": "必要なら払える"}),
    "machine": (2, False, "開発に使うパソコンはどれですか？", {
        "windows_wsl2": "Windows（WSL2 あり）", "windows": "Windows（WSL2 なし）", "linux": "Linux", "macos": "Mac"}),
    "docker": (2, False, "Docker は使えますか？", {"yes": "使える", "no": "入れていない"}),
    "delegate": (2, False, "承認した作業を、隔離した環境の AI に並行して任せたいですか？（試用版）", {
        "yes": "任せたい", "no": "まずは対話だけで進める"}),
    "night": (2, False, "寝ている間や、決めた時間に作業を進めたいですか？（試用版）", {"yes": "進めたい", "no": "いらない"}),
    "publish": (3, True, "どこに公開・配布しますか？", {
        "web_server": "Web サーバー", "ios": "iPhone（App Store）", "android": "Android（Google Play）",
        "other": "そのほか（Steam、手渡しなど）", "none": "まだ公開しない"}),
    "infra": (3, False, "サーバーやネットワークの設定も、コードで管理したいですか？（試用版）", {"yes": "したい", "no": "いらない"}),
    "monitor": (3, False, "公開後に、止まっていないかの監視も取り込みたいですか？（試用版）", {"yes": "取り込みたい", "no": "いらない"}),
    "dashboard": (3, False, "進み具合を、ブラウザの管理画面でも見たいですか？（試用版）", {"yes": "見たい", "no": "いらない"}),
}
# Free text: kept as the operator wrote it, never interpreted here.
TEXTS = {
    "goal": (1, "何をしたいですか？ だれの、どんな困りごとを解決しますか？"),
    "budget": (2, "予算の上限はありますか？（例: 月3,000円まで、初期費用は5万円まで）"),
    "tools": (2, "使いたいツールや、すでに使っているものはありますか？（例: Flutter、Godot、Blender、AWS）"),
    "deadline": (3, "いつまでに必要ですか？"),
}
EXCLUSIVE = "none"

# What each module does now, and how far it has been tried. Shown to operators as is.
MODULES = {
    "core": ("基本機能", "状態の記録と、モジュールの選択", "実際の作業で確認"),
    "agent_bridge": ("別の AI のレビュー", "承認した差分を Codex が読み取り専用でレビューする", "小さな練習コードで確認"),
    "worktree_manager": ("作業の振り分け", "機能ごとに作業場所を分け、ぶつかりを防ぐ", "実際の作業で確認"),
    "worker_launcher": ("AI への作業依頼", "承認した作業を AI に始めさせ、時間や終了を見張る", "実際の作業で確認"),
    "docker_backend": ("隔離した作業場", "Docker の中で作業し、許可したファイルの変更だけを受け取る", "実際の作業で確認（WSL2 のみ）"),
    "nightly_scheduler": ("夜間運転", "承認した作業を、決めた時間に自動で始めて朝に報告する", "練習で確認。複数の夜は未確認"),
    "multimedia_manager": ("素材の生成と取り込み", "絵、音、3Dモデルを生成し、形式を検査して、作業ブランチに入れる",
                           "Codex の絵と音は練習で確認。3D とほかのツールは未確認"),
    "release_manager": ("アプリの配布", "iOS / Android のテスト配布を Codemagic で始める", "実際のサービスでは未確認"),
    "deployment_manager": ("サーバーへの配備", "確認用の環境に配備し、失敗したら前の版に戻す", "実際のサーバーでは未確認"),
    "infrastructure_manager": ("インフラの管理", "Terraform などの変更を計画し、承認後に確認用の環境へ適用する", "実際のサービスでは未確認"),
    "operations_manager": ("公開後の監視", "UptimeRobot の状態を読み、修理の候補を作る", "実際のサービスでは未確認"),
    "control_center": ("管理画面", "進み具合をブラウザで見る。承認や実行はできない", "空のデータで画面だけ確認"),
}


class SetupError(ValueError):
    pass


def questions():
    """Everything the interviewer needs, grouped in rounds."""
    rounds = {}
    for key, (number, text) in TEXTS.items():
        rounds.setdefault(number, []).append({"id": key, "question": text, "answer": "text"})
    for key, (number, many, text, options) in QUESTIONS.items():
        rounds.setdefault(number, []).append({"id": key, "question": text, "answer": "many" if many else "one",
                                              "options": options})
    return {"schema": SCHEMA, "unknown": UNKNOWN, "rounds": [rounds[n] for n in sorted(rounds)]}


def normalize(raw):
    """Reject what is not understood; an omitted answer is unknown, not a default."""
    if not isinstance(raw, dict) or raw.get("schema") != SCHEMA or type(raw.get("schema")) is not int:
        raise SetupError("Answers must be an object with schema 1.")
    extra = set(raw) - set(QUESTIONS) - set(TEXTS) - {"schema"}
    if extra:
        raise SetupError("Unknown answer: " + ", ".join(sorted(map(str, extra))))
    out = {"schema": SCHEMA}
    for key in TEXTS:
        value = raw.get(key, UNKNOWN)
        if not isinstance(value, str) or not value.strip() or len(value) > MAX_TEXT:
            raise SetupError(f"{key}: text of 1 to {MAX_TEXT} characters, or \"{UNKNOWN}\".")
        out[key] = " ".join(value.split())
    for key, (_, many, _, options) in QUESTIONS.items():
        value = raw.get(key, UNKNOWN)
        if value == UNKNOWN:
            out[key] = UNKNOWN
            continue
        values = value if many else [value]
        if (not isinstance(values, list) or not values or any(not isinstance(v, str) or v not in options for v in values)
                or len(set(values)) != len(values) or (EXCLUSIVE in values and len(values) > 1)):
            raise SetupError(f"{key}: choose from {', '.join(options)}" + (" (a list)" if many else "") + f", or \"{UNKNOWN}\".")
        out[key] = values if many else value
    return out


def plan(raw):
    a = normalize(raw)
    has = lambda key, value: a[key] != UNKNOWN and value in a[key]
    yes = lambda key: a[key] == "yes"
    picked, now, later, manual, warnings = {}, [], [], [], []

    def pick(name, reason):
        picked.setdefault(name, reason)

    def task(where, title, why):
        where.append({"task": title, "why": why})

    # Modules
    if yes("delegate"):
        pick("docker_backend", "承認した作業を、隔離した AI に任せるため")
    if yes("night"):
        pick("nightly_scheduler", "決めた時間に作業を進めるため")
    media = [n for v, n in (("image", "絵"), ("audio", "音"), ("model3d", "3Dモデル")) if has("assets", v)]
    if media:
        pick("multimedia_manager", "、".join(media) + "を生成・検査して取り込むため")
    if has("publish", "ios") or has("publish", "android"):
        pick("release_manager", "スマホアプリをテスト配布するため")
    if has("publish", "web_server"):
        pick("deployment_manager", "Web サーバーの確認用の環境に配備するため")
    if yes("infra"):
        pick("infrastructure_manager", "サーバーの設定をコードで管理するため")
    if yes("monitor"):
        pick("operations_manager", "公開後の監視を取り込むため")
    if yes("dashboard"):
        pick("control_center", "進み具合をブラウザで見るため")
    resolved = factory_modules.resolve({"schema": factory_modules.SCHEMA, "modules": list(picked), "disabled": []})
    enabled = resolved["enabled"] if picked else []
    workers = "worker_launcher" in enabled

    # Things only a person can prepare
    task(now, "Claude Code と Git、Python 3.10 以上を使えるようにする", "本体を動かすため")
    if not has("subscriptions", "claude"):
        task(now, "Claude の定額プランを契約するか決める", "本体は Claude Code で動くため。料金は公式の案内で確認する")
    if a["machine"] == "windows":
        task(now, "WSL2 を入れる", "動作を確かめた環境が WSL2 だけのため")
    if a["docker"] != "yes":
        task(now, "Docker を入れて、起動できることを確かめる", "作ったアプリを、だれの環境でも同じように動かすため")
    if has("kinds", "mobile") or has("kinds", "game"):
        task(now, "使う開発ツール（Flutter、Android Studio、Xcode、ゲームエンジンなど）を入れる",
             "画面のある開発ツールの導入と初期設定は、AI が代わりにできないため")
    if a["stage"] in ("existing", "running"):
        task(now, "今のコードを Git に保存し、作業用のブランチを作る", "うまくいかないときに、元へ戻せるようにするため")
    if workers:
        task(later, "作業を任せる AI に、専用の環境でログインする（docs/factory/getting-started.md）",
             "ログインは本人しかできないため")
        task(later, "練習用のプロジェクトで1件試す", "自分の環境で動くことを、先に確かめるため")
    if "nightly_scheduler" in enabled:
        task(later, "夜に実行する作業、日付、時間帯を承認し、PC が休止しないようにする",
             "承認していない作業は始まらず、PC が眠ると止まるため")
    if "multimedia_manager" in enabled:
        if has("generators", "codex"):
            task(later, "Codex CLI を入れて、ChatGPT でログインする", "絵と音の生成に使うため。ログインは本人しかできない")
        if has("generators", "comfyui"):
            task(later, "ComfyUI を動かし、使うモデルとワークフロー（API 形式）を用意する", "GPU の準備と、モデルのライセンスの確認が必要なため")
        if has("generators", "tripo"):
            task(later, "Tripo を契約して API キーを発行し、クレジットの上限を決める", "使った分だけ料金がかかるため。料金は公式で確認する")
        if has("generators", "own_tool"):
            task(later, "使うツールの契約やキーを用意する", "つなぐプログラムは AI が書ける。契約とキーの発行は本人が行うため")
        task(later, "作る素材の一覧（種類、大きさ、生成元、上限額）を承認する", "承認したものだけを、自動で生成して取り込むため")
    if "release_manager" in enabled:
        stores = [n for v, n in (("ios", "Apple Developer Program"), ("android", "Google Play Console")) if has("publish", v)]
        task(later, "開発者登録をする: " + "、".join(stores), "本人確認と支払いが必要なため")
        task(later, "Codemagic を契約し、アプリの署名を設定する", "テスト配布に使うため。無料枠と料金は公式で確認する")
    if "deployment_manager" in enabled:
        task(later, "確認用のサーバーと、公開先のドメインを用意する", "契約と支払いが必要なため")
        task(later, "配備に使う GitHub の権限を、対象を絞って発行する", "権限の発行は本人が行うため")
    if "infrastructure_manager" in enabled:
        task(later, "確認用のクラウドアカウントと、期限つきの権限を用意する", "本番と分けて試すため")
    if "operations_manager" in enabled:
        task(later, "UptimeRobot に監視先を登録し、読み取り専用のキーを発行する", "登録とキーの発行は本人が行うため")

    # Not automatic, whatever the answers
    manual.append("要件と、重要な機能の設計の承認")
    manual.append("できた機能の動作確認と、合流の判断")
    if "multimedia_manager" in enabled:
        manual.append("取り込んだ素材の見た目・音・形と、権利の確認")
    if has("publish", "ios") or has("publish", "android"):
        manual.append("アプリの審査への提出と、一般公開")
    if has("publish", "web_server"):
        manual.append("本番環境への公開")

    # Conflicts and limits
    if media and a["generators"] != UNKNOWN:
        uses = lambda *names: any(has("generators", n) for n in names)
        if has("assets", "model3d") and not uses("comfyui", "tripo", "own_tool", "files"):
            warnings.append("3Dモデルを作るものが決まっていません。Codex は絵と音だけです。ComfyUI、Tripo、ほかのツール、手元のファイルから選んでください。")
        if (has("assets", "image") or has("assets", "audio")) and not uses("codex", "comfyui", "own_tool", "files"):
            warnings.append("絵や音を作るものが決まっていません。ChatGPT の有料プランがあれば、Codex で作れます。")
    if media and has("generators", "tripo") and a["extra_cost"] in ("zero", UNKNOWN):
        warnings.append("Tripo は使った分だけ料金がかかります。使うかどうかと、上限額を先に決めてください。")
    if workers and a["machine"] == "macos":
        warnings.append("隔離した AI に作業を任せる機能は、Mac に対応していません。Linux か WSL2 の PC が必要です。")
    elif a["machine"] in ("macos", "linux"):
        warnings.append("動作を確かめた環境は WSL2 だけです。お使いの環境では、最初に小さな作業で試してください。")
    if workers and a["docker"] == "no":
        warnings.append("隔離した AI に作業を任せるには、Docker が必要です。")
    if workers and a["subscriptions"] != UNKNOWN and not has("subscriptions", "chatgpt"):
        warnings.append("作業を任せる相手は Codex を勧めます（ChatGPT の有料プランが必要）。Claude Code のワーカーは、"
                        "この仕組みを組み込んだプロジェクトでは起動しません。")
    if media and has("generators", "codex") and a["subscriptions"] != UNKNOWN and not has("subscriptions", "chatgpt"):
        warnings.append("Codex で絵や音を作るには、ChatGPT の有料プランが必要です。")
    if a["extra_cost"] == "zero" and {"release_manager", "deployment_manager", "infrastructure_manager"} & set(enabled):
        warnings.append("追加のお金をかけない希望ですが、公開先の登録料やサーバー代がかかる場合があります。始める前に公式の料金を確認してください。")
    if a["extra_cost"] == "small" and a["budget"] == UNKNOWN:
        warnings.append("毎月の上限額が決まっていません。有料のサービスを契約する前に決めてください。")
    untested = [MODULES[n][0] for n in enabled if "未確認" in MODULES[n][2] or "空のデータ" in MODULES[n][2]]
    if untested:
        warnings.append("まだ十分に試せていない機能を含みます: " + "、".join(untested) + "。本番で使う前に、練習で確かめてください。")

    open_questions = [text for key, (_, text) in TEXTS.items() if a[key] == UNKNOWN]
    open_questions += [QUESTIONS[key][2] for key in QUESTIONS if a[key] == UNKNOWN]
    return {"schema": SCHEMA, "answers": a,
            "modules": [{"id": n, "name": MODULES[n][0], "does": MODULES[n][1], "tested": MODULES[n][2],
                         "reason": picked.get(n, "ほかの機能に必要なため")} for n in enabled],
            "human_now": now, "human_later": later, "always_human": manual,
            "warnings": warnings, "open_questions": open_questions}


def label(key, value):
    if value == UNKNOWN:
        return "未定"
    if key in TEXTS:
        return value
    options = QUESTIONS[key][3]
    return "、".join(options[v] for v in value) if isinstance(value, list) else options[value]


def cell(text):
    return text.replace("\\", "\\\\").replace("|", "\\|").replace("<", "&lt;")


def markdown(result):
    a = result["answers"]
    out = ["# 開発環境の準備", "", "最初の聞き取りの答えから作った計画です。答えが変わったら、聞き取りからやり直して更新します。",
           "", "**この計画は承認ではありません。** 何も導入されておらず、契約も支払いも行われていません。", "",
           "## 聞き取りの結果", "", "| 質問 | 答え |", "|---|---|"]
    out += [f"| {cell(text)} | {cell(label(key, a[key]))} |" for key, (_, text) in TEXTS.items()]
    out += [f"| {cell(QUESTIONS[key][2])} | {cell(label(key, a[key]))} |" for key in QUESTIONS]
    if result["open_questions"]:
        out += ["", "## まだ決まっていないこと", ""] + ["- " + q for q in result["open_questions"]]
    out += ["", "## 使う機能", "", "- **本体:** 要件定義、設計、実装、テスト、確認を順番に進めます"]
    if result["modules"]:
        out += ["", "追加するモジュール:", "", "| モジュール | すること | 使う理由 | 試した範囲 |", "|---|---|---|---|"]
        out += [f"| {m['name']}（`{m['id']}`） | {m['does']} | {m['reason']} | {m['tested']} |" for m in result["modules"]]
    else:
        out += ["- 追加するモジュールはありません。必要になったときに足せます"]
    for title, key in (("## 始める前に、あなたが準備すること", "human_now"), ("## その機能を使う前に、あなたが準備すること", "human_later")):
        if result[key]:
            out += ["", title, ""] + [f"- [ ] {t['task']} — {t['why']}" for t in result[key]]
    out += ["", "## いつも人が行うこと", ""] + ["- " + m for m in result["always_human"]]
    if result["warnings"]:
        out += ["", "## 注意", ""] + ["- " + w for w in result["warnings"]]
    return "\n".join(out) + "\n"


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp = tempfile.mkstemp(dir=path.parent, prefix=".setup-")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            out.write(text)
        os.chmod(temp, 0o644)
        os.replace(temp, path)
    except BaseException:
        os.unlink(temp)
        raise


def save(project, result, update):
    project = Path(project).resolve(strict=True)
    targets = [project / PLAN_JSON, project / PLAN_MD]
    for target in targets:
        if target.is_symlink() or not target.parent.resolve().is_relative_to(project):
            raise SetupError(f"Refusing a link: {target}")
        if target.exists() and not update:
            raise SetupError(f"Already exists: {target}. Use --update to replace the plan.")
    write(targets[1], markdown(result))
    write(targets[0], json.dumps(result, ensure_ascii=False, indent=2) + "\n")  # last: marks a complete plan
    return [str(t) for t in targets]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("questions", help="print the interview as JSON")
    p = commands.add_parser("plan", help="print the plan; write it only with --project")
    p.add_argument("--answers", required=True, type=Path, help="JSON file with the answers")
    p.add_argument("--project", type=Path, help="project that receives " + f"{PLAN_JSON} and {PLAN_MD}")
    p.add_argument("--update", action="store_true", help="replace an existing plan")
    args = parser.parse_args()
    try:
        if args.command == "questions":
            print(json.dumps(questions(), ensure_ascii=False, indent=2))
            return 0
        result = plan(json.loads(args.answers.read_text(encoding="utf-8")))
        print(markdown(result))
        if args.project:
            print("保存しました: " + "、".join(save(args.project, result, args.update)))
        else:
            print("まだ保存していません（--project を付けると保存します）")
    except (SetupError, factory_modules.ModuleError, OSError, ValueError) as exc:
        print(f"失敗しました。計画は完成していません: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
