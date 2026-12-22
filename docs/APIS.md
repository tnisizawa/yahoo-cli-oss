# Yahoo!ショッピング Webサービス API 対応表

正本: https://developer.yahoo.co.jp/webapi/shopping/
最終確認: 2026-09-21（実際にリクエストを送って確認）

## 実装済み（生存確認済み）

| コマンド | API | パス | 形式 | 備考 |
|---|---|---|---|---|
| `search` | 商品検索 V3 | `ShoppingWebService/V3/itemSearch` | JSON | 現行の検索API。全30パラメータ対応 |
| `lookup` | 商品コード検索 V1 | `ShoppingWebService/V1/json/itemLookup` | JSON | `output=json` は効かないため `/json/` 経由。itemcode・URL複数可 |
| `category` | カテゴリ取得 V1 | `ShoppingWebService/V1/json/categorySearch` | JSON | `category_id=1` でルート |
| `trend-ranking` | 高評価トレンドランキング V1 | `ShoppingWebService/V1/highRatingTrendRanking` | JSON | `offset` は 1起算 |
| `query-ranking` | キーワードランキング V2 | `ShoppingWebService/V2/queryRanking` | JSON | `offset` は 0起算 |

## 提供終了 / 実測で不可（実装しない）

| API | 状態 |
|---|---|
| 商品検索 V1 (`V1/itemSearch`) | 実測 HTTP 500（汎用エラーページ）。V3 を使うこと |
| レビュー検索 V1 (`V1/reviewSearch`) | 公式告知どおり 2021-09-30 提供終了（実測 HTTP 500 で確認） |
| モジュール取得 V1 (`V1/getModule`) | 実測 HTTP 500 |
| イベント検索 V1 (`V1/eventSearch`) | 実測 HTTP 500 |
| カテゴリランキング V1 | 公式告知どおり 2021-08-31 提供終了 |
| カテゴリランキング V2 | 公式告知どおり 2024-01-17 提供終了 |
| クエリランキング V1 (`V1/queryRanking`) | 終了。V2 (`query-ranking`) を使うこと |
| キャンペーン検索 (`shopCampaignSearch`) | 終了 |

## 対象外（この CLI の appid では叩けない）

ストア運営系API（Yahoo!ショッピング ストア向け）は **OAuth アクセストークン +
API 利用申請（ストアアカウント紐付け）** が必要で、`.env` の appid とは
別の認証系。対象外とする。

- 注文API・サブスクリプション注文API・商品API・在庫API・商品画像API
- 商品カテゴリAPI・SHPカテゴリAPI・ブランドAPI・ストアカテゴリAPI
- 出品管理API・デザインAPI・問合せ管理API・ストア在庫API など

## レスポンス形式の注意

- V3 / V1 JSON系 / V2 はデフォルトで JSON を返す
- V1 XML 系（itemLookup / categorySearch）は `output=json` を渡しても XML のまま。
  JSON が欲しい場合は **`/json/` をパスに挟む**（本CLIは常にそうする）
- `callback=` を付けると JSONP ラップになる。`--callback` 指定時は CLI 側で
  ラップを剥がしてパースする。生の JSONP が欲しいときは `--raw`

## ページネーション仕様（実測・公式表記）

| コマンド | 開始パラメータ | 原点 | 件数パラメータ | 上限 |
|---|---|---|---|---|
| `search` | `start` | 1起算 | `results`（既定20・最大100） | start+results ≤ 1000 |
| `trend-ranking` | `offset` | **1起算**（offset=1 が1位） | `limit`（既定20・最大100） | — |
| `query-ranking` | `offset` | **0起算**（offset=0 が1位） | `hits`（既定20・最大100） | —（※ `hits`/`offset` は type=ranking のみ有効） |
| `lookup` / `category` | なし | — | — | — |

`--page-all` で上限まで自動取得、`--max-results N` で件数キャップ。
`total` が取れない応答や offset を無視するパラメータ組み合わせ
（`query-ranking --type up`）に備えて、`--page-all` は内部で **50 ページ**
（`Pagination.max_pages`）で打ち切る。それ以上は `--start`/`--offset` で
手動取得する。`trend-ranking` / `query-ranking` の offset 側に総件数上限の
公式記載は無い（実測では meta.total_results_available=1000 まで存在）。

## レスポンス構造（実測メモ）

- `search`: `{"totalResultsAvailable": N, "hits": [{code,name,price,janCode,seller,...}]}`
- `lookup`/`category`: `{"ResultSet": {"0": {"Result": {...}}}}`。
  商品フィールドはさらに `Result["0"]` にネストし、`Code` は small 応答だと
  `Result.ItemCode.0.Code` にしか無い（パーサが両方見る）。
  子カテゴリは応答により `Categories.Children._child`（リスト）か
  `Children` の数値キーの2形式で返る（`category` の children 件数は両方を見る）
- `trend-ranking`: `{"high_rating_trend_ranking": {"meta": {...}, "ranking_data": [...]}}`
- `query-ranking`: `{"keyword_ranking": {"meta": {...}, "ranking_data": [...]}}`

## エラー・レート制限

- 429 / 403（レート系）/ 5xx / ネットワークエラー → 指数バックオフ（1回の待ちは最大60秒）で
  リトライ。既定は2回
- 403 で本文が認証・権限系（`Your Request was Forbidden`、invalid appid 等）→ リトライせず exit 3。
  公式の説明では、403 は Client ID の削除のほか、利用制限を超えた場合にも返る
- `lookup` で商品が見つからない場合は HTTP 200 で `"Result": ""` が返る → 0件として扱う
- 全リトライ枯渇 → exit 4
- 公式ガイドライン 1クエリ/秒 準拠のため `--delay` 既定は 1.0 秒
