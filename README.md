# 予定の自動更新（collector）

公式サイトの予定を集めて Firestore に保存するプログラムです。
GitHub Actions（main の `.github/workflows/update-events.yml`）で1時間に1回動きます。

- 秘密鍵・Gemini の APIキーは GitHub の Secrets に入れています。このブランチには置きません。
- 利用者からの報告は、パソコンで `python fetch_events.py --reports` を実行して集めます。
