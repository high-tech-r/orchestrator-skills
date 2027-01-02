# 協力の方法

試用版です。返事や対応の期限はお約束できません。

## 特に助かること

- **試した環境の報告。** Mac、Linux、WSL2 のどれで、どこまで動いたか。失敗の報告も歓迎します
- **README や手順書で迷った箇所の報告**
- **「未確認」のモジュールを実際のサービスで試した結果**（[一覧](docs/modules.md)）
- 再現手順のある不具合の報告と、その修正

[Issue](https://github.com/high-tech-r/software-factory/issues) に、版、環境、実行したこと、出た表示を書いてください。英語でも構いません。
**ログインの情報、API キー、顧客やプロジェクトの中身は書かないでください。**
安全上の問題は、Issue ではなく[非公開の報告フォーム](https://github.com/high-tech-r/software-factory/security/advisories/new)へお願いします。

## 変更を送るとき

大きな変更は、作り始める前に Issue で相談してください。テストは追加のライブラリなしで動きます。

```bash
python3 -m unittest discover -s tests
python3 scripts/verify_permission_hooks.py
```

## 受け付けないもの

- 危険な操作の拒否や、人の確認を弱める変更
- 確かめていないことを「動作確認済み」と書く変更
- 特定の有料サービスがないと本体が動かなくなる変更

送っていただいた変更は、このリポジトリと同じ [MIT License](LICENSE) で公開します。
