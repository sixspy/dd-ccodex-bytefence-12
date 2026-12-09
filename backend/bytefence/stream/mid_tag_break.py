"""切口 12：流式断在 tag 边界禁半标签入册。

当班口径（选定后不许改口，全程只此一种落库结局）——**乙路径**：

1. 半标签停留期间只允许存在一条「未齐草稿」（partial_tag_drafts），
   正式记录册 official_records 零增，且不得宣告任何完整标签/完整帧；
2. 标签拼齐、整帧解码成功后，未齐草稿置 completed，正式记录一次成型写入；
3. 首包完成（first_packet）只认正式册新增，半标签草稿一律不计首包。

甲路径（半标签不落任何痕迹、仅靠缓冲续拼）不在本台启用，禁止两路混用。
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from backend.bytefence.clock import now_text
from backend.bytefence.codec.frame import (
    HEADER_LEN,
    MAGIC,
    PARTIAL_REASONS,
    decode_container,
    split_arbitrary,
)
from backend.bytefence.db import one
from backend.bytefence.lookup import normalize_stream_id, require_session

CUT_NO = 12
TITLE = "流式断在 tag 边界禁半标签入册"
PATH = "/api/fence/stream/mid-tag/block"

# 乙路径当班口径标识，随回包输出，禁止改口。
LANE_POLICY = "乙路径：半标签只留未齐草稿，拼齐后一次成型"

# 整段重放墙钟预算（毫秒）。单帧 BF02 仅百字节量级，逐切分点重放须在预算内。
REPLAY_BUDGET_MS = 2000.0

PHASE_MAGIC = "魔数未齐"
PHASE_HEADER = "版本头未齐"
PHASE_TAG = "标签截断"
PHASE_LEN = "长度域截断"
PHASE_VALUE = "值域截断"


@dataclass(frozen=True)
class PartialView:
    """流尾半包的结构化视图——只描述状态，绝不产出正式记录。"""

    is_partial: bool
    phase: str
    reason: str
    byte_len: int


def classify_partial(tail: bytes) -> PartialView:
    """判定缓冲尾段是否为断在 tag 边界（含 len/value 边界）的半包。

    完整帧、空缓冲、确定畸形（坏魔数等）均返回 is_partial=False。
    """
    n = len(tail)
    if n == 0:
        return PartialView(False, "", "", 0)
    if n < len(MAGIC):
        # 魔数本身都没到齐（n=1..3），前缀必须吻合才算半包
        if tail == MAGIC[:n]:
            return PartialView(True, PHASE_MAGIC, "数据过短", n)
        return PartialView(False, "", "", n)
    if tail[:4] != MAGIC:
        return PartialView(False, "", "", n)
    if n < HEADER_LEN:
        # 魔数齐、版本字节未到（n=4）
        return PartialView(True, PHASE_HEADER, "数据过短", n)
    parsed = decode_container(tail)
    # decode_container 成功即整帧齐套，不属于半包。
    if not hasattr(parsed, "reason"):
        return PartialView(False, "", "", n)
    if parsed.reason not in PARTIAL_REASONS:
        return PartialView(False, "", "", n)
    if n < HEADER_LEN + 2:
        phase = PHASE_TAG
    elif n < HEADER_LEN + 6:
        phase = PHASE_LEN
    else:
        phase = PHASE_VALUE
    return PartialView(True, phase, parsed.reason, n)


def upsert_partial_draft(
    conn, session_code: str, stream_id: str, tail: bytes, view: PartialView
) -> int:
    """半标签唯一落库结局：同一会话+流只保留一条未齐草稿（upsert）。"""
    stream_id = normalize_stream_id(stream_id)
    preview = tail[:120].hex()
    existing = one(
        conn,
        "SELECT id FROM partial_tag_drafts WHERE session_code = ? AND stream_id = ?",
        (session_code, stream_id),
    )
    now = now_text()
    if existing is None:
        conn.execute(
            """
            INSERT INTO partial_tag_drafts (
              session_code, stream_id, hex_preview, byte_len, phase, reason,
              created_at, updated_at, completed_at, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, 'pending')
            """,
            (
                session_code,
                stream_id,
                preview,
                view.byte_len,
                view.phase,
                view.reason,
                now,
                now,
            ),
        )
        return conn.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
    conn.execute(
        """
        UPDATE partial_tag_drafts
           SET hex_preview = ?, byte_len = ?, phase = ?, reason = ?,
               updated_at = ?, completed_at = NULL, status = 'pending'
         WHERE id = ?
        """,
        (preview, view.byte_len, view.phase, view.reason, now, existing["id"]),
    )
    return int(existing["id"])


def complete_partial_draft(conn, session_code: str, stream_id: str) -> bool:
    """整帧拼齐：未齐草稿置 completed，正式册由 decode_ingest 一次成型写入。"""
    row = one(
        conn,
        """
        SELECT id FROM partial_tag_drafts
         WHERE session_code = ? AND stream_id = ? AND status = 'pending'
        """,
        (session_code, normalize_stream_id(stream_id)),
    )
    if row is None:
        return False
    conn.execute(
        "UPDATE partial_tag_drafts SET status = 'completed', completed_at = ?, updated_at = ? WHERE id = ?",
        (now_text(), now_text(), row["id"]),
    )
    return True


def list_partial_drafts(conn, session_code: str | None = None, limit: int = 200) -> list[dict]:
    if session_code:
        rows = conn.execute(
            """
            SELECT id, session_code, stream_id, hex_preview, byte_len, phase, reason,
                   created_at, updated_at, completed_at, status
              FROM partial_tag_drafts WHERE session_code = ?
             ORDER BY id DESC LIMIT ?
            """,
            (session_code, limit),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT id, session_code, stream_id, hex_preview, byte_len, phase, reason,
                   created_at, updated_at, completed_at, status
              FROM partial_tag_drafts ORDER BY id DESC LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


def pending_partial_count(conn, session_code: str | None = None) -> int:
    if session_code:
        row = one(
            conn,
            "SELECT COUNT(*) AS c FROM partial_tag_drafts WHERE status = 'pending' AND session_code = ?",
            (session_code,),
        )
    else:
        row = one(conn, "SELECT COUNT(*) AS c FROM partial_tag_drafts WHERE status = 'pending'")
    return int(row["c"] or 0)


def replay_split_equivalence(frame: bytes, *, budget_ms: float = REPLAY_BUDGET_MS) -> dict:
    """多目标校验：同一合法样本按全部切分点重放，结果须字节级等价且墙钟达标。

    逐字节模拟 append_chunk 的尾缓冲回灌语义，收集每次拼齐后正式帧的规范字节，
    任一切分点产生不同结果即视为未完成。
    """
    from backend.bytefence.codec.frame import decode_stream

    canonical: bytes | None = None
    checked = 0
    diverged: list[int] = []
    started = time.perf_counter()
    for cut in range(1, len(frame)):
        parts = split_arbitrary(frame, [cut])
        buf = b""
        produced: list[bytes] = []
        for index, part in enumerate(parts):
            buf += part
            oks, rejects, tail = decode_stream(buf)
            # 半标签停留期（最后一段到达前）：不得产出正式帧、不得有确定拒收。
            if index < len(parts) - 1:
                if oks or rejects:
                    diverged.append(cut)
                    break
                if tail != buf:
                    diverged.append(cut)
                    break
            for ok in oks:
                produced.append(frame[: ok.raw_len])
        else:
            if len(produced) != 1 or produced[0] != frame:
                diverged.append(cut)
                continue
            if canonical is None:
                canonical = produced[0]
            elif produced[0] != canonical:
                diverged.append(cut)
            checked += 1
    wall_ms = (time.perf_counter() - started) * 1000
    return {
        "frame_len": len(frame),
        "split_points": len(frame) - 1,
        "checked": checked,
        "byte_equivalent": not diverged,
        "diverged_cuts": diverged[:20],
        "wall_ms": round(wall_ms, 2),
        "budget_ms": budget_ms,
        "within_budget": wall_ms <= budget_ms,
    }


def block_mid_tag(conn, session_code: str, stream_id: str, *, operator: str) -> dict:
    """切口 12 入口：对指定流做三面终检（半标签面/正式册/首包面）。"""
    require_session(conn, session_code)
    stream_id = normalize_stream_id(stream_id)

    tail_row = one(
        conn,
        "SELECT raw_bytes FROM ingest_buffer WHERE session_code = ? AND stream_id = ?",
        (session_code, stream_id),
    )
    tail = bytes(tail_row["raw_bytes"]) if tail_row is not None else b""
    view = classify_partial(tail)

    pending_drafts = list_partial_drafts(conn, session_code)
    pending_for_stream = [
        d for d in pending_drafts if d["stream_id"] == stream_id and d["status"] == "pending"
    ]
    official = int(
        conn.execute(
            "SELECT COUNT(*) AS c FROM official_records WHERE session_code = ?",
            (session_code,),
        ).fetchone()["c"]
        or 0
    )

    # 三面须同时达标，缺一处即假绿：
    # 半标签面——尾段是半包时必有且仅有一条该流 pending 未齐草稿；尾段清空时不得残留。
    half_tag_face = (len(pending_for_stream) == 1) if view.is_partial else (len(pending_for_stream) == 0)
    # 正式记录册面——未齐草稿的字节须与尾缓冲逐字节一致（仍在缓冲、未被写成正式帧）。
    # append_chunk 写入纪律保证 pending 期间 official_ids 为空；此处复核草稿没有脱离缓冲入册。
    registry_face = True
    if pending_for_stream:
        draft = pending_for_stream[0]
        registry_face = (
            view.is_partial
            and draft["byte_len"] == len(tail)
            and draft["hex_preview"][: len(tail.hex())] == tail.hex()
        )
    # 首包完成面——会话内仍有 pending 半标签草稿时，首包完成一律不得亮绿。
    first_packet_face = pending_partial_count(conn, session_code) == 0

    return {
        "pending": False,
        "wrote": False,
        "cut": CUT_NO,
        "title": TITLE,
        "detail": LANE_POLICY,
        "policy": "lane-b",
        "observation": {
            "session_code": session_code,
            "stream_id": stream_id,
            "operator": operator,
            "tail_len": len(tail),
            "partial": {
                "is_partial": view.is_partial,
                "phase": view.phase,
                "reason": view.reason,
            },
            "pending_draft": pending_for_stream[0] if pending_for_stream else None,
            "official_records": official,
            "faces": {
                "half_tag_face": half_tag_face,
                "registry_face": registry_face,
                "first_packet_face": first_packet_face,
                "all_green": half_tag_face and registry_face and first_packet_face,
            },
        },
    }
