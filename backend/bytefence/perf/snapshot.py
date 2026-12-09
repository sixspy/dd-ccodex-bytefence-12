"""内存与稳定看板快照。"""

from backend.bytefence.calc import decode_budget_flags, heap_estimate_kb, stability_score
from backend.bytefence.clock import now_text
from backend.bytefence.db import one
from backend.bytefence.perf.timing import estimate_payload_bytes, waterfall_score
from backend.bytefence.stream.mid_tag_break import pending_partial_count


def _first_packet_face(conn, snap: dict) -> dict:
    """首包完成面：半标签未齐草稿不得计成首包，pending 期间齐套绿强制熄灭。"""
    pending = pending_partial_count(conn)
    # 首包只认真正落进正式册的记录；有 pending 半标签时首包未达成。
    official_total = int(snap.get("official_total", 0) or 0)
    first_packet_complete = official_total > 0 and pending == 0
    return {
        "pending_partial_drafts": pending,
        "first_packet_complete": first_packet_complete,
        "green_allowed": pending == 0,
    }


def capture_snapshot(
    conn,
    *,
    decode_heap_kb: float,
    peak_heap_kb: float,
    samples_decoded: int,
    rejects_count: int,
    budget_green: bool,
    ttfb_ms: float,
    notes: str = "",
) -> dict:
    conn.execute(
        """
        INSERT INTO memory_stability_log (
          captured_at, decode_heap_kb, peak_heap_kb, samples_decoded,
          rejects_count, budget_green, ttfb_ms, notes
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            now_text(),
            decode_heap_kb,
            peak_heap_kb,
            samples_decoded,
            rejects_count,
            1 if budget_green else 0,
            ttfb_ms,
            notes,
        ),
    )
    snap = {
        "captured_at": now_text(),
        "decode_heap_kb": decode_heap_kb,
        "peak_heap_kb": peak_heap_kb,
        "samples_decoded": samples_decoded,
        "rejects_count": rejects_count,
        "budget_green": budget_green,
        "ttfb_ms": ttfb_ms,
        "payload_bytes": estimate_payload_bytes(
            "fence-shell", "ingest-desk", "decode-preview", "stability-board"
        ),
        "requests_waterfall": waterfall_score(8, 1),
        "notes": notes,
    }
    snap["heap_limit_kb"] = 8192
    snap["peak_limit_kb"] = 12288
    snap["budget"] = decode_budget_flags(snap)
    snap["stability"] = stability_score(decode_heap_kb, peak_heap_kb, rejects_count)
    return snap


def latest_snapshot(conn) -> dict:
    row = one(
        conn,
        """
        SELECT captured_at, decode_heap_kb, peak_heap_kb, samples_decoded,
               rejects_count, budget_green, ttfb_ms, notes
        FROM memory_stability_log ORDER BY id DESC LIMIT 1
        """,
    )
    if row is None:
        snap = {
            "captured_at": None,
            "decode_heap_kb": 2100.0,
            "peak_heap_kb": 3800.0,
            "samples_decoded": 12,
            "rejects_count": 3,
            "budget_green": False,
            "ttfb_ms": 265.0,
            "payload_bytes": estimate_payload_bytes("fence-shell", "stability-board"),
            "requests_waterfall": 9,
            "notes": "冷启动合成",
            "synthetic": True,
        }
    else:
        snap = {
            "captured_at": row["captured_at"],
            "decode_heap_kb": row["decode_heap_kb"],
            "peak_heap_kb": row["peak_heap_kb"],
            "samples_decoded": row["samples_decoded"],
            "rejects_count": row["rejects_count"],
            "budget_green": bool(row["budget_green"]),
            "ttfb_ms": row["ttfb_ms"],
            "notes": row["notes"],
            "payload_bytes": estimate_payload_bytes("fence-shell", "ingest-desk"),
            "requests_waterfall": 10,
            "synthetic": False,
        }
    rec = conn.execute("SELECT COUNT(*) AS c FROM official_records").fetchone()
    snap["official_total"] = int(rec["c"] or 0)
    snap["heap_limit_kb"] = 8192
    snap["peak_limit_kb"] = 12288
    snap["budget"] = decode_budget_flags(snap)
    snap["stability"] = stability_score(
        snap["decode_heap_kb"], snap["peak_heap_kb"], snap["rejects_count"]
    )
    # 首包完成面（bytefence-12）：半标签草稿 pending 时首包/齐套绿不得亮。
    face = _first_packet_face(conn, snap)
    snap["first_packet"] = face
    if face["pending_partial_drafts"] > 0:
        snap["budget_green"] = False
        snap["budget"]["budget_green"] = False
    snap["thresholds"] = {
        "decode_heap_kb": 8192,
        "peak_heap_kb": 12288,
        "ttfb_ms": 340,
    }
    return snap


def estimate_from_raw(raw_len: int, tlv_guess: int = 6, depth: int = 2) -> dict:
    heap = heap_estimate_kb(raw_len, tlv_guess, depth)
    return {"decode_heap_kb": heap, "peak_heap_kb": round(heap * 1.35, 2)}