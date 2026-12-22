"""yahoo_cli.py の対応セクションのテスト。"""
import sys
import os

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import yahoo_cli


def test_生存5コマンドとメタコマンドが定義されている():
    for name in ("search", "lookup", "category", "trend-ranking", "query-ranking",
                 "keys", "commands", "schema"):
        assert name in yahoo_cli.COMMANDS, name


def test_終了apiはコマンドに存在しない():
    for name in ("search-v1", "module", "event", "review"):
        assert name not in yahoo_cli.COMMANDS, name


def test_全apiコマンドにaffiliate共通パラメータがある():
    api_cmds = [c for c in yahoo_cli.COMMANDS.values() if c.endpoint]
    for cmd in api_cmds:
        names = {p.api for p in cmd.params}
        assert "affiliate_type" in names, cmd.name
        assert "affiliate_id" in names, cmd.name


def test_args_to_params_janはjan_codeへマップ():
    parser = yahoo_cli.build_parser()
    args = parser.parse_args(["search", "--jan", "4905524535815"])
    params = yahoo_cli.args_to_params(args)
    assert params["jan_code"] == "4905524535815"


def test_parser_sortはイコール形式で符号値を受理():
    parser = yahoo_cli.build_parser()
    args = parser.parse_args(["search", "--query", "nike", "--sort=-score"])
    params = yahoo_cli.args_to_params(args)
    assert params["sort"] == "-score"


def test_parser_sortの未定義値は拒否():
    parser = yahoo_cli.build_parser()
    with pytest.raises(SystemExit) as e:
        parser.parse_args(["search", "--sort=bogus"])
    assert e.value.code == 2


def test_lookup_複数itemcodeを位置引数で受理():
    parser = yahoo_cli.build_parser()
    args = parser.parse_args(["lookup", "a_1", "b_2"])
    assert args.itemcode == ["a_1", "b_2"]


def test_lookup_urlをそのまま位置引数で受理():
    parser = yahoo_cli.build_parser()
    args = parser.parse_args(
        ["lookup", "https://store.shopping.yahoo.co.jp/hikaritv/2010126022.html"])
    assert args.itemcode[0].startswith("https://")


def test_category_位置引数のcategory_id():
    parser = yahoo_cli.build_parser()
    args = parser.parse_args(["category", "1"])
    params = yahoo_cli.args_to_params(args)
    assert params["category_id"] == "1"


def test_param_任意のKEY_VALUEをクエリへ通す():
    parser = yahoo_cli.build_parser()
    args = parser.parse_args(
        ["--param", "future_flag=1", "--param", "x=y", "search", "--query", "nike"])
    params = yahoo_cli.args_to_params(args)
    assert params["future_flag"] == "1"
    assert params["x"] == "y"


def test_schema_全コマンド分のparam一覧を返す():
    s = yahoo_cli.schema()
    assert set(s["commands"].keys()) >= {
        "search", "lookup", "category", "trend-ranking", "query-ranking"}
    search_params = {p["flag"] for p in s["commands"]["search"]["params"]}
    assert "--jan" in search_params
    assert "--price-from" in search_params
    assert "--affiliate-id" in search_params


def test_ページネーション原点はコマンド別():
    assert yahoo_cli.COMMANDS["search"].pagination.start_origin == 1
    assert yahoo_cli.COMMANDS["query-ranking"].pagination.start_origin == 0
    assert yahoo_cli.COMMANDS["trend-ranking"].pagination.start_origin == 1


def test_search_v3の全パラメータがオプション化されている():
    flags = {p.flag for p in yahoo_cli.COMMANDS["search"].params}
    expected = {
        "--query", "--jan", "--genre-category-id", "--brand-id", "--seller-id",
        "--price-from", "--price-to", "--affiliate-rate-from", "--affiliate-rate-to",
        "--preorder", "--results", "--start", "--in-stock", "--is-discounted",
        "--shipping", "--payment", "--user-rank", "--sale-start-from",
        "--sale-start-to", "--sale-end-from", "--sale-end-to", "--delivery-area",
        "--delivery-day", "--delivery-deadline", "--sort", "--condition",
        "--image-size", "--is-cross-border-agency", "--affiliate-type",
        "--affiliate-id",
    }
    missing = expected - flags
    assert not missing, f"未実装オプション: {missing}"


def test_メタコマンドは鍵不要():
    for name in ("commands", "schema", "keys"):
        assert yahoo_cli.COMMANDS[name].needs_key is False
    # keys --probe は鍵を使うが、コマンド自体は .env 無しで起動できる


def test_runnersとcommandsのキーが一致():
    import yahoo_cli
    assert set(yahoo_cli.RUNNERS) == set(yahoo_cli.COMMANDS)


def test_requiredフラグ引数はargparseで必須化される():
    # spec の required が argparse に効くことを確認する仕組み
    from yahoo_cli import Param, _add_param
    import argparse
    p = argparse.ArgumentParser()
    _add_param(p, Param(api="must", flag="--must", required=True))
    import pytest as _pt
    with _pt.raises(SystemExit):
        p.parse_args([])


def test_csvとchoices併用はspec構築時に弾く():
    # 併用は早期に ValueError で落とす（-O 実行でも残るよう assert ではなく例外）
    from yahoo_cli import Param
    import pytest as _pt
    with _pt.raises(ValueError):
        Param(api="x", flag="--x", kind="csv", choices=("a",))


def test_schemaにmax_pagesとlist_keyが含まれる():
    # C13
    s = yahoo_cli.schema()
    assert s["commands"]["search"]["pagination"]["max_pages"] == 50
    assert s["commands"]["category"]["list_key"] == "categories"
