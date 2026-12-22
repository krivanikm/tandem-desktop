import re

from tandem.approvals import Approvals, action_hash


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_hash_ignores_volatile_keys():
    a = action_hash("click", {"x": 1, "y": 2, "intent": "a", "include_tree": True})
    b = action_hash("click", {"y": 2, "x": 1, "intent": "b", "approval_id": "zz", "screenshot_after": True})
    assert a == b
    assert a != action_hash("click", {"x": 1, "y": 3})
    assert re.fullmatch(r"[0-9a-f]{64}", a)


def test_approval_bound_to_window_and_snapshot(tmp_path):
    ap = Approvals(tmp_path)
    args = {"window_id": 1, "element_index": 3, "snapshot_id": "s1"}
    aid = ap.request("click", args, "Odoslať", "send")
    assert ap.approve(aid)
    assert not ap.consume(aid, "click", {**args, "window_id": 2})
    assert not ap.consume(aid, "click", {**args, "snapshot_id": "s2"})
    assert not ap.consume(aid, "click", {"window_id": 1, "element_index": 3})
    assert ap.consume(aid, "click", args)


def test_flow_once(tmp_path):
    c = Clock()
    ap = Approvals(tmp_path, ttl_s=600, now=c)
    i = ap.request("click", {"x": 1}, "Odoslať", "send")
    assert re.fullmatch(r"[a-z0-9]{8}", i)
    assert [p["id"] for p in ap.pending()] == [i]
    assert not ap.consume(i, "click", {"x": 1})
    assert ap.approve(i)
    assert ap.pending() == []
    assert ap.consume(i, "click", {"x": 1, "intent": "x"})
    assert not ap.consume(i, "click", {"x": 1})


def test_hash_mismatch_keeps_approval(tmp_path):
    ap = Approvals(tmp_path, now=Clock())
    i = ap.request("type_text", {"text": "a"}, "r", "auth")
    ap.approve(i)
    assert not ap.consume(i, "type_text", {"text": "b"})
    assert ap.consume(i, "type_text", {"text": "a"})


def test_expired(tmp_path):
    c = Clock()
    ap = Approvals(tmp_path, ttl_s=60, now=c)
    i = ap.request("click", {}, "r", None)
    c.t += 61
    assert not ap.approve(i)
    j = ap.request("click", {}, "r", None)
    ap.approve(j)
    c.t += 61
    assert not ap.consume(j, "click", {})


def test_unknown_id(tmp_path):
    ap = Approvals(tmp_path, now=Clock())
    assert not ap.approve("nope1234")
    assert not ap.consume("../../etc", "click", {})
