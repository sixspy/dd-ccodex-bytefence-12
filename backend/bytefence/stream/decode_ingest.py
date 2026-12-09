"""样本字节缓冲、解码预览与正式记录写入。"""

from backend.bytefence.clock import now_text
from backend.bytefence.codec.frame import decode_container, decode_stream
from backend.bytefence.db import one
from backend.bytefence.lookup import normalize_stream_id, require_session
from backend.bytefence.stream.mid_tag_break import (
    LANE_POLICY,
    classify_partial,
    complete_partial_draft,
    pending_partial_count,
    upsert_partial_draft,
)


def _load_buffer(conn, session_code: str, stream_id: str) -> bytes:
    row = one(
        conn,
        "SELECT raw_bytes FROM ingest_buffer WHERE session_code = ? AND stream_id = ?",
        (session_code, stream_id),
    )
    if row is None:
        return b""
    return bytes(row["raw_bytes"])


def _save_buffer(conn, session_code: str, stream_id: str, data: bytes) -> None:
    conn.execute(
        """
        INSERT INTO ingest_buffer (session_code, stream_id, raw_bytes, updated_at)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(session_code, stream_id) DO UPDATE SET
          raw_bytes = excluded.raw_bytes,
          updated_at = excluded.updated_at
        """,
        (session_code, stream_id, data, now_text()),
    )


def _log_reject(conn, session_code: str, stream_id: str, reason: str, byte_len: int) -> None:
    conn.execute(
        """
        INSERT INTO ingest_rejects (session_code, stream_id, reason, rejected_at, byte_len)
        VALUES (?, ?, ?, ?, ?)
        """,
        (session_code, stream_id, reason, now_text(), byte_len),
    )


def _isolate(conn, session_code: str, reason: str, raw: bytes) -> int:
    preview = raw[:120].hex()
    conn.execute(
        """
        INSERT INTO isolated_drafts (session_code, reason, hex_preview, isolated_at, byte_len)
        VALUES (?, ?, ?, ?, ?)
        """,
        (session_code, reason, preview, now_text(), len(raw)),
    )
    return conn.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]


def _write_records(conn, session_code: str, parsed, stream_id: str) -> list[int]:
    ids: list[int] = []
    for rec in parsed.records:
        conn.execute(
            """
            INSERT INTO official_records (
              session_code, record_id, title, body, payload_json, decoded_at, container_version, official
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 1)
            """,
            (
                session_code,
                str(rec.get("record_id", f"auto-{stream_id}")),
                str(rec.get("title", "未命名记录")),
                str(rec.get("body", "")),
                __import__("json").dumps(rec, ensure_ascii=False),
                now_text(),
                parsed.version,
            ),
        )
        ids.append(conn.execute("SELECT last_insert_rowid() AS id").fetchone()["id"])
    return ids


def append_chunk(conn, session_code: str, stream_id: str, chunk: bytes) -> dict:
    require_session(conn, session_code)
    stream_id = normalize_stream_id(stream_id)
    official_before = conn.execute(
        "SELECT COUNT(*) AS c FROM official_records WHERE session_code = ?",
        (session_code,),
    ).fetchone()["c"]

    merged = _load_buffer(conn, session_code, stream_id) + chunk
    oks, rejects, tail = decode_stream(merged)
    official_ids: list[int] = []
    isolate_ids: list[int] = []
    from backend.bytefence.codec.frame import PARTIAL_REASONS

    for reject in rejects:
        if reject.reason in PARTIAL_REASONS:
            continue
        _log_reject(conn, session_code, stream_id, reject.reason, reject.byte_len)
        if reject.reason not in ("帧前噪声",):
            isolate_ids.append(_isolate(conn, session_code, reject.reason, chunk))

    # 乙路径纪律：先写正式帧（拼齐才可能有 oks），再处理尾段半标签草稿。
    for ok in oks:
        official_ids.extend(_write_records(conn, session_code, ok, stream_id))
    _save_buffer(conn, session_code, stream_id, tail)

    # 半标签面：尾段若断在 tag/len/value 边界，只落一条未齐草稿；拼齐则关闭草稿。
    view = classify_partial(tail)
    partial_draft_id: int | None = None
    if view.is_partial:
        partial_draft_id = upsert_partial_draft(conn, session_code, stream_id, tail, view)
        completed_this_feed = False
    elif tail == b"":
        completed_this_feed = complete_partial_draft(conn, session_code, stream_id)
    else:
        completed_this_feed = False

    official_after = conn.execute(
        "SELECT COUNT(*) AS c FROM official_records WHERE session_code = ?",
        (session_code,),
    ).fetchone()["c"]
    registry_grew = int(official_after or 0) - int(official_before or 0)

    # 首包完成只认正式册新增；半标签停留期（有 pending 草稿）永不计首包。
    pending = pending_partial_count(conn, session_code)
    first_packet_complete = registry_grew > 0 and pending == 0

    # 完整帧：尾缓冲清空且本喂产出过正式帧、无任何拒收。裸 header 半包不再算 complete。
    complete = len(tail) == 0 and len(oks) > 0 and not rejects
    return {
        "session_code": session_code,
        "stream_id": stream_id,
        "appended": len(chunk),
        "buffer_len": len(tail),
        "frames_ok": len(oks),
        "rejects": [{"reason": r.reason, "byte_len": r.byte_len} for r in rejects],
        "official_ids": official_ids,
        "isolated_ids": isolate_ids,
        "complete": complete,
        "policy": LANE_POLICY,
        "partial": {
            "is_partial": view.is_partial,
            "phase": view.phase,
            "reason": view.reason,
            "draft_id": partial_draft_id,
        },
        "first_packet_complete": first_packet_complete,
        "pending_drafts": pending,
        "faces": {
            # 半标签面：半包必有未齐草稿；无半包则不得残留该流 pending 草稿
            "half_tag_face": (not view.is_partial) or partial_draft_id is not None,
            # 正式记录册面：半标签停留期正式记录零增
            "registry_face": (not view.is_partial) or registry_grew == 0,
            # 首包完成面：半标签草稿未被误计成首包（停留期 first_packet 必为 False）
            "first_packet_face": (not view.is_partial) or not first_packet_complete,
        },
        "draft_completed": completed_this_feed,
    }


def preview_bytes(conn, session_code: str, raw: bytes) -> dict:
    require_session(conn, session_code)
    from backend.bytefence.codec.frame import preview_tree

    return preview_tree(raw)


def one_shot_ingest(conn, session_code: str, raw: bytes) -> dict:
    from backend.bytefence.codec.frame import DecodeReject

    require_session(conn, session_code)
    parsed = decode_container(raw)
    if isinstance(parsed, DecodeReject):
        _log_reject(conn, session_code, "oneshot", parsed.reason, parsed.byte_len)
        draft_id = _isolate(conn, session_code, parsed.reason, raw)
        return {
            "ok": False,
            "reason": parsed.reason,
            "isolated_id": draft_id,
            "official_ids": [],
        }
    ids = _write_records(conn, session_code, parsed, "oneshot")
    return {"ok": True, "official_ids": ids, "records": parsed.records, "version": parsed.version}


def buffer_state(conn, session_code: str | None = None) -> list[dict]:
    if session_code:
        rows = conn.execute(
            """
            SELECT session_code, stream_id, length(raw_bytes) AS buf_len, updated_at
            FROM ingest_buffer WHERE session_code = ? AND length(raw_bytes) > 0
            ORDER BY updated_at DESC
            """,
            (session_code,),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT session_code, stream_id, length(raw_bytes) AS buf_len, updated_at
            FROM ingest_buffer WHERE length(raw_bytes) > 0
            ORDER BY updated_at DESC LIMIT 200
            """
        ).fetchall()
    return [dict(r) for r in rows]