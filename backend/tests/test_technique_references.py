"""Unpooled technique reference caching and repertoire isolation."""

from __future__ import annotations

import collections

from app import db
from app.config import settings
from app.practice import references, shingles, store
from app.practice.models import EventBatch, WireNote
from app.practice.similarity import Fingerprint

BASE_MS = 1_700_011_800_000
STEP_MS = 10 * 60 * 1000

SCALE_C = [60, 62, 64, 65, 67, 69, 71, 72]
ARPEGGIO_A = [45, 48, 52, 57, 60, 64, 69, 72]
PIECE_A = [55, 57, 59, 60, 62, 64, 66, 67]
PIECE_B = [48, 51, 55, 58, 60, 63, 67, 70]


def _make_drill(index: int, pitches: list[int], *, spacing_ms: int = 250) -> int:
    base = BASE_MS + index * STEP_MS
    events = [
        WireNote(
            epoch_ms=base + position * spacing_ms,
            pitch=pitch,
            velocity=70,
            duration_ms=200,
            channel=0,
        )
        for position, pitch in enumerate(pitches)
    ]
    result = store.ingest(EventBatch(tz_offset_minutes=0, events=events))
    assert result.sitting_id is not None
    segments = store.ensure_segments(result.sitting_id)
    assert len(segments) == 1
    return segments[0].id


def _create_pieces() -> tuple[int, int]:
    conn = db.connect(settings.db_path)
    try:
        first = conn.execute("INSERT INTO pieces (title) VALUES ('Piece A')").lastrowid
        second = conn.execute("INSERT INTO pieces (title) VALUES ('Piece B')").lastrowid
        conn.commit()
        return int(first), int(second)
    finally:
        conn.close()


def _read_both() -> tuple[
    tuple[list, dict[int, collections.Counter], dict[int, collections.Counter]],
    tuple[list[tuple[int, Fingerprint]], dict[int, collections.Counter]],
]:
    conn = db.connect(settings.db_path)
    try:
        return references.cached_references(conn), references.cached_technique_references(conn)
    finally:
        conn.close()


def _read_technique() -> tuple[list[tuple[int, Fingerprint]], dict[int, collections.Counter]]:
    conn = db.connect(settings.db_path)
    try:
        return references.cached_technique_references(conn)
    finally:
        conn.close()


def _read_repertoire() -> tuple[list, dict[int, collections.Counter], dict[int, collections.Counter]]:
    conn = db.connect(settings.db_path)
    try:
        return references.cached_references(conn)
    finally:
        conn.close()


def test_empty_technique_references_and_repertoire_isolation(fresh_db) -> None:
    piece_a, piece_b = _create_pieces()
    rep_a = _make_drill(0, PIECE_A)
    rep_b = _make_drill(1, PIECE_B)
    store.assign_piece(rep_a, piece_a)
    store.assign_piece(rep_b, piece_b)

    rep_before, tech_empty = _read_both()
    assert tech_empty == ([], {})
    assert {ex.segment_id for ex in rep_before[0]} == {rep_a, rep_b}
    idf_before = shingles.idf(rep_before[2])

    # Mark two technique segments (one even shares pitches, one distinct) and one ignored.
    tech_1 = _make_drill(2, SCALE_C)
    tech_2 = _make_drill(3, ARPEGGIO_A)
    ignored = _make_drill(4, [36, 40, 43, 48, 52, 55, 60, 64])
    store.set_disposition(tech_1, "technique")
    store.set_disposition(tech_2, "technique")
    store.set_disposition(ignored, "ignored")

    rep_after, (tech_prints, tech_features) = _read_both()

    # Repertoire cache and IDF weights are completely untouched by technique/ignored segments.
    assert [ex.segment_id for ex in rep_after[0]] == [ex.segment_id for ex in rep_before[0]]
    assert rep_after[1] == rep_before[1]
    assert rep_after[2] == rep_before[2]
    assert shingles.idf(rep_after[2]) == idf_before

    # Technique cache is unpooled: each technique segment has its own entry, and ignored is absent.
    assert [seg_id for seg_id, _fp in tech_prints] == [tech_1, tech_2]
    assert all(isinstance(fp, Fingerprint) and fp.note_count == 8 for _seg_id, fp in tech_prints)
    assert set(tech_features) == {tech_1, tech_2}
    assert all(isinstance(feat, collections.Counter) and feat for feat in tech_features.values())
    assert ignored not in tech_features


def test_technique_cache_hit_and_forget_references(fresh_db) -> None:
    tech_id = _make_drill(0, SCALE_C)
    store.set_disposition(tech_id, "technique")

    first = _read_technique()
    second = _read_technique()
    assert second[0] is first[0]
    assert second[1] is first[1]

    references.forget_references()
    rebuilt = _read_technique()
    assert rebuilt[0] is not first[0]
    assert rebuilt[0] == first[0]
    assert rebuilt[1] == first[1]

    # init_db also drops the technique cache so a subsequent read rebuilds rather than
    # returning the stale pre-init list object.
    db.init_db(settings.db_path)
    after_init = _read_technique()
    assert after_init[0] is not rebuilt[0]
    assert after_init[0] == rebuilt[0]
    assert after_init[1] == rebuilt[1]


def test_reference_inputs_includes_disposition(fresh_db) -> None:
    seg_id = _make_drill(0, SCALE_C)
    store.set_disposition(seg_id, "technique")

    conn = db.connect(settings.db_path)
    try:
        row = references._technique_rows(conn)[0]
    finally:
        conn.close()

    inputs = references._reference_inputs(row)
    assert len(inputs) == 5
    assert inputs[3] is None
    assert inputs[4] == "technique"


def test_incremental_technique_update_reads_only_changed_segment(fresh_db, monkeypatch) -> None:
    piece_a, _piece_b = _create_pieces()
    rep_id = _make_drill(0, PIECE_A)
    store.assign_piece(rep_id, piece_a)
    tech_1 = _make_drill(1, SCALE_C)
    store.set_disposition(tech_1, "technique")

    # Warm both caches.
    _read_both()

    calls: list[tuple[str, int]] = []
    original_range = store._notes_in_range
    original_sitting = store._notes_for_segments

    def tracked_range(conn, sitting_id, start_ms, end_ms):
        calls.append(("range", int(sitting_id)))
        return original_range(conn, sitting_id, start_ms, end_ms)

    def tracked_sitting(conn, rows):
        calls.append(("sitting", len(rows)))
        return original_sitting(conn, rows)

    monkeypatch.setattr(store, "_notes_in_range", tracked_range)
    monkeypatch.setattr(store, "_notes_for_segments", tracked_sitting)

    # Adding a second technique segment re-derives only that one segment via range read.
    tech_2 = _make_drill(2, ARPEGGIO_A)
    calls.clear()
    store.set_disposition(tech_2, "technique")
    prints, features = _read_technique()
    assert [seg_id for seg_id, _fp in prints] == [tech_1, tech_2]
    assert set(features) == {tech_1, tech_2}
    assert [kind for kind, _ in calls] == ["range"]

    # Changing a repertoire segment bumps reference_state.version, but technique cache
    # sees no moved technique rows and performs zero note reads.
    rep_2 = _make_drill(3, PIECE_B)
    calls.clear()
    store.assign_piece(rep_2, piece_a)
    _read_technique()
    assert calls == []


def test_incremental_technique_references_equal_full_rebuild(fresh_db) -> None:
    piece_a, _piece_b = _create_pieces()
    tech_1 = _make_drill(0, SCALE_C)
    tech_2 = _make_drill(1, ARPEGGIO_A)
    store.set_disposition(tech_1, "technique")
    store.set_disposition(tech_2, "technique")
    _read_technique()  # warm

    def assert_matches_rebuild(label: str) -> None:
        incremental = _read_technique()
        references.forget_references()
        rebuilt = _read_technique()
        assert incremental[0] == rebuilt[0], f"{label}: fingerprints differ"
        assert incremental[1] == rebuilt[1], f"{label}: features differ"
        assert set(incremental[1]) == set(rebuilt[1]), f"{label}: feature keys differ"

    tech_3 = _make_drill(2, [60, 64, 67, 72, 67, 64, 60, 55])
    store.set_disposition(tech_3, "technique")
    assert_matches_rebuild("adding a technique segment")

    store.split_segment(tech_2, 1_000)
    assert_matches_rebuild("splitting a technique segment")

    store.set_disposition(tech_1, "ignored")
    assert_matches_rebuild("moving technique segment to ignored")

    store.assign_piece(tech_3, piece_a)
    assert_matches_rebuild("moving technique segment to repertoire")

    conn = db.connect(settings.db_path)
    try:
        conn.execute("DELETE FROM segments WHERE id = ?", (tech_2,))
        conn.commit()
    finally:
        conn.close()
    assert_matches_rebuild("deleting a technique segment")


def test_moving_only_segment_from_repertoire_to_technique_or_ignored_drops_empty_piece_key(
    fresh_db,
) -> None:
    piece_a, piece_b = _create_pieces()
    only_a = _make_drill(0, PIECE_A)
    stay_b = _make_drill(1, PIECE_B)
    store.assign_piece(only_a, piece_a)
    store.assign_piece(stay_b, piece_b)

    # Warm repertoire cache so the transition takes the incremental `_adjust_pooled` path.
    rep_before = _read_repertoire()
    assert set(rep_before[2]) == {piece_a, piece_b}

    # Repertoire -> technique must drop piece_a from pooled (not leave an all-zero Counter).
    store.set_disposition(only_a, "technique")
    rep_after_tech, (tech_prints, tech_features) = _read_both()
    assert piece_a not in rep_after_tech[2]
    assert set(rep_after_tech[2]) == {piece_b}
    assert [seg_id for seg_id, _fp in tech_prints] == [only_a]
    assert set(tech_features) == {only_a}

    references.forget_references()
    rep_rebuilt = _read_repertoire()
    assert set(rep_after_tech[2]) == set(rep_rebuilt[2])
    assert shingles.idf(rep_after_tech[2]) == shingles.idf(rep_rebuilt[2])

    # Repertoire -> ignored must also drop an empty piece_b key from pooled.
    store.set_disposition(stay_b, "ignored")
    rep_after_ignored = _read_repertoire()
    assert rep_after_ignored[0] == []
    assert rep_after_ignored[1] == {}
    assert rep_after_ignored[2] == {}


def test_moving_technique_segment_to_repertoire_updates_both_caches(fresh_db) -> None:
    piece_a, _piece_b = _create_pieces()
    seg_id = _make_drill(0, SCALE_C)
    store.set_disposition(seg_id, "technique")

    rep_1, tech_1 = _read_both()
    assert rep_1 == ([], {}, {})
    assert [sid for sid, _fp in tech_1[0]] == [seg_id]

    store.assign_piece(seg_id, piece_a)
    rep_2, tech_2 = _read_both()
    assert tech_2 == ([], {})
    assert [ex.segment_id for ex in rep_2[0]] == [seg_id]
    assert set(rep_2[1]) == {seg_id}
    assert set(rep_2[2]) == {piece_a}


def test_technique_query_requires_null_piece_id_and_repertoire_requires_null_disposition(
    fresh_db,
) -> None:
    piece_a, _piece_b = _create_pieces()
    seg_id = _make_drill(0, SCALE_C)

    conn = db.connect(settings.db_path)
    try:
        # Simulate an inconsistent row that has both piece_id and disposition='technique'.
        conn.execute(
            "UPDATE segments SET piece_id = ?, disposition = 'technique' WHERE id = ?",
            (piece_a, seg_id),
        )
        conn.commit()
        assert references._technique_rows(conn) == []
        assert references._labelled_rows(conn) == []
        assert references.cached_technique_references(conn) == ([], {})
        assert references.cached_references(conn) == ([], {}, {})
    finally:
        conn.close()
