"""Sittings, segments and their mutations.

Ported from the standalone logger's ``test_segments.py``, with the additions this
app brings: metrics, real piece foreign keys, and sight-reading tagging.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from app.config import settings
from app.db import connect
from app.practice import store
from app.practice.models import EventBatch, WireMark, WireNote, WirePedal
from tests.conftest import phrase_offsets

# 2023-11-15 01:30:00 UTC: safely in the past, so sittings read as "closed".
BASE_MS = 1_700_011_800_000
#: Long enough after BASE_MS that any sitting is closed.
LATER_MS = BASE_MS + 10_000_000


def batch(offsets: list[int], *, source: str = "web_midi", tz: int = 0) -> EventBatch:
    return EventBatch(
        tz_offset_minutes=tz,
        source=source,
        events=[
            WireNote(
                epoch_ms=BASE_MS + offset,
                pitch=60 + index,
                velocity=70,
                duration_ms=300,
                channel=0,
            )
            for index, offset in enumerate(offsets)
        ],
    )


def _prepared() -> int:
    return store.ingest(batch([0, 500, 1_000])).sitting_id


# --- ingest ---------------------------------------------------------------


def test_one_batch_creates_one_sitting(fresh_db) -> None:
    result = store.ingest(batch([0, 500, 1_000]))
    assert (result.accepted, result.duplicates) == (3, 0)
    sittings = store.list_sittings()
    assert len(sittings) == 1
    assert sittings[0].note_count == 3
    assert sittings[0].duration_s == 1.3


def test_reposting_a_batch_adds_nothing(fresh_db) -> None:
    first = store.ingest(batch([0, 500]))
    second = store.ingest(batch([0, 500]))
    assert (first.accepted, first.duplicates) == (2, 0)
    assert (second.accepted, second.duplicates) == (0, 2)
    assert second.sitting_id == first.sitting_id
    assert len(store.list_sittings()) == 1


def test_a_long_silence_splits_sittings(fresh_db) -> None:
    store.ingest(batch([0, 500]))
    store.ingest(batch([600_000, 600_500]))
    assert len(store.list_sittings()) == 2


def test_a_batch_spanning_the_gap_creates_two_sittings(fresh_db) -> None:
    store.ingest(batch([0, 500, 900_000]))
    assert len(store.list_sittings()) == 2


def test_replaying_a_batch_spanning_two_sittings_is_idempotent(fresh_db) -> None:
    """Regression: a retried older batch must not be appended to the newest
    sitting. Bounding only the upper gap did exactly that, storing the earlier
    notes with a negative onset and inventing a boundary."""
    payload = batch([0, 500, 900_000, 900_500])
    first = store.ingest(payload)
    second = store.ingest(payload)
    assert (first.accepted, first.duplicates) == (4, 0)
    assert (second.accepted, second.duplicates) == (0, 4)
    assert sorted(row.note_count for row in store.list_sittings()) == [2, 2]


def test_no_event_is_stored_before_its_sitting_start(fresh_db) -> None:
    payload = batch([0, 500, 900_000, 900_500])
    store.ingest(payload)
    store.ingest(payload)
    conn = connect()
    try:
        negative = conn.execute(
            "SELECT COUNT(*) FROM note_events WHERE onset_ms < 0"
        ).fetchone()[0]
    finally:
        conn.close()
    assert negative == 0


def test_timezone_offset_moves_the_local_date(fresh_db) -> None:
    # 2023-11-15 01:30:00 UTC is still 2023-11-14 in UTC-3. An instant that lands
    # on the same local day in both offsets would prove only that the column is
    # populated, not that the offset is applied.
    store.ingest(
        EventBatch(
            tz_offset_minutes=-180,
            events=[
                WireNote(
                    epoch_ms=BASE_MS, pitch=60, velocity=70, duration_ms=100, channel=0
                )
            ],
        )
    )
    assert store.list_sittings()[0].local_date == "2023-11-14"


def test_an_empty_batch_is_rejected(fresh_db) -> None:
    with pytest.raises(store.InvalidRequest):
        store.ingest(EventBatch(tz_offset_minutes=0, events=[]))


# --- the sustain pedal ----------------------------------------------------


def pedal_batch(offsets: list[int], *, value: int = 127, events: list[int] | None = None):
    """A batch of pedal moves, optionally with notes of its own."""
    return EventBatch(
        tz_offset_minutes=0,
        events=[
            WireNote(
                epoch_ms=BASE_MS + offset,
                pitch=60 + index,
                velocity=70,
                duration_ms=300,
                channel=0,
            )
            for index, offset in enumerate(events or [])
        ],
        pedals=[
            WirePedal(epoch_ms=BASE_MS + offset, value=value, channel=0) for offset in offsets
        ],
    )


def test_a_pedal_move_is_stored_against_its_sitting(fresh_db) -> None:
    sitting_id = _prepared()
    result = store.ingest(pedal_batch([400], value=127))

    assert result.pedals_accepted == 1
    assert result.pedals_ignored == 0
    assert result.sitting_id == sitting_id, "the pedal joins the sitting the notes opened"
    stored = store.sitting_notes(sitting_id)
    assert [(item.onset_ms, item.value) for item in stored.pedals] == [(400, 127)]


def test_notes_and_pedals_travel_in_one_batch(fresh_db) -> None:
    """The first batch of a sitting can carry both, and the pedal's onset has to
    be measured from the sitting the notes just created."""
    result = store.ingest(pedal_batch([200], events=[0, 500]))
    assert (result.accepted, result.pedals_accepted) == (2, 1)

    stored = store.sitting_notes(result.sitting_id)
    assert [item.onset_ms for item in stored.notes] == [0, 500]
    assert [item.onset_ms for item in stored.pedals] == [200]


def test_a_pedal_with_no_sitting_around_it_is_dropped(fresh_db) -> None:
    """Not practice, and not allowed to invent a sitting: a foot resting on the
    pedal while the player is away must not open one."""
    store.ingest(batch([0, 500]))
    before = len(store.list_sittings())

    result = store.ingest(pedal_batch([60 * 60 * 1000], value=127))

    assert result.pedals_ignored == 1
    assert result.pedals_accepted == 0
    assert result.sitting_id is None, "there is nothing to report a sitting for"
    assert len(store.list_sittings()) == before


def test_a_pedal_does_not_extend_a_sitting(fresh_db) -> None:
    """The sitting's end is the last *note*. Letting a pedal move push it out
    would keep a sitting open for as long as a foot rests on the pedal."""
    sitting_id = _prepared()
    before = next(row for row in store.list_sittings() if row.id == sitting_id).duration_s

    store.ingest(pedal_batch([60_000], value=127))

    after = next(row for row in store.list_sittings() if row.id == sitting_id).duration_s
    assert after == before


def test_a_retried_pedal_batch_does_not_double_the_moves(fresh_db) -> None:
    sitting_id = _prepared()
    assert store.ingest(pedal_batch([400], value=127)).pedals_accepted == 1
    assert store.ingest(pedal_batch([400], value=127)).pedals_accepted == 0

    assert len(store.sitting_notes(sitting_id).pedals) == 1


def test_both_halves_of_a_pedal_press_are_kept(fresh_db) -> None:
    """Down and up are two rows, not one interval: a release that never arrives
    must not leave a note sounding past the end of the sitting."""
    sitting_id = _prepared()
    store.ingest(pedal_batch([400], value=127))
    store.ingest(pedal_batch([1_200], value=0))

    stored = store.sitting_notes(sitting_id)
    assert [(item.onset_ms, item.value) for item in stored.pedals] == [(400, 127), (1_200, 0)]


def test_a_sitting_without_pedalling_reports_none(fresh_db) -> None:
    """The field is additive on the wire, so an old client must read as "no
    pedalling" rather than as a missing key."""
    sitting_id = _prepared()
    assert store.sitting_notes(sitting_id).pedals == []


# --- segmentation ---------------------------------------------------------


def test_a_closed_sitting_is_segmented_once(fresh_db) -> None:
    sitting_id = _prepared()
    segments = store.ensure_segments(sitting_id, now_ms=LATER_MS)
    assert len(segments) == 1
    assert segments[0].start_ms == 0
    assert segments[0].end_ms == 1_300
    assert segments[0].note_count == 3


def test_segments_carry_their_metrics(fresh_db) -> None:
    sitting_id = _prepared()
    metrics = store.ensure_segments(sitting_id, now_ms=LATER_MS)[0].metrics
    assert metrics is not None
    assert metrics.note_count == 3
    assert metrics.duration_s == 1.3
    assert metrics.mean_velocity == 70.0
    # Three notes 500 ms apart are three attacks at 120 BPM.
    assert metrics.median_tempo == 120.0


def test_an_open_sitting_is_not_segmented(fresh_db) -> None:
    """Materialising boundaries mid-performance would freeze a partial view."""
    store.ingest(batch([0]))
    assert store.ensure_segments(1, now_ms=BASE_MS + 1_000) == []
    detail = store.sitting_detail(1, now_ms=BASE_MS + 1_000)
    assert detail.closed is False
    assert detail.segments == []


def test_two_phrases_become_two_segments(fresh_db) -> None:
    sitting_id = store.ingest(batch(phrase_offsets(0, 8) + phrase_offsets(30_000, 8))).sitting_id
    segments = store.ensure_segments(sitting_id, now_ms=LATER_MS)
    assert len(segments) == 2
    assert [segment.note_count for segment in segments] == [8, 8]


def test_existing_segments_are_never_recomputed(fresh_db) -> None:
    sitting_id = _prepared()
    first = store.ensure_segments(sitting_id, now_ms=LATER_MS)
    conn = connect()
    try:
        conn.execute("BEGIN")
        conn.execute("UPDATE segments SET end_ms = 999 WHERE id = ?", (first[0].id,))
        conn.execute("COMMIT")
    finally:
        conn.close()
    again = store.ensure_segments(sitting_id, now_ms=LATER_MS)
    assert again[0].end_ms == 999


def test_missing_sitting_is_not_found(fresh_db) -> None:
    with pytest.raises(store.NotFound):
        store.ensure_segments(999, now_ms=LATER_MS)


def test_missing_sitting_detail_is_not_found(fresh_db) -> None:
    with pytest.raises(store.NotFound):
        store.sitting_detail(999, now_ms=LATER_MS)


def test_zero_duration_note_stays_in_its_own_segment(fresh_db) -> None:
    result = store.ingest(
        EventBatch(
            tz_offset_minutes=0,
            events=[
                WireNote(
                    epoch_ms=BASE_MS, pitch=60, velocity=70, duration_ms=0, channel=0
                )
            ],
        )
    )
    segments = store.ensure_segments(result.sitting_id, now_ms=LATER_MS)
    assert segments[0].note_count == 1


# --- labelling ------------------------------------------------------------


def _piece(client, title: str, **extra) -> int:
    body = {"title": title, "status": "active", **extra}
    return client.post("/api/repertoire/pieces", json=body).json()["id"]


def test_assigning_a_piece_records_a_manual_label(fresh_db, client) -> None:
    sitting_id = _prepared()
    segments = store.ensure_segments(sitting_id, now_ms=LATER_MS)
    piece_id = _piece(client, "Ballade No. 1", key="g")

    updated = store.assign_piece(segments[0].id, piece_id)
    assert updated[0].piece_id == piece_id
    assert updated[0].piece_title == "Ballade No. 1"
    assert updated[0].identified_by == "manual"
    assert updated[0].confidence == 1.0
    assert updated[0].source == "repertoire"


def test_assigning_an_unknown_piece_is_rejected(fresh_db) -> None:
    sitting_id = _prepared()
    segments = store.ensure_segments(sitting_id, now_ms=LATER_MS)
    with pytest.raises(store.InvalidRequest):
        store.assign_piece(segments[0].id, 9999)


def test_clearing_a_label_removes_it(fresh_db, client) -> None:
    sitting_id = _prepared()
    segments = store.ensure_segments(sitting_id, now_ms=LATER_MS)
    piece_id = _piece(client, "Ballade")
    store.assign_piece(segments[0].id, piece_id)
    cleared = store.assign_piece(segments[0].id, None)
    assert cleared[0].piece_id is None
    assert cleared[0].identified_by is None
    assert cleared[0].source is None


def test_deleting_a_piece_orphans_the_segment_not_the_history(fresh_db, client) -> None:
    sitting_id = _prepared()
    segments = store.ensure_segments(sitting_id, now_ms=LATER_MS)
    piece_id = _piece(client, "Ballade")
    store.assign_piece(segments[0].id, piece_id)

    client.delete(f"/api/repertoire/pieces/{piece_id}")

    detail = store.sitting_detail(sitting_id, now_ms=LATER_MS)
    assert detail.segments[0].piece_id is None
    assert detail.segments[0].note_count == 3
    assert detail.note_count == 3


# --- split and merge ------------------------------------------------------


def test_split_creates_a_second_segment_from_the_same_notes(fresh_db) -> None:
    sitting_id = _prepared()
    segments = store.ensure_segments(sitting_id, now_ms=LATER_MS)

    after = store.split_segment(segments[0].id, 700)
    assert len(after) == 2
    assert [segment.note_count for segment in after] == [2, 1]
    assert after[0].start_ms == 0
    assert after[0].end_ms == 800
    assert after[1].start_ms == 1_000
    assert sum(segment.note_count for segment in after) == 3


def test_split_refreshes_metrics_for_both_halves(fresh_db) -> None:
    sitting_id = _prepared()
    segments = store.ensure_segments(sitting_id, now_ms=LATER_MS)
    after = store.split_segment(segments[0].id, 700)
    # Two metrics rows now exist, one per segment, and the total note count is
    # conserved — the check that a merge or split has not silently dropped notes.
    assert [segment.metrics.note_count for segment in after] == [2, 1]
    # Two notes 500 ms apart are 120 BPM; a single note has no tempo at all.
    assert after[0].metrics.median_tempo == 120.0
    assert after[1].metrics.median_tempo is None


def test_split_outside_the_segment_is_rejected(fresh_db) -> None:
    sitting_id = _prepared()
    segments = store.ensure_segments(sitting_id, now_ms=LATER_MS)
    for bad in (0, 1_300, 5_000):
        with pytest.raises(store.InvalidRequest):
            store.split_segment(segments[0].id, bad)


def test_split_that_would_empty_a_side_is_rejected(fresh_db) -> None:
    sitting_id = _prepared()
    segments = store.ensure_segments(sitting_id, now_ms=LATER_MS)
    with pytest.raises(store.InvalidRequest):
        store.split_segment(segments[0].id, 1_200)


def test_split_carries_the_sight_reading_label_to_both_halves(fresh_db) -> None:
    """A boundary is a statement about phrasing, not about what was practised."""
    sitting_id = store.ingest(batch([0, 500, 1_000], source="sight_reading")).sitting_id
    segments = store.ensure_segments(sitting_id, now_ms=LATER_MS)
    assert segments[0].source == "sight_reading"
    after = store.split_segment(segments[0].id, 700)
    assert [segment.source for segment in after] == ["sight_reading", "sight_reading"]


def test_merge_rejoins_a_split_and_keeps_the_label(fresh_db, client) -> None:
    sitting_id = _prepared()
    segments = store.ensure_segments(sitting_id, now_ms=LATER_MS)
    piece_id = _piece(client, "Ballade")
    store.assign_piece(segments[0].id, piece_id)

    parts = store.split_segment(segments[0].id, 700)
    left, right = parts[0], parts[1]
    merged = store.merge_segments(left.id, right.id)
    assert len(merged) == 1
    assert merged[0].start_ms == 0
    assert merged[0].end_ms == 1_300
    assert merged[0].piece_id == piece_id
    assert merged[0].note_count == 3


def test_merging_non_adjacent_segments_is_rejected(fresh_db) -> None:
    phrases = phrase_offsets(0, 8) + phrase_offsets(30_000, 8) + phrase_offsets(60_000, 8)
    sitting_id = store.ingest(batch(phrases)).sitting_id
    segments = store.ensure_segments(sitting_id, now_ms=LATER_MS)
    assert len(segments) == 3
    with pytest.raises(store.InvalidRequest):
        store.merge_segments(segments[0].id, segments[2].id)


def test_merge_rejects_itself_and_missing_segments(fresh_db) -> None:
    sitting_id = _prepared()
    segments = store.ensure_segments(sitting_id, now_ms=LATER_MS)
    with pytest.raises(store.InvalidRequest):
        store.merge_segments(segments[0].id, segments[0].id)
    with pytest.raises(store.NotFound):
        store.merge_segments(segments[0].id, 9999)


def test_resegment_refuses_to_discard_labels_without_confirmation(fresh_db, client) -> None:
    sitting_id = _prepared()
    segments = store.ensure_segments(sitting_id, now_ms=LATER_MS)
    store.assign_piece(segments[0].id, _piece(client, "Ballade"))

    with pytest.raises(store.ConfirmationRequired):
        store.resegment_sitting(sitting_id, now_ms=LATER_MS)

    refreshed = store.resegment_sitting(sitting_id, confirm=True, now_ms=LATER_MS)
    assert len(refreshed) == 1
    assert refreshed[0].piece_id is None


def test_resegment_absorbs_notes_that_arrived_after_segmentation(fresh_db) -> None:
    """The stale-boundary case that makes the endpoint necessary."""
    sitting_id = store.ingest(batch(phrase_offsets(0, 8))).sitting_id
    store.ensure_segments(sitting_id, now_ms=LATER_MS)
    # A phrase that arrived after the sitting was segmented, past any pause the rule
    # could have read as part of the first.
    store.ingest(batch(phrase_offsets(40_000, 8)))

    detail = store.sitting_detail(sitting_id, now_ms=LATER_MS)
    covered = sum(segment.note_count for segment in detail.segments)
    assert covered == 8
    assert detail.note_count == 16

    refreshed = store.resegment_sitting(sitting_id, confirm=True, now_ms=LATER_MS)
    assert len(refreshed) == 2
    assert sum(segment.note_count for segment in refreshed) == 16


def test_resegment_missing_sitting_is_not_found(fresh_db) -> None:
    with pytest.raises(store.NotFound):
        store.resegment_sitting(999, confirm=True, now_ms=LATER_MS)


# --- configuration --------------------------------------------------------


def test_the_ported_gaps_are_still_the_ported_defaults() -> None:
    """The port must not quietly retune the thresholds the behaviour rests on.

    `segment_gap_s` is the deliberate exception: 20 s was measured against a real
    session and missed every piece change in it (they sat on 9.5 s and 11.7 s gaps),
    so it is 8 s. It is listed here explicitly rather than dropped from the test, so
    that the difference reads as a decision instead of as drift.
    """
    assert settings.sitting_gap_s == 300
    assert settings.restart_gap_ms == 3000
    assert settings.attack_window_ms == 50
    assert settings.segment_gap_s == 8, "deliberately retuned — see config.py"


# --- closing a sitting because the piano went away -------------------------


def test_a_sitting_can_be_closed_without_waiting_out_the_silence(fresh_db) -> None:
    """Switching the piano off is a far sooner answer to "are they done?" than five
    minutes of silence, and it is what makes the sitting appear on the dashboard."""
    sitting_id = store.ingest(batch([0, 500, 1_000])).sitting_id
    # Far too soon for the silence to have closed it: the gap is five minutes.
    assert store.ensure_segments(sitting_id, now_ms=BASE_MS + 10_000) == []

    # Ten seconds of quiet, which is past `close_quiet_ms` and nowhere near the
    # five-minute silence the sitting would otherwise wait for.
    outcome = store.close_open_sitting(now_ms=BASE_MS + 10_000)
    assert outcome.sitting_id == sitting_id
    assert outcome.reason == "closed"

    segments = store.ensure_segments(sitting_id, now_ms=BASE_MS + 10_000)
    assert len(segments) == 1, "closed means closed: the boundaries exist at once"


def test_closing_takes_no_more_notes(fresh_db) -> None:
    """A note after the piano comes back is a *new* sitting, not a continuation of
    the one the player ended by switching off."""
    first = store.ingest(batch([0, 500])).sitting_id
    assert store.close_open_sitting(now_ms=BASE_MS + 10_000).sitting_id == first

    second = store.ingest(batch([2_000, 2_500])).sitting_id
    assert second != first
    assert len(store.list_sittings()) == 2


def test_closing_while_notes_are_still_arriving_is_refused(fresh_db) -> None:
    """A device blip mid-session — a USB hiccup, a statechange race — must not cut a
    sitting in half. `close_quiet_ms` is the guard, and it is the reason the client
    can report the event without judging it."""
    import time

    base = int(time.time() * 1000)
    events = [
        WireNote(epoch_ms=base - 500, pitch=60, velocity=70, duration_ms=200, channel=0),
        WireNote(epoch_ms=base - 200, pitch=62, velocity=70, duration_ms=200, channel=0),
    ]
    sitting_id = store.ingest(EventBatch(tz_offset_minutes=0, events=events)).sitting_id

    refused = store.close_open_sitting(now_ms=base)
    assert refused.sitting_id is None
    assert refused.reason == "still playing", "and it says so, rather than looking idle"
    assert store.close_open_sitting(now_ms=base, quiet_ms=0).sitting_id == sitting_id, (
        "and the guard can be dropped when the caller knows better"
    )


def test_nothing_to_close_is_not_an_error(fresh_db) -> None:
    assert store.close_open_sitting(now_ms=BASE_MS).reason == "nothing open"

    store.ingest(batch([0, 500]))
    assert store.close_open_sitting(now_ms=BASE_MS + 10_000).sitting_id is not None, (
        "the first call closes it"
    )
    assert store.close_open_sitting(now_ms=BASE_MS + 10_000).reason == "nothing open", (
        "and the second finds nothing open"
    )


def test_a_long_forgotten_sitting_is_not_closed_by_a_stray_device_event(fresh_db) -> None:
    """The piano being plugged back in days later must not "close" a sitting that the
    silence closed long ago — there is nothing to close by then."""
    store.ingest(batch([0, 500]))
    assert store.close_open_sitting(now_ms=BASE_MS + 10_000).sitting_id is not None

    # Days later the device reappears. The sitting is long closed, and the lookback
    # is what stops a stray event from reaching back and touching it.
    assert store.close_open_sitting(now_ms=BASE_MS + 3 * 24 * 60 * 60 * 1000).sitting_id is None


# --------------------------------------------------------------------------
# Phase 18a — the journal's minutes, and the history a re-segment used to eat
# --------------------------------------------------------------------------


def test_the_calendar_keeps_written_time_apart_from_measured_time(fresh_db) -> None:
    """Journal minutes are a second series and are never added to the measured one.

    A session can be both played and written about, so summing them would count it
    twice — which is the rule the per-piece view already follows. Both are put on the
    same day here, which is the only arrangement in which adding them would show.
    """
    import datetime
    import time

    # A sitting spanning a minute, today, so the measured series is non-zero on the
    # same day the entry is written about.
    #
    # The declared offset is the *runner's*, and the expected day is derived with the same
    # offset rather than read off the wall clock independently. Sittings are bucketed by the
    # client's timezone (`local_date`) while `today()` is server-local, and the design assumes
    # one host in one timezone — so a test that declares UTC on a machine at UTC-3 is asking
    # about two different days. That made this fail for three hours every evening west of
    # Greenwich, which is exactly when someone is likely to be practising.
    now = int(time.time() * 1000)
    offset = datetime.datetime.now().astimezone().utcoffset() or datetime.timedelta()
    tz_minutes = int(offset.total_seconds() // 60)
    events = [
        WireNote(epoch_ms=now - 120_000, pitch=60, velocity=70, duration_ms=300, channel=0),
        WireNote(epoch_ms=now - 60_000, pitch=62, velocity=70, duration_ms=300, channel=0),
    ]
    store.ingest(EventBatch(tz_offset_minutes=tz_minutes, events=events))
    today = store.local_date(now, tz_minutes)

    conn = connect()
    try:
        piece = conn.execute("INSERT INTO pieces (title, status) VALUES ('Intermezzo', 'active')")
        conn.execute(
            "INSERT INTO piece_journal (piece_id, entry_date, content, practice_minutes)"
            " VALUES (?, ?, 'slow coda', 35)",
            (int(piece.lastrowid), today),
        )
        conn.commit()
        days = {day.date: day for day in store.calendar(conn, 7)}
    finally:
        conn.close()

    row = next(day for day in days.values() if day.written_entries == 1)
    assert row.minutes == 1.0, "the measured series is the sitting, and only the sitting"
    assert row.written_minutes == 35
    assert row.minutes != 36.0, "and the two are never summed"


def test_a_day_with_only_prose_still_appears_on_the_calendar(fresh_db) -> None:
    """Written and measured are different facts, and a written-only day is one of them.

    Built from sittings alone, the calendar dropped such a day entirely, so the entry
    existed and the picture denied it.
    """
    import datetime

    day = (datetime.datetime.now().date() - datetime.timedelta(days=2)).isoformat()
    conn = connect()
    try:
        piece = conn.execute("INSERT INTO pieces (title, status) VALUES ('Ballade', 'active')")
        conn.execute(
            "INSERT INTO piece_journal (piece_id, entry_date, content, practice_minutes)"
            " VALUES (?, ?, 'read through once', 12)",
            (int(piece.lastrowid), day),
        )
        conn.commit()
        days = {row.date: row for row in store.calendar(conn, 7)}
    finally:
        conn.close()

    row = days[day]
    assert row.minutes == 0.0, "nothing was measured that day"
    assert row.written_minutes == 12
    assert row.written_entries == 1


def test_a_sitting_closed_by_the_piano_reports_itself_closed(fresh_db) -> None:
    """`closed` has to mean what `ensure_segments` means by it.

    Derived from the clock alone it reported "not closed" for a sitting the piano had
    already ended, so the interface disagreed with the segmentation underneath it.
    """
    import time

    now = int(time.time() * 1000)
    events = [
        WireNote(epoch_ms=now - 300, pitch=60, velocity=70, duration_ms=100, channel=0)
    ]
    sitting_id = store.ingest(EventBatch(tz_offset_minutes=0, events=events)).sitting_id

    # Well inside the five-minute gap, so the clock on its own says "not closed".
    assert store.sitting_detail(sitting_id, now_ms=now).closed is False

    store.close_open_sitting(now_ms=now + 2_000)
    assert store.sitting_detail(sitting_id, now_ms=now + 2_000).closed is True


def test_re_segmenting_does_not_delete_the_matchers_track_record(fresh_db) -> None:
    """`resegment` rebuilds every boundary; it must not also rebuild the history.

    `identification_outcomes` is the only record of how often the matcher is right,
    and its `segment_id` used to cascade — so the app's own corrective action shrank
    the accuracy panel's denominators without leaving a trace.
    """
    sitting_id = store.ingest(batch([0, 500, 20_000])).sitting_id
    segments = store.ensure_segments(sitting_id, now_ms=LATER_MS)
    assert segments, "there is something to label"

    conn = connect()
    try:
        conn.execute(
            "INSERT INTO identification_outcomes"
            " (segment_id, guessed_piece_id, resolved_piece_id, action, accepted, score)"
            " VALUES (?, 1, 1, 'confirmed', 1, 0.91)",
            (segments[0].id,),
        )
        conn.commit()
    finally:
        conn.close()

    store.resegment_sitting(sitting_id, confirm=True)

    conn = connect()
    try:
        rows = [
            dict(row)
            for row in conn.execute(
                "SELECT segment_id, action, score FROM identification_outcomes"
            )
        ]
    finally:
        conn.close()

    assert len(rows) == 1, "the boundaries were rebuilt, not the evidence"
    assert rows[0]["action"] == "confirmed"
    assert rows[0]["score"] == 0.91
    assert rows[0]["segment_id"] is None, "and it no longer claims a segment that is gone"


def test_the_outcome_table_is_rebuilt_out_of_the_cascading_shape(fresh_db) -> None:
    """An existing database keeps its outcomes when the constraint is widened.

    SQLite cannot alter a constraint, so this is a table rebuild — and the test is
    here because a rebuild that lost rows would be worse than the defect it fixes.
    """
    from app.practice.schema import migrate

    sitting_id = store.ingest(batch([0, 500, 20_000])).sitting_id
    segments = store.ensure_segments(sitting_id, now_ms=LATER_MS)
    segment_id = segments[0].id

    conn = connect()
    try:
        # Put the old shape back, with a row in it, and run the migration over it.
        conn.executescript(
            f"""
            DROP TABLE identification_outcomes;
            CREATE TABLE identification_outcomes (
                id                 INTEGER PRIMARY KEY AUTOINCREMENT,
                segment_id         INTEGER NOT NULL REFERENCES segments(id) ON DELETE CASCADE,
                guessed_piece_id   INTEGER,
                resolved_piece_id  INTEGER,
                action             TEXT NOT NULL,
                accepted           INTEGER NOT NULL,
                score              REAL,
                resolved_at        TEXT NOT NULL DEFAULT (datetime('now'))
            );
            INSERT INTO identification_outcomes
                (segment_id, guessed_piece_id, resolved_piece_id, action, accepted, score)
                VALUES ({segment_id}, 2, 2, 'changed', 0, 0.64);
            """
        )
        applied = migrate(conn)
        assert "identification_outcomes.segment_id -> ON DELETE SET NULL" in applied

        rows = [
            dict(row)
            for row in conn.execute(
                "SELECT segment_id, action, score FROM identification_outcomes"
            )
        ]
        assert len(rows) == 1, "the rebuild keeps every row"
        assert rows[0] == {"segment_id": segment_id, "action": "changed", "score": 0.64}

        assert migrate(conn) == [], "and running it again has nothing left to do"
    finally:
        conn.close()


def pedalled_batch() -> EventBatch:
    """A chord arriving over a note the pedal is holding: one blur, by construction.

    Pitch 48 is released at 200ms and the pedal is down until 2000ms, so the pedal is
    what keeps it ringing when the triad at 500ms arrives. The closing note at 2500ms
    is what puts the pedal-up *inside* the segment — a release after the last note
    belongs to whatever comes next, not to this figure.
    """
    return EventBatch(
        tz_offset_minutes=0,
        events=[
            WireNote(epoch_ms=BASE_MS, pitch=48, velocity=50, duration_ms=200, channel=0),
            WireNote(epoch_ms=BASE_MS, pitch=60, velocity=60, duration_ms=200, channel=0),
            WireNote(epoch_ms=BASE_MS + 500, pitch=65, velocity=90, duration_ms=200, channel=0),
            WireNote(epoch_ms=BASE_MS + 500, pitch=67, velocity=90, duration_ms=200, channel=0),
            WireNote(epoch_ms=BASE_MS + 500, pitch=69, velocity=90, duration_ms=200, channel=0),
            WireNote(epoch_ms=BASE_MS + 2_500, pitch=48, velocity=50, duration_ms=200, channel=0),
        ],
        pedals=[
            WirePedal(epoch_ms=BASE_MS, value=127, channel=0),
            WirePedal(epoch_ms=BASE_MS + 2_000, value=0, channel=0),
        ],
    )


def test_a_segment_carries_the_pedal_and_the_touch(fresh_db) -> None:
    """The figures the app had the data for all along, now written where they can be read."""
    sitting_id = store.ingest(pedalled_batch()).sitting_id
    metrics = store.ensure_segments(sitting_id, now_ms=LATER_MS)[0].metrics

    assert metrics is not None
    assert metrics.pedal_basis == "observed", "the basis is stored, not re-derived"
    assert metrics.pedal_changes == 2, "one press and one release, both inside the span"
    assert metrics.pedal_blur == 1, "the triad arrives over what the pedal is holding"
    assert metrics.pedal_down_ratio is not None and 0 < metrics.pedal_down_ratio < 1

    assert metrics.median_velocity == 75.0
    assert metrics.velocity_range == 40.0
    assert metrics.mean_velocity_low == 50.0, "pitch 48 is below middle C"
    assert metrics.mean_velocity_high == 82.5, "60, 65, 67 and 69 are not"


def test_a_partly_depressed_pedal_is_measured_and_kept(fresh_db) -> None:
    """A continuous pedal's third state survives the round trip to the row.

    The pedal never reaches 64, so by MIDI's rule nothing was "pedalled" — and a reader
    that only looked at `pedal_down_ratio` would see zero and conclude the pedal was
    never touched. Half-pedalling is exactly this case: the damper is lifted but still
    touching. It is measured, written and read back rather than computed and dropped.
    """
    sitting_id = store.ingest(
        EventBatch(
            tz_offset_minutes=0,
            events=[
                WireNote(epoch_ms=BASE_MS, pitch=60, velocity=64, duration_ms=400, channel=0)
            ],
            pedals=[
                WirePedal(epoch_ms=BASE_MS, value=40, channel=0),
                WirePedal(epoch_ms=BASE_MS + 1_000, value=0, channel=0),
            ],
        )
    ).sitting_id
    store.ensure_segments(sitting_id, now_ms=LATER_MS)
    metrics = store.sitting_detail(sitting_id).segments[0].metrics

    assert metrics is not None
    assert metrics.pedal_down_ratio == 0.0, "nothing here crossed the threshold"
    assert metrics.pedal_partial_ratio is not None
    assert metrics.pedal_partial_ratio > 0.5, (
        "the band is measured, not rounded away — and read back from the column rather "
        "than recomputed by the caller"
    )


def test_a_sitting_with_no_pedal_rows_reports_no_basis(fresh_db) -> None:
    """Imported history has no pedal rows at all.

    Reading that as "no pedal problems" would report a fault that was never observed,
    which is why the distinction is carried in the stored basis rather than inferred
    from a zero.
    """
    sitting_id = store.ingest(batch([0, 500])).sitting_id
    metrics = store.ensure_segments(sitting_id, now_ms=LATER_MS)[0].metrics

    assert metrics is not None
    assert metrics.pedal_basis is None, "not recorded, as distinct from not used"
    assert metrics.pedal_changes == 0
    assert metrics.pedal_blur == 0


def _blurred_sitting() -> int:
    """A sitting carrying exactly two pedal blurs, at 1,000 ms and 1,600 ms.

    Two rather than one: with a single blur a truncation of the positions still passes the
    invariant below, which is the break that test exists to catch.
    """
    return store.ingest(
        EventBatch(
            tz_offset_minutes=0,
            source="web_midi",
            events=[
                # Released at 200 under the pedal, so the pedal is holding C.
                WireNote(epoch_ms=BASE_MS, pitch=60, velocity=70, duration_ms=200, channel=0),
                # A triad sharing no pitch class with it, arriving over the ringing note.
                WireNote(epoch_ms=BASE_MS + 1_000, pitch=65, velocity=70, duration_ms=200, channel=0),
                WireNote(epoch_ms=BASE_MS + 1_000, pitch=67, velocity=70, duration_ms=200, channel=0),
                WireNote(epoch_ms=BASE_MS + 1_000, pitch=69, velocity=70, duration_ms=200, channel=0),
                # A second arrival over a longer ring: three more new classes.
                WireNote(epoch_ms=BASE_MS + 1_600, pitch=71, velocity=70, duration_ms=200, channel=0),
                WireNote(epoch_ms=BASE_MS + 1_600, pitch=73, velocity=70, duration_ms=200, channel=0),
                WireNote(epoch_ms=BASE_MS + 1_600, pitch=74, velocity=70, duration_ms=200, channel=0),
            ],
            pedals=[
                WirePedal(epoch_ms=BASE_MS, value=127, channel=0),
                WirePedal(epoch_ms=BASE_MS + 2_000, value=0, channel=0),
            ],
        )
    ).sitting_id


def test_the_stored_blur_positions_are_where_the_stored_count_says(fresh_db) -> None:
    """One number and the places it is made of, from one pass over the same data.

    The invariant the cache exists to keep. A count alone cannot be acted on — "nine blurs" in a
    two-thousand-note segment says nothing about where to look — and a count that disagreed with
    its own positions would be worse than either.
    """
    sitting_id = _blurred_sitting()
    store.ensure_segments(sitting_id)

    metrics = store._segment_rows(connect(), sitting_id)[0].metrics
    assert metrics is not None
    assert metrics.pedal_blur >= 1, (
        "the fixture must actually produce a blur, or this asserts nothing"
    )
    assert metrics.pedal_blur_ms == [1_000, 1_600], "both triads, in the order they arrived"
    assert metrics.pedal_blur == len(metrics.pedal_blur_ms)


def test_a_sitting_from_before_the_column_gets_its_places_on_the_first_read(fresh_db) -> None:
    """An upgraded library has the count and no positions; the read fills them in.

    This is the state the user's own sitting is in: 14 blurs across two segments, computed before
    the column existed. A startup migration would recompute every sitting in the database on every
    machine including the ones that never open the Log, so the first read of a sitting — which is
    already the one that decides "these segments exist" — brings its own cache up to date.
    """
    sitting_id = _blurred_sitting()
    store.ensure_segments(sitting_id)

    conn = connect()
    conn.execute(
        "UPDATE segment_metrics SET pedal_blur_ms = NULL WHERE segment_id IN"
        " (SELECT id FROM segments WHERE sitting_id = ?)",
        (sitting_id,),
    )
    conn.commit()

    metrics = store.sitting_detail(sitting_id).segments[0].metrics
    assert metrics is not None
    assert metrics.pedal_blur == 2, "the count was there all along"
    assert metrics.pedal_blur_ms == [1_000, 1_600], "and the first read supplied the places"


# --- review marks ---------------------------------------------------------


def test_a_mark_is_stored_relative_to_its_sitting(fresh_db) -> None:
    payload = EventBatch(
        tz_offset_minutes=0,
        events=[
            WireNote(epoch_ms=BASE_MS, pitch=60, velocity=70, duration_ms=300, channel=0),
            WireNote(epoch_ms=BASE_MS + 4_000, pitch=62, velocity=70, duration_ms=300, channel=0),
        ],
        marks=[WireMark(epoch_ms=BASE_MS + 1_500, channel=0)],
    )
    result = store.ingest(payload)

    assert (result.marks_accepted, result.marks_ignored) == (1, 0)
    detail = store.sitting_detail(result.sitting_id, now_ms=LATER_MS)
    assert detail.review_marks_ms == [1_500], "relative to the sitting, not absolute"


def test_reposting_a_batch_does_not_double_a_mark(fresh_db) -> None:
    payload = EventBatch(
        tz_offset_minutes=0,
        events=[WireNote(epoch_ms=BASE_MS, pitch=60, velocity=70, duration_ms=300, channel=0)],
        marks=[WireMark(epoch_ms=BASE_MS + 500, channel=0)],
    )
    first = store.ingest(payload)
    second = store.ingest(payload)

    assert first.marks_accepted == 1
    assert second.marks_accepted == 0, "the second pass is a duplicate, not a second flag"
    assert store.sitting_detail(first.sitting_id, now_ms=LATER_MS).review_marks_ms == [500]


def test_a_mark_with_no_music_around_it_is_ignored(fresh_db) -> None:
    # The rule a pedal press already follows: a foot on a pedal is not practice, so a flag must
    # not invent a sitting or extend one.
    result = store.ingest(
        EventBatch(tz_offset_minutes=0, marks=[WireMark(epoch_ms=BASE_MS, channel=0)])
    )

    assert result.sitting_id is None
    assert (result.marks_accepted, result.marks_ignored) == (0, 1)


def test_marks_survive_a_resegment(fresh_db) -> None:
    # A mark is a fact about the sitting, not about a boundary, so rebuilding the segments must
    # not touch it.
    payload = EventBatch(
        tz_offset_minutes=0,
        events=[
            WireNote(
                epoch_ms=BASE_MS + offset,
                pitch=pitch,
                velocity=70,
                duration_ms=300,
                channel=0,
            )
            for offset, pitch in ((0, 60), (1_000, 62), (20_000, 64), (21_000, 65))
        ],
        marks=[WireMark(epoch_ms=BASE_MS + 1_500, channel=0)],
    )
    sitting_id = store.ingest(payload).sitting_id
    store.resegment_sitting(sitting_id, confirm=True)

    assert store.sitting_detail(sitting_id, now_ms=LATER_MS).review_marks_ms == [1_500]


# --- where a blur position is measured from -------------------------------


def _blurred_second_segment() -> int:
    """Two phrases far enough apart to segment separately, with the blur in the second.

    The older blur fixture is a single segment beginning at offset 0 — and at offset 0,
    "relative to the sitting" and "relative to the segment" are the same number. This one makes
    them differ by the first segment's length, which is the only way a test can state which
    convention `pedal_blur_ms` uses. The second phrase's pitches are chosen so the pedal is
    holding C and A when the triad at 71.5 s arrives with three classes neither of them shares.
    """
    first = [0, 1_000, 2_000, 3_000, 7_000, 8_000, 9_000, 10_000]
    second = [70_000 + step * 1_000 for step in range(8)]
    events = [
        WireNote(epoch_ms=BASE_MS + offset, pitch=pitch, velocity=70, duration_ms=300, channel=0)
        for offset, pitch in list(zip(first, [60, 62, 64, 65, 67, 69, 71, 72]))
        + list(zip(second, [45, 48, 52, 55, 57, 60, 48, 52]))
    ]
    events += [
        WireNote(epoch_ms=BASE_MS + 71_500, pitch=pitch, velocity=70, duration_ms=200, channel=0)
        for pitch in (61, 63, 66)
    ]
    return store.ingest(
        EventBatch(
            tz_offset_minutes=0,
            events=events,
            pedals=[
                WirePedal(epoch_ms=BASE_MS + 70_000, value=127, channel=0),
                WirePedal(epoch_ms=BASE_MS + 76_000, value=0, channel=0),
            ],
        )
    ).sitting_id


def test_a_blur_position_is_measured_from_the_sitting_not_its_segment(fresh_db) -> None:
    """The convention the timeline depends on, pinned where the value is produced.

    The timeline divides a position by the sitting's length and draws it on the strip's own axis,
    so a position that were segment-relative would be drawn one segment-length too early; and a
    renderer that added the segment's start to a position that is already sitting-relative draws it
    one segment-length too late. Both are the same ambiguity, and neither can be caught by a
    fixture whose segment starts at zero.
    """
    sitting_id = _blurred_second_segment()
    detail = store.sitting_detail(sitting_id, now_ms=LATER_MS)

    assert len(detail.segments) == 2, "the fixture must split, or this test asserts nothing"
    second = detail.segments[1]
    assert second.start_ms > 0, "and the blur must be in the segment that does not start at zero"
    assert second.metrics is not None
    assert second.metrics.pedal_blur >= 1, "the fixture must produce a blur"

    for at in second.metrics.pedal_blur_ms:
        # The range *is* the convention on this fixture: a position measured from the sitting's
        # start lands inside the second segment, while a segment-relative one is near that
        # segment's start and so falls below it. At offset 0 the same assertion holds either way,
        # which is exactly why this fixture has to exist. (A second assertion that the position is
        # greater than the segment's start was removed: it can never be the one that fails, because
        # a segment-relative value already violates the range.)
        assert second.start_ms <= at <= second.end_ms, (
            "a position must lie inside its own segment, which is only true if it is measured"
            f" from the sitting's start ({at} not in {second.start_ms}..{second.end_ms})"
        )


# --- what a read costs ----------------------------------------------------
#
# PERFORMANCE.md owns the rule these guard: a click's cost is a function of the *request*, never
# of how large the log has grown. They count work rather than milliseconds, because a timing
# assertion passes on a quiet laptop with the defect present and fails on a loaded machine with
# it absent (R6).


#: One day, for building sittings that fall in different calendar windows.
DAY_MS = 24 * 60 * 60 * 1000


def _work(conn, call, *, step: int = 200) -> int:
    """The work SQLite did, in deterministic units of `step` VM instructions.

    ``set_progress_handler`` is called every N virtual-machine instructions, so this counts work
    performed rather than time spent: the same number on a fast laptop and on the piano machine,
    which is what makes it safe to assert on.
    """
    ticks = 0

    def tick() -> int:
        nonlocal ticks
        ticks += 1
        return 0

    conn.set_progress_handler(tick, step)
    try:
        call()
    finally:
        conn.set_progress_handler(None, 0)
    return ticks


def _local_offset_minutes() -> int:
    """The server's own UTC offset, so a fixture's ``local_date`` is the day it really was.

    The wire format carries the client's offset and the store derives ``local_date`` from it.
    Building a recent-day fixture with an offset of zero would date it by UTC, and `calendar`
    asks about *server-local* days — so the newest sitting would land outside its own window.
    """
    offset = datetime.now().astimezone().utcoffset() or timedelta()
    return int(offset.total_seconds() // 60)


def _notes_at(epoch_ms: int, count: int) -> EventBatch:
    """`count` distinct notes inside one sitting's window, so they all join one sitting."""
    return EventBatch(
        tz_offset_minutes=_local_offset_minutes(),
        events=[
            WireNote(
                epoch_ms=epoch_ms + index * 50,
                pitch=60 + index % 12,
                velocity=70,
                duration_ms=40,
                channel=0,
            )
            for index in range(count)
        ],
    )


def _recent_sitting(days_ago: int, *, notes: int = 2) -> int:
    """A sitting on a real recent day, so a calendar window actually contains it.

    ``BASE_MS`` is in 2023 and every window ends today, so the fixtures above sit outside every
    window — which is why a calendar test cannot use them.
    """
    epoch = int((datetime.now() - timedelta(days=days_ago, hours=1)).timestamp() * 1000)
    return store.ingest(_notes_at(epoch, notes)).sitting_id


def test_reading_a_sitting_again_does_not_derive_its_passages_again(
    fresh_db, monkeypatch
) -> None:
    """The passages are a pass over the sitting's notes, and every open paid for them again.

    Measured on the owner's library: 130 ms of a 165 ms open on the largest sitting — and an
    edit re-reads the detail, and the dashboard poll re-reads it too, so it was paid several
    times a minute. Counted rather than timed (R6): an unchanged sitting must not derive twice.
    """
    sitting_id = store.ingest(batch(phrase_offsets(0, 8) + phrase_offsets(30_000, 8))).sitting_id
    store.ensure_segments(sitting_id, now_ms=LATER_MS)

    derivations = {"n": 0}
    original = store._segment_features

    def counted(conn, rows):
        derivations["n"] += 1
        return original(conn, rows)

    monkeypatch.setattr(store, "_segment_features", counted)

    store.sitting_detail(sitting_id, now_ms=LATER_MS, materialise=False)
    first = derivations["n"]
    assert first >= 1, "the first read has to derive them, or this asserts nothing"

    store.sitting_detail(sitting_id, now_ms=LATER_MS, materialise=False)
    assert derivations["n"] == first, (
        "an unchanged sitting must not be derived again: "
        f"{first} derivation(s) on the first read, {derivations['n'] - first} more on the second"
    )


def test_a_label_written_after_a_read_is_answered_not_remembered(fresh_db, client) -> None:
    """What is cached is `passages.derive`'s output, not the rows it was derived from.

    Both halves matter, and the second is the subtle one: the segment rows carry each piece's
    *title*, so caching them beside the derivation would serve a renamed piece under its old
    name. The rows are read fresh on every call for exactly that reason.
    """
    sitting_id = store.ingest(batch(phrase_offsets(0, 8) + phrase_offsets(30_000, 8))).sitting_id
    segments = store.ensure_segments(sitting_id, now_ms=LATER_MS)
    piece_id = _piece(client, "Ballade No. 1")

    before = store.sitting_detail(sitting_id, now_ms=LATER_MS, materialise=False).passages
    assert before and all(passage.piece_id is None for passage in before)

    store.assign_piece(segments[0].id, piece_id)
    after = store.sitting_detail(sitting_id, now_ms=LATER_MS, materialise=False).passages
    assert any(passage.piece_id == piece_id for passage in after), (
        "a label written after the first read must be answered, not remembered"
    )
    assert any(passage.piece_title == "Ballade No. 1" for passage in after)

    renamed = client.patch(
        f"/api/repertoire/pieces/{piece_id}", json={"title": "Ballade No. 2"}
    )
    assert renamed.status_code == 200, renamed.text
    again = store.sitting_detail(sitting_id, now_ms=LATER_MS, materialise=False).passages
    assert any(passage.piece_title == "Ballade No. 2" for passage in again), (
        "a renamed piece must not be served under its old name out of the cache"
    )


def test_listing_the_newest_sittings_does_not_read_the_older_ones(fresh_db, conn) -> None:
    """The dashboard's list is ten rows, so its work must be ten rows' worth.

    The join form grouped every note event in the database and sorted the result with a temp
    B-tree *before* ``LIMIT`` applied, so a ten-row list cost what a thousand-row one did: work
    that grows with the log while the request does not (R1). Counted rather than timed (R6) —
    notes on a sitting the list does not return must not change the work it does.
    """
    for index in range(12):
        offset = index * 600_000
        store.ingest(batch([offset, offset + 500]))

    store.list_sittings_conn(conn, 10)  # warm the statement cache before counting
    before = _work(conn, lambda: store.list_sittings_conn(conn, 10))

    # 400 more notes on the *oldest* sitting, which the ten newest rows do not include.
    store.ingest(_notes_at(BASE_MS, 400))
    # The write moved the WAL on, so the next read re-reads its index whatever the query is.
    # Warm that away too: it is not the cost this test is about.
    store.list_sittings_conn(conn, 10)

    after = _work(conn, lambda: store.list_sittings_conn(conn, 10))
    assert after <= before * 1.25, (
        "the list must not read notes it does not return: "
        f"{before} units before, {after} after 400 notes below the returned window"
    )


def test_the_calendar_only_reads_its_own_window(fresh_db, conn) -> None:
    """``days`` has to bound the *queries*, not only the list they produce.

    It used to filter nothing at all: a one-day calendar grouped every note event in the
    database and then kept a single day, so a narrow window cost exactly what a wide one did —
    20 ms flat on the owner's library, on a poll, which is a cost that grows with the log while
    the request does not (R1).
    """
    for days_ago in range(20):
        _recent_sitting(days_ago)

    store.calendar(conn, 40)  # warm the statement cache before counting
    one_day = _work(conn, lambda: store.calendar(conn, 1))
    wide = _work(conn, lambda: store.calendar(conn, 40))
    assert wide > 0, "the fixture must give the wide window something to read"
    assert one_day * 2 < wide, (
        "a narrow window must be less work than a wide one: "
        f"1 day cost {one_day} units, 40 days cost {wide}"
    )


def test_the_calendar_still_answers_exactly_its_window(fresh_db, conn, client) -> None:
    """Equivalence, for a filter whose whole intent was to be invisible.

    The oracle is the unfiltered grouping the old code did, computed from the tables here and
    sliced to the window — so it agrees only if the `WHERE` clause neither drops a day inside
    the window nor admits one outside it. A prose-only day is included on purpose: it is
    filtered by a *different* column, and it still has to appear.
    """
    for days_ago in range(5):
        _recent_sitting(days_ago)
    piece_id = _piece(client, "Ballade No. 1")
    today = store._today()
    prose_day = (today - timedelta(days=2)).isoformat()
    written = client.post(
        f"/api/repertoire/pieces/{piece_id}/journal",
        json={
            "entry_date": prose_day,
            "content": "read through the exposition",
            "practice_minutes": 20,
        },
    )
    assert written.status_code == 201, written.text

    # The whole log, grouped the way the old code grouped it, before any window is applied.
    by_date: dict[str, list] = {}
    for row in conn.execute(
        "SELECT local_date AS date, COUNT(*) AS sittings,"
        " SUM(ended_ms - started_ms) / 60000.0 AS minutes FROM sittings GROUP BY local_date"
    ):
        by_date[row["date"]] = [round(float(row["minutes"] or 0.0), 1), 0, int(row["sittings"])]
    for row in conn.execute(
        "SELECT s.local_date AS date, COUNT(*) AS notes FROM note_events e"
        " JOIN sittings s ON s.id = e.sitting_id GROUP BY s.local_date"
    ):
        if row["date"] in by_date:
            by_date[row["date"]][1] = int(row["notes"])

    for days in (1, 3, 7, 30):
        expected = []
        for offset in range(days - 1, -1, -1):
            key = (today - timedelta(days=offset)).isoformat()
            minutes, notes, sittings = by_date.get(key, [0.0, 0, 0])
            expected.append((key, minutes, notes, sittings))

        got = store.calendar(conn, days)
        assert [(day.date, day.minutes, day.notes, day.sittings) for day in got] == expected, (
            f"the {days}-day window disagrees with the whole-log grouping"
        )
        if days >= 3:
            prose = next(day for day in got if day.date == prose_day)
            assert (prose.written_minutes, prose.written_entries) == (20.0, 1), (
                "a day with prose and no notes must still appear in the window"
            )


# --- segment dispositions -------------------------------------------------


def test_set_disposition_enforces_mutual_exclusivity_and_preserves_notes(fresh_db, client) -> None:
    sitting_id = _prepared()
    segments = store.ensure_segments(sitting_id, now_ms=LATER_MS)
    seg_id = segments[0].id
    piece_id = _piece(client, "Etude")
    store.assign_piece(seg_id, piece_id)

    after = store.set_disposition(seg_id, "technique")
    assert after[0].disposition == "technique"
    assert after[0].piece_id is None
    assert after[0].confidence is None
    assert after[0].identified_by == "manual"
    assert after[0].note_count == 3
    assert store.sitting_detail(sitting_id, now_ms=LATER_MS).note_count == 3

    # Re-assigning a piece clears disposition via _settle_label.
    reassigned = store.assign_piece(seg_id, piece_id)
    assert reassigned[0].piece_id == piece_id
    assert reassigned[0].disposition is None


def test_set_disposition_records_rejection_for_similarity_guess(fresh_db, client) -> None:
    sitting_id = _prepared()
    seg_id = store.ensure_segments(sitting_id, now_ms=LATER_MS)[0].id
    piece_id = _piece(client, "Nocturne")

    conn = connect()
    try:
        conn.execute(
            "UPDATE segments SET piece_id = ?, confidence = 0.87, identified_by = 'similarity'"
            " WHERE id = ?",
            (piece_id, seg_id),
        )
        conn.commit()
    finally:
        conn.close()

    after = store.set_disposition(seg_id, "ignored")
    assert after[0].disposition == "ignored"
    assert after[0].piece_id is None
    assert after[0].identified_by == "manual"

    conn = connect()
    try:
        outcomes = [
            dict(row)
            for row in conn.execute(
                "SELECT segment_id, guessed_piece_id, resolved_piece_id, action, accepted, score"
                " FROM identification_outcomes"
            )
        ]
    finally:
        conn.close()
    assert outcomes == [
        {
            "segment_id": seg_id,
            "guessed_piece_id": piece_id,
            "resolved_piece_id": None,
            "action": "rejected",
            "accepted": 0,
            "score": 0.87,
        }
    ]


def test_set_disposition_ignored_clears_offered_kind_only_and_clear_restores_identified_by(
    fresh_db,
) -> None:
    sitting_id = store.ingest(batch(phrase_offsets(0, 8) + phrase_offsets(30_000, 8))).sitting_id
    segments = store.ensure_segments(sitting_id, now_ms=LATER_MS)
    offered_id, manual_id = segments[0].id, segments[1].id

    conn = connect()
    try:
        conn.execute(
            "INSERT INTO workouts (started_ms, ended_ms, local_date)"
            " VALUES (100, 200, '2023-11-15')"
        )
        conn.execute(
            "UPDATE segments SET practice_kind = 'section', practice_kind_basis = 'offered'"
            " WHERE id = ?",
            (offered_id,),
        )
        conn.execute(
            "UPDATE segments SET practice_kind = 'memory', practice_kind_basis = 'manual',"
            " workout_id = 1, source = 'sight_reading', identified_by = 'workout'"
            " WHERE id = ?",
            (manual_id,),
        )
        conn.commit()
    finally:
        conn.close()

    after_offered = {s.id: s for s in store.set_disposition(offered_id, "ignored")}
    assert after_offered[offered_id].practice_kind is None
    assert after_offered[offered_id].practice_kind_basis is None

    after_manual = {s.id: s for s in store.set_disposition(manual_id, "ignored")}
    assert after_manual[manual_id].practice_kind == "memory"
    assert after_manual[manual_id].practice_kind_basis == "manual"
    assert after_manual[manual_id].identified_by == "manual"

    cleared_plain = {s.id: s for s in store.set_disposition(offered_id, None)}
    assert cleared_plain[offered_id].disposition is None
    assert cleared_plain[offered_id].identified_by is None

    cleared_workout = {s.id: s for s in store.set_disposition(manual_id, None)}
    assert cleared_workout[manual_id].disposition is None
    assert cleared_workout[manual_id].identified_by == "workout"


def test_split_merge_and_resegment_with_disposition_and_high_inheritance(
    fresh_db, client
) -> None:
    sitting_id = _prepared()
    seg_id = store.ensure_segments(sitting_id, now_ms=LATER_MS)[0].id
    store.set_disposition(seg_id, "technique")

    # Resegment guard blocks without confirmation when a segment carries disposition.
    with pytest.raises(store.ConfirmationRequired):
        store.resegment_sitting(sitting_id, now_ms=LATER_MS)

    # Split copies disposition to right half.
    halves = store.split_segment(seg_id, 700)
    assert [s.disposition for s in halves] == ["technique", "technique"]
    assert [s.identified_by for s in halves] == ["manual", "manual"]

    # Merge preserves disposition when neither carries piece_id.
    merged = store.merge_segments(halves[0].id, halves[1].id)
    assert len(merged) == 1
    assert merged[0].disposition == "technique"

    # Merge keeps piece_id over disposition (mutually exclusive) and inherits source/workout_id from high.
    halves = store.split_segment(merged[0].id, 700)
    left_id, right_id = halves[0].id, halves[1].id
    piece_id = _piece(client, "Prelude")
    store.assign_piece(right_id, piece_id)
    merged_piece = store.merge_segments(left_id, right_id)
    assert merged_piece[0].piece_id == piece_id
    assert merged_piece[0].disposition is None
    assert merged_piece[0].source == "repertoire"

    # Pre-existing bug fix: high workout segment inherits source & workout_id onto low.
    halves2 = store.split_segment(merged_piece[0].id, 700)
    l2, r2 = halves2[0].id, halves2[1].id
    store.assign_piece(l2, None)
    conn = connect()
    try:
        conn.execute(
            "INSERT INTO workouts (started_ms, ended_ms, local_date)"
            " VALUES (100, 200, '2023-11-15')"
        )
        workout_id = int(conn.execute("SELECT MAX(id) FROM workouts").fetchone()[0])
        conn.execute(
            "UPDATE segments SET piece_id = NULL, source = NULL, workout_id = NULL,"
            " identified_by = NULL WHERE id = ?",
            (l2,),
        )
        conn.execute(
            "UPDATE segments SET piece_id = NULL, source = 'sight_reading', workout_id = ?,"
            " identified_by = 'workout' WHERE id = ?",
            (workout_id, r2),
        )
        conn.commit()
    finally:
        conn.close()

    merged_workout = store.merge_segments(l2, r2)
    assert merged_workout[0].source == "sight_reading"
    assert merged_workout[0].workout_id == workout_id
    assert merged_workout[0].identified_by == "workout"


def test_offer_practice_kinds_and_passages_exclude_dispositions(fresh_db) -> None:
    # Two 8-note segments, each with 3 restart gaps (> 3s) so offer_practice_kinds would offer 'section'.
    offsets = [0, 3_500, 7_000, 10_500, 11_000, 11_500, 12_000, 12_500]
    sitting_id = store.ingest(batch(offsets + [60_000 + o for o in offsets])).sitting_id
    segments = store.ensure_segments(sitting_id, now_ms=LATER_MS)
    assert len(segments) == 2

    # Clear offers and mark segment 0 as technique, segment 1 as ignored.
    conn = connect()
    try:
        conn.execute(
            "UPDATE segments SET practice_kind = NULL, practice_kind_basis = NULL"
            " WHERE sitting_id = ?",
            (sitting_id,),
        )
        conn.commit()
    finally:
        conn.close()

    store.set_disposition(segments[0].id, "technique")
    store.set_disposition(segments[1].id, "ignored")

    conn = connect()
    try:
        written = store.offer_practice_kinds(conn, sitting_id)
        conn.commit()
    finally:
        conn.close()
    assert written == 0

    # Both excluded -> no passages derived.
    detail_excluded = store.sitting_detail(sitting_id, now_ms=LATER_MS, materialise=False)
    assert detail_excluded.passages == []

    # Clearing disposition invalidates _PASSAGES cache key and includes the segment again.
    store.set_disposition(segments[0].id, None)
    detail_one = store.sitting_detail(sitting_id, now_ms=LATER_MS, materialise=False)
    assert len(detail_one.passages) == 1
    assert detail_one.passages[0].attempt_ids == [segments[0].id]


def test_effective_sitting_note_counts_match_across_list_calendar_sources_and_summary(
    fresh_db, conn
) -> None:
    """Active, technique, partially-ignored, and all-ignored sittings report exact note counts."""
    today = store._today()
    yesterday = today - timedelta(days=1)

    def insert_sitting(day, hour: int, source: str, onsets_ms: list[int]) -> int:
        start_ms = int(datetime.combine(day, datetime.min.time()).timestamp() * 1000) + hour * 3_600_000
        end_ms = start_ms + max(onsets_ms, default=0) + 1_000
        cur = conn.execute(
            "INSERT INTO sittings (started_ms, ended_ms, started_at, ended_at, local_date, source)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (start_ms, end_ms, store.utc_text(start_ms), store.utc_text(end_ms), day.isoformat(), source),
        )
        sid = int(cur.lastrowid)
        for idx, onset in enumerate(onsets_ms):
            conn.execute(
                "INSERT INTO note_events (sitting_id, onset_ms, duration_ms, pitch, velocity, channel)"
                " VALUES (?, ?, 200, ?, 70, 0)",
                (sid, onset, 60 + (idx % 12)),
            )
        conn.commit()
        return sid

    def insert_seg(sid: int, start_ms: int, end_ms: int, disposition: str | None) -> None:
        conn.execute(
            "INSERT INTO segments (sitting_id, start_ms, end_ms, disposition) VALUES (?, ?, ?, ?)",
            (sid, start_ms, end_ms, disposition),
        )
        conn.commit()

    # 1) Yesterday, web_midi: active sitting (4 notes, 1 active segment).
    active_sid = insert_sitting(yesterday, 10, "web_midi", [0, 500, 1_000, 1_500])
    insert_seg(active_sid, 0, 2_000, None)

    # 2) Yesterday, sight_reading: technique sitting (3 notes, 1 technique segment).
    tech_sid = insert_sitting(yesterday, 12, "sight_reading", [0, 400, 800])
    insert_seg(tech_sid, 0, 1_000, "technique")

    # 3) Today, web_midi: partially-ignored sitting (6 notes: 2 ignored in [0..1_000], 4 active in [5_000..8_000]).
    partial_sid = insert_sitting(today, 14, "web_midi", [0, 800, 5_000, 5_500, 6_000, 7_000])
    insert_seg(partial_sid, 0, 1_000, "ignored")
    insert_seg(partial_sid, 5_000, 8_000, None)

    # 4) Today, sight_reading: all-ignored sitting (5 notes, all ignored) -> excluded everywhere by default.
    ignored_sid = insert_sitting(today, 16, "sight_reading", [0, 300, 600, 900, 1_200])
    insert_seg(ignored_sid, 0, 2_000, "ignored")

    filtered = store.list_sittings_conn(conn, limit=20)
    assert [(row.id, row.note_count) for row in filtered] == [
        (partial_sid, 4),
        (tech_sid, 3),
        (active_sid, 4),
    ]

    with_ignored = store.list_sittings_conn(conn, limit=20, include_ignored=True)
    assert [(row.id, row.note_count) for row in with_ignored] == [
        (ignored_sid, 5),
        (partial_sid, 6),
        (tech_sid, 3),
        (active_sid, 4),
    ]

    cal = {day.date: day.notes for day in store.calendar(conn, 7)}
    assert cal[yesterday.isoformat()] == 7
    assert cal[today.isoformat()] == 4

    by_source = {row.source: row.notes for row in store.sources(conn, 7)}
    assert by_source == {"web_midi": 8, "sight_reading": 3}

    summary = store.summary(conn, days=30, recent=10)
    assert summary.total_notes == 11
    assert [(row.id, row.note_count) for row in summary.recent] == [
        (partial_sid, 4),
        (tech_sid, 3),
        (active_sid, 4),
    ]


def test_summary_and_sittings_note_counts_do_not_scan_segments_per_note(
    fresh_db, conn
) -> None:
    """Note counting must not run a per-note subquery over segments (O(notes * segments))."""
    today = store._today()
    start_ms = int(datetime.combine(today, datetime.min.time()).timestamp() * 1000) + 12 * 3_600_000
    end_ms = start_ms + 1_000 * 50 + 20_000
    cur = conn.execute(
        "INSERT INTO sittings (started_ms, ended_ms, started_at, ended_at, local_date, source)"
        " VALUES (?, ?, ?, ?, ?, 'web_midi')",
        (start_ms, end_ms, store.utc_text(start_ms), store.utc_text(end_ms), today.isoformat()),
    )
    sitting_id = int(cur.lastrowid)
    # Place notes after the segment range [0..5_000] so any per-note scan over
    # idx_segments_sitting(sitting_id, start_ms) visits every segment row.
    conn.executemany(
        "INSERT INTO note_events (sitting_id, onset_ms, duration_ms, pitch, velocity, channel)"
        " VALUES (?, ?, 40, ?, 70, 0)",
        [(sitting_id, 10_000 + idx * 50, 60 + (idx % 12)) for idx in range(1_000)],
    )
    conn.execute(
        "INSERT INTO segments (sitting_id, start_ms, end_ms, disposition) VALUES (?, 0, 50, NULL)",
        (sitting_id,),
    )
    conn.commit()

    def measure() -> int:
        def run() -> None:
            store.summary(conn, days=30)
            store.list_sittings_conn(conn, limit=10)

        run()  # warm statement cache / WAL state
        return _work(conn, run, step=50)

    before = measure()

    conn.executemany(
        "INSERT INTO segments (sitting_id, start_ms, end_ms, disposition) VALUES (?, ?, ?, NULL)",
        [(sitting_id, 100 + idx * 100, 100 + idx * 100 + 50) for idx in range(40)],
    )
    conn.commit()

    after = measure()
    assert after < before * 1.5, (
        "summary/list_sittings_conn scaled with non-ignored segment count: "
        f"{before} ticks before, {after} ticks after adding 40 segments"
    )

