"""yahoo_cli.py の対応セクションのテスト。"""
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import yahoo_cli


def test_url_to_itemcode_store_shopping():
    assert yahoo_cli.url_to_itemcode(
        "https://store.shopping.yahoo.co.jp/hikaritv/2010126022.html"
    ) == "hikaritv_2010126022"


def test_url_to_itemcode_lohaco():
    assert yahoo_cli.url_to_itemcode(
        "https://lohaco.yahoo.co.jp/store/h-lohaco/item/nw69933/"
    ) == "rd-lohaco_nw69933"


def test_url_to_itemcode_urlでないならNone():
    assert yahoo_cli.url_to_itemcode("hikaritv_2010126022") is None
    assert yahoo_cli.url_to_itemcode("https://example.com/foo") is None


def test_jsonp_unwrap_ラップを剥がす():
    assert yahoo_cli.jsonp_unwrap('cb({"a":1})') == '{"a":1}'
    assert yahoo_cli.jsonp_unwrap('{"a":1}') == '{"a":1}'


def test_xml_to_dict_ネスト要素を辞書化():
    import xml.etree.ElementTree as ET
    root = ET.fromstring(
        "<Result><Name>n</Name><Price>100</Price><Store><Id>s1</Id></Store></Result>")
    d = yahoo_cli.xml_to_dict(root)
    assert d["Name"] == "n"
    assert d["Price"] == "100"
    assert d["Store"]["Id"] == "s1"


def test_parse_response_xmlのerrorを検出():
    body = b"<ResultSet><Error><Message>invalid appid</Message></Error></ResultSet>"
    parsed = yahoo_cli.parse_response(body.decode(), content_type="text/xml")
    assert "error" in parsed or "Error" in str(parsed)


def test_parse_response_jsonを辞書化():
    parsed = yahoo_cli.parse_response('{"totalResultsAvailable": 3}', content_type="application/json")
    assert parsed["totalResultsAvailable"] == 3


def test_parse_response_jsonpラップも辞書化():
    parsed = yahoo_cli.parse_response('cb({"a": 5});', content_type="text/javascript")
    assert parsed["a"] == 5


def test_v1_jsonのResultSetをhitsへ正規化():
    body = ('{"ResultSet":{"totalResultsAvailable":"1",'
            '"0":{"Result":{"Code":"abc_1","Name":"商品","JanCode":"4901",'
            '"Store":{"Id":"abc"}}}}}')
    hits = yahoo_cli.v1_resultset_hits(yahoo_cli.parse_response(body, "application/json"))
    assert hits[0]["Code"] == "abc_1"


def test_htmlエラーページはapi_errorとして検出():
    parsed = yahoo_cli.parse_response(
        "<html><head><title>ページが表示できません</title></head></html>",
        content_type="text/html")
    assert parsed.get("error") is not None


def test_小文字doctypeのhtmlエラーページも検出():
    parsed = yahoo_cli.parse_response(
        "<!doctype html><html><title>エラー</title></html>", content_type="text/html")
    assert "html_error_page" in parsed.get("error", "")


def test_小文字htmlタグも検出():
    parsed = yahoo_cli.parse_response("<html><body>x</body></html>")
    assert "html_error_page" in parsed.get("error", "")


def test_xml形状のResultSetからもhitsを取れる():
    # XML 応答（Result が list）でも 0件誤報にならない
    body = ("<ResultSet><Result><Code>x_1</Code></Result>"
            "<Result><Code>x_2</Code></Result></ResultSet>")
    hits = yahoo_cli.v1_resultset_hits(yahoo_cli.parse_response(body))
    assert [h["Code"] for h in hits] == ["x_1", "x_2"]
