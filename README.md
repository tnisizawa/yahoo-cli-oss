# yahoo-cli

yahoo-cli は、Yahoo!ショッピングの公開 API を使って、商品やカテゴリ、ランキングを調べる非公式のコマンドラインツールです。LINEヤフー株式会社とは関係ありません。

利用には Python 3.10 以上と、ご自身で取得した Yahoo!デベロッパーネットワークの Client ID（アプリケーション ID、appid）が必要です。依存ライブラリはありません。

注文・在庫・商品登録などのストア運営用 API には対応していません。

## セットアップ

[Yahoo!デベロッパーネットワーク](https://developer.yahoo.co.jp/)でアプリケーションを登録し、Client ID を取得します。

次に、リポジトリを取得して設定ファイルを作ります。

```bash
git clone https://github.com/tnisizawa/yahoo-cli-oss.git
cd yahoo-cli-oss
cp .env.example .env
```

PowerShell では `cp` の代わりに `Copy-Item .env.example .env` を実行します。

`.env` の `YAHOO_APPID` に Client ID を設定し、次のコマンドで `ok` と表示されれば使えます。

```text
python yahoo_cli.py keys --probe
```

環境変数 `YAHOO_APPID` を設定した場合は、`.env` より優先されます。

### パッケージとしてインストールする場合

インストールすると、どこからでも `yahoo-cli` コマンドで実行できます。

```bash
pipx install git+https://github.com/tnisizawa/yahoo-cli-oss.git
```

この場合、Client ID は環境変数 `YAHOO_APPID` に設定してください（作業フォルダの `.env` は読みません）。以降の例の `python yahoo_cli.py` は `yahoo-cli` に読み替えられます。

## コマンド一覧

| コマンド | 内容 |
| --- | --- |
| `search` | 商品検索。キーワード、JAN コード、価格、在庫、セールなどで絞り込む |
| `lookup` | 商品コードまたは商品ページの URL から詳細を取得（複数指定可） |
| `category` | カテゴリ階層の取得（`1` でルート） |
| `trend-ranking` | 高評価トレンドランキング |
| `query-ranking` | キーワードランキング（`--type up` で急上昇） |
| `keys` | 設定した Client ID の本数。`--probe` で疎通確認 |
| `commands` / `schema` | コマンドとパラメータの一覧（Client ID 不要） |

各コマンドのオプションは `python yahoo_cli.py search --help` のように確認できます。対応している API と、提供が終了した API は [docs/APIS.md](docs/APIS.md) にまとめています。

## 使い方

```bash
# 商品検索
python yahoo_cli.py search --query "洗濯洗剤" --price-to 3000 --in-stock
python yahoo_cli.py search --jan 4902102072625

# 商品詳細（search の結果にある商品コード、または商品ページの URL に置き換えてください）
python yahoo_cli.py lookup storeid_itemcode
python yahoo_cli.py lookup "https://store.shopping.yahoo.co.jp/storeid/itemcode.html"

# ランキング
python yahoo_cli.py trend-ranking --genre-category-id 2494 --limit 10
python yahoo_cli.py query-ranking --type up

# JSON で受け取る
python yahoo_cli.py --format json search --jan 4902102072625 | jq '.data.hits'

# 複数ページをまとめて取得
python yahoo_cli.py search --query マグカップ --page-all --max-results 200

# リクエストを送らず、URL だけ確認
python yahoo_cli.py --dry-run search --query nike --sort=-score
```

`--sort` の値は `-` や `+` で始まるため、`--sort=-score` のように `=` でつないで指定します。複数指定は `--sort=-score,+price` です。

## 共通オプション

コマンド名の前後どちらにも書けます。

| オプション | 内容 |
| --- | --- |
| `--format text\|json\|jsonl` | 出力形式（既定 `text`） |
| `--delay SEC` | リクエストの間隔（既定 1.0 秒） |
| `--timeout SEC` / `--max-retries N` | タイムアウト（既定 15 秒）/ リトライ回数（既定 2 回） |
| `--page-all` / `--max-results N` | 自動で次のページも取得 / N 件で打ち切り |
| `--dry-run` | URL を組み立てるだけで、リクエストは送らない |
| `--param KEY=VALUE` | 任意のパラメータを追加（複数可） |
| `--raw` / `--save PATH` | 生のレスポンスを出力 / ファイルに保存（複数ページのときは最後のページ） |
| `--appid ID` | Client ID を直接指定（環境変数や `.env` より優先） |
| `--key-index N` / `--rotate-keys` | `.env` に複数の Client ID があるとき、N 番目から使う / 429・403 のとき次へ切り替える |
| `--fail-on-warning` | 警告があれば終了コード 5 にする |
| `--quiet` / `--log-level` | ログの抑制 / レベルの指定 |

## 利用制限

公式ドキュメントでは「1クエリー/秒」が目安とされ、短時間に大量にアクセスすると、一定時間利用できなくなることがあります。

- 既定では 1 秒以上の間隔を空けてリクエストを送ります。
- この間隔は 1 回のコマンド実行の中だけで守られます。複数を並行して動かす場合は、`--delay` を長くしてください。
- 429 が続く場合は、`--delay` を長くするか、時間をおいて実行してください。

## 出力

プログラムから使う場合は `--format json` を付けてください。次の形の JSON が標準出力に出ます（主な項目だけを抜粋）。

```json
{
  "contract_version": "yahoo-cli/1.0",
  "ok": true,
  "command": "search",
  "exit_code": 0,
  "summary": "20件取得（total=90）",
  "warnings": [],
  "errors": [],
  "data": {"total": 90, "hits": [], "pages": 1, "url": "...appid=***"}
}
```

- 処理の分岐には、`summary` ではなく `exit_code` と `errors[].code` を使ってください。
- `--format jsonl` は 1 件 1 行の出力です。エラーの詳細は標準出力に出ないので、終了コードで判定してください。
- Client ID は出力や保存ファイルの中で `***` に置き換えます。ログは標準エラー出力に出ます。

## 終了コード

| 終了コード | 意味 |
| --- | --- |
| 0 | 正常終了 |
| 1 | API エラー、予期しないエラー |
| 2 | 引数エラー |
| 3 | 認証エラー（Client ID が未設定または無効。利用制限の超過で 403 が返った場合も含む） |
| 4 | 一時的な失敗（429 や 5xx、通信エラーでリトライしても成功しなかった） |
| 5 | 一部だけ取得できた、または `--fail-on-warning` で警告があった |
| 6 | 結果が 0 件 |
| 130 | Ctrl-C で中断 |

## 構成

| パス | 役割 |
| --- | --- |
| `yahoo_cli.py` | CLI 本体。`COMMANDS` テーブルから引数と `schema` を生成する |
| `docs/APIS.md` | 対応 API の一覧と、ページ送り・レスポンス形式の注意点 |
| `tests/` | ユニットテスト |
| `pyproject.toml` | パッケージ定義（`yahoo-cli` コマンドとバージョン） |
| `.github/workflows/test.yml` | GitHub Actions のユニットテスト（Python 3.10 / 3.12） |

## テスト

Client ID も通信も不要です。

```bash
python -m pip install pytest
python -m pytest tests -q
```

## 開発・リリース

変更の進め方とリリース手順は [CONTRIBUTING.md](CONTRIBUTING.md) にまとめています。

## ライセンス

この CLI のソースコードと付属文書は [MIT License](LICENSE) で公開しています。API と取得したデータの利用条件は、[Yahoo!デベロッパーネットワークのガイドライン](https://developer.yahoo.co.jp/guideline/)を確認してください。この CLI を組み込んだサイトやアプリを公開する場合は、[クレジット表示](https://developer.yahoo.co.jp/attribution/)も必要です。

Webサービス by Yahoo! JAPAN （https://developer.yahoo.co.jp/sitemap/）
