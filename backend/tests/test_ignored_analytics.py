"""Exclusion of `ignored` segments and all-ignored sittings from listing and analytics."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

from app.practice import analytics, store
from app.practice.store_core import list_sittings_conn


def _insert_sitting(
    conn,
    day: date,
    minutes: float,
    *,
    hour: int = 18,
    source: str = "web_midi",
    notes_at_ms: list[int] | None = None,
) -> int:
    start = datetime.combine(day, time(hour, 0))
    start_ms = int(start.timestamp() * 1000)
    end_ms = start_ms + int(minutes * 60_000)
    cursor = conn.execute(
        "INSERT INTO sittings (started_ms, ended_ms, started_at, ended_at, local_date, source)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (start_ms, end_ms, store.utc_text(start_ms), store.utc_text(end_ms), day.isoformat(), source),
    )
    sitting_id = int(cursor.lastrowid)
    for index, onset_ms in enumerate(notes_at_ms or ()):
        conn.execute(
            "INSERT INTO note_events (sitting_id, onset_ms, duration_ms, pitch, velocity, channel)"
            " VALUES (?, ?, 300, ?, 75, 0)",
            (sitting_id, onset_ms, 60 + (index % 12)),
        )
    conn.commit()
    return sitting_id


def _insert_segment(
    conn,
    sitting_id: int,
    start_ms: int,
    end_ms: int,
    *,
    disposition: str | None = None,
    practice_kind: str | None = None,
    practice_kind_basis: str | None = None,
) -> int:
    cursor = conn.execute(
        "INSERT INTO segments"
        " (sitting_id, start_ms, end_ms, disposition, practice_kind, practice_kind_basis)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (sitting_id, start_ms, end_ms, disposition, practice_kind, practice_kind_basis),
    )
    conn.commit()
    return int(cursor.lastrowid)


def test_list_sittings_conn_and_endpoint_filter_ignored_while_status_stays_raw(
    conn, client
) -> None:
    today = date.today()
    yesterday = today - timedelta(days=1)

    # 0-segment sitting -> remains visible.
    unsegmented_id = _insert_sitting(
        conn, yesterday, 5.0, hour=10, notes_at_ms=[0, 500]
    )

    # Mixed sitting: 10 min total, 4 min ignored [0..240_000] (2 notes), 6 min active [300_000..360_000] (3 notes).
    mixed_id = _insert_sitting(
        conn,
        today,
        10.0,
        hour=12,
        notes_at_ms=[0, 120_000, 300_000, 310_000, 320_000],
    )
    _insert_segment(conn, mixed_id, 0, 240_000, disposition="ignored")
    _insert_segment(conn, mixed_id, 300_000, 360_000, disposition="technique")

    # All-ignored sitting: 8 min, 2 notes -> hidden by default, visible with include_ignored=True.
    all_ignored_id = _insert_sitting(
        conn, today, 8.0, hour=14, notes_at_ms=[0, 1_000]
    )
    _insert_segment(conn, all_ignored_id, 0, 60_000, disposition="ignored")

    filtered = list_sittings_conn(conn, 20)
    assert [s.id for s in filtered] == [mixed_id, unsegmented_id]

    mixed_row = next(s for s in filtered if s.id == mixed_id)
    assert mixed_row.duration_s == 360.0  # 600 - 240 (Q3=A)
    assert mixed_row.note_count == 3
    assert mixed_row.segment_count == 1

    unseg_row = next(s for s in filtered if s.id == unsegmented_id)
    assert unseg_row.duration_s == 300.0
    assert unseg_row.note_count == 2
    assert unseg_row.segment_count == 0

    with_ignored = list_sittings_conn(conn, 20, include_ignored=True)
    assert [s.id for s in with_ignored] == [all_ignored_id, mixed_id, unsegmented_id]
    raw_mixed = next(s for s in with_ignored if s.id == mixed_id)
    assert raw_mixed.duration_s == 600.0
    assert raw_mixed.note_count == 5
    assert raw_mixed.segment_count == 2

    # HTTP GET /api/practice/sittings mirrors include_ignored flag.
    http_default = client.get("/api/practice/sittings").json()
    assert [row["id"] for row in http_default] == [mixed_id, unsegmented_id]

    http_all = client.get("/api/practice/sittings?include_ignored=true").json()
    assert [row["id"] for row in http_all] == [all_ignored_id, mixed_id, unsegmented_id]

    # GET /api/practice/status stays raw (counts all sittings and all notes).
    status = client.get("/api/practice/status").json()
    assert status["sittings"] == 3
    assert status["notes"] == 9


def test_effective_sitting_duration_clamps_to_zero_if_ignored_exceeds_span(conn) -> None:
    today = date.today()
    sitting_id = _insert_sitting(conn, today, 2.0, notes_at_ms=[0, 60_000])
    # Artificial oversized ignored span + one active segment so sitting is mixed.
    _insert_segment(conn, sitting_id, 0, 300_000, disposition="ignored")
    _insert_segment(conn, sitting_id, 300_001, 301_000, disposition=None)

    rows = list_sittings_conn(conn, 10)
    assert len(rows) == 1
    assert rows[0].duration_s == 0.0


def test_calendar_and_sources_exclude_ignored_and_keep_technique_and_journal(conn) -> None:
    today = date.today()
    two_days_ago = today - timedelta(days=2)

    # Two days ago: only an all-ignored sight_reading sitting + a journal entry.
    sr_ignored_id = _insert_sitting(
        conn, two_days_ago, 12.0, hour=11, source="sight_reading", notes_at_ms=[0, 500, 1_000]
    )
    _insert_segment(conn, sr_ignored_id, 0, 2_000, disposition="ignored")

    piece_id = int(
        conn.execute("INSERT INTO pieces (title, status) VALUES ('Etude', 'active')").lastrowid
    )
    conn.execute(
        "INSERT INTO piece_journal (piece_id, entry_date, content, practice_minutes)"
        " VALUES (?, ?, 'mental score reading', 15)",
        (piece_id, two_days_ago.isoformat()),
    )

    # Today: mixed web_midi sitting (10 min total, 3 min ignored, 7 min technique).
    mixed_id = _insert_sitting(
        conn,
        today,
        10.0,
        hour=15,
        source="web_midi",
        notes_at_ms=[100, 200, 200_000, 200_500, 201_000],
    )
    _insert_segment(conn, mixed_id, 0, 180_000, disposition="ignored")
    _insert_segment(conn, mixed_id, 180_000, 600_000, disposition="technique")
    conn.commit()

    cal = {day.date: day for day in analytics.calendar(conn, 7)}
    day_ig = cal[two_days_ago.isoformat()]
    assert day_ig.sittings == 0
    assert day_ig.minutes == 0.0
    assert day_ig.notes == 0
    assert day_ig.written_minutes == 15.0
    assert day_ig.written_entries == 1

    day_today = cal[today.isoformat()]
    assert day_today.sittings == 1
    assert day_today.minutes == 7.0
    assert day_today.notes == 3

    splits = {row.source: row for row in analytics.sources(conn, 7)}
    assert set(splits) == {"web_midi"}
    assert splits["web_midi"].minutes == 7.0
    assert splits["web_midi"].notes == 3


def test_streak_ignores_all_ignored_days_but_keeps_mixed_technique_and_unsegmented(conn) -> None:
    today = date.today()
    yesterday = today - timedelta(days=1)
    two_days_ago = today - timedelta(days=2)
    three_days_ago = today - timedelta(days=3)

    # Today: all-ignored only -> does NOT count as practised today.
    ig_today = _insert_sitting(conn, today, 5.0, notes_at_ms=[0, 500])
    _insert_segment(conn, ig_today, 0, 1_000, disposition="ignored")

    # Yesterday: technique sitting -> counts.
    tech_yest = _insert_sitting(conn, yesterday, 5.0, notes_at_ms=[0, 500])
    _insert_segment(conn, tech_yest, 0, 1_000, disposition="technique")

    # Two days ago: all-ignored sitting -> missed day (1 rest day forgiven by grace rule).
    ig_two = _insert_sitting(conn, two_days_ago, 5.0, notes_at_ms=[0, 500])
    _insert_segment(conn, ig_two, 0, 1_000, disposition="ignored")

    # Three days ago: 0-segment sitting -> counts.
    _insert_sitting(conn, three_days_ago, 5.0, notes_at_ms=[0, 500])

    run = analytics.streak(conn)
    # Run starts at yesterday (today not actively played), bridges two_days_ago via 1 grace day,
    # and includes three_days_ago -> 3 days with 1 grace day used.
    assert run.days == 3
    assert run.grace_used == 1


def test_kinds_breakdown_and_summary_exclude_ignored_and_keep_technique(conn) -> None:
    today = date.today()
    old_day = today - timedelta(days=60)

    # Old sitting (outside 30-day window, inside all-time summary totals): all-ignored with a stray note.
    old_ig = _insert_sitting(conn, old_day, 20.0, notes_at_ms=[0, 500, 900_000])
    _insert_segment(conn, old_ig, 0, 1_000, disposition="ignored")

    # Today: mixed sitting (10 min span): 2-min ignored segment + 3-min technique + 5-min manual slow.
    mixed_id = _insert_sitting(
        conn,
        today,
        10.0,
        hour=16,
        notes_at_ms=[100, 200, 150_000, 350_000, 351_000],
    )
    _insert_segment(
        conn,
        mixed_id,
        0,
        120_000,
        disposition="ignored",
        practice_kind="memory",
        practice_kind_basis="manual",
    )
    _insert_segment(conn, mixed_id, 120_000, 300_000, disposition="technique")
    _insert_segment(
        conn,
        mixed_id,
        300_000,
        600_000,
        disposition=None,
        practice_kind="slow",
        practice_kind_basis="manual",
    )

    kinds = {row.kind: row for row in analytics.kinds_breakdown(conn, 30)}
    assert "memory" not in kinds
    assert kinds["slow"].minutes == 5.0
    assert kinds["slow"].notes == 2
    assert kinds["slow"].segments == 1
    assert kinds[None].minutes == 3.0
    assert kinds[None].notes == 1
    assert kinds[None].segments == 1

    summary = analytics.summary(conn, days=30, recent=10)
    assert summary.total_minutes == 8.0
    assert summary.total_notes == 3
    assert summary.today_minutes == 8.0
    assert summary.streak_days == 1
    assert [s.id for s in summary.recent] == [mixed_id]
    assert summary.recent[0].duration_s == 480.0
    assert summary.recent[0].note_count == 3
    assert summary.recent[0].segment_count == 2
