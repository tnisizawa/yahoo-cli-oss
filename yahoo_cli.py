#!/usr/bin/env python3
"""Yahoo!ショッピング Webサービス CLI（単一ファイル版）。

公式ドキュメントで現行稼働が確認できた公開APIをカバーする:
  search / lookup / category / trend-ranking / query-ranking
メタ: keys / commands / schema

Client ID（appid）は環境変数 YAHOO_APPID か、このファイルと同じ場所の .env に書く。
結果を機械処理する場合は `--format json` を付ける（CliResult 契約）。

例:
  python yahoo_cli.py keys
  python yahoo_cli.py --format json search --jan 4902102072625
  python yahoo_cli.py lookup storeid_itemcode
  python yahoo_cli.py lookup https://store.shopping.yahoo.co.jp/storeid/itemcode.html
"""
from __future__ import annotations

import argparse
import io
import json
import logging
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from contextlib import redirect_stdout
from dataclasses import dataclass, field
from typing import Any, Callable

log = logging.getLogger("yahoo-cli")


# ================================================================
# 契約
# ================================================================

CONTRACT_VERSION = "yahoo-cli/1.0"
# stdout に出す JSON の captured_stdout の最大文字数
CAPTURED_STDOUT_LIMIT = 200_000


class ExitCode:
    OK = 0
    UNEXPECTED = 1
    USAGE = 2
    AUTH = 3
    TEMPORARY = 4
    PARTIAL = 5
    NO_HIT = 6


def error_dict(code: str, message: str, retryable: bool = False,
               details: Any = None) -> dict:
    return {"code": code, "message": message, "retryable": retryable,
            "details": details}


@dataclass
class CliResult:
    command: str
    ok: bool = True
    exit_code: int = ExitCode.OK
    summary: str = ""
    warnings: list[str] = field(default_factory=list)
    errors: list[dict] = field(default_factory=list)
    data: Any = None
    artifacts: list[str] = field(default_factory=list)
    started_at: float = 0.0
    finished_at: float = 0.0
    captured_stdout: str = ""

    def finish(self) -> "CliResult":
        if not self.finished_at:
            self.finished_at = time.time()
        if self.exit_code != ExitCode.OK:
            self.ok = False
        if self.errors:
            self.ok = False
        return self

    @property
    def duration_seconds(self) -> float:
        end = self.finished_at or time.time()
        return round(end - self.started_at, 3) if self.started_at else 0.0


def result_to_dict(r: CliResult) -> dict:
    truncated = len(r.captured_stdout) > CAPTURED_STDOUT_LIMIT
    captured = r.captured_stdout[:CAPTURED_STDOUT_LIMIT]
    return {
        "contract_version": CONTRACT_VERSION,
        "ok": r.ok,
        "command": r.command,
        "started_at": r.started_at,
        "finished_at": r.finished_at,
        "duration_seconds": r.duration_seconds,
        "exit_code": r.exit_code,
        "summary": r.summary,
        "warnings": r.warnings,
        "errors": r.errors,
        "data": r.data,
        "artifacts": r.artifacts,
        "captured_stdout": captured,
        "captured_stdout_truncated": truncated,
    }


def mask_text(text: str, secrets: list[str]) -> str:
    for s in secrets:
        if s:
            text = text.replace(s, "***")
    return text


def mask_obj(obj: Any, secrets: list[str]) -> Any:
    """JSON 化する値から秘密値を再帰的にマスクする。"""
    if not secrets:
        return obj
    if isinstance(obj, str):
        return mask_text(obj, secrets)
    if isinstance(obj, dict):
        return {mask_obj(k, secrets): mask_obj(v, secrets) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [mask_obj(v, secrets) for v in obj]
    return obj


# ================================================================
# パース
# ================================================================

_JSONP_RE = re.compile(r"^[\w$]+\((.*)\)\s*;?\s*$", re.S)


def url_to_itemcode(value: str) -> str | None:
    """商品ページ URL を itemcode（store_item 形式）へ変換する。URL でなければ None。"""
    m = re.search(r"store\.shopping\.yahoo\.co\.jp/([^/]+)/([^/.?]+)", value)
    if m:
        return f"{m.group(1)}_{m.group(2)}"
    m = re.search(r"lohaco\.yahoo\.co\.jp/store/[^/]+/item/([^/]+)", value)
    if m:
        return f"rd-lohaco_{m.group(1)}"
    return None


def jsonp_unwrap(text: str) -> str:
    """`callback({...});` → `{...}`。ラップされていなければそのまま返す。"""
    s = text.strip()
    m = _JSONP_RE.match(s)
    if m and m.group(1).lstrip().startswith(("{", "[")):
        return m.group(1)
    return s


def xml_to_dict(elem: ET.Element) -> dict | str:
    """Element を dict へ。子が無ければ text、同名子は list 化する。
    属性は落とす（V1 エラー検出用のフォールバックであり全量パーサではない）。"""
    children = list(elem)
    if not children:
        return elem.text or ""
    out: dict[str, Any] = {}
    for child in children:
        tag = child.tag.split("}")[-1]  # 名前空間を落とす
        val = xml_to_dict(child)
        if tag in out:
            if not isinstance(out[tag], list):
                out[tag] = [out[tag]]
            out[tag].append(val)
        else:
            out[tag] = val
    return out


def parse_response(text: str, content_type: str = "") -> dict:
    """レスポンス本文を dict へ正規化する。

    - JSON / JSONP → dict
    - XML → dict（Error/Message があれば {"error": msg} を含める）。
      V1 API は失敗時に Error XML を返すためパーサを残している
      （--param output=xml で XML 応答を受けた場合のフォールバックでもある）
    - HTML エラーページ → {"error": ...}
    """
    s = text.strip()
    ct = content_type.lower()
    head = s[:200].lower().lstrip()
    if "html" in ct or head.startswith(("<!doctype", "<html")):
        title = re.search(r"<title>(.*?)</title>", s, re.S | re.I)
        return {"error": f"html_error_page: {title.group(1).strip() if title else s[:80]}"}
    if s.startswith(("{", "[")) or _JSONP_RE.match(s):
        try:
            return json.loads(jsonp_unwrap(s))
        except json.JSONDecodeError:
            pass
    if s.startswith("<"):
        try:
            root = ET.fromstring(s)
        except ET.ParseError:
            return {"error": f"unparseable_body: {s[:120]}"}
        d = xml_to_dict(root)
        if not isinstance(d, dict):
            d = {"value": d}
        err = _find_error_message(root)
        if err:
            d["error"] = err
        return d
    return {"error": f"unknown_body: {s[:120]}"}


def _find_error_message(root: ET.Element) -> str | None:
    err = root.find(".//{*}Error")
    if err is None:
        return None
    msg = err.find(".//{*}Message")
    if msg is not None and (msg.text or "").strip():
        return msg.text.strip()
    return (err.text or "").strip() or None


def v1_resultset_hits(parsed: dict) -> list[dict]:
    """V1 /json/ 応答 `{"ResultSet": {"0": {"Result": {"0": {...実フィールド...}}}}}`
    から商品フィールド本体だけのリストを返す。

    実測の構造: ResultSet の数値キー → {"Result": {"0": {Code/Name/Price/...},
    "ItemCode": {...}, "_container": ...}} と二段ネストする。
    Result["0"] があればそれを採用し、なければ Result 自体を返す。
    """
    rs = parsed.get("ResultSet")
    if not isinstance(rs, dict):
        rs = parsed  # XML 応答はルートが ResultSet 自体（Result 直下）
    if not isinstance(rs, dict):
        return []
    # XML 応答（xml_to_dict 経由）は数値キーではなく Result が dict/list になる
    if not any(k.isdigit() for k in rs) and isinstance(rs.get("Result"), (dict, list)):
        results = rs["Result"]
        if isinstance(results, dict):
            results = [results]
        return [dict(r) for r in results if isinstance(r, dict)]
    hits = []
    for k in sorted((k for k in rs if k.isdigit()), key=int):
        item = rs[k]
        if isinstance(item, dict) and isinstance(item.get("Result"), dict):
            result = item["Result"]
            inner = result.get("0")
            hit = dict(inner) if isinstance(inner, dict) else result
            # responsegroup=small では Code が Result.ItemCode 側にしか無い
            if "Code" not in hit:
                ic = result.get("ItemCode")
                if isinstance(ic, dict):
                    ic0 = ic.get("0")
                    if isinstance(ic0, dict) and ic0.get("Code"):
                        hit["Code"] = ic0["Code"]
            hits.append(hit)
        elif isinstance(item, dict) and item.get("Result") == "":
            continue  # 見つからない商品は HTTP 200 + Result:"" で返る
        else:
            hits.append(item)
    return hits


def v1_total(parsed: dict) -> int | None:
    """V1 応答の totalResultsAvailable。取れなければ None（0 とは区別する）。"""
    rs = parsed.get("ResultSet")
    if not isinstance(rs, dict):
        return None
    try:
        return int(rs["totalResultsAvailable"])
    except (KeyError, TypeError, ValueError):
        return None


# ================================================================
# 仕様テーブル
# ================================================================

BASE_URL = "https://shopping.yahooapis.jp/ShoppingWebService"


@dataclass(frozen=True)
class Param:
    api: str                      # API のクエリパラメータ名
    flag: str | None = None       # "--jan" 形式。None は位置引数
    kind: str = "str"             # str | int | bool | csv | sort
    choices: tuple = ()
    required: bool = False
    nargs: str | None = None      # 位置引数用 ("+" など)
    send: bool = True             # False はローカルフラグ（API へ送らない）
    help: str = ""

    def __post_init__(self):
        # csv は list を返すため argparse の choices 検証と両立しない。
        # トークン検証が必要なら kind="sort" のような専用 type を使う。
        if self.kind == "csv" and self.choices:
            raise ValueError(f"{self.api}: csv + choices は両立しない")
        # 位置引数で未対応の kind（bool/sort/csv）は宣言と実挙動がずれるため弾く
        if self.flag is None and self.kind not in ("str", "int"):
            raise ValueError(
                f"{self.api}: 位置引数で kind={self.kind} は未対応")

    @property
    def dest(self) -> str:
        if self.flag:
            return self.flag.lstrip("-").replace("-", "_")
        return self.api


@dataclass(frozen=True)
class Pagination:
    start_param: str              # "start" | "offset"
    size_param: str               # "results" | "hits" | "limit"
    start_origin: int             # search=1, trend-ranking=1, query-ranking=0
    max_size: int
    max_total: int | None = None  # search は start+results<=1000（実測確認済み）
    max_pages: int = 50           # --page-all の安全上限（total が取れない API 対策）
    default_size: int = 20        # 件数未指定時の API 既定値（上限検証用。注入はしない）


@dataclass(frozen=True)
class CommandSpec:
    name: str
    endpoint: str                 # "V3/itemSearch" など。空ならローカルコマンド
    summary: str
    params: tuple[Param, ...] = ()
    pagination: Pagination | None = None
    needs_key: bool = True
    list_key: str | None = None   # jsonl の1件1行に使う data 内のキー


def _csv_type(s: str) -> list[str]:
    """カンマ区切り値 → list（argparse の type 用。エラー表示のため名前付き）。
    空トークン（"a,,b" / ","）は usage エラーとして弾く。"""
    tokens = s.split(",")
    if not s or any(not t.strip() for t in tokens):
        raise argparse.ArgumentTypeError(
            f"カンマ区切り値に空の要素があります: {s!r}")
    if len(tokens) > 50:
        raise argparse.ArgumentTypeError(
            f"カンマ区切り値は最大50個です: {len(tokens)}個")
    return [t.strip() for t in tokens]


def _p(api, flag=None, kind="str", choices=(), required=False, nargs=None,
       send=True, help=""):
    # argparse の help は % 展開されるので % は %% に逃がす
    return Param(api=api, flag=flag, kind=kind, choices=choices,
                 required=required, nargs=nargs, send=send,
                 help=help.replace("%", "%%"))


# 全公開API共通: affiliate（callback は V1 の /json/ 系のみ別途追加）
_AFFILIATE = (
    _p("affiliate_type", "--affiliate-type", choices=("vc",),
       help="バリューコマースアフィリエイト種別"),
    _p("affiliate_id", "--affiliate-id", help="バリューコマースアフィリエイトID"),
)
_CALLBACK = (_p("callback", "--callback",
                help="JSONP コールバック関数名（指定時は JSONP ラップ応答。パースは自動で剥がす）"),)

_IMAGE_SIZES = ("76", "106", "132", "146", "300", "600")

_SORT_VALUES = ("-score", "+price", "-price", "-review_count")


def _sort_type(value: str) -> str:
    """`--sort=-score,+price` のようなカンマ連結をトークンごとに検証する。"""
    for token in value.split(","):
        if token not in _SORT_VALUES:
            raise argparse.ArgumentTypeError(
                f"invalid sort token: {token!r}（候補: {', '.join(_SORT_VALUES)}。"
                " `-`/`+` 始まりの値は --sort=値 の形式で指定）")
    return value


COMMANDS: dict[str, CommandSpec] = {}


def _add(spec_: CommandSpec) -> None:
    COMMANDS[spec_.name] = spec_


_add(CommandSpec(
    name="search",
    endpoint="V3/itemSearch",
    summary="商品検索（V3 新仕様・JSON）",
    list_key="hits",
    pagination=Pagination(start_param="start", size_param="results",
                          start_origin=1, max_size=100, max_total=1000),
    params=(
        _p("query", "--query", help="検索クエリ（UTF-8）"),
        _p("jan_code", "--jan", help="JAN コード"),
        _p("image_size", "--image-size", kind="int",
           choices=tuple(int(s) for s in _IMAGE_SIZES),
           help="画像サイズ " + "/".join(_IMAGE_SIZES)),
        _p("genre_category_id", "--genre-category-id", kind="int",
           help="ジャンルカテゴリID"),
        _p("brand_id", "--brand-id", kind="int", help="ブランドID"),
        _p("seller_id", "--seller-id", help="ストアID"),
        _p("price_from", "--price-from", kind="int", help="価格下限（含む）"),
        _p("price_to", "--price-to", kind="int", help="価格上限（含む）"),
        _p("affiliate_rate_from", "--affiliate-rate-from", kind="int",
           help="アフィリエイト料率下限（%）"),
        _p("affiliate_rate_to", "--affiliate-rate-to", kind="int",
           help="アフィリエイト料率上限（%）"),
        _p("preorder", "--preorder", kind="bool", help="予約商品も含める"),
        _p("results", "--results", kind="int",
           help="1回の取得件数（既定20・最大100。start+results<=1000）"),
        _p("start", "--start", kind="int",
           help="取得開始位置（1起算。start+results<=1000）"),
        _p("in_stock", "--in-stock", kind="bool", help="在庫ありのみ"),
        _p("is_discounted", "--is-discounted", kind="bool", help="値下げ中のみ"),
        _p("shipping", "--shipping", choices=("free", "conditional_free"),
           help="送料条件"),
        _p("payment", "--payment", kind="int",
           help="支払い方法コード（公式ドキュメントのビット値）"),
        _p("user_rank", "--user-rank",
           choices=("guest", "diamond", "platinum", "gold", "silver", "bronze"),
           help="購入者ランクで絞込"),
        _p("sale_start_from", "--sale-start-from", help="セール開始日時from(yyyyMMddHHmm)"),
        _p("sale_start_to", "--sale-start-to", help="セール開始日時to"),
        _p("sale_end_from", "--sale-end-from", help="セール終了日時from"),
        _p("sale_end_to", "--sale-end-to", help="セール終了日時to"),
        _p("delivery_area", "--delivery-area", kind="int",
           help="配送エリア（都道府県コード 1-47。delivery_day/deadline と3点セットで有効）"),
        _p("delivery_day", "--delivery-day",
           help="配送日数コード（公式ドキュメント参照）"),
        _p("delivery_deadline", "--delivery-deadline",
           help="配送締切コード（公式ドキュメント参照）"),
        _p("sort", "--sort", kind="sort", help="ソート。"
           " -score/+price/-price/-review_count。カンマ連結可。"
           " 符号始まりのため --sort=-score の = 形式で指定"),
        _p("condition", "--condition", choices=("new", "used"),
           help="新品/中古"),
        _p("is_cross_border_agency", "--is-cross-border-agency", kind="bool",
           help="越境購入代行対象商品のみ"),
    ) + _AFFILIATE,
))

_add(CommandSpec(
    name="lookup",
    endpoint="V1/json/itemLookup",
    summary="商品コード検索・商品詳細（V1。/json/ で JSON 取得）",
    list_key="hits",
    params=(
        _p("itemcode", nargs="+", required=True,
           help="商品コード（store_item の形）または商品ページ URL。複数可"),
        _p("responsegroup", "--responsegroup",
           choices=("small", "medium", "large"), help="レスポンス粒度"),
        _p("image_size", "--image-size", kind="int",
           choices=tuple(int(s) for s in _IMAGE_SIZES), help="画像サイズ"),
    ) + _AFFILIATE + _CALLBACK,
))

_add(CommandSpec(
    name="category",
    endpoint="V1/json/categorySearch",
    summary="カテゴリID取得（V1。category_id=1 でルート）",
    list_key="categories",
    params=(
        _p("category_id", required=True, help="カテゴリID（1=ルート）"),
    ) + _AFFILIATE + _CALLBACK,
))

_add(CommandSpec(
    name="trend-ranking",
    endpoint="V1/highRatingTrendRanking",
    summary="高評価トレンドランキング（JSON）",
    list_key="hits",
    pagination=Pagination(start_param="offset", size_param="limit",
                          start_origin=1, max_size=100),
    params=(
        _p("query", "--query", help="検索クエリ"),
        _p("genre_category_id", "--genre-category-id", kind="csv",
           help="ジャンルカテゴリID（カンマ区切りOR・最大50）"),
        _p("brand_id", "--brand-id", kind="csv",
           help="ブランドコード（カンマ区切りOR・最大50）"),
        _p("exclude_genre_category_id", "--exclude-genre-category-id", kind="csv",
           help="除外カテゴリID（カンマ区切りAND否定・最大50）"),
        _p("exclude_brand_id", "--exclude-brand-id", kind="csv",
           help="除外ブランド（カンマ区切りAND否定・最大50）"),
        _p("price_from", "--price-from", kind="int", help="価格下限（含む）"),
        _p("price_to", "--price-to", kind="int", help="価格上限（含む）"),
        _p("seller_id", "--seller-id", kind="csv",
           help="ストアID（カンマ区切りOR・最大50）"),
        _p("delivery", "--delivery", kind="bool", help="送料無料のみ"),
        _p("app_ban", "--app-ban", kind="int", choices=(0, 1, 2),
           help="アプリ最適化 0=全商品/1=iOS/2=Android"),
        _p("offset", "--offset", kind="int",
           help="取得開始順位（1起算。offset=1で1位から）"),
        _p("limit", "--limit", kind="int", help="取得件数（既定20・最大100）"),
    ) + _AFFILIATE,
))

_add(CommandSpec(
    name="query-ranking",
    endpoint="V2/queryRanking",
    summary="キーワードランキング v2（JSON）",
    list_key="hits",
    pagination=Pagination(start_param="offset", size_param="hits",
                          start_origin=0, max_size=100),
    params=(
        _p("type", "--type", choices=("ranking", "up"),
           help="ranking=検索キーワードランキング / up=急上昇"),
        _p("hits", "--hits", kind="int",
           help="取得件数（最大100。type=ranking のみ有効）"),
        _p("offset", "--offset", kind="int",
           help="開始位置（0起算。type=ranking のみ有効）"),
        _p("category_id", "--category-id", kind="int",
           help="カテゴリIDで絞込"),
    ) + _AFFILIATE,
))

_add(CommandSpec(
    name="keys",
    endpoint="",
    summary=".env の appid 本数表示。--probe で各鍵の疎通確認",
    needs_key=False,
    params=(
        _p("probe", "--probe", kind="bool", send=False,
           help="各鍵で categorySearch を打って応答可否を一覧（既定OFF）"),
    ),
))

_add(CommandSpec(
    name="commands",
    endpoint="",
    summary="コマンド一覧を返す（メタ）",
    needs_key=False,
))

_add(CommandSpec(
    name="schema",
    endpoint="",
    summary="コマンド・パラメータ定義を JSON で返す（メタ）",
    needs_key=False,
))


# ---------------------------------------------------------------- argparse

def _add_param(sp: argparse._ActionsContainer, p: Param) -> None:
    kw: dict[str, Any] = {"help": p.help}
    if p.flag is None:  # 位置引数
        if p.nargs:
            kw["nargs"] = p.nargs
        if p.kind == "int":
            kw["type"] = int
        if p.choices:
            kw["choices"] = p.choices
        sp.add_argument(p.api, **kw)
        return
    if p.kind == "bool":
        sp.add_argument(p.flag, action="store_true", **kw)
        return
    if p.kind == "int":
        kw["type"] = int
    elif p.kind == "sort":
        kw["type"] = _sort_type
    elif p.kind == "csv":
        kw["type"] = _csv_type
    if p.choices:
        kw["choices"] = p.choices
    if p.required:
        kw["required"] = True
    sp.add_argument(p.flag, **kw)


def add_global_options(parser: argparse.ArgumentParser,
                       suppress_defaults: bool = False) -> None:
    """グローバルオプションを登録する。

    suppress_defaults=True の場合、全オプションの default を SUPPRESS にする。
    サブパーサ側で使い、未指定時に root 側で解決済みの値を潰さないため
    （argparse の subparser は子側の default で親側の値を上書きする）。
    """
    def D(v):
        return argparse.SUPPRESS if suppress_defaults else v

    g = parser.add_argument_group("global options")
    g.add_argument("--format", choices=("text", "json", "jsonl"),
                   default=D("text"), help="出力形式（既定 text）")
    g.add_argument("--log-level", default=D("INFO"),
                   choices=("DEBUG", "INFO", "WARNING", "ERROR"),
                   help="ログレベル（stderr へ出力）")
    g.add_argument("--quiet", action="store_true", default=D(False),
                   help="ログを抑制")
    g.add_argument("--no-progress", action="store_true", default=D(False),
                   help="進捗表示を抑制（互換用・現在進捗出力なし）")
    g.add_argument("--fail-on-warning", action="store_true", default=D(False),
                   help="警告があるとき exit 5 で終了")
    g.add_argument("--appid", default=D(None),
                   help="appid を明示指定（環境変数・.env より優先）")
    g.add_argument("--key-index", type=int, default=D(0),
                   help=".env の N 番目の鍵を先頭に使う（0起算）")
    g.add_argument("--rotate-keys", action="store_true", default=D(False),
                   help="429/403 のとき .env の次の鍵へ切り替える（既定は切り替えない）")
    g.add_argument("--delay", type=float, default=D(1.0),
                   help="リクエスト間隔秒（既定 1.0。公式 1クエリ/秒 準拠）")
    g.add_argument("--timeout", type=float, default=D(15.0),
                   help="HTTP タイムアウト秒（既定 15）")
    g.add_argument("--max-retries", type=int, default=D(2),
                   help="429/5xx 等のリトライ上限（既定 2・指数バックオフ。"
                        "複数鍵ローテ時は最低でも全鍵を1巡する）")
    g.add_argument("--dry-run", action="store_true", default=D(False),
                   help="URL を組み立てて表示するだけ（API は叩かない）")
    # サブパーサ側は dest を分ける: argparse の append は root 側で解決済みの
    # list を子側 default で上書きするため、コマンド前後の --param を両立させる
    param_dest = "param_post" if suppress_defaults else "param"
    g.add_argument("--param", action="append", default=D([]),
                   dest=param_dest, metavar="KEY=VALUE",
                   help="任意パラメータをそのままクエリへ追加（複数可）")
    g.add_argument("--raw", action="store_true", default=D(False),
                   help="生レスポンスを扱う（text: stdout 差替え / json: data.raw。"
                        "複数ページ時は最終ページ）")
    g.add_argument("--save", metavar="PATH", default=D(None),
                   help="生レスポンスをファイルへ保存（複数ページ時は最終ページ）")
    g.add_argument("--page-all", action="store_true", default=D(False),
                   help="全ページ自動取得（API 上限まで）")
    g.add_argument("--max-results", type=int, metavar="N", default=D(None),
                   help="最大取得件数（単独指定でも自動ページングして N 件で打ち切る）")


def build_parser() -> argparse.ArgumentParser:
    """グローバル + サブコマンド構成の ArgumentParser を返す。

    グローバルオプションはコマンド名の前後どちらでも書けるよう、
    root と各サブパーサの両方へ登録する。サブパーサ側は default=SUPPRESS にして、
    未指定時に root で解決済みの値を子側の default で潰さないようにする。
    """
    globals_root = argparse.ArgumentParser(add_help=False)
    add_global_options(globals_root)
    globals_sub = argparse.ArgumentParser(add_help=False)
    add_global_options(globals_sub, suppress_defaults=True)

    parser = argparse.ArgumentParser(
        prog="yahoo-cli", parents=[globals_root],
        description="Yahoo!ショッピング Webサービス CLI")
    sub = parser.add_subparsers(dest="command", metavar="<command>")
    for cmd in COMMANDS.values():
        sp = sub.add_parser(cmd.name, help=cmd.summary,
                            parents=[globals_sub])
        for p in cmd.params:
            _add_param(sp, p)
    return parser


def args_to_params(args: argparse.Namespace) -> dict[str, str]:
    """namespace → API クエリパラメータ dict。位置引数の複数値（itemcode等）は除外。"""
    cmd = COMMANDS.get(getattr(args, "command", "") or "")
    params: dict[str, str] = {}
    if cmd:
        for p in cmd.params:
            if not p.send:
                continue
            if p.flag is None:
                if p.nargs:  # 複数位置引数は呼び出し側で処理
                    continue
                value = getattr(args, p.api, None)
            else:
                value = getattr(args, p.dest, None)
            if value is None or value is False:
                continue
            if value is True:
                params[p.api] = "true"
            elif isinstance(value, (list, tuple)):
                params[p.api] = ",".join(str(v) for v in value)
            else:
                params[p.api] = str(value)
    # --param は root（コマンド前）と subparser（コマンド後）で dest が別
    for attr in ("param", "param_post"):
        for kv in getattr(args, attr, None) or []:
            if "=" not in kv:
                raise UsageError(f"--param は KEY=VALUE 形式で指定してください: {kv!r}")
            k, v = kv.split("=", 1)
            params[k] = v
    return params


class UsageError(Exception):
    """引数組み立て時のエラー（呼び出し側で exit 2 に変換する）。"""


def schema() -> dict:
    """spec テーブルを機械可読な dict で返す（schema コマンドの出力）。"""
    out: dict[str, Any] = {"base_url": BASE_URL, "commands": {}}
    for cmd in COMMANDS.values():
        out["commands"][cmd.name] = {
            "endpoint": cmd.endpoint,
            "summary": cmd.summary,
            "needs_key": cmd.needs_key,
            "list_key": cmd.list_key,
            "pagination": (
                {"start_param": cmd.pagination.start_param,
                 "size_param": cmd.pagination.size_param,
                 "start_origin": cmd.pagination.start_origin,
                 "max_size": cmd.pagination.max_size,
                 "max_total": cmd.pagination.max_total,
                 "max_pages": cmd.pagination.max_pages,
                 "default_size": cmd.pagination.default_size}
                if cmd.pagination else None),
            "params": [
                {"api": p.api, "flag": p.flag, "kind": p.kind,
                 "choices": list(p.choices), "required": p.required,
                 "positional": p.flag is None,
                 "help": p.help.replace("%%", "%")}
                for p in cmd.params
            ],
        }
    return out


# ================================================================
# HTTP クライアント
# ================================================================

USER_AGENT = "yahoo-cli/1.0"

# 403 本文がこれらに一致したら認証・権限系（リトライしない）
# "Invalid appid" / "appid is invalid" / "Invalid parameter: appid" など
# 語順・共起に依存せず、appid 系の語を含む 403 は認証エラーとみなす
# 無効な Client ID への実際の応答は "Your Request was Forbidden"（appid の語なし）
_AUTH_BODY_RE = re.compile(
    r"appid|application.{0,10}id|access.{0,10}token|unauthoriz|認証|権限"
    r"|request was forbidden", re.I)
# 公式の説明では Client ID の削除と利用制限の超過のどちらでも返る 403。
# 原因が鍵ごとに違いうるので、切り替え有効なら次の鍵も試す
_FORBIDDEN_RE = re.compile(r"request was forbidden", re.I)


class AuthError(Exception):
    """認証・権限系の失敗（exit 3）。"""


class TemporaryFailure(Exception):
    """リトライしても解消しなかった一時的失敗（exit 4）。"""

    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


class ApiError(Exception):
    """リトライ対象外の API/HTTP エラー（exit 1）。"""

    def __init__(self, message: str, status: int = 0, body: str = ""):
        super().__init__(message)
        self.status = status
        self.body = body


def default_transport(url: str, timeout: float):
    """(status, body_bytes, content_type) を返す transport の本番実装。"""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read(), r.info().get_content_type() or ""
    except urllib.error.HTTPError as e:
        try:
            return e.code, e.read(), e.headers.get_content_type() or ""
        except Exception:
            return e.code, b"", ""


@dataclass
class RawResponse:
    status: int
    text: str
    display_url: str   # appid マスク済み（表示用）
    key_index: int
    content_type: str = ""


class Client:
    def __init__(self, keys: list[str], key_index: int = 0,
                 delay: float = 1.0, timeout: float = 15.0,
                 max_retries: int = 2, rotate: bool = False,
                 transport=None, sleep=None, logger=None):
        self.keys = list(keys)
        self.key_index = key_index if 0 <= key_index < len(self.keys) else 0
        self.delay = delay
        self.timeout = timeout
        self.max_retries = max_retries
        self.rotate = rotate
        self.transport = transport or default_transport
        self.sleep = sleep or time.sleep
        self._log = logger
        self._last_request_at = 0.0

    # ------------------------------------------------------------ 内部

    def _build_url(self, path: str, params: dict,
                   key_index: int) -> tuple[str, str]:
        q = dict(params)
        q["appid"] = self.keys[key_index]
        url = f"{BASE_URL}/{path}?{urllib.parse.urlencode(q)}"
        q["appid"] = "***"
        display = f"{BASE_URL}/{path}?{urllib.parse.urlencode(q)}"
        return url, display

    def _rate_wait(self) -> None:
        if self.delay <= 0 or not self._last_request_at:
            return
        remain = self.delay - (time.monotonic() - self._last_request_at)
        if remain > 0:
            self.sleep(remain)

    @staticmethod
    def _is_auth_error(status: int, body: str) -> bool:
        if status == 401:
            return True
        return status == 403 and bool(_AUTH_BODY_RE.search(body))

    @staticmethod
    def _is_retryable(status: int, body: str) -> bool:
        if status == 429 or status >= 500:
            return True
        return status == 403 and not Client._is_auth_error(status, body)

    def _safe_body(self, body: str, limit: int = 200) -> str:
        """例外メッセージ用に、鍵を先にマスクしてから切り詰める
        （切り詰め位置が鍵の途中に当たると後段の mask では置換できず断片漏洩する）。"""
        for k in sorted(self.keys, key=len, reverse=True):
            if k:
                body = body.replace(k, "***")
        return body[:limit]

    def _next_key(self) -> bool:
        """ローテ可能なら key_index を進めて True。"""
        if self.rotate and len(self.keys) > 1:
            self.key_index = (self.key_index + 1) % len(self.keys)
            return True
        return False

    # ------------------------------------------------------------ 公開

    def get(self, path: str, params: dict, dry_run: bool = False,
            key_index: int | None = None) -> RawResponse:
        """GET して RawResponse を返す。dry_run では通信しない。

        key_index を明示した場合（probe 等）はその鍵に固定し、ローテしない。
        """
        if key_index is not None and not 0 <= key_index < len(self.keys):
            raise ApiError(
                f"key_index {key_index} は範囲外（鍵数 {len(self.keys)}）")
        ki = self.key_index if key_index is None else key_index
        pinned = key_index is not None
        if dry_run:
            _url, display = self._build_url(path, params, ki)
            return RawResponse(status=0, text="", display_url=display,
                               key_index=ki)

        # ローテ有効かつ複数鍵なら、最低でも全鍵を一巡するまで試行する
        max_attempts = self.max_retries + 1
        if not pinned and self.rotate and len(self.keys) > 1:
            max_attempts = max(max_attempts, len(self.keys))

        attempts = 0
        last_body = ""
        while True:
            self._rate_wait()
            url, display = self._build_url(path, params, ki)
            attempts += 1
            content_type = ""
            try:
                res = self.transport(url, self.timeout)
                status, body_b = res[0], res[1]
                if len(res) > 2:
                    content_type = res[2]
                last_body = body_b.decode("utf-8", "replace") if isinstance(
                    body_b, bytes) else str(body_b)
            except OSError as e:
                status, last_body = 0, str(e)
            self._last_request_at = time.monotonic()

            if status == 200:
                return RawResponse(status=200, text=last_body,
                                   display_url=display, key_index=ki,
                                   content_type=content_type)

            if self._is_auth_error(status, last_body):
                if (not pinned and _FORBIDDEN_RE.search(last_body)
                        and attempts < len(self.keys) and self._next_key()):
                    ki = self.key_index
                    continue  # 間隔は次ループ冒頭の _rate_wait が守る
                raise AuthError(f"HTTP {status}: 認証/権限エラー。Client ID が無効か、"
                                "利用制限を超えている可能性があります"
                                f"（鍵 index={ki}）: {self._safe_body(last_body)}")

            retryable = self._is_retryable(status, last_body) or status == 0
            if retryable and attempts < max_attempts:
                if not pinned:
                    self._next_key()
                    ki = self.key_index
                if self._log:
                    self._log.debug(
                        "retry %d/%d (key_index=%d, status=%s)",
                        attempts, max_attempts - 1, ki, status or "network")
                # 指数バックオフ（60秒でキャップ）。backoff >= delay なので
                # 次ループ冒頭の _rate_wait は事実上 0 秒（二重待ちにならない）
                self.sleep(min(max(1.0, self.delay) * (2 ** (attempts - 1)), 60.0))
                continue
            if retryable:
                raise TemporaryFailure(
                    f"HTTP {status or 'network'}: リトライ上限"
                    f"（試行{attempts}回 / 鍵{len(self.keys)}本）: {self._safe_body(last_body)}",
                    status=status)
            raise ApiError(f"HTTP {status}: {self._safe_body(last_body)}",
                           status=status, body=last_body)


# ================================================================
# 共通実行器
# ================================================================

def _check_cap(params: dict, pag: Pagination,
               warnings: list[str], *, paged: bool) -> str | None:
    """start+size が API 上限を超える指定を clamp し、警告を残す。

    paged=True（--page-all 経路）では start/size を必ず注入する。
    paged=False の単発呼び出しでは、ユーザーが start/size のどちらも
    指定していない限りパラメータを触らない（type=up で offset が無効な
    API へ無断で offset=0 を載せないため）。
    戻り値: 致命的な指定誤りのエラーメッセージ（呼び出し側で exit 2 化）。
    """
    try:
        start = int(params.get(pag.start_param) or pag.start_origin)
    except (TypeError, ValueError):
        return f"{pag.start_param} は整数が必要です（{params.get(pag.start_param)}）"
    size_s = params.get(pag.size_param)
    if start < pag.start_origin:
        return (f"{pag.start_param} は {pag.start_origin} 以上が必要です"
                f"（{pag.start_param}={start}）")
    if paged:
        params[pag.start_param] = str(start)
    elif size_s is None:
        if pag.start_param not in params:
            return None
        # 単発で start のみ指定: size は注入せず、API 既定件数で上限検証だけ行う
        if pag.max_total and start + pag.default_size > pag.max_total:
            return (f"{pag.start_param}={start} は合計上限 {pag.max_total}"
                    f"（API 既定 {pag.default_size}件）を超えます"
                    f"（--{pag.size_param} を小さく指定すれば取得可能です）")
        return None
    if size_s is None:
        size = pag.max_size
    else:
        try:
            size = int(size_s)
        except (TypeError, ValueError):
            return f"{pag.size_param} は整数が必要です（{size_s}）"
        if size <= 0:
            return f"{pag.size_param} は 1 以上が必要です"
        if size > pag.max_size:
            warnings.append(
                f"{pag.size_param}={size} は上限 {pag.max_size} に clamp しました")
            size = pag.max_size
            params[pag.size_param] = str(size)
    # 公式制約: start+size <= max_total（search 実測: 999+2 は 400、999+1 は OK）
    if pag.max_total and start + size > pag.max_total:
        size = pag.max_total - start
        if size <= 0:
            return (f"{pag.start_param}={start} は合計上限 "
                    f"{pag.max_total} を超えています")
        warnings.append(
            f"{pag.start_param}+{pag.size_param} の合計上限 {pag.max_total} を超えるため "
            f"{pag.size_param}={size} に clamp しました")
        params[pag.size_param] = str(size)
    return None


def secrets_for(client: Client, params: dict) -> list[str]:
    """マスク対象の秘密値: 登録済みの全鍵 + --param で来た appid。"""
    secrets = list(client.keys)
    if params.get("appid") and params["appid"] not in secrets:
        secrets.append(params["appid"])
    return secrets


def warn_param_overrides(params: dict, warnings: list) -> None:
    """--param で渡されても client が上書きするキーを警告する。"""
    if "appid" in params:
        warnings.append("--param appid は .env / --appid の鍵で上書きされます")


def safe_params(params: dict) -> dict:
    """dry-run の data エコー用。appid 値だけはマスクする
    （--param appid=X で渡された鍵が JSON 出力へ平文で出るのを防ぐ）。"""
    return {k: ("***" if k == "appid" else v) for k, v in params.items()}


def save_raw(r: CliResult, path: str, text: str,
             secrets: list[str] | None = None) -> None:
    """--save: 生レスポンスをマスクして保存する。失敗は警告に変換し
    出力は続行する（存在しない dir・書込不可パスで取得済みデータを失わない）。"""
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(mask_text(text, secrets or []))
        r.artifacts.append(path)
    except OSError as e:
        r.warnings.append(f"--save 失敗（{path}）: {e}")


def run_paged_list(args, client: Client, cmd: CommandSpec,
                   extract: Callable[[dict], tuple[list, int | None]],
                   print_items: Callable[[list], None],
                   pre_adjust: Callable[[dict, Any, list], bool] | None = None
                   ) -> CliResult:
    """list 系 API コマンドの共通実行。extract は parsed dict から
    (items, total) を返す。print_items は text 表示を print する。
    pre_adjust(params, args, warnings) -> bool でコマンド固有の正規化を挟める。
    True を返すとページングを無効化する（type=up 等）。"""
    r = CliResult(command=cmd.name)
    warnings: list[str] = []
    params = args_to_params(args)
    warn_param_overrides(params, warnings)
    # pre_adjust(params, args, warnings) -> True でページング無効化を要求できる
    disable_paging = (bool(pre_adjust(params, args, warnings))
                      if pre_adjust else False)

    pag = cmd.pagination
    want_all = bool(args.page_all or args.max_results) and not disable_paging

    # 件数・上限系の不正値は usage エラー（無限ループ防止を含む）
    usage_err = None
    if args.max_results is not None and args.max_results <= 0:
        usage_err = "--max-results は 1 以上が必要です"
    elif pag:
        usage_err = _check_cap(params, pag, warnings,
                               paged=bool(want_all))
    if usage_err:
        r.warnings.extend(warnings)
        r.errors.append(error_dict("usage", usage_err))
        r.exit_code = ExitCode.USAGE
        r.ok = False
        return r

    if args.dry_run:
        if pag and want_all:
            # 実行経路と同じく size を注入して実 URL と一致させる
            size = int(params.get(pag.size_param) or pag.max_size)
            params[pag.size_param] = str(size)
        resp = client.get(cmd.endpoint, params, dry_run=True)
        r.data = {"url": resp.display_url, "params": safe_params(params)}
        r.warnings.extend(warnings)
        r.summary = f"dry-run: {resp.display_url}"
        print(f"[dry-run] {resp.display_url}")
        return r

    items: list[dict] = []
    total: int | None = None
    pages = 0
    raw_text = ""
    last_display = ""

    if pag is None or not want_all:
        try:
            resp = client.get(cmd.endpoint, params)
        except (TemporaryFailure, ApiError) as e:
            # 警告（clamp 等）を捨てずにエラーへ変換
            r.warnings.extend(warnings)
            temp = isinstance(e, TemporaryFailure)
            r.errors.append(error_dict(
                "temporary" if temp else "api_error", str(e), retryable=temp))
            r.exit_code = (ExitCode.TEMPORARY if temp
                           else ExitCode.UNEXPECTED)
            r.ok = False
            return r
        raw_text, last_display = resp.text, resp.display_url
        parsed = parse_response(resp.text, resp.content_type)
        if parsed.get("error"):
            r.errors.append(error_dict("api_error", str(parsed["error"])))
            r.exit_code = ExitCode.UNEXPECTED
            r.summary = "APIエラー"
        else:
            items, total = extract(parsed)
            pages = 1
    else:
        start = int(params[pag.start_param])
        size = int(params.get(pag.size_param) or pag.max_size)
        params[pag.size_param] = str(size)
        limit = (args.max_results if args.max_results is not None
                 else pag.max_total or 10**9)
        max_pages = pag.max_pages
        page_items: list = []
        while True:
            # 次ページの実効サイズ: API 上限・--max-results の残数で絞る
            eff = size
            if pag.max_total:
                eff = min(eff, pag.max_total - start)
            eff = min(eff, limit - len(items))
            if eff <= 0:
                break  # 上限到達（最終部分ページまで取得済み）
            params[pag.size_param] = str(eff)
            params[pag.start_param] = str(start)
            try:
                resp = client.get(cmd.endpoint, params)
            except AuthError as e:
                if not items:
                    raise
                # 途中で拒否された: 取得済み分を残して PARTIAL にする
                r.errors.append(error_dict("auth", str(e)))
                r.exit_code = ExitCode.PARTIAL
                r.ok = False
                r.summary = f"{len(items)}件取得後に認証エラー（{pages + 1}ページ目）"
                break
            except (TemporaryFailure, ApiError) as e:
                # 途中の一時失敗/HTTP エラー: 取得済み分を残して PARTIAL にする
                temp = isinstance(e, TemporaryFailure)
                r.errors.append(error_dict(
                    "temporary" if temp else "api_error", str(e),
                    retryable=temp))
                r.exit_code = (
                    ExitCode.PARTIAL if items
                    else ExitCode.TEMPORARY if temp else ExitCode.UNEXPECTED)
                r.ok = False
                r.summary = (f"{len(items)}件取得後に"
                             f"{'リトライ枯渇' if temp else 'APIエラー'}"
                             f"（{pages + 1}ページ目）")
                break
            raw_text, last_display = resp.text, resp.display_url
            parsed = parse_response(resp.text, resp.content_type)
            if parsed.get("error"):
                r.errors.append(error_dict("api_error", str(parsed["error"])))
                # 途中ページの失敗: 部分取得があれば PARTIAL
                r.exit_code = ExitCode.PARTIAL if items else ExitCode.UNEXPECTED
                r.ok = False
                r.summary = f"{len(items)}件取得後にAPIエラー（{pages + 1}ページ目）"
                break
            page_items, page_total = extract(parsed)
            if total is None:
                total = page_total  # 最初に取れた非 None を保持
            items.extend(page_items)
            pages += 1
            start += eff
            # 打ち切り: 短いページ=最終 / 上限到達 / 総件数到達 / max_pages 到達
            if (len(page_items) < eff or len(items) >= limit
                    or (total is not None and len(items) >= total)
                    or pages >= max_pages):
                break
        items = items[:limit]
        # 「まだ続きがある可能性がある」のに max_pages で止まった場合だけ警告
        if (not r.errors and pages >= max_pages and page_items
                and not (total is not None and len(items) >= total)
                and len(items) < limit):
            warnings.append(
                f"max_pages={max_pages} で打ち切り（続きは --start/offset で手動取得）")

    # 警告表示は _emit 側に集約（ここでは CliResult に積むだけ）
    r.warnings.extend(warnings)

    if args.save and raw_text:
        save_raw(r, args.save, raw_text, secrets_for(client, params))

    data: dict[str, Any] = {"total": total,
                            cmd.list_key or "hits": items, "pages": pages,
                            "url": last_display}
    if args.raw:
        data["raw"] = raw_text
    r.data = data

    # 0件判定は --raw と無関係に終了コードへ効かせる。
    # 判定は取得件数主体: total>0 でも items が空なら範囲外指定として no_hit
    no_hit = not r.errors and not items
    if no_hit:
        r.exit_code = ExitCode.NO_HIT
        r.ok = False
        r.summary = "0件"

    if args.raw:
        # text は生出力のみ。json/jsonl は data.raw に入れるので整形行は出さない
        if args.format == "text":
            print(raw_text)
        if not r.summary:
            r.summary = f"{len(items)}件取得（raw）"
    elif items:
        # 途中エラー（PARTIAL）でも取得済み分は表示する。
        # errors があるときは途中失敗の summary を優先する
        if not r.errors:
            r.summary = f"{len(items)}件取得（total={total}）"
        print_items(items)
    return r


# ================================================================
# search
# ================================================================

def _extract_search(parsed: dict):
    hits = parsed.get("hits") or []
    total = parsed.get("totalResultsAvailable")
    return hits, int(total) if total is not None else None


def _print_search(items: list[dict]) -> None:
    for h in items:
        seller = h.get("seller") or {}
        name = str(h.get("name") or "")[:60]
        print(f"{h.get('code')}\t¥{h.get('price')}\t{seller.get('sellerId')}"
              f"\tstock={h.get('inStock')}\t{name}")


def run_search(args, client, cmd, keys) -> CliResult:
    return run_paged_list(args, client, cmd, _extract_search, _print_search)


# ================================================================
# lookup
# ================================================================

def _print_hit(h: dict) -> None:
    store = h.get("Store") or {}
    price = h.get("Price")
    if isinstance(price, dict):
        price = price.get("_value") or price.get("Value")
    print(f"{h.get('Code')}\t¥{price}\t{store.get('Id')}"
          f"\tjan={h.get('JanCode')}\t{str(h.get('Name'))[:60]}")


def _resolve_code(raw: str) -> str | None:
    """itemcode または商品ページURLを itemcode へ。解決不能なら None。"""
    return url_to_itemcode(raw) if "/" in raw else raw


def run_lookup(args, client, cmd, keys) -> CliResult:
    r = CliResult(command=cmd.name)
    base_params = args_to_params(args)
    warn_param_overrides(base_params, r.warnings)

    if args.dry_run:
        urls = []
        for raw in args.itemcode:
            code = _resolve_code(raw)
            if not code:
                r.warnings.append(f"URL→itemcode 変換失敗: {raw}")
                continue
            resp = client.get(cmd.endpoint, {**base_params, "itemcode": code},
                              dry_run=True)
            urls.append(resp.display_url)
            print(f"[dry-run] {resp.display_url}")
        r.data = {"urls": urls}
        r.summary = f"dry-run: {len(urls)}件"
        if not urls:
            # 本番と揃える: 解決できた itemcode が0件なら NO_HIT
            r.exit_code = ExitCode.NO_HIT
            r.ok = False
        return r

    hits: list[dict] = []
    failures: list[str] = []
    raw_last = ""
    last_display = ""
    sent = 0
    items_iter = iter(args.itemcode)
    for raw in items_iter:
        code = _resolve_code(raw)
        if not code:
            failures.append(raw)
            r.warnings.append(f"URL→itemcode 変換失敗: {raw}")
            continue
        try:
            resp = client.get(cmd.endpoint, {**base_params, "itemcode": code})
            sent += 1
        except AuthError as e:
            if not hits:
                raise  # 認証系は即死（他のコードも同じ結果になるため）
            # 途中まで取れていた鍵が拒否された: 取得済みを残して打ち切る
            failures.append(code)
            for rest in items_iter:
                failures.append(_resolve_code(rest) or rest)
            r.errors.append(error_dict("auth", f"{code}: {e}"))
            break
        except TemporaryFailure as e:
            # 全鍵枯渇相当: 残りも同じ失敗になるので残件をまとめて失敗化
            failures.append(code)
            for rest in items_iter:
                failures.append(_resolve_code(rest) or rest)
            r.errors.append(error_dict("temporary", f"{code}: {e}",
                                       retryable=True))
            break
        except ApiError as e:
            # 取得済み hits を捨てないため失敗だけ積んで先へ進む
            failures.append(code)
            r.errors.append(error_dict("api_error", f"{code}: {e}"))
            continue
        raw_last = resp.text
        last_display = resp.display_url
        parsed = parse_response(resp.text, resp.content_type)
        if parsed.get("error"):
            failures.append(code)
            r.errors.append(error_dict("api_error", f"{code}: {parsed['error']}"))
            continue
        page_hits = v1_resultset_hits(parsed)
        if not page_hits:
            failures.append(code)
            r.warnings.append(f"no_hit: {code}")
            continue
        hits.extend(page_hits)

    if args.save and raw_last:
        save_raw(r, args.save, raw_last, secrets_for(client, base_params))

    r.data = {"total": len(hits), "hits": hits,
              "requests": sent,  # 実際に送信したリクエスト数
              "requested": len(args.itemcode),
              "url": last_display or ""}
    if args.raw:
        # text は生出力のみ。json/jsonl は data.raw に入れ、整形行は出さない
        r.data["raw"] = raw_last
        if args.format == "text":
            print(raw_last)
    else:
        for h in hits:
            _print_hit(h)

    if not hits:
        if not r.errors:
            r.exit_code = ExitCode.NO_HIT
        elif all(e.get("retryable") for e in r.errors):
            r.exit_code = ExitCode.TEMPORARY  # 全件が一時的失敗（全鍵枯渇等）
        else:
            r.exit_code = ExitCode.UNEXPECTED
        r.ok = False
        r.summary = "0件"
    elif failures:
        r.exit_code = ExitCode.PARTIAL
        r.ok = False
        r.summary = f"{len(hits)}件取得・{len(failures)}件失敗"
    else:
        r.summary = f"{len(hits)}件取得"
    return r


# ================================================================
# category
# ================================================================

def run_category(args, client, cmd, keys) -> CliResult:
    r = CliResult(command=cmd.name)
    params = args_to_params(args)
    warn_param_overrides(params, r.warnings)
    if args.max_results is not None and args.max_results <= 0:
        r.errors.append(error_dict(
            "usage", "--max-results は 1 以上が必要です"))
        r.exit_code = ExitCode.USAGE
        r.ok = False
        return r

    if args.dry_run:
        resp = client.get(cmd.endpoint, params, dry_run=True)
        r.data = {"url": resp.display_url, "params": safe_params(params)}
        r.summary = f"dry-run: {resp.display_url}"
        print(f"[dry-run] {resp.display_url}")
        return r

    try:
        resp = client.get(cmd.endpoint, params)
    except (TemporaryFailure, ApiError) as e:
        temp = isinstance(e, TemporaryFailure)
        r.errors.append(error_dict(
            "temporary" if temp else "api_error", str(e), retryable=temp))
        r.exit_code = ExitCode.TEMPORARY if temp else ExitCode.UNEXPECTED
        r.ok = False
        return r
    parsed = parse_response(resp.text, resp.content_type)

    if args.save:
        save_raw(r, args.save, resp.text, secrets_for(client, params))

    if parsed.get("error"):
        if args.raw:
            # --raw は本文を見せる契約なので、エラー本文も失わない
            r.data = {"raw": resp.text, "url": resp.display_url}
            if args.format == "text":
                print(resp.text)
        r.errors.append(error_dict("api_error", str(parsed["error"])))
        r.exit_code = ExitCode.UNEXPECTED
        r.ok = False
        r.summary = "APIエラー"
        return r

    hits = v1_resultset_hits(parsed)
    total = v1_total(parsed)
    if total is None:
        total = len(hits)  # 総件数が無い応答（数値キー直下形式）のフォールバック
    data: dict = {"total": total, "categories": hits,
                  "pages": 1,
                  "url": resp.display_url}
    if args.raw:
        data["raw"] = resp.text
    r.data = data

    # raw 出力は 0件判定より先（run_paged_list と同じ順序）
    if args.raw:
        # text は生出力のみ。json/jsonl は data.raw に入れる
        if args.format == "text":
            print(resp.text)
    elif hits:
        for h in hits:
            cats = h.get("Categories") or {}
            cur = cats.get("Current") or {}
            title = cur.get("Title")
            if isinstance(title, dict):
                title = title.get("Medium") or title.get("Short")
            children = cats.get("Children")
            n_children = 0
            if isinstance(children, dict):
                child = children.get("_child")
                if isinstance(child, list):
                    n_children = len(child)
                else:
                    n_children = len(
                        [k for k in children if k.lstrip("-").isdigit()])
            print(f"{cur.get('Id')}\t{title}\tchildren={n_children}")
    if not hits:
        r.exit_code = ExitCode.NO_HIT
        r.ok = False
        r.summary = "0件"
        return r
    r.summary = f"category_id={params.get('category_id')} 取得"
    return r


# ================================================================
# trend-ranking
# ================================================================

_ROOT_TREND = "high_rating_trend_ranking"


def _extract_trend(parsed: dict):
    root = parsed.get(_ROOT_TREND) or {}
    meta = root.get("meta") or {}
    items = root.get("ranking_data") or []
    total = meta.get("total_results_available")
    return items, int(total) if total is not None else None


def _print_trend(items: list[dict]) -> None:
    for h in items:
        info = h.get("item_information") or {}
        print(f"{h.get('rank')}\t¥{info.get('regular_price')}"
              f"\t{info.get('code')}\t{str(info.get('name'))[:60]}")


def run_trend_ranking(args, client, cmd, keys) -> CliResult:
    return run_paged_list(args, client, cmd, _extract_trend, _print_trend)


# ================================================================
# query-ranking
# ================================================================

_ROOT_QUERY = "keyword_ranking"


def _extract_query(parsed: dict):
    root = parsed.get(_ROOT_QUERY) or {}
    meta = root.get("meta") or {}
    items = root.get("ranking_data") or []
    total = meta.get("total_results_available")
    return items, int(total) if total is not None else None


def _print_query(items: list[dict]) -> None:
    for h in items:
        print(f"{h.get('rank')}\t{h.get('score')}\t{h.get('vector')}"
              f"\t{h.get('query')}")


def _pre_adjust_query(params: dict, args, warnings: list) -> bool:
    """type=up では hits/offset が無効なので警告して落とす。
    戻り値 True で共通側へページング無効化を要求する（args は読み取り専用）。"""
    if params.get("type") != "up":
        return False
    dropped = [k for k in ("hits", "offset") if k in params]
    for k in dropped:
        params.pop(k)
    if dropped:
        warnings.append(
            f"type=up では {', '.join(dropped)} は無効のため除外しました")
    if args.page_all or args.max_results:
        warnings.append("type=up では --page-all/--max-results は無効です")
    return True  # type=up は常に単発（ページング対象外）


def run_query_ranking(args, client, cmd, keys) -> CliResult:
    return run_paged_list(args, client, cmd, _extract_query, _print_query,
                          pre_adjust=_pre_adjust_query)


# ================================================================
# keys
# ================================================================

# probe は軽量なカテゴリルート取得を使う（spec テーブルを正本として参照）
_PROBE_ENDPOINT = COMMANDS["category"].endpoint
_PROBE_PARAMS = {"category_id": "1"}


def run_keys(args, client, cmd, keys: list[str]) -> CliResult:
    r = CliResult(command="keys")
    if not args.probe:
        print(f"{len(keys)} keys")
        r.data = {"count": len(keys)}
        r.summary = f"{len(keys)} keys"
        return r

    if not keys:
        r.data = {"count": 0, "probe": []}
        r.errors.append(error_dict(
            "no_appid", "probe には .env の appid が必要です"))
        r.exit_code = ExitCode.AUTH
        r.ok = False
        r.summary = "probe: 鍵なし"
        return r

    if args.dry_run:
        probe = []
        for i in range(len(keys)):
            resp = client.get(_PROBE_ENDPOINT, _PROBE_PARAMS,
                              dry_run=True, key_index=i)
            probe.append({"index": i, "url": resp.display_url,
                          "status": "dry-run"})
            print(f"[dry-run] key[{i}]: {resp.display_url}")
        r.data = {"count": len(keys), "probe": probe}
        r.summary = f"dry-run: {len(keys)}鍵分の URL"
        return r

    probe = []
    for i, _key in enumerate(keys):
        ok = False
        detail = ""
        try:
            client.get(_PROBE_ENDPOINT, _PROBE_PARAMS, key_index=i)
            ok = True  # 非200は例外化するので、到達すれば成功
        except AuthError as e:
            detail = f"auth: {e}"
        except (TemporaryFailure, ApiError) as e:
            detail = str(e)[:120]
        probe.append({"index": i, "ok": ok, "detail": detail})
        if not ok:
            r.errors.append(error_dict(
                "probe_ng", f"key[{i}]: {detail or '応答なし'}",
                retryable=not detail.startswith("auth:")))
        print(f"key[{i}]: {'ok' if ok else 'NG'} {detail}")
    r.data = {"count": len(keys), "probe": probe}
    n_ok = sum(1 for p in probe if p["ok"])
    n_auth = sum(1 for p in probe
                 if not p["ok"] and p["detail"].startswith("auth:"))
    n_fail = len(keys) - n_ok
    r.summary = f"probe: {n_ok}/{len(keys)} 鍵が応答"
    if n_ok == 0:
        # 全滅の原因で終了コードを分ける（契約: auth=3・一時的=4）
        if n_auth == n_fail:
            r.exit_code = ExitCode.AUTH
        elif n_auth == 0:
            r.exit_code = ExitCode.TEMPORARY
        else:
            r.exit_code = ExitCode.UNEXPECTED
    elif n_fail:
        r.exit_code = ExitCode.PARTIAL  # 一部の鍵が NG
    if r.exit_code:
        r.ok = False
    return r


# ================================================================
# メタ
# ================================================================

def run_commands(args, client, cmd, keys) -> CliResult:
    r = CliResult(command="commands")
    data = {name: {"endpoint": c.endpoint, "summary": c.summary,
                   "needs_key": c.needs_key}
            for name, c in COMMANDS.items()}
    r.data = {"commands": data}
    for name, c in COMMANDS.items():
        print(f"{name}\t{c.summary}")
    r.summary = f"{len(data)} commands"
    return r


def run_schema(args, client, cmd, keys) -> CliResult:
    r = CliResult(command="schema")
    r.data = schema()
    print(f"{len(r.data['commands'])} commands in schema")
    r.summary = "schema"
    return r


# ================================================================
# ディスパッチ表
# ================================================================

RUNNERS = {
    "search": run_search,
    "lookup": run_lookup,
    "category": run_category,
    "trend-ranking": run_trend_ranking,
    "query-ranking": run_query_ranking,
    "keys": run_keys,
    "commands": run_commands,
    "schema": run_schema,
}


# ================================================================
# エントリポイント
# ================================================================

# .env の探索基準
HERE = os.path.dirname(os.path.abspath(__file__))


def _reconfigure_utf8() -> None:
    """Windows の既定 cp932 で日本語出力が落ちないよう UTF-8 へ寄せる。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def load_keys(env_path: str) -> tuple[list[str], list[str]]:
    """(keys, warnings) を返す。1行1 appid。YAHOO_APPID=xxx / APPID=xxx
    形式（大小無視）は値側を使う。他の環境変数風の行は appid ではないので
    警告付きで無視する（誤鍵混入で間欠的な 403 を防ぐ）。"""
    if not os.path.exists(env_path):
        return [], []
    keys: list[str] = []
    warnings: list[str] = []
    with open(env_path, encoding="utf-8-sig") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            head = line.split("=", 1)[0]
            if "=" in line and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", head):
                if re.fullmatch(r"(?i)(yahoo_)?appid\d*", head):
                    value = line.split("=", 1)[1].strip()
                    if value:
                        keys.append(value)
                else:
                    warnings.append(
                        f".env: appid ではない変数行を無視: {head}=..."
                        "（生の鍵なら KEY= を付けず1行に書いてください）")
            else:
                keys.append(line)
    return keys, warnings


def _emit(result: CliResult, fmt: str, secrets: list[str],
          quiet: bool = False) -> None:
    # 先にマスクしてからトリミングしないと、200,000文字境界で
    # appid の途中切断が残りうる（mask 後に truncate される順序を保証）
    if secrets and result.captured_stdout:
        result.captured_stdout = mask_text(result.captured_stdout, secrets)
    if fmt == "json":
        doc = mask_obj(result_to_dict(result), secrets)
        print(json.dumps(doc, ensure_ascii=False))
    elif fmt == "jsonl":
        data = result.data or {}
        items = None
        list_key = None
        if result.command in COMMANDS:
            list_key = COMMANDS[result.command].list_key
        if isinstance(data, dict):
            # data 内のリストキーは spec.list_key が正本（全コマンド定義済み）
            if list_key and isinstance(data.get(list_key), list):
                items = data[list_key]
        if not data:
            items = []
        elif items is None:
            items = [data]
        for item in items:
            print(mask_text(json.dumps(item, ensure_ascii=False), secrets))
    else:
        out = mask_text(result.captured_stdout, secrets)
        if out:
            print(out, end="" if out.endswith("\n") else "\n")
    # stdout が明細専用の text/jsonl は warnings/errors を stderr へ
    # （json は CliResult 自体に入るので除外。--quiet で警告は抑制するが
    #  errors は無言終了防止のため残す）
    if fmt in ("text", "jsonl"):
        if not quiet:
            for w in result.warnings:
                print(f"[warn] {mask_text(w, secrets)}", file=sys.stderr)
        for e in result.errors:
            print(f"[error] {e.get('code')}: "
                  f"{mask_text(str(e.get('message')), secrets)}",
                  file=sys.stderr)


def _resolve_keys(args, env_path: str | None) -> tuple[list[str], list[str]]:
    """優先順は --appid > 環境変数 YAHOO_APPID > .env。

    env_path を明示した呼び出し（テスト等）では環境変数を見ない。
    """
    env_key = os.environ.get("YAHOO_APPID", "").strip()
    if env_path is None and env_key:
        keys, env_warnings = [env_key], []
    else:
        keys, env_warnings = load_keys(env_path or os.path.join(HERE, ".env"))
    if getattr(args, "appid", None):
        # 明示指定はその1鍵に固定（.env キーへのローテで別鍵に切り替わらない）
        return [args.appid], env_warnings
    return keys, env_warnings


def _error_result(command: str, code: int, err: dict) -> CliResult:
    r = CliResult(command=command or "", ok=False, exit_code=code)
    r.errors.append(err)
    return r


def _detect_format(argv: list[str] | None) -> str:
    """parse_args 失敗時用に argv から --format 値だけを拾う。"""
    args = sys.argv[1:] if argv is None else argv
    for i, a in enumerate(args):
        if a == "--format" and i + 1 < len(args):
            return args[i + 1]
        if a.startswith("--format="):
            return a.split("=", 1)[1]
    return "text"


def dispatch(args, client, keys: list[str]) -> CliResult:
    cmd = COMMANDS[args.command]
    runner = RUNNERS[args.command]
    try:
        return runner(args, client, cmd, keys)
    except UsageError as e:
        # --param 形式違反など、実行直前に検出した引数エラー
        r = _error_result(args.command, ExitCode.USAGE,
                          error_dict("usage", str(e)))
        return r


def main(argv: list[str] | None = None, *, env_path: str | None = None,
         transport=None, sleep=None) -> int:
    _reconfigure_utf8()

    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as e:
        # --format json 指定時は引数エラーも CliResult で返す
        code = e.code if isinstance(e.code, int) else ExitCode.USAGE
        fmt = _detect_format(argv)
        if fmt in ("json", "jsonl") and code != 0:
            r = _error_result("", ExitCode.USAGE,
                              error_dict("usage", "引数エラー")).finish()
            r.started_at = r.finished_at = time.time()
            _emit(r, fmt, [])
            return code
        raise

    logging.basicConfig(
        level=getattr(logging, args.log_level, logging.INFO),
        format="%(levelname)s %(message)s", stream=sys.stderr, force=True)
    if args.quiet:
        log.setLevel(logging.CRITICAL)

    if not args.command:
        if args.format in ("json", "jsonl"):
            r = _error_result("", ExitCode.USAGE,
                              error_dict("usage",
                                         "コマンドを指定してください")).finish()
            r.started_at = r.finished_at = time.time()
            _emit(r, args.format, [])
        else:
            parser.print_help()
        return ExitCode.USAGE

    cmd = COMMANDS[args.command]
    keys, env_warnings = _resolve_keys(args, env_path)
    if cmd.needs_key and not keys:
        # 絶対パス（ユーザー名を含みうる）は出力へ出さずファイル名のみ
        r = _error_result(args.command, ExitCode.AUTH,
                          error_dict(
                              "no_appid",
                              "Client ID がありません。環境変数 YAHOO_APPID か "
                              ".env に設定してください")).finish()
        r.started_at = r.finished_at = time.time()
        _emit(r, args.format, [])
        return r.exit_code

    client = Client(
        keys=keys or ["***"], key_index=args.key_index,
        delay=args.delay, timeout=args.timeout,
        max_retries=args.max_retries, rotate=args.rotate_keys,
        transport=transport, sleep=sleep, logger=log)

    secrets = list(keys)
    if getattr(args, "appid", None) and args.appid not in secrets:
        secrets.append(args.appid)

    if keys and not 0 <= args.key_index < len(keys):
        key_index_warning = (f"--key-index {args.key_index} は鍵数 {len(keys)} を"
                             "超えるため index 0 を使用")
    else:
        key_index_warning = ""

    started_at = time.time()
    result = CliResult(command=args.command)
    result.started_at = started_at
    buf = io.StringIO()
    try:
        with redirect_stdout(buf):
            result = dispatch(args, client, keys)
            if not result.started_at:
                result.started_at = started_at
    except AuthError as e:
        result.errors.append(error_dict("auth", str(e)))
        result.exit_code = ExitCode.AUTH
    except TemporaryFailure as e:
        result.errors.append(error_dict("temporary", str(e), retryable=True))
        result.exit_code = ExitCode.TEMPORARY
    except ApiError as e:
        result.errors.append(error_dict("api", str(e)))
        result.exit_code = ExitCode.UNEXPECTED
    except KeyboardInterrupt:
        result.errors.append(error_dict("interrupted", "中断"))
        result.exit_code = 130  # 慣例の SIGINT 終了コード
    except Exception as e:  # noqa: BLE001
        log.debug("unhandled", exc_info=True)
        result.errors.append(error_dict("unexpected", f"{type(e).__name__}: {e}"))
        result.exit_code = ExitCode.UNEXPECTED
    finally:
        result.captured_stdout = buf.getvalue()

    if cmd.pagination is None and (args.page_all or args.max_results):
        result.warnings.append(
            "--page-all/--max-results はこのコマンドでは無効です")
    # .env の変数行スキップ等の警告を最終 result へ合流
    for w in env_warnings:
        if w not in result.warnings:
            result.warnings.insert(0, w)
    if key_index_warning and key_index_warning not in result.warnings:
        result.warnings.insert(0, key_index_warning)
    result.finish()
    if args.fail_on_warning and result.warnings and result.exit_code == 0:
        result.exit_code = ExitCode.PARTIAL
        result.ok = False

    _emit(result, args.format, secrets, quiet=args.quiet)
    return result.exit_code


if __name__ == "__main__":
    sys.exit(main())
