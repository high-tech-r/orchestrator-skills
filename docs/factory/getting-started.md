# Software Factory をはじめる（試用版）

Codex または Claude Code に小さな作業を1つ任せ、差分を受け取るところまでを、練習用のプロジェクトで試す手順です。上から順に進めてください。

**試用版です。** 仕事のコードで使う前に、この練習を最後まで通してください。

## できること・できないこと

- 承認した作業を、隔離した Docker コンテナの中の AI に任せる
- 決めたファイルの変更だけを、機能ごとのブランチに受け取る
- テストの合格、レビュー、マージは**しない**。`submitted` は「提出された」の意味で、合格ではない

| 確かめた範囲 | 状態 |
|---|---|
| Codex ワーカー | 練習と、実際のプロジェクトの Tier B の作業で成功 |
| Claude ワーカー | 練習で成功。**フックのあるプロジェクトでは起動しない**（このリポジトリ自身も含む） |
| Codex と Claude の同時実行 | 練習で成功 |
| 夜間運転 | お試し。手動の起動と、cron での自動開始1回、練習課題での約2時間48分の連続運転を確認。systemd のタイマー、利用枠を使い切ったとき、複数の夜の継続は未確認 |
| 素材の生成（Codex の絵と音） | 練習用リポジトリで確認 |
| 素材の生成（3D、ほかのツール）、リリース、配備、インフラ、監視の各モジュール | 実際の外部サービスでは未確認 |

動かしたことがあるのは WSL2（Ubuntu）だけです。macOS や、Docker の rootless モードには対応していません。記録は [live-verification.md](live-verification.md) にあります。

## 用意するもの

- WSL2 または Linux、Python 3.10 以上、Git
- Docker。自分のユーザーのままで `/var/run/docker.sock` を使えること
- ChatGPT または Claude の定額プラン。**API キーは使わない**
- 空き容量 5 GB ほど

追加課金を避けるため、はじめる前に、使うアカウントの画面で、追加の使用量やクレジットの自動購入がオフなのを確かめてください。このツールからは、オフかどうかを確かめられません。

## 1. ダウンロードして、動くか確かめる

WSL2 では `/mnt/c` の下ではなく、ホームの下に置きます。以下のコマンドは、**同じターミナルで続けて**実行してください。途中で閉じたら「[ターミナルを開き直したとき](#ターミナルを開き直したとき)」を見てください。

```bash
cd "$HOME"
git clone https://github.com/high-tech-r/orchestrator-skills.git
cd orchestrator-skills
python3 -m unittest discover -s tests
docker --host unix:///var/run/docker.sock version --format '{{.Server.Version}}'
```

テストは1〜4分ほどで、最後に `OK` と出ます。

## 2. ワーカーのイメージを作る

下の版で動作を確かめています。別の版にすると、手順3の `probe` が通らないことがあります。初回は5〜10分かかり、最後に `"status": "passed"` と出ます。

```bash
BASE_IMAGE='node:24-bookworm-slim@sha256:57701ab7c5e907b8a28c043c4ae5dad66156fc2016bc05602f07d688cf2c0202'
docker build -f docker/factory/Dockerfile -t orchestrator-factory:local \
  --build-arg BASE_IMAGE="$BASE_IMAGE" \
  --build-arg CODEX_VERSION=0.180.0 --build-arg CLAUDE_VERSION=2.1.358 \
  --build-arg WORKER_UID="$(id -u)" --build-arg WORKER_GID="$(id -g)" .
IMAGE="$(docker image inspect orchestrator-factory:local --format '{{.Id}}')"
python3 scripts/factory_docker_smoke.py --image "$IMAGE"
```

## 3. 隔離したネットワークを作る

ワーカーは外に直接出られません。許可した相手だけにつなぐ中継（プロキシ）を1つ置きます。`sample` は好きな名前に変えられます。

```bash
NS=sample
NETWORK="factory-$NS-in"
OUTBOUND="factory-$NS-out"
CONFIG="$HOME/factory-$NS-docker.json"
docker network create --internal --label "factory.namespace=$NS" \
  -o com.docker.network.bridge.gateway_mode_ipv4=isolated "$NETWORK"
docker network create --label "factory.namespace=$NS" "$OUTBOUND"
for PROVIDER in claude codex; do
  docker volume create --label "factory.namespace=$NS" \
    --label "factory.provider=$PROVIDER" "factory-$NS-$PROVIDER"
done
python3 - "$IMAGE" "$NETWORK" "$OUTBOUND" "$NS" > "$CONFIG" <<'PY'
import json, sys
value = dict(zip(("image", "network", "outbound", "namespace"), sys.argv[1:]))
value["egress_hosts"] = ["api.anthropic.com", "auth.openai.com", "chatgpt.com", "platform.claude.com"]
print(json.dumps(value))
PY
chmod 600 "$CONFIG"
python3 scripts/factory_egress.py up --docker-config "$CONFIG"
python3 scripts/factory_egress.py probe --docker-config "$CONFIG"
```

`probe` は、ワーカーが許可した相手以外につながらないことを確かめます。失敗したら、先へ進まないでください。Codex だけを使うなら、`egress_hosts` から `api.anthropic.com` と `platform.claude.com` を外せます。

## 4. ログインする

使うほうだけでかまいません。**自分でログインしてください。** 普段使っているログイン情報はコピーしません。

Codex（ChatGPT のプラン）:

```bash
docker run --rm -it --pull never --network "$NETWORK" \
  --env HTTPS_PROXY=http://factory-egress:3128 \
  --user "$(id -u):$(id -g)" --read-only --cap-drop ALL \
  --security-opt no-new-privileges --tmpfs /tmp:rw,nosuid,nodev,size=512m \
  --mount "type=volume,source=factory-$NS-codex,target=/home/factory" \
  --entrypoint codex "$IMAGE" login --device-auth
```

Claude Code（Claude のプラン）:

```bash
docker run --rm -it --pull never --network "$NETWORK" \
  --env HTTPS_PROXY=http://factory-egress:3128 \
  --user "$(id -u):$(id -g)" --read-only --cap-drop ALL \
  --security-opt no-new-privileges --tmpfs /tmp:rw,nosuid,nodev,size=512m \
  --mount "type=volume,source=factory-$NS-claude,target=/home/factory" \
  --entrypoint claude "$IMAGE" auth login
```

ログイン情報は `factory-sample-codex` のような Docker ボリュームに残ります。人に渡したり、公開したりしないでください。

## 5. 練習用のプロジェクトを作る

空き枠の数を返す関数を1つ足す、小さな Python の課題です。Claude で試すときは、最初の行の最後に `--provider claude` を付けます。

```bash
python3 scripts/factory_sample.py "$HOME/factory-practice"
ROOT="$HOME/factory-practice/factory"
python3 scripts/factory_scheduler.py --root "$ROOT" init \
  --repo "$HOME/factory-practice/repo" --manifest "$HOME/factory-practice/manifest.json"
cat "$HOME/factory-practice/plan.json"
```

`plan.json` が、AI に渡す指示と、変えてよいファイルです。**中身を読み、よければ次へ進みます。** 次のコマンドを実行することが、あなたの承認になります。

## 6. 作業を任せる

ここで初めて AI が動き、プランの利用枠を少し使います。

```bash
python3 scripts/factory_launcher.py --root "$ROOT" run \
  --plan "$HOME/factory-practice/plan.json" --docker-config "$CONFIG" \
  --isolated-environment-confirmed --subscription-only-confirmed
```

最後の2つは、「隔離した環境で動かす」「定額プランだけを使う」ことを自分で確かめた、という印です。付けても、隔離や課金の停止が自動で行われるわけではありません。

- 1分ほどで終わり、`F-001` が `submitted` になれば成功です
- それ以外になったら、下の「[うまくいかないとき](#うまくいかないとき)」を見てください

## 7. 結果を確かめる

AI の「できました」は証拠になりません。差分を読み、テストを自分で流します。AI が書いたコードなので、通信のないコンテナの中で動かします。

```bash
WT="$ROOT/worktrees/F-001"
git -C "$WT" diff main...HEAD
docker run --rm --pull never --network none --read-only --cap-drop ALL \
  --security-opt no-new-privileges --user "$(id -u):$(id -g)" \
  --mount "type=bind,source=$WT,target=/work,readonly" --workdir /work \
  --entrypoint python3 "$IMAGE" -B -m unittest
```

変更が `src/slots.py` だけで、テスト4件が `OK` なら、練習は終わりです。

## 自分のプロジェクトで使う

1. 作業中のフォルダではなく、**専用の clone** を使う（未追跡のファイルがあると起動しない）
2. `manifest.json` と `plan.json` を、練習用のものを手本に書く。作業は小さく分け、変えてよいファイルを具体的に決める → [worktrees.md](worktrees.md)・[launcher.md](launcher.md)
3. ワーカーの中には Git の履歴、依存パッケージ、データベースがない。指示に「それは想定内で、blocked の理由ではない」と書き、テストは外で流す。まだ合流していない別の作業のテストが失敗する場合は、そのことも指示に書く。Gate 1 の証跡には、実際に何を確かめて承認したかを書く。「レビューしていない」と書いてあると、ワーカーが止まることがある
4. 秘密の情報が Git に入っていないことを確かめる。AI はプロジェクトの追跡中のファイルを全部読め、読んだ内容は AI の提供元に送られる
5. プロジェクトの Git フックは、ワーカーの成果には動かない。シークレット検査などは自分で流す
6. 夜間に動かすのは、これを何度か成功させてから → [nightly.md](nightly.md)

## 止める・片付ける

動いている作業を止めるには、別のターミナルで変数を入れ直し、手順6の最初に表示された `run_id` を使います。

```bash
RUN_ID='ここに run_id を入れる'
python3 scripts/factory_launcher.py --root "$ROOT" stop --run-id "$RUN_ID"
```

使い終わったら、中継を止めます。

```bash
python3 scripts/factory_egress.py down --docker-config "$CONFIG"
```

全部やめるときは、中継を止めたあとに次を実行します。**ログイン情報も消えます。**

```bash
docker volume rm "factory-$NS-codex" "factory-$NS-claude"
docker network rm "$NETWORK" "$OUTBOUND"
docker image rm orchestrator-factory:local
```

`$HOME/factory-practice` と `$CONFIG` は、要らなければ自分で消してください。

## うまくいかないとき

理由は次のコマンドで見られます。くわしい記録は `$ROOT/runs/` の中にあります。プロジェクトの情報が入るので、公開しないでください。

```bash
python3 scripts/factory_scheduler.py --root "$ROOT" report
```

| 症状 | 見る所 |
|---|---|
| `no name set for network` など、値が空のエラー | 途中でターミナルを開き直した。下の手順で値を入れ直す |
| PC の再起動のあとで動かない | 中継は自動で戻らない。`factory_egress.py` を `down`、`up`、`probe` の順に実行する |
| `launch_rejected` | 中継、イメージ、作業フォルダの状態が承認した設定とちがう |
| `cli_failed` | `$ROOT/runs/<run_id>/F-001/` の `stderr.log` と `stdout.log` に理由がある。`Subscription login not confirmed` なら、手順4のログインがまだか、切れている |
| `provider_held` | 同じ AI が先に失敗したので、残りの作業を始めなかった。利用枠を使い切ったときなど。別の AI や有料の枠には自動で切り替えない |
| `egress_changed` | 実行中に、中継やネットワークの状態が変わった。**同じネットワークで `run` を2つ同時に動かしても、この理由で両方止まる**。同時に進めたい作業は、1つの計画にまとめて `max_parallel` を上げる |
| `honesty_review_required` | AI が、エラーを無視するコードを足した疑い。何も取り込まれていない → [docker.md](docker.md) |
| `blocked` | AI が「進められない」と報告したか、検査で止まった |
| `permission_denied` | Claude が許可されていない操作を1回でも試した。その後に完成していても取り込まない |

同じ練習をやり直すときは、別の名前（`factory-practice2` など）で手順5から始めます。

### ターミナルを開き直したとき

```bash
cd "$HOME/orchestrator-skills"
NS=sample
NETWORK="factory-$NS-in"
OUTBOUND="factory-$NS-out"
CONFIG="$HOME/factory-$NS-docker.json"
ROOT="$HOME/factory-practice/factory"
IMAGE="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["image"])' "$CONFIG")"
```
