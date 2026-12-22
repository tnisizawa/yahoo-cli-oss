"""yahoo_cli.py エンドツーエンド: CliResult 契約・終了コード・フォーマット。"""
import io
import json
import os
import pathlib
import sys
from contextlib import redirect_stdout

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import yahoo_cli

HERE = os.path.dirname(os.path.abspath(__file__))
ENV_FIXTURE = os.path.join(HERE, "fixture.env")  # コミット済みフィクスチャを読むだけ

MISSING_ENV = os.path.join(HERE, "no-such.env")

SEARCH_BODY = json.dumps({
    "totalResultsAvailable": 2,
    "totalResultsReturned": 2,
    "firstResultsPosition": 1,
    "hits": [
        {"code": "s_1", "name": "商品1", "janCode": "4901",
         "price": 100, "seller": {"sellerId": "s"}},
        {"code": "s_2", "name": "商品2", "janCode": "4902",
         "price": 200, "seller": {"sellerId": "s"}},
    ],
}, ensure_ascii=False).encode()

LOOKUP_BODY = json.dumps({
    "ResultSet": {
        "totalResultsReturned": 1,
        "0": {"Result": {
            "0": {
                "Code": "abc_1", "Name": "商品A", "JanCode": "4901234567890",
                "Price": {"_value": "1000"}, "Store": {"Id": "abc"},
            },
            "ItemCode": {"0": {"Code": "abc_1"}, "_container": "Codes"},
            "_container": "Results",
        }},
    },
}, ensure_ascii=False).encode()

CATEGORY_BODY = json.dumps({
    "ResultSet": {
        "totalResultsAvailable": "1",
        "0": {"Result": {
            "Categories": {"Current": {"Id": "1", "Title": {"Medium": "全カテゴリ"}},
                           "Children": {"_child": []}},
        }},
    },
}).encode()


def run_cli(argv, responses=(), env_path=ENV_FIXTURE):
    """main() を stub transport 付きで呼び、(exit_code, stdout_text, captured_urls) を返す。"""
    responses = list(responses)
    calls = []

    def transport(url, timeout):
        calls.append(url)
        if responses:
            return responses.pop(0)
        return (200, b"{}")

    buf = io.StringIO()
    with redirect_stdout(buf):
        code = yahoo_cli.main(argv, env_path=env_path, transport=transport,
                              sleep=lambda s: None)
    return code, buf.getvalue(), calls


def test_keys_jsonは契約キーを持つ():
    code, out, _ = run_cli(["--format", "json", "keys"])
    assert code == 0
    doc = json.loads(out)
    for k in ("contract_version", "ok", "command", "exit_code", "data",
              "errors", "warnings", "summary"):
        assert k in doc, k
    assert doc["ok"] is True
    assert doc["data"]["count"] == 3


def test_keys_textは本数を表示():
    code, out, _ = run_cli(["keys"], env_path=ENV_FIXTURE)
    assert code == 0
    assert "3" in out


def test_メタコマンドはenv無しで動く():
    code, out, _ = run_cli(["--format", "json", "commands"], env_path=MISSING_ENV)
    assert code == 0
    doc = json.loads(out)
    assert doc["ok"] is True
    assert "search" in doc["data"]["commands"]


def test_schemaはenv無しで動く():
    code, out, _ = run_cli(["--format", "json", "schema"], env_path=MISSING_ENV)
    assert code == 0
    assert "search" in json.loads(out)["data"]["commands"]


def test_env不在でapiコマンドはexit3():
    code, out, _ = run_cli(["--format", "json", "search", "--query", "x"],
                           env_path=MISSING_ENV)
    assert code == 3
    assert json.loads(out)["ok"] is False


def test_search_janのjson契約():
    code, out, calls = run_cli(
        ["--format", "json", "search", "--jan", "4905524535815"],
        responses=[(200, SEARCH_BODY)])
    assert code == 0
    doc = json.loads(out)
    assert doc["data"]["total"] == 2
    assert doc["data"]["hits"][0]["code"] == "s_1"
    assert "jan_code=4905524535815" in calls[0]


def test_searchのjsonlは1件1行():
    code, out, _ = run_cli(["--format", "jsonl", "search", "--query", "x"],
                           responses=[(200, SEARCH_BODY)])
    assert code == 0
    lines = [l for l in out.strip().splitlines() if l.strip()]
    assert len(lines) == 2
    assert json.loads(lines[0])["code"] == "s_1"


def test_lookup_urlからitemcodeへ変換():
    code, out, calls = run_cli(
        ["--format", "json", "lookup",
         "https://store.shopping.yahoo.co.jp/abc/1.html"],
        responses=[(200, LOOKUP_BODY)])
    assert code == 0
    assert "itemcode=abc_1" in calls[0]
    doc = json.loads(out)
    assert doc["data"]["hits"][0]["Code"] == "abc_1"


def test_lookup_複数codeは複数リクエスト():
    code, out, calls = run_cli(
        ["--format", "json", "lookup", "a_1", "b_2"],
        responses=[(200, LOOKUP_BODY), (200, LOOKUP_BODY)])
    assert code == 0
    assert len(calls) == 2
    assert "itemcode=a_1" in calls[0] and "itemcode=b_2" in calls[1]


def test_no_hitはexit6():
    body = json.dumps({"totalResultsAvailable": 0, "hits": []}).encode()
    code, out, _ = run_cli(["--format", "json", "search", "--query", "zzz"],
                           responses=[(200, body)])
    assert code == 6
    assert json.loads(out)["ok"] is False


def test_dry_runはapiを叩かない():
    code, out, calls = run_cli(
        ["--format", "json", "--dry-run", "search", "--query", "nike"])
    assert code == 0
    assert calls == []
    doc = json.loads(out)
    assert "TESTKEY" not in out  # appid 露出なし
    assert "appid=" in doc["data"]["url"]


def test_json出力にappidを露出しない():
    code, out, _ = run_cli(
        ["--format", "json", "search", "--query", "x"],
        responses=[(200, SEARCH_BODY)])
    assert "TESTKEY1" not in out
    assert "TESTKEY2" not in out


def test_raw_textモードは生出力():
    code, out, _ = run_cli(["--raw", "search", "--query", "x"],
                           responses=[(200, SEARCH_BODY)])
    assert code == 0
    assert "商品1" in out


def test_raw_jsonモードはdata_rawに格納():
    code, out, _ = run_cli(["--format", "json", "--raw", "search", "--query", "x"],
                           responses=[(200, SEARCH_BODY)])
    doc = json.loads(out)
    assert doc["data"]["raw"].startswith("{") or "totalResultsAvailable" in doc["data"]["raw"]


def test_引数エラーはexit2():
    with pytest.raises(SystemExit) as e:
        yahoo_cli.main(["search", "--bogus"], env_path=ENV_FIXTURE,
                       transport=lambda u, t: (200, b"{}"), sleep=lambda s: None)
    assert e.value.code == 2


def test_429で全リトライ失敗はexit4():
    # ローテ有効時は全鍵を一巡するまで試行する（3鍵全て 429 で尽きる）
    code, out, _ = run_cli(["--format", "json", "--max-retries", "0",
                            "search", "--query", "x"],
                           responses=[(429, b"")] * 5)
    assert code == 4
    assert json.loads(out)["errors"][0]["retryable"] is True


def test_403認証系はexit3():
    code, out, _ = run_cli(["--format", "json", "search", "--query", "x"],
                           responses=[(403, b"<Error><Message>invalid appid</Message></Error>")])
    assert code == 3


def test_category_json():
    code, out, calls = run_cli(["--format", "json", "category", "1"],
                               responses=[(200, CATEGORY_BODY)])
    assert code == 0
    assert "categorySearch" in calls[0]


def test_query_ranking():
    body = json.dumps({
        "keyword_ranking": {
            "meta": {"total_results_available": 100,
                     "total_results_returned": 3},
            "ranking_data": [{"rank": 1, "query": "test", "score": 10}]}}).encode()
    code, out, calls = run_cli(["--format", "json", "query-ranking", "--hits", "3"],
                               responses=[(200, body)])
    assert code == 0
    assert "V2/queryRanking" in calls[0]
    assert "hits=3" in calls[0]
    doc = json.loads(out)
    assert doc["data"]["hits"][0]["query"] == "test"


def test_trend_ranking():
    body = json.dumps({
        "high_rating_trend_ranking": {
            "meta": {"total_results_available": 1,
                     "total_results_returned": 1},
            "ranking_data": [{"rank": 1,
                              "item_information": {"name": "x", "code": "a_1"}}]}}).encode()
    code, out, calls = run_cli(["--format", "json", "trend-ranking", "--limit", "3"],
                               responses=[(200, body)])
    assert code == 0
    assert "highRatingTrendRanking" in calls[0]
    doc = json.loads(out)
    assert doc["data"]["hits"][0]["rank"] == 1


def test_keys_probeは各鍵の生死を返す():
    code, out, _ = run_cli(
        ["--format", "json", "keys", "--probe"],
        responses=[(200, CATEGORY_BODY),
                   (403, b"<Error><Message>invalid appid</Message></Error>"),
                   (200, CATEGORY_BODY)])
    assert code == 5  # 一部の鍵が NG → PARTIAL
    doc = json.loads(out)
    probe = doc["data"]["probe"]
    assert len(probe) == 3
    assert probe[0]["ok"] is True
    assert probe[1]["ok"] is False
    assert probe[2]["ok"] is True
    assert "TESTKEY" not in out


def test_fail_on_warningでexit5():
    # start+results が API 上限を超える指定は警告（clamp）される
    code, out, _ = run_cli(
        ["--format", "json", "--fail-on-warning",
         "search", "--query", "x", "--start", "999", "--results", "20"],
        responses=[(200, SEARCH_BODY)])
    assert code == 5
    assert json.loads(out)["warnings"]


def test_上限clampは警告付きで成功():
    code, out, calls = run_cli(
        ["--format", "json",
         "search", "--query", "x", "--start", "999", "--results", "20"],
        responses=[(200, SEARCH_BODY)])
    assert code == 0
    doc = json.loads(out)
    assert doc["warnings"]
    # clamp されて start+results <= 1000 で送られる
    assert "results=" in calls[0]


# ------------------------------------------------------------ 回帰テスト

def test_page_all_無指定でも動く_2ページ目はsize分進む():
    # --page-all に --start/--results 無しで KeyError しない
    page1 = json.dumps({"totalResultsAvailable": 4,
                        "hits": [{"code": "a"}, {"code": "b"}]},
                       ensure_ascii=False).encode()
    page2 = json.dumps({"totalResultsAvailable": 4,
                        "hits": [{"code": "c"}, {"code": "d"}]},
                       ensure_ascii=False).encode()
    code, out, calls = run_cli(
        ["--format", "json", "--page-all",
         "search", "--query", "x", "--results", "2"],
        responses=[(200, page1), (200, page2)])
    assert code == 0
    assert len(calls) == 2
    assert "start=3" in calls[1]
    doc = json.loads(out)
    assert len(doc["data"]["hits"]) == 4


def test_page_all_start無指定でも注入される():
    page = json.dumps({"totalResultsAvailable": 2,
                       "hits": [{"code": "a"}]}, ensure_ascii=False).encode()
    code, out, calls = run_cli(
        ["--format", "json", "--page-all", "--max-results", "1",
         "search", "--query", "x"],
        responses=[(200, page)])
    assert code == 0
    assert calls and "start=1" in calls[0]


def test_page_all_短いページで打ち切る():
    # size 未満のページが来たら最終ページとみなす
    page = json.dumps({"totalResultsAvailable": 999,
                       "hits": [{"code": "a"}]}, ensure_ascii=False).encode()
    code, out, calls = run_cli(
        ["--format", "json", "--page-all",
         "search", "--query", "x", "--results", "10"],
        responses=[(200, page)] * 50)
    assert len(calls) == 1  # 1件しか返らない → 打ち切り


def test_probeは429で同一鍵を再試行する():
    # key_index 指定時はローテしない
    code, out, calls = run_cli(
        ["--format", "json", "keys", "--probe"],
        responses=[(429, b""), (200, CATEGORY_BODY)] + [(200, CATEGORY_BODY)] * 5)
    doc = json.loads(out)
    assert doc["data"]["probe"][0]["ok"] is True
    assert "appid=TESTKEY1" in calls[0]
    assert "appid=TESTKEY1" in calls[1]  # K2 へ差し替わらない


def test_引数エラーでもjson契約を返す():
    # --format json + 引数エラー → CliResult exit 2
    buf = io.StringIO()
    with redirect_stdout(buf):
        code = yahoo_cli.main(
            ["--format", "json", "search", "--bogus"],
            env_path=ENV_FIXTURE, transport=lambda u, t: (200, b"{}"),
            sleep=lambda s: None)
    assert code == 2
    doc = json.loads(buf.getvalue())
    assert doc["ok"] is False
    assert doc["exit_code"] == 2


def test_category_raw_textで生出力():
    # category も text+raw で生レスポンス
    code, out, _ = run_cli(["--raw", "category", "1"],
                           responses=[(200, CATEGORY_BODY)])
    assert code == 0
    assert "ResultSet" in out


def test_category_0件はexit6():
    # C27
    body = json.dumps({"ResultSet": {"totalResultsAvailable": "0"}}).encode()
    code, out, _ = run_cli(["--format", "json", "category", "999"],
                           responses=[(200, body)])
    assert code == 6


def test_lookup_dryrunと実行でitemcode解決が一致():
    # 変換失敗URLはdry-runでも警告で飛ばす（全件失敗は本番と同じ NO_HIT=6）
    code, out, calls = run_cli(
        ["--format", "json", "--dry-run", "lookup", "https://unknown.example/x/1"])
    assert code == 6
    assert calls == []
    doc = json.loads(out)
    assert doc["warnings"]
    assert not doc["data"]["urls"]


def test_raw_jsonは整形行をcaptured_stdoutに出さない():
    # raw+json → captured_stdout は空（data.raw に格納）
    code, out, _ = run_cli(["--format", "json", "--raw", "lookup", "a_1"],
                           responses=[(200, LOOKUP_BODY)])
    doc = json.loads(out)
    assert "raw" in doc["data"]
    assert "abc_1" in doc["data"]["raw"]
    assert doc["captured_stdout"].strip() == ""


def test_search_raw_jsonも整形行を出さない():
    code, out, _ = run_cli(["--format", "json", "--raw", "search", "--query", "x"],
                           responses=[(200, SEARCH_BODY)])
    doc = json.loads(out)
    assert "raw" in doc["data"]
    assert doc["captured_stdout"].strip() == ""


def test_page_all途中エラーは部分失敗():
    # C26
    page1 = json.dumps({"totalResultsAvailable": 4,
                        "hits": [{"code": "a"}, {"code": "b"}]}).encode()
    code, out, calls = run_cli(
        ["--format", "json", "--page-all", "--max-retries", "0",
         "search", "--query", "x", "--results", "2"],
        responses=[(200, page1), (200, b'{"error": "weird"}')])
    assert code == 5
    doc = json.loads(out)
    assert len(doc["data"]["hits"]) == 2
    assert doc["errors"]


def test_key_index範囲外は警告():
    code, out, _ = run_cli(
        ["--format", "json", "--key-index", "99", "search", "--query", "x"],
        responses=[(200, SEARCH_BODY)])
    assert code == 0
    assert json.loads(out)["warnings"]


def test_jsonp_callbackを剥がしてパース():
    body = b'cb({"ResultSet": {"0": {"Result": {"0": {"Code": "x_1"}}}}});'
    code, out, calls = run_cli(
        ["--format", "json", "lookup", "--callback", "cb", "x_1"],
        responses=[(200, body)])
    assert code == 0
    assert "callback=cb" in calls[0]
    assert json.loads(out)["data"]["hits"][0]["Code"] == "x_1"


def test_上限clamp値を固定():
    code, out, calls = run_cli(
        ["--format", "json",
         "search", "--query", "x", "--start", "999", "--results", "20"],
        responses=[(200, SEARCH_BODY)])
    assert "results=1" in calls[0]  # 999+20>1000 → results=1（実測: 999+1 は OK, 999+2 は 400）


# ------------------------------------------------------------ 回帰テスト

def test_page_all_results0はusageエラー():
    # size=0 の無限ループ防止
    code, out, calls = run_cli(
        ["--format", "json", "--page-all",
         "search", "--query", "x", "--results", "0"],
        responses=[(200, SEARCH_BODY)] * 5)
    assert code == 2
    assert calls == []


def test_envのコメント行は鍵に数えない():
    # .env.example 互換（# コメント・空行を除外）
    import tempfile
    with tempfile.NamedTemporaryFile("w", suffix=".env", delete=False,
                                     encoding="utf-8") as f:
        f.write("# comment\nK1\n\n# another\nK2\n")
        env = f.name
    code, out, _ = run_cli(["--format", "json", "keys"], env_path=env)
    assert json.loads(out)["data"]["count"] == 2


def test_probe_dry_runはapiを叩かない():
    # C8
    code, out, calls = run_cli(["--format", "json", "--dry-run", "keys", "--probe"])
    assert code == 0
    assert calls == []
    doc = json.loads(out)
    assert len(doc["data"]["probe"]) == 3
    assert all("url" in p for p in doc["data"]["probe"])


def test_query_ranking_type_upはhits_offsetを無効化():
    # type=up では hits/offset は無効 → 警告して落とす
    body = json.dumps({"keyword_ranking": {
        "meta": {}, "ranking_data": [{"rank": 1, "query": "x"}]}}).encode()
    code, out, calls = run_cli(
        ["--format", "json", "query-ranking", "--type", "up",
         "--hits", "5", "--offset", "10"],
        responses=[(200, body)])
    assert code == 0
    doc = json.loads(out)
    assert doc["warnings"]
    assert "hits=" not in calls[0] and "offset=" not in calls[0]


def test_page_all_停止しない無限ページをmax_pagesで打ち切る():
    # total が取れない API で同一ページが続いても止まる
    page = json.dumps({"keyword_ranking": {
        "meta": {}, "ranking_data": [{"rank": 1, "query": "a"},
                                     {"rank": 2, "query": "b"}]}}).encode()
    code, out, calls = run_cli(
        ["--format", "json", "--page-all", "query-ranking", "--hits", "2"],
        responses=[(200, page)] * 100)
    assert code == 0
    assert len(calls) == 50  # max_pages 既定値で打ち切り


def test_query_ranking_page_all_2ページ目はoffsetがsize分進む():
    # 0起算の進行確認
    page = json.dumps({"keyword_ranking": {
        "meta": {"total_results_available": 4},
        "ranking_data": [{"rank": 1, "query": "a"}, {"rank": 2, "query": "b"}]}}).encode()
    code, out, calls = run_cli(
        ["--format", "json", "--page-all", "query-ranking", "--hits", "2"],
        responses=[(200, page), (200, page)])
    assert code == 0
    assert len(calls) == 2
    assert "offset=2" in calls[1]


def test_page_all途中エラーはsummaryに件数が入る():
    # C11
    page1 = json.dumps({"totalResultsAvailable": 4,
                        "hits": [{"code": "a"}, {"code": "b"}]}).encode()
    code, out, _ = run_cli(
        ["--format", "json", "--page-all", "--max-retries", "0",
         "search", "--query", "x", "--results", "2"],
        responses=[(200, page1), (200, b'{"error": "x"}')])
    doc = json.loads(out)
    assert doc["exit_code"] == 5
    assert "2" in doc["summary"]


def test_key_index負値も警告():
    # C4
    code, out, _ = run_cli(
        ["--format", "json", "--key-index", "-1", "search", "--query", "x"],
        responses=[(200, SEARCH_BODY)])
    assert json.loads(out)["warnings"]


def test_category_raw_textで0件でも生出力():
    # raw 出力は no_hit 判定より先
    body = json.dumps({"ResultSet": {"totalResultsAvailable": "0"}}).encode()
    code, out, _ = run_cli(["--raw", "category", "999"],
                           responses=[(200, body)])
    assert code == 6
    assert "ResultSet" in out


def test_max_results0はusageエラー():
    # C13
    code, out, calls = run_cli(
        ["--format", "json", "--page-all", "--max-results", "0",
         "search", "--query", "x"],
        responses=[(200, SEARCH_BODY)])
    assert code == 2
    assert calls == []


def test_keysにpathフィールドを出さない():
    # C16
    code, out, _ = run_cli(["--format", "json", "keys"])
    assert "path" not in json.loads(out)["data"]


# ------------------------------------------------------------ 回帰テスト

TREND_BODY = json.dumps({
    "high_rating_trend_ranking": {
        "meta": {"total_results_available": "2"},
        "ranking_data": [{"rank": 1,
                          "item_information": {"code": "t_1", "name": "商品"}}],
    }}, ensure_ascii=False).encode()


def test_403本文の語順が逆でも認証エラー():
    # "appid is invalid" の語順も AuthError
    code, out, _ = run_cli(["--format", "json", "--max-retries", "0",
                            "search", "--query", "x"],
                           responses=[(403, b"appid is invalid")] * 5)
    assert code == 3
    assert json.loads(out)["errors"][0]["code"] == "auth"


def test_403_Invalid_appidも認証エラー():
    code, out, _ = run_cli(["--format", "json", "--max-retries", "0",
                            "search", "--query", "x"],
                           responses=[(403, b"Invalid appid")] * 5)
    assert code == 3


def test_lookup途中失敗でも取得済みhitsを部分成功で返す():
    # 2件目が全鍵ローテしても 500（TemporaryFailure）→ 取得済み hits は部分成功
    code, out, calls = run_cli(
        ["--format", "json", "--max-retries", "0", "lookup", "a_1", "b_2"],
        responses=[(200, LOOKUP_BODY)] + [(500, b"server error")] * 5)
    assert code == 5
    doc = json.loads(out)
    assert len(doc["data"]["hits"]) == 1
    assert doc["errors"]


def test_textモードでもerrorsをstderrへ出す():
    # text モードで無言終了しない
    import contextlib
    err_buf = io.StringIO()
    out_buf = io.StringIO()
    with redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
        code = yahoo_cli.main(["search", "--query", "x"],
                              env_path=MISSING_ENV)
    assert code == 3
    assert "error" in err_buf.getvalue() or "appid" in err_buf.getvalue()


def test_startが合計上限超過はusageエラー():
    # clamp で size<=0 になる指定は早期に exit 2
    code, out, calls = run_cli(
        ["--format", "json",
         "search", "--query", "x", "--start", "1001", "--results", "5"],
        responses=[(200, SEARCH_BODY)])
    assert code == 2
    assert calls == []


def test_trend_ranking_offset0はusageエラー():
    # 1起算 API に offset=0 は無効
    code, out, calls = run_cli(
        ["--format", "json", "trend-ranking", "--offset", "0"],
        responses=[(200, TREND_BODY)])
    assert code == 2
    assert calls == []


def test_jsonlはエラー時に空行を出さない():
    # data=None で {} を出力しない
    code, out, _ = run_cli(
        ["--format", "jsonl", "--max-retries", "0", "search", "--query", "x"],
        responses=[(403, b"Invalid appid")])
    assert code == 3
    assert out.strip() == ""


# ------------------------------------------------------------ 回帰テスト

def test_後置のparamもクエリへ通る():
    # コマンド名の後に置いた --param も有効
    code, out, calls = run_cli(
        ["search", "--query", "x", "--param", "future_flag=1"],
        responses=[(200, SEARCH_BODY)])
    assert "future_flag=1" in calls[0]


def test_totalが0より大きくても取得0件はexit6():
    # 範囲外 start で hits=[] かつ total=100 → exit 6
    body = json.dumps({"totalResultsAvailable": 100, "hits": []},
                      ensure_ascii=False).encode()
    code, out, _ = run_cli(
        ["--format", "json", "search", "--query", "x", "--start", "900"],
        responses=[(200, body)])
    assert code == 6


def test_start単独指定でresultsを注入しない():
    # --start だけのとき results を足さない
    code, out, calls = run_cli(
        ["--format", "json", "search", "--query", "x", "--start", "950"],
        responses=[(200, SEARCH_BODY)])
    assert code == 0
    assert "results=" not in calls[0]
    assert json.loads(out)["warnings"] == []


def test_probeで鍵0本は非0(tmp_path):
    # C14
    env = str(tmp_path / ".env")
    pathlib.Path(env).write_text("", encoding="utf-8")  # 空 .env
    code, out, _ = run_cli(["--format", "json", "keys", "--probe"],
                           env_path=env)
    assert code == 3


# ------------------------------------------------------------ 回帰テスト

def test_コマンド未指定でもjson契約():
    # --format json でサブコマンド無し → help ではなく CliResult
    buf = io.StringIO()
    with redirect_stdout(buf):
        code = yahoo_cli.main(["--format", "json"], env_path=ENV_FIXTURE,
                              transport=lambda u, t: (200, b"{}"),
                              sleep=lambda s: None)
    assert code == 2
    doc = json.loads(buf.getvalue())
    assert doc["exit_code"] == 2 and doc["ok"] is False


def test_page_all途中のTemporaryFailureは部分成功():
    # 2ページ目でリトライ枯渇 → 取得済み items を PARTIAL で返す
    page1 = json.dumps({"totalResultsAvailable": 4,
                        "hits": [{"code": "a"}, {"code": "b"}]}).encode()
    code, out, calls = run_cli(
        ["--format", "json", "--page-all", "--max-retries", "0",
         "search", "--query", "x", "--results", "2"],
        responses=[(200, page1)] + [(429, b"")] * 5)
    assert code == 5
    doc = json.loads(out)
    assert len(doc["data"]["hits"]) == 2


def test_page_all最初からTemporaryFailureはexit4():
    code, out, _ = run_cli(
        ["--format", "json", "--page-all", "--max-retries", "0",
         "search", "--query", "x", "--results", "2"],
        responses=[(429, b"")] * 5)
    assert code == 4


def test_dry_runでもclamp後のURLを見せる():
    # --start 999 --results 20 --dry-run → results=1 に clamp された URL
    code, out, calls = run_cli(
        ["--format", "json", "--dry-run",
         "search", "--query", "x", "--start", "999", "--results", "20"],
        responses=[(200, SEARCH_BODY)])
    assert calls == []
    doc = json.loads(out)
    assert "results=1" in doc["data"]["url"]
    assert doc["warnings"]


def test_dry_run_page_allはstartを含む():
    code, out, _ = run_cli(
        ["--format", "json", "--dry-run", "--page-all",
         "search", "--query", "x"])
    doc = json.loads(out)
    assert "start=1" in doc["data"]["url"]


def test_probe全滅はexit3():
    # C6
    code, out, _ = run_cli(
        ["--format", "json", "--max-retries", "0", "keys", "--probe"],
        responses=[(403, b"Invalid appid")] * 5)
    assert code == 3


def test_probe一部失敗はexit5():
    code, out, _ = run_cli(
        ["--format", "json", "--max-retries", "0", "keys", "--probe"],
        responses=[(200, CATEGORY_BODY), (403, b"Invalid appid"),
                   (200, CATEGORY_BODY)])
    assert code == 5


def test_lookup全滅でTemporaryFailureはexit4():
    # C7
    code, out, _ = run_cli(
        ["--format", "json", "--max-retries", "0", "lookup", "a_1", "b_2"],
        responses=[(500, b"err")] * 10)
    assert code == 4


def test_param前後併用でも両方残る():
    # --param a=1 search --param b=2 → 両方クエリへ
    code, out, calls = run_cli(
        ["--param", "pre=1", "search", "--query", "x", "--param", "post=2"],
        responses=[(200, SEARCH_BODY)])
    assert "pre=1" in calls[0] and "post=2" in calls[0]


def test_textモードの警告は一度だけstderrへ():
    # run_paged_list と _emit の二重出力を解消
    import contextlib
    err_buf = io.StringIO()
    out_buf = io.StringIO()
    page = SEARCH_BODY
    calls = []

    def t(u, to):
        calls.append(u)
        return (200, page)
    with redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
        code = yahoo_cli.main(
            ["search", "--query", "x", "--results", "200"],
            env_path=ENV_FIXTURE, transport=t, sleep=lambda s: None)
    err = err_buf.getvalue()
    assert err.count("[warn]") <= 1  # clamp 警告が2回出ない


# ------------------------------------------------------------ 回帰テスト

def test_403でappid単独言及でも認証エラー():
    # 語順・共起に関係なく appid を含む 403 は認証系
    code, out, _ = run_cli(
        ["--format", "json", "--max-retries", "0",
         "search", "--query", "x"],
        responses=[(403, b"Invalid parameter: appid")] * 5)
    assert code == 3


def test_paramで数値でないstartはusageエラー():
    # --param start=abc → exit 1 ではなく 2
    code, out, _ = run_cli(
        ["--format", "json", "search", "--query", "x",
         "--param", "start=abc"],
        responses=[(200, SEARCH_BODY)])
    assert code == 2


def test_start単独で既定件数超過はusageエラー():
    # --start 1000（API 既定20件）→ 1020>1000 で API エラーになるので exit 2
    code, out, calls = run_cli(
        ["--format", "json", "search", "--query", "x", "--start", "1000"],
        responses=[(200, SEARCH_BODY)])
    assert code == 2
    assert calls == []


def test_ページング非対応コマンドへのpage_allは警告():
    # C17
    code, out, _ = run_cli(
        ["--format", "json", "--page-all", "lookup", "a_1"],
        responses=[(200, LOOKUP_BODY)])
    doc = json.loads(out)
    assert any("page-all" in w for w in doc["warnings"])


def test_quietでwarnは抑制errorは残る(tmp_path):
    # C14
    import contextlib
    err_buf = io.StringIO()
    out_buf = io.StringIO()
    with redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
        yahoo_cli.main(
            ["--quiet", "search", "--query", "x", "--results", "200"],
            env_path=ENV_FIXTURE,
            transport=lambda u, t: (200, SEARCH_BODY),
            sleep=lambda s: None)
    assert "[warn]" not in err_buf.getvalue()


def test_probe失敗はerrorsに乗る():
    code, out, _ = run_cli(
        ["--format", "json", "--max-retries", "0", "keys", "--probe"],
        responses=[(403, b"Invalid appid"), (200, CATEGORY_BODY),
                   (200, CATEGORY_BODY)])
    doc = json.loads(out)
    assert doc["errors"] and doc["errors"][0]["code"] == "probe_ng"


# ------------------------------------------------------------ 回帰テスト

def test_page_all境界で上限超えリクエストを出さない():
    # start=995 --page-all（results=5 に clamp → 995+5=1000 で打ち止め）
    page = json.dumps({"totalResultsAvailable": 1000,
                       "hits": [{"code": str(i)} for i in range(5)]}).encode()
    code, out, calls = run_cli(
        ["--format", "json", "--page-all",
         "search", "--query", "x", "--start", "995"],
        responses=[(200, page)])
    assert code == 0
    assert len(calls) == 1  # start=1000&results=5 の上限超えリクエストは出さない


def test_appid明示は単鍵固定でローテしない():
    # --appid は .env の他鍵へ切り替わらない
    urls = []

    def t(u, to):
        urls.append(u)
        return (429, b"rate")
    buf = io.StringIO()
    with redirect_stdout(buf):
        yahoo_cli.main(
            ["--appid", "MYAPPID", "--max-retries", "1",
             "search", "--query", "x"],
            env_path=ENV_FIXTURE, transport=t, sleep=lambda s: None)
    assert all("appid=MYAPPID" in u for u in urls)
    assert not any("TESTKEY" in u for u in urls)


def test_clientのkey_index範囲外はApiError():
    # C17
    from yahoo_cli import Client, ApiError
    c = Client(keys=["K1"], sleep=lambda s: None)
    try:
        c.get("V1/json/categorySearch", {"category_id": "1"}, key_index=5)
        assert False
    except ApiError:
        pass


def test_dry_run_page_allはsizeも注入する():
    # --dry-run --page-all は実行経路と同じ size 注入（start=1&results=100）
    code, out, _ = run_cli(
        ["--format", "json", "--dry-run", "--page-all",
         "search", "--query", "x"])
    doc = json.loads(out)
    assert "start=1" in doc["data"]["url"]
    assert "results=100" in doc["data"]["url"]


# ------------------------------------------------------------ 回帰テスト

def test_page_allは最終部分ページも取得する():
    # start=901 以降の残り99件ページを取りこぼさない
    full = json.dumps({"totalResultsAvailable": 1000,
                       "hits": [{"code": str(i)} for i in range(100)]}).encode()
    last = json.dumps({"totalResultsAvailable": 1000,
                       "hits": [{"code": str(i)} for i in range(99)]}).encode()
    code, out, calls = run_cli(
        ["--format", "json", "--page-all", "search", "--query", "x"],
        responses=[(200, full)] * 9 + [(200, last)])
    doc = json.loads(out)
    assert len(calls) == 10
    assert "start=901" in calls[-1] and "results=99" in calls[-1]
    assert len(doc["data"]["hits"]) == 999


def test_stderrにもappidを出さない():
    # 403 本文に appid がエコーされても stderr でマスク
    import contextlib
    err_buf = io.StringIO()
    key = yahoo_cli.load_keys(ENV_FIXTURE)[0][0]
    body = f"Invalid appid: {key}".encode()
    out_buf = io.StringIO()
    with redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
        yahoo_cli.main(
            ["--max-retries", "0", "search", "--query", "x"],
            env_path=ENV_FIXTURE,
            transport=lambda u, t: (403, body), sleep=lambda s: None)
    assert key not in err_buf.getvalue()


# ------------------------------------------------------------ 回帰テスト

def test_envのKEY_EQ_VALUE形式は値側を使う(tmp_path):
    # YAHOO_APPID=xxx は値側、ベアの鍵行はそのまま
    env = str(tmp_path / ".env")
    pathlib.Path(env).write_text("YAHOO_APPID=REALKEY1\nAPPID2=REALKEY2\n",
                                 encoding="utf-8")
    assert yahoo_cli.load_keys(env) == (["REALKEY1", "REALKEY2"], [])


def test_番号付きAPPIDを順番どおり読む(tmp_path):
    # 見出しコメント + YAHOO_APPIDn=鍵 の形。
    # 鍵は base64 で末尾が = のことがある。並び順は --key-index の意味に関わる。
    env = str(tmp_path / ".env")
    pathlib.Path(env).write_text(
        "# Client ID の一覧\n"
        "YAHOO_APPID1=dj0zaiJpA-Zz==\nYAHOO_APPID2=dj0zaiJpB-Zz=\n"
        "YAHOO_APPID10=dj0zaiJpC-Zz\n", encoding="utf-8")
    assert yahoo_cli.load_keys(env) == (
        ["dj0zaiJpA-Zz==", "dj0zaiJpB-Zz=", "dj0zaiJpC-Zz"], [])


def test_envでイコールを含む行の扱い(tmp_path, capsys):
    env = str(tmp_path / ".env")
    # 識別子風の KEY= 行は環境変数とみなし非APPIDなら警告して無視
    pathlib.Path(env).write_text("dj0zaiJpUGFyYW0=\n", encoding="utf-8")
    keys, warns = yahoo_cli.load_keys(env)
    assert keys == [] and warns
    # = を含んでも左辺が識別子でない行（ハイフン等）は鍵自体として保持
    pathlib.Path(env).write_text("dj0zaiJp-UGFyYW0=\n", encoding="utf-8")
    assert yahoo_cli.load_keys(env)[0] == ["dj0zaiJp-UGFyYW0="]


def test_max_pagesちょうど到達では警告なし():
    # 総件数にちょうど到達する50ページでは「打ち切り」警告を出さない
    page = json.dumps({"meta": {"total_results_available": "100"},
                       "ranking_data": [{"rank": 1,
                                         "item_information": {"code": "x"}},
                                        {"rank": 2,
                                         "item_information": {"code": "y"}}]
                       }).encode()
    wrapped = json.dumps({"high_rating_trend_ranking": json.loads(page)})
    body = wrapped.encode()
    code, out, calls = run_cli(
        ["--format", "json", "--page-all",
         "trend-ranking", "--limit", "2"],
        responses=[(200, body)] * 50)
    assert len(calls) == 50
    assert json.loads(out)["warnings"] == []


# ------------------------------------------------------------ 回帰テスト

def test_csvに空トークンはusageエラー():
    # "a,,b" は引数エラー（text では SystemExit(2)）
    with pytest.raises(SystemExit) as ei:
        yahoo_cli.main(
            ["search", "--query", "x", "--genre-category-id", "a,,b"],
            env_path=ENV_FIXTURE,
            transport=lambda u, t: (200, SEARCH_BODY),
            sleep=lambda s: None)
    assert ei.value.code == 2


def test_save失敗は警告に変換して出力は続行(tmp_path):
    # 存在しない dir へ --save → 警告だが hits は出力される
    code, out, _ = run_cli(
        ["--format", "json", "search", "--query", "x",
         "--save", str(tmp_path / "no_dir" / "out.json")],
        responses=[(200, SEARCH_BODY)])
    doc = json.loads(out)
    assert doc["data"]["hits"]
    assert any("save" in w for w in doc["warnings"])
    assert doc["artifacts"] == []


def test_単発の一時失敗でもclamp警告を残す():
    # --results 500 → clamp 警告 + 429 枯渇 → warnings が消えない
    code, out, _ = run_cli(
        ["--format", "json", "--max-retries", "0",
         "search", "--query", "x", "--results", "500"],
        responses=[(429, b"")] * 5)
    assert code == 4
    doc = json.loads(out)
    assert doc["warnings"]


# ------------------------------------------------------------ 回帰テスト

def test_probe全滅が一時失敗ならexit4():
    # 全鍵 429 枯渇 → TEMPORARY（auth 全滅の exit3 と区別）
    code, out, _ = run_cli(
        ["--format", "json", "keys", "--probe"],
        responses=[(429, b"rate")] * 30)
    assert code == 4


def test_probe全滅がauthならexit3():
    code, out, _ = run_cli(
        ["--format", "json", "keys", "--probe"],
        responses=[(403, b"Invalid appid")] * 3)
    assert code == 3


def test_categoryのAPIエラーは例外化してdataがnull():
    # category でも client.get の例外を捕捉する
    code, out, _ = run_cli(
        ["--format", "json", "--max-retries", "0", "category", "1"],
        responses=[(500, b"")] * 3)
    assert code == 4


def test_no_appidエラーに絶対パスを出さない():
    import contextlib
    out_buf = io.StringIO()
    with redirect_stdout(out_buf), contextlib.redirect_stderr(io.StringIO()):
        code = yahoo_cli.main(
            ["--format", "json", "search", "--query", "x"],
            env_path="nonexistent_dir/nonexistent.env",
            transport=lambda u, t: (200, SEARCH_BODY),
            sleep=lambda s: None)
    assert code == 3
    assert "nonexistent_dir" not in out_buf.getvalue()


# ------------------------------------------------------------ 回帰テスト

def test_例外メッセージでappidの断片が漏れない():
    # 本文の切り詰めが鍵の途中に当たっても mask 済みなので漏れない
    key = yahoo_cli.load_keys(ENV_FIXTURE)[0][0]
    body = ("x" * 195 + key + "yyy").encode()  # 200文字切り詰めが鍵の途中を割る
    out_buf = io.StringIO()
    err_buf = io.StringIO()
    import contextlib
    with redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
        yahoo_cli.main(
            ["--format", "json", "--max-retries", "0",
             "search", "--query", "x"],
            env_path=ENV_FIXTURE,
            transport=lambda u, t: (500, body), sleep=lambda s: None)
    # 鍵の先頭8文字さえ漏れないこと
    assert key[:8] not in out_buf.getvalue()


def test_dry_runのparamsエコーでappidをマスク():
    # --param appid=X で渡した鍵が data.params に出ない
    code, out, _ = run_cli(
        ["--format", "json", "--dry-run", "--param", "appid=MYSECRETKEY",
         "search", "--query", "x"])
    assert "MYSECRETKEY" not in out


def test_envのAPPID系以外のKEY_VALUE行は無視(tmp_path):
    env = str(tmp_path / ".env")
    pathlib.Path(env).write_text(
        "YAHOO_APPID=REAL1\nTAVILY_API_KEY=other\nKEY2\n", encoding="utf-8")
    keys, warns = yahoo_cli.load_keys(env)
    assert keys == ["REAL1", "KEY2"]
    assert any("無視" in w for w in warns)


def test_lookup_dry_runで全件解決失敗はno_hit():
    code, out, _ = run_cli(
        ["--format", "json", "--dry-run",
         "lookup", "https://invalid.example.com/x"])
    assert code == 6


# ------------------------------------------------------------ 回帰テスト

def test_paramのKEY_EQ_VALUE違反はusageエラー():
    # = を含まない --param は黙殺せず exit 2
    code, out, _ = run_cli(
        ["--format", "json", "search", "--query", "x", "--param", "future_flag"])
    assert code == 2


def test_param_appidは上書き警告():
    # --param appid=X は鍵で上書きされるので警告
    code, out, _ = run_cli(
        ["--format", "json", "search", "--query", "x", "--param", "appid=X"],
        responses=[(200, SEARCH_BODY)])
    doc = json.loads(out)
    assert any("appid" in w for w in doc["warnings"])


def test_categoryのmax_results0はusageエラー():
    # C4残部: search と同じく <=0 は exit 2
    code, out, _ = run_cli(
        ["--format", "json", "category", "1", "--max-results", "0"])
    assert code == 2


# ------------------------------------------------------------ 回帰テスト

def test_category_rawでエラー本文も見せる():
    # --raw はエラー本文を失わない
    body = b"<ResultSet><Error><Message>bad request</Message></Error></ResultSet>"
    code, out, _ = run_cli(
        ["--format", "json", "--raw", "category", "1"],
        responses=[(200, body)])
    doc = json.loads(out)
    assert doc["data"]["raw"].startswith("<ResultSet>")


def test_jsonlでもwarningsをstderrへ():
    # --fail-on-warning が黙って失敗しないよう warnings を stderr へ
    import contextlib
    page = json.dumps({"totalResultsAvailable": 100,
                       "hits": [{"code": "a"}]}).encode()
    err_buf = io.StringIO()
    out_buf = io.StringIO()
    with redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
        code = yahoo_cli.main(
            ["--format", "jsonl", "--fail-on-warning",
             "search", "--query", "x", "--results", "200"],
            env_path=ENV_FIXTURE,
            transport=lambda u, t: (200, page), sleep=lambda s: None)
    assert code == 5
    assert "[warn]" in err_buf.getvalue()


# ------------------------------------------------------------ 回帰テスト

def test_saveファイルにappidを書かない(tmp_path):
    # 応答本文に appid があっても保存前にマスクする
    key = yahoo_cli.load_keys(ENV_FIXTURE)[0][0]
    out_file = str(tmp_path / "out.json")
    body = json.dumps({"totalResultsAvailable": 1,
                       "hits": [{"code": "x", "name": f"dbg:{key}"}]}
                      ).encode()
    code, out, _ = run_cli(
        ["--format", "json", "search", "--query", "x",
         "--save", out_file],
        responses=[(200, body)])
    saved = pathlib.Path(out_file).read_text(encoding="utf-8")
    assert key not in saved and "***" in saved


def test_envの変数行スキップがCliResultのwarningsに乗る(tmp_path):
    # stderr 直出しではなく result.warnings 経由（--format json で検知可能）
    env = str(tmp_path / ".env")
    pathlib.Path(env).write_text("TAVILY_API_KEY=x\nK1\n", encoding="utf-8")
    out_buf = io.StringIO()
    with redirect_stdout(out_buf):
        yahoo_cli.main(["--format", "json", "keys"],
                       env_path=env,
                       transport=lambda u, t: (200, b"{}"),
                       sleep=lambda s: None)
    doc = json.loads(out_buf.getvalue())
    assert any("無視" in w for w in doc["warnings"])


# ------------------------------------------------------------ Client ID の読み込み

def _run_default_env(monkeypatch, tmp_path, argv, env_text=None, env_var=None):
    """env_path を渡さない本番と同じ経路で実行し、叩いた URL を返す。"""
    monkeypatch.setattr(yahoo_cli, "HERE", str(tmp_path))
    monkeypatch.delenv("YAHOO_APPID", raising=False)
    if env_var is not None:
        monkeypatch.setenv("YAHOO_APPID", env_var)
    if env_text is not None:
        (tmp_path / ".env").write_text(env_text, encoding="utf-8")
    calls = []

    def transport(url, timeout):
        calls.append(url)
        return 200, b'{"totalResultsAvailable": 1, "hits": [{"code": "x"}]}'

    buf = io.StringIO()
    with redirect_stdout(buf):
        code = yahoo_cli.main(argv, transport=transport, sleep=lambda s: None)
    return code, buf.getvalue(), calls


SEARCH = ["--format", "json", "search", "--query", "x"]


def test_環境変数はenvファイルより優先(monkeypatch, tmp_path):
    code, _, calls = _run_default_env(
        monkeypatch, tmp_path, SEARCH, "YAHOO_APPID=FILEKEY\n", "ENVKEY")
    assert code == 0
    assert "appid=ENVKEY" in calls[0]


def test_環境変数が無ければenvファイルを使う(monkeypatch, tmp_path):
    code, _, calls = _run_default_env(
        monkeypatch, tmp_path, SEARCH, "YAHOO_APPID=FILEKEY\n")
    assert code == 0
    assert "appid=FILEKEY" in calls[0]


def test_appid指定は環境変数より優先(monkeypatch, tmp_path):
    _, _, calls = _run_default_env(
        monkeypatch, tmp_path, ["--appid", "ARGKEY", *SEARCH], None, "ENVKEY")
    assert "appid=ARGKEY" in calls[0]


def test_環境変数の鍵も出力でマスクされる(monkeypatch, tmp_path):
    _, out, _ = _run_default_env(monkeypatch, tmp_path, SEARCH, None, "ENVKEY")
    assert "ENVKEY" not in out


def test_見本のまま値が空なら鍵なし扱い(monkeypatch, tmp_path):
    code, out, calls = _run_default_env(
        monkeypatch, tmp_path, SEARCH, "# 見本\nYAHOO_APPID=\n")
    assert code == yahoo_cli.ExitCode.AUTH
    assert json.loads(out)["errors"][0]["code"] == "no_appid"
    assert calls == []


def test_BOM付きのenvも読める(tmp_path):
    env = tmp_path / ".env"
    env.write_text("YAHOO_APPID=KEY1\n", encoding="utf-8-sig")
    assert yahoo_cli.load_keys(str(env)) == (["KEY1"], [])


@pytest.mark.parametrize("flags, second", [([], "TESTKEY"), (["--rotate-keys"], "OTHER")])
def test_鍵の切り替えは指定したときだけ(tmp_path, flags, second):
    env = tmp_path / ".env"
    env.write_text("TESTKEY\nOTHER\n", encoding="utf-8")
    calls = []

    def transport(url, timeout):
        calls.append(url)
        return (429, b"") if len(calls) == 1 else (200, b'{"hits": []}')

    with redirect_stdout(io.StringIO()):
        yahoo_cli.main([*flags, *SEARCH], env_path=str(env),
                       transport=transport, sleep=lambda s: None)
    assert calls[0].endswith("appid=TESTKEY")
    assert calls[1].endswith(f"appid={second}")


# ------------------------------------------------------------ 実際の API 応答の再現

# 見つからない商品コードを渡したときの応答（HTTP 200 で Result が空文字列）
LOOKUP_NOT_FOUND = (b'{"ResultSet":{"totalResultsReturned":"0","firstResultPosition":"0",'
                    b'"0":{"Codes":[{"Code":"nosuchstore_1"}],"Result":""}}}')
# 無効な Client ID を渡したときの応答（appid という語を含まない）
FORBIDDEN = b'{"Error":{"Message":"Your Request was Forbidden"}}'


def test_lookup_見つからない商品は0件():
    code, out, _ = run_cli(["--format", "json", "lookup", "nosuchstore_1"],
                           responses=[(200, LOOKUP_NOT_FOUND)])
    d = json.loads(out)
    assert code == yahoo_cli.ExitCode.NO_HIT
    assert d["data"]["hits"] == []
    assert any("nosuchstore_1" in w for w in d["warnings"])


def test_lookup_一部だけ見つからなければ部分成功():
    code, out, _ = run_cli(["--format", "json", "lookup", "a_1", "nosuchstore_1"],
                           responses=[(200, LOOKUP_BODY), (200, LOOKUP_NOT_FOUND)])
    assert code == yahoo_cli.ExitCode.PARTIAL
    assert len(json.loads(out)["data"]["hits"]) == 1


def test_無効なClient_IDは再試行せずexit3():
    code, out, calls = run_cli(["--format", "json", "search", "--query", "x"],
                               responses=[(403, FORBIDDEN)] * 5)
    assert code == yahoo_cli.ExitCode.AUTH
    assert len(calls) == 1
    assert "Client ID" in json.loads(out)["errors"][0]["message"]


def test_途中で403になっても取得済みページを残す():
    page = json.dumps({"totalResultsAvailable": 300,
                       "hits": [{"code": f"s_{i}"} for i in range(100)]}).encode()
    code, out, _ = run_cli(["--format", "json", "--page-all", "search", "--query", "x"],
                           responses=[(200, page)] + [(403, FORBIDDEN)] * 20)
    d = json.loads(out)
    assert code == yahoo_cli.ExitCode.PARTIAL
    assert len(d["data"]["hits"]) == 100
    assert d["errors"][0]["code"] == "auth"


def test_lookup途中で403になっても取得済みを残す():
    code, out, _ = run_cli(["--format", "json", "lookup", "a_1", "a_2", "a_3"],
                           responses=[(200, LOOKUP_BODY)] + [(403, FORBIDDEN)] * 20)
    d = json.loads(out)
    assert code == yahoo_cli.ExitCode.PARTIAL
    assert len(d["data"]["hits"]) == 1
    assert "2件失敗" in d["summary"]
