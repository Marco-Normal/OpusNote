"""End-to-end cache-invalidation and invariant regressions for segment dispositions."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

import pytest

from app import db
from app.config import settings
from app.practice import analytics, autotag, materialise, portrait, references, sequence, store
from app.practice.models import EventBatch, WireNote

BASE_MS = 1_700_011_800_000
STEP_MS = 10 * 60 * 1000

PIECE_A = [60, 62, 64, 65, 67, 69, 71, 72]
PIECE_B = [45, 48, 52, 55, 57, 60, 48, 52]
SCALE_TECH = [72, 73, 74, 75, 76, 77, 78, 79, 80, 81, 82, 83]
RANDOM_NOTES = [87, 89, 87, 95, 54, 53, 95, 90, 53, 42, 87, 68, 48, 41, 35, 80]


def _ingest_sitting(
    groups: list[list[int]], *, start_ms: int = BASE_MS, gap_ms: int = 40_000
) -> int:
    events: list[WireNote] = []
    cursor = start_ms
    for pitches in groups:
        for offset, pitch in enumerate(pitches):
            events.append(
                WireNote(
                    epoch_ms=cursor + offset * 200,
                    pitch=pitch,
                    velocity=75,
                    duration_ms=150,
                    channel=0,
                )
            )
        cursor += len(pitches) * 200 + gap_ms
    result = store.ingest(EventBatch(tz_offset_minutes=0, events=events))
    assert result.sitting_id is not None
    return result.sitting_id


def _create_piece(client, title: str) -> int:
    resp = client.post("/api/repertoire/pieces", json={"title": title})
    assert resp.status_code in (200, 201), resp.text
    return int(resp.json()["id"])


def _set_disp(client, seg_id: int, disposition: str | None) -> None:
    resp = client.patch(
        f"/api/practice/segments/{seg_id}/disposition", json={"disposition": disposition}
    )
    assert resp.status_code == 200, resp.text


def _insert_dated_sitting(conn, day: date, minutes: float) -> int:
    start_ms = int(datetime.combine(day, time(14, 0)).timestamp() * 1000)
    end_ms = start_ms + int(minutes * 60_000)
    cur = conn.execute(
        "INSERT INTO sittings (started_ms, ended_ms, started_at, ended_at, local_date, source)"
        " VALUES (?, ?, ?, ?, ?, 'web_midi')",
        (start_ms, end_ms, store.utc_text(start_ms), store.utc_text(end_ms), day.isoformat()),
    )
    sitting_id = int(cur.lastrowid)
    for idx in range(4):
        conn.execute(
            "INSERT INTO note_events (sitting_id, onset_ms, duration_ms, pitch, velocity, channel)"
            " VALUES (?, ?, 250, ?, 75, 0)",
            (sitting_id, idx * 500, 60 + idx),
        )
    conn.commit()
    return sitting_id


def _insert_seg(conn, sitting_id: int, span: tuple[int, int, str | None]) -> int:
    start_ms, end_ms, disposition = span
    cur = conn.execute(
        "INSERT INTO segments (sitting_id, start_ms, end_ms, disposition) VALUES (?, ?, ?, ?)",
        (sitting_id, start_ms, end_ms, disposition),
    )
    conn.commit()
    return int(cur.lastrowid)


def test_disposition_toggles_invalidate_all_three_caches_without_forget(client) -> None:
    """Populating _REFERENCES, _PASSAGES, and _PORTRAITS, then toggling disposition
    (None -> 'technique' -> 'ignored' -> None) invalidates all three caches automatically."""
    piece_a = _create_piece(client, "Piece A")
    piece_b = _create_piece(client, "Piece B")

    today_anchor = int(datetime.combine(date.today(), time(10, 0)).timestamp() * 1000)
    anchor_sid = _ingest_sitting([PIECE_B], start_ms=today_anchor)
    anchor_seg = store.ensure_segments(anchor_sid)[0].id
    assert client.patch(f"/api/practice/segments/{anchor_seg}", json={"piece_id": piece_b}).status_code == 200

    # seg_probe (RANDOM_NOTES) stays undecided so every sitting read exercises cached_references.
    sitting_id = _ingest_sitting([PIECE_A, SCALE_TECH, RANDOM_NOTES], start_ms=today_anchor + STEP_MS)
    segs = store.ensure_segments(sitting_id)
    assert len(segs) == 3
    seg_stay, seg_toggle, seg_probe = segs[0].id, segs[1].id, segs[2].id
    assert segs[2].piece_id is None and seg_probe != seg_toggle
    client.patch(f"/api/practice/segments/{seg_stay}", json={"piece_id": piece_a})
    client.patch(f"/api/practice/segments/{seg_toggle}", json={"piece_id": piece_a})

    db_key = str(settings.db_path)
    detail_0 = client.get(f"/api/practice/sittings/{sitting_id}").json()
    portrait_0 = client.get("/api/practice/analytics/portrait?days=90").json()
    assert db_key in references._REFERENCES
    assert sitting_id in materialise._PASSAGES[db_key]
    assert db_key in portrait._PORTRAITS

    ref_ver_0 = references._REFERENCES[db_key][0]
    pass_key_0 = materialise._PASSAGES[db_key][sitting_id][0]
    port_sig_0 = portrait._PORTRAITS[db_key][0]
    assert seg_toggle in {ex.segment_id for ex in references._REFERENCES[db_key][2]}
    assert seg_toggle in [aid for p in detail_0["passages"] for aid in p["attempt_ids"]]
    assert portrait_0["notes"] == 44

    # 1) None -> 'technique'
    _set_disp(client, seg_toggle, "technique")
    detail_1 = client.get(f"/api/practice/sittings/{sitting_id}").json()
    portrait_1 = client.get("/api/practice/analytics/portrait?days=90").json()
    assert references._REFERENCES[db_key][0] > ref_ver_0
    assert seg_toggle not in {ex.segment_id for ex in references._REFERENCES[db_key][2]}
    assert seg_toggle in [sid for sid, _fp in references._TECHNIQUE_REFERENCES[db_key][2]]
    assert materialise._PASSAGES[db_key][sitting_id][0] != pass_key_0
    assert seg_toggle not in [aid for p in detail_1["passages"] for aid in p["attempt_ids"]]
    assert portrait_1["notes"] == 44

    # 2) 'technique' -> 'ignored'
    ref_ver_1 = references._REFERENCES[db_key][0]
    pass_key_1 = materialise._PASSAGES[db_key][sitting_id][0]
    _set_disp(client, seg_toggle, "ignored")
    client.get(f"/api/practice/sittings/{sitting_id}").json()
    portrait_2 = client.get("/api/practice/analytics/portrait?days=90").json()
    assert references._REFERENCES[db_key][0] > ref_ver_1
    assert seg_toggle not in [sid for sid, _fp in references._TECHNIQUE_REFERENCES[db_key][2]]
    assert materialise._PASSAGES[db_key][sitting_id][0] != pass_key_1
    assert portrait._PORTRAITS[db_key][0] != port_sig_0
    assert portrait_2["notes"] == 32 and portrait_2["minutes"] < portrait_1["minutes"]

    # 3) 'ignored' -> None
    pass_key_2 = materialise._PASSAGES[db_key][sitting_id][0]
    port_sig_2 = portrait._PORTRAITS[db_key][0]
    _set_disp(client, seg_toggle, None)
    detail_3 = client.get(f"/api/practice/sittings/{sitting_id}").json()
    portrait_3 = client.get("/api/practice/analytics/portrait?days=90").json()
    assert materialise._PASSAGES[db_key][sitting_id][0] != pass_key_2
    assert seg_toggle in [aid for p in detail_3["passages"] for aid in p["attempt_ids"]]
    assert portrait._PORTRAITS[db_key][0] != port_sig_2
    assert portrait_3["notes"] == 44 and portrait_3["minutes"] == portrait_1["minutes"]


def test_one_piece_library_rejects_random_playing_as_unknown(client) -> None:
    """A 1-piece library rejects random playing with winner_kind == 'unknown' and band == 'none'."""
    piece_a = _create_piece(client, "Only Piece")
    ref_sitting = _ingest_sitting([PIECE_A], start_ms=BASE_MS)
    client.patch(f"/api/practice/segments/{store.ensure_segments(ref_sitting)[0].id}", json={"piece_id": piece_a})

    random_sitting = _ingest_sitting([RANDOM_NOTES], start_ms=BASE_MS + STEP_MS)
    seg = client.get(f"/api/practice/sittings/{random_sitting}").json()["segments"][0]
    assert seg["piece_id"] is None and seg["identified_by"] is None
    assert seg["disposition"] is None and seg["technique_suggested"] is False
    assert seg["candidates"] and seg["candidates"][0]["band"] == "none"

    conn = db.connect(settings.db_path)
    try:
        rows = conn.execute(
            f"SELECT {store._SEGMENT_COLUMNS} FROM segments g WHERE g.sitting_id = ? ORDER BY g.start_ms",
            (random_sitting,),
        ).fetchall()
        examples, _local, signatures = references.cached_references(conn)
        _idents, beliefs = autotag._score_and_decode_sitting(
            conn, rows, wanted={int(rows[0]["id"])},
            notes_by_segment=store._notes_for_segments(conn, rows),
            examples=examples, signatures=signatures,
            share_weights=store.shingles.idf(signatures),
        )
    finally:
        conn.close()

    belief = beliefs[int(rows[0]["id"])]
    assert belief.winner_kind == "unknown" and belief.chosen is None
    band = sequence.band(
        belief,
        auto_probability=settings.autotag_auto_probability,
        prompt_probability=settings.autotag_prompt_probability,
        min_notes=settings.autotag_min_notes,
    )
    assert band == "none"


def test_calibration_auto_probability_uses_real_repertoire_piece_count(
    client, monkeypatch: pytest.MonkeyPatch
) -> None:
    """calibration.auto_probability receives only real repertoire piece count (never UNKNOWN,
    TECHNIQUE, or ignored segments), so crossing CROWDED_PIECES=8 responds strictly to pieces."""
    piece_ids: list[int] = []
    for idx in range(8):
        pid = _create_piece(client, f"Piece {idx}")
        piece_ids.append(pid)
        base_pitch = 36 + idx * 5
        pitches = [base_pitch + (k % 5) * (1 + (idx % 3)) for k in range(10)]
        sid = _ingest_sitting([pitches], start_ms=BASE_MS + idx * STEP_MS)
        client.patch(f"/api/practice/segments/{store.ensure_segments(sid)[0].id}", json={"piece_id": pid})

    for extra in range(5):
        pitches = [72 + ((k + extra) % 6) for k in range(10)]
        sid = _ingest_sitting([pitches], start_ms=BASE_MS + (10 + extra) * STEP_MS)
        _set_disp(client, store.ensure_segments(sid)[0].id, "technique" if extra < 3 else "ignored")

    seen_pieces: list[int] = []
    real_auto_probability = store.calibration.auto_probability

    def spy_auto_probability(*, notes: int, pieces: int, base: float) -> float | None:
        seen_pieces.append(pieces)
        return real_auto_probability(notes=notes, pieces=pieces, base=base)

    monkeypatch.setattr(store.calibration, "auto_probability", spy_auto_probability)

    p0_pitches = [36 + (k % 5) for k in range(10)]
    query_8 = _ingest_sitting([p0_pitches], start_ms=BASE_MS + 20 * STEP_MS)
    detail_8 = client.get(f"/api/practice/sittings/{query_8}").json()
    assert seen_pieces and all(count == 8 for count in seen_pieces)
    assert detail_8["segments"][0]["piece_id"] == piece_ids[0]

    p8 = _create_piece(client, "Piece 8")
    p8_sid = _ingest_sitting([[84 + (k % 4) * 2 for k in range(10)]], start_ms=BASE_MS + 21 * STEP_MS)
    client.patch(f"/api/practice/segments/{store.ensure_segments(p8_sid)[0].id}", json={"piece_id": p8})

    seen_pieces.clear()
    query_9 = _ingest_sitting([p0_pitches], start_ms=BASE_MS + 22 * STEP_MS)
    detail_9 = client.get(f"/api/practice/sittings/{query_9}").json()
    assert seen_pieces and all(count == 9 for count in seen_pieces)
    assert detail_9["segments"][0]["piece_id"] is None
    assert detail_9["segments"][0]["candidates"][0]["band"] == "suggest"


def test_mixed_sitting_clamps_nonnegative_and_all_ignored_excluded_from_streak_and_analytics(
    conn, client
) -> None:
    """Mixed sitting durations clamp >= 0 across sittings/analytics/portrait, and toggling a
    sitting to all-ignored excludes it from streak, calendar, sources, summary, and portrait."""
    today, yesterday = date.today(), date.today() - timedelta(days=1)

    yest_sid = _insert_dated_sitting(conn, yesterday, 5.0)
    _insert_seg(conn, yest_sid, (0, 1_500, "technique"))

    today_sid = _insert_dated_sitting(conn, today, 2.0)
    _insert_seg(conn, today_sid, (0, 300_000, "ignored"))
    active_seg = _insert_seg(conn, today_sid, (300_001, 301_000, None))

    today_row = next(row for row in client.get("/api/practice/sittings").json() if row["id"] == today_sid)
    assert today_row["duration_s"] == 0.0
    cal_today = next(d for d in analytics.calendar(conn, 7) if d.date == today.isoformat())
    assert cal_today.sittings == 1 and cal_today.minutes == 0.0
    assert analytics.sources(conn, 7)[0].minutes == 5.0
    assert analytics.streak(conn).days == 2
    assert analytics.summary(conn, days=30).streak_days == 2
    assert portrait.portrait(conn, 90).minutes == 5.0

    _set_disp(client, active_seg, "ignored")

    assert [row["id"] for row in client.get("/api/practice/sittings").json()] == [yest_sid]
    cal_after = next(d for d in analytics.calendar(conn, 7) if d.date == today.isoformat())
    assert cal_after.sittings == 0 and cal_after.minutes == 0.0
    assert analytics.streak(conn).days == 1
    summary_after = analytics.summary(conn, days=30)
    assert summary_after.streak_days == 1 and summary_after.today_minutes == 0.0
    assert summary_after.total_notes == 4 and portrait.portrait(conn, 90).notes == 4


def test_raw_note_events_and_sittings_counts_never_decrease_on_ignored_toggles(
    conn, client
) -> None:
    """Raw note_events and sittings table counts (and /api/practice/status) never decrease
    across disposition toggles to 'ignored' and back."""
    sid = _ingest_sitting([PIECE_A, PIECE_B], start_ms=BASE_MS)
    segs = store.ensure_segments(sid)
    assert len(segs) == 2

    raw_sittings = conn.execute("SELECT COUNT(*) FROM sittings").fetchone()[0]
    raw_notes = conn.execute("SELECT COUNT(*) FROM note_events").fetchone()[0]
    assert raw_sittings == 1 and raw_notes == 16

    for seg_id, disposition in (
        (segs[0].id, "technique"), (segs[0].id, "ignored"),
        (segs[1].id, "ignored"), (segs[0].id, None), (segs[0].id, "ignored"),
    ):
        _set_disp(client, seg_id, disposition)
        assert conn.execute("SELECT COUNT(*) FROM sittings").fetchone()[0] == raw_sittings
        assert conn.execute("SELECT COUNT(*) FROM note_events").fetchone()[0] == raw_notes
        status = client.get("/api/practice/status").json()
        assert status["sittings"] == raw_sittings and status["notes"] == raw_notes
        assert len(client.get(f"/api/practice/sittings/{sid}/notes").json()["notes"]) == raw_notes
