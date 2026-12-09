"""bytefence-12：流式断在 tag 边界禁半标签入册（乙路径）。

三面终态须同时达标：半标签面（未齐草稿）/ 正式记录册面（零增→一次成型）/
首包完成面（草稿不计首包）。另含争用零双成与任意切分点重放字节等价+预算。
"""

import threading

import pytest

from backend.bytefence.codec.frame import (
    HEADER_LEN,
    encode_payload_record,
    split_arbitrary,
)
from backend.bytefence.stream.mid_tag_break import LANE_POLICY, REPLAY_BUDGET_MS

SESS = "DEC-2508A"
FRAME = encode_payload_record("SMP-MIDTAG-12", "半截标签复现", "流在 tag 中段断开")


def _feed(client, headers, stream_id, raw):
    return client.post(
        "/api/fence/ingest/chunk",
        headers=headers,
        json={
            "session_code": SESS,
            "stream_id": stream_id,
            "body": raw.hex(),
            "encoding": "hex",
        },
    )


def _official_ids(client, headers):
    rows = client.get(f"/api/fence/records?session_code={SESS}", headers=headers).json()
    return {r["record_id"] for r in rows}


def _drafts(client, headers):
    return client.get(f"/api/fence/partial-drafts?session_code={SESS}", headers=headers).json()


@pytest.mark.parametrize(
    "cut,phase",
    [
        (3, "魔数未齐"),
        (4, "版本头未齐"),    # 魔数齐、版本字节未到
        (5, "标签截断"),      # 仅 BF02+版本，tag 零字节（题面事故点）
        (6, "标签截断"),      # tag 高字节
        (HEADER_LEN + 1, "标签截断"),
        (HEADER_LEN + 2, "长度域截断"),
        (HEADER_LEN + 4, "长度域截断"),
        (HEADER_LEN + 6, "值域截断"),
    ],
)
def test_half_tag_never_enters_registry(authed, cut, phase):
    client, headers = authed
    before = _official_ids(client, headers)
    sid = f"half-{cut}"

    r1 = _feed(client, headers, sid, FRAME[:cut])
    assert r1.status_code == 200, r1.text
    body1 = r1.json()
    # 失败现象甲：半标签不得写入正式记录
    assert body1["frames_ok"] == 0
    assert body1["official_ids"] == []
    assert body1["complete"] is False
    assert _official_ids(client, headers) == before
    # 半标签面：唯一落库结局是一条 pending 未齐草稿
    assert body1["partial"]["is_partial"] is True
    assert body1["partial"]["phase"] == phase
    drafts = [d for d in _drafts(client, headers) if d["stream_id"] == sid]
    assert len(drafts) == 1 and drafts[0]["status"] == "pending"
    # 失败现象乙：半标签草稿不得计成首包完成
    assert body1["first_packet_complete"] is False
    perf = client.get("/api/fence/perf/snapshot", headers=headers).json()
    assert perf["first_packet"]["first_packet_complete"] is False
    assert perf["first_packet"]["pending_partial_drafts"] >= 1
    assert perf["budget_green"] is False
    # 三面在半标签停留期：正式册零增、首包未误报，两面不变量均成立（不假绿）
    assert body1["faces"]["registry_face"] is True
    assert body1["faces"]["first_packet_face"] is True
    assert body1["faces"]["half_tag_face"] is True


def test_draft_upsert_single_row_per_stream(authed):
    client, headers = authed
    sid = "upsert-one"
    # 分三次都停在半包：同流只允许一条草稿行，反复 upsert
    _feed(client, headers, sid, FRAME[:5])
    _feed(client, headers, sid, FRAME[5:6])
    r3 = _feed(client, headers, sid, FRAME[6:HEADER_LEN + 1])
    drafts = [d for d in _drafts(client, headers) if d["stream_id"] == sid]
    assert len(drafts) == 1
    assert r3.json()["partial"]["is_partial"] is True


def test_completion_one_shot_registry_and_draft_closed(authed):
    client, headers = authed
    sid = "complete-12"
    cut = HEADER_LEN + 3
    _feed(client, headers, sid, FRAME[:cut])
    r2 = _feed(client, headers, sid, FRAME[cut:])
    body2 = r2.json()
    # 拼齐后一次成型：恰好一条正式记录、complete、草稿关闭
    assert body2["complete"] is True
    assert body2["frames_ok"] == 1
    assert len(body2["official_ids"]) == 1
    assert body2["draft_completed"] is True
    assert body2["first_packet_complete"] is True
    rows = [r for r in client.get(
        f"/api/fence/records?session_code={SESS}", headers=headers
    ).json() if r["record_id"] == "SMP-MIDTAG-12" and r["title"] == "半截标签复现"]
    assert len(rows) == 1
    drafts = [d for d in _drafts(client, headers) if d["stream_id"] == sid]
    assert len(drafts) == 1 and drafts[0]["status"] == "completed"
    assert drafts[0]["completed_at"]
    # 终态三面同时达标（切口中检）
    check = client.post(
        "/api/fence/stream/mid-tag/block",
        headers=headers,
        json={"session_code": SESS, "stream_id": sid},
    ).json()
    assert check["policy"] == "lane-b"
    faces = check["observation"]["faces"]
    assert faces == {
        "half_tag_face": True,
        "registry_face": True,
        "first_packet_face": True,
        "all_green": True,
    }


def test_incident_cut5_no_longer_swallowed(authed):
    """题面原事故：BF02+版本（tag 零字节）不再被当完整空帧，续字节不丢帧。"""
    client, headers = authed
    sid = "incident"
    r1 = _feed(client, headers, sid, FRAME[:5])
    assert r1.json()["complete"] is False
    assert r1.json()["buffer_len"] == 5
    r2 = _feed(client, headers, sid, FRAME[5:])
    assert r2.json()["complete"] is True
    assert r2.json()["frames_ok"] == 1
    # 续包不得被当噪声隔离
    assert all(x["reason"] != "找不到 BF02 魔数" for x in r2.json()["rejects"])


def test_interleaved_two_streams_no_double_commit(authed):
    """争用失败现象：两路交错半标签，各自恰好入册一次，无双成。"""
    client, headers = authed
    f1 = encode_payload_record("RACE-A", "甲路", "x")
    f2 = encode_payload_record("RACE-B", "乙路", "y")
    cut1, cut2 = 5, 8

    def drive(stream_id, frame, cut, errors):
        try:
            _feed(client, headers, stream_id, frame[:cut])
            _feed(client, headers, stream_id, frame[cut:])
        except Exception as exc:  # pragma: no cover - 并发不得抛错
            errors.append(exc)

    errors: list = []
    t1 = threading.Thread(target=drive, args=("race-a", f1, cut1, errors))
    t2 = threading.Thread(target=drive, args=("race-b", f2, cut2, errors))
    t1.start(); t2.start(); t1.join(); t2.join()
    assert not errors
    rows = client.get(f"/api/fence/records?session_code={SESS}", headers=headers).json()
    assert len([r for r in rows if r["record_id"] == "RACE-A"]) == 1
    assert len([r for r in rows if r["record_id"] == "RACE-B"]) == 1
    for sid in ("race-a", "race-b"):
        drafts = [d for d in _drafts(client, headers) if d["stream_id"] == sid]
        assert len(drafts) == 1 and drafts[0]["status"] == "completed"


def test_all_split_points_byte_equivalent_and_budget(authed):
    client, headers = authed
    report = client.post(
        "/api/fence/stream/mid-tag/replay",
        headers=headers,
        json={"session_code": SESS, "record_id": "SMP-MIDTAG-12"},
    ).json()
    assert report["byte_equivalent"] is True
    assert report["diverged_cuts"] == []
    assert report["split_points"] == len(FRAME) - 1
    assert report["within_budget"] is True
    assert report["wall_ms"] <= REPLAY_BUDGET_MS


def test_every_split_full_http_chain(authed):
    """端到端：每个切分点独立流，半程零增、全程恰好一条且字节等价。"""
    client, headers = authed
    seen_payloads = set()
    for cut in range(1, len(FRAME)):
        sid = f"chain-{cut}"
        parts = split_arbitrary(FRAME, [cut])
        mid = _feed(client, headers, sid, parts[0]).json()
        assert mid["complete"] is False or mid["frames_ok"] == 0
        if mid["partial"]["is_partial"]:
            assert mid["official_ids"] == []
        done = _feed(client, headers, sid, parts[1]).json()
        assert done["frames_ok"] == 1
        rows = client.get(f"/api/fence/records?session_code={SESS}", headers=headers).json()
        target = [r for r in rows if r["title"] == "半截标签复现"]
        assert target
        seen_payloads.add((target[-1]["body"], target[-1]["container_version"]))
    assert len(seen_payloads) == 1


def test_policy_is_lane_b_only(authed):
    client, headers = authed
    sid = "policy-check"
    body = _feed(client, headers, sid, FRAME[:7]).json()
    assert body["policy"] == LANE_POLICY
    assert "乙路径" in body["policy"]
    # 不允许甲路径字段混用
    assert "lane_a" not in body and "甲路径" not in body
