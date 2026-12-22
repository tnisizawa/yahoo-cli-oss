"""yahoo_cli.py の対応セクションのテスト。"""
import sys
import os

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import yahoo_cli


class FakeTransport:
    """transport(url, timeout) -> (status, body:bytes) のスタブ。"""

    def __init__(self, responses):
        # responses: list of (status, body) を順に返す。尽きたら最後を繰り返す
        self.responses = list(responses)
        self.calls = []

    def __call__(self, url, timeout):
        self.calls.append(url)
        if self.responses:
            return self.responses.pop(0)
        return (500, b"unexpected extra call")


def make_client(keys=("K1",), responses=(), **kw):
    transport = FakeTransport(responses)
    sleeps = []
    kw.setdefault("delay", 0)
    c = yahoo_cli.Client(keys=list(keys), transport=transport,
                  sleep=sleeps.append, **kw)
    return c, transport, sleeps


def test_get_urlにappidとパラメータを注入():
    c, t, _ = make_client(responses=[(200, b'{"ok":true}')])
    c.get("V3/itemSearch", {"query": "nike", "jan_code": "4901"})
    url = t.calls[0]
    assert "V3/itemSearch?" in url
    assert "appid=K1" in url
    assert "query=nike" in url
    assert "jan_code=4901" in url


def test_display_urlはappidをマスク():
    c, _, _ = make_client(responses=[(200, b"{}")])
    r = c.get("V3/itemSearch", {"query": "x"})
    assert "K1" not in r.display_url
    assert "appid=" in r.display_url


def test_dry_runはtransportを呼ばない():
    c, t, _ = make_client(responses=[(200, b"{}")])
    r = c.get("V3/itemSearch", {"query": "x"}, dry_run=True)
    assert t.calls == []
    assert "K1" not in r.display_url
    assert r.status == 0


def test_200は1回で返す():
    c, t, _ = make_client(responses=[(200, b"ok")])
    r = c.get("V3/itemSearch", {})
    assert r.status == 200
    assert len(t.calls) == 1


def test_429はバックオフしてリトライ():
    c, t, sleeps = make_client(responses=[(429, b""), (200, b"ok")], max_retries=2)
    r = c.get("V3/itemSearch", {})
    assert r.status == 200
    assert len(t.calls) == 2
    assert sleeps and sleeps[0] > 0


def test_403の認証系はAuthError():
    c, t, _ = make_client(responses=[(403, b"<Error><Message>invalid appid</Message></Error>")])
    with pytest.raises(yahoo_cli.AuthError):
        c.get("V3/itemSearch", {})
    assert len(t.calls) == 1  # リトライしない


def test_403のレート系はリトライ():
    c, t, _ = make_client(responses=[(403, b"<Error><Message>over rate limit</Message></Error>"),
                                     (200, b"ok")], max_retries=2)
    r = c.get("V3/itemSearch", {})
    assert r.status == 200
    assert len(t.calls) == 2


def test_5xxはリトライ対象():
    c, t, _ = make_client(responses=[(503, b""), (200, b"ok")], max_retries=2)
    assert c.get("V3/itemSearch", {}).status == 200


def test_リトライ上限超過はTemporaryFailure():
    c, t, _ = make_client(responses=[(500, b"")] * 5, max_retries=2)
    with pytest.raises(yahoo_cli.TemporaryFailure):
        c.get("V3/itemSearch", {})
    assert len(t.calls) == 3  # 初回 + 2リトライ


def test_複数鍵でローテーション():
    c, t, _ = make_client(keys=("K1", "K2"), rotate=True,
                          responses=[(429, b""), (200, b"ok")], max_retries=2)
    c.get("V3/itemSearch", {})
    assert "appid=K1" in t.calls[0]
    assert "appid=K2" in t.calls[1]


def test_単一鍵ではローテしない():
    c, t, _ = make_client(keys=("K1",), rotate=True,
                          responses=[(429, b""), (200, b"ok")], max_retries=2)
    c.get("V3/itemSearch", {})
    assert all("appid=K1" in u for u in t.calls)


def test_delayがリクエスト間で働く():
    c, t, sleeps = make_client(responses=[(200, b"{}"), (200, b"{}")], delay=5.0)
    c.get("V3/itemSearch", {})
    c.get("V3/itemSearch", {})
    # 2回目の前に delay 分だけ待つ（実時計をstubしないので sleep 呼出し自体を確認）
    assert any(s > 0 for s in sleeps)


def test_ネットワーク例外はリトライして最終的にTemporaryFailure():
    def boom(url, timeout):
        raise OSError("connection refused")
    c = yahoo_cli.Client(keys=["K1"], transport=boom, sleep=lambda s: None,
                  delay=0, max_retries=1)
    with pytest.raises(yahoo_cli.TemporaryFailure):
        c.get("V3/itemSearch", {})


def test_endpointのパスがそのままURLに入る():
    c, t, _ = make_client(responses=[(200, b"{}")])
    c.get("V1/json/itemLookup", {"itemcode": "a_1"})
    assert "/json/itemLookup" in t.calls[0]


FORBIDDEN = b'{"Error":{"Message":"Your Request was Forbidden"}}'


def test_切り替え有効なら403の次の鍵を試す():
    c, t, _ = make_client(keys=("K1", "K2"), rotate=True,
                          responses=[(403, FORBIDDEN), (200, b"ok")])
    assert c.get("V3/itemSearch", {}).status == 200
    assert "appid=K2" in t.calls[1]


def test_全部の鍵が403なら一巡でAuthError():
    c, t, _ = make_client(keys=("K1", "K2", "K3"), rotate=True,
                          responses=[(403, FORBIDDEN)] * 10)
    with pytest.raises(yahoo_cli.AuthError):
        c.get("V3/itemSearch", {})
    assert len(t.calls) == 3


def test_切り替え無効なら403で次の鍵へ進まない():
    c, t, _ = make_client(keys=("K1", "K2"), rotate=False,
                          responses=[(403, FORBIDDEN)] * 10)
    with pytest.raises(yahoo_cli.AuthError):
        c.get("V3/itemSearch", {})
    assert len(t.calls) == 1
