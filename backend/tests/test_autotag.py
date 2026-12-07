"""Recognising a segment from your own labelled practice.

The matcher's arithmetic is tested in `test_similarity.py`. What is tested here is
everything that makes it part of the app: which segments count as training data,
what is written when a match is confident, what happens when a person disagrees,
and whether the accuracy claim can be checked.

The fixtures are drills rather than whole pieces on purpose: eight notes, drilled
slowly, sometimes one hand — because that is what the log actually contains.
"""

from __future__ import annotations

import collections
import dataclasses

import pytest

from app import db
from app.config import settings
from app.practice import autotag, store
from app.practice.models import EventBatch, WireNote

#: 2023-11-15, so every sitting created here is closed and segments exist.
BASE_MS = 1_700_011_800_000
#: Ten minutes between drills, comfortably past the five-minute sitting gap, so each
#: drill is its own sitting — which is also what a day of drilling looks like.
STEP_MS = 10 * 60 * 1000

#: Two pieces that are as close as two pieces can be without being the same music.
#: The second differs by one note, which is the case the matcher must not be
#: confident about.
PIECE_A = [60, 62, 64, 65, 67, 69, 71, 72]
PIECE_B = [60, 62, 64, 65, 67, 69, 71, 73]
#: A third that shares nothing: a different key and a different register.
PIECE_C = [45, 48, 52, 55, 57, 60, 48, 52]


def make_drill(index: int, pitches: list[int], *, spacing_ms: int = 250) -> int:
    """One drill in its own sitting, and its id."""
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
    return result.sitting_id


def segment_of(sitting_id: int) -> int:
    segments = store.ensure_segments(sitting_id)
    assert len(segments) == 1, "a single drill is a single segment"
    return segments[0].id


def labelled_drill(index: int, pitches: list[int], piece_id: int, **kwargs) -> int:
    """A drill a person has tagged: one row of the training set."""
    sitting_id = make_drill(index, pitches, **kwargs)
    segment_id = segment_of(sitting_id)
    store.assign_piece(segment_id, piece_id)
    return segment_id


def two_pieces() -> tuple[int, int]:
    """Two library pieces. Created by direct insert: the repertoire API is not
    what is under test here."""
    conn = db.connect(settings.db_path)
    try:
        first = conn.execute("INSERT INTO pieces (title) VALUES ('Piece A')").lastrowid
        second = conn.execute("INSERT INTO pieces (title) VALUES ('Piece B')").lastrowid
        conn.commit()
        return int(first), int(second)
    finally:
        conn.close()


def distinct_library() -> tuple[int, int]:
    """Two hand-tagged pieces that sound nothing alike.

    Built so that *no* inferred label appears while building it — every drill here
    is either the first of its piece or far from the other's — which keeps the
    outcome counters clean for the tests that count them. A drill of this library
    then matches confidently, which is what the confident-band tests need.
    """
    piece_a, piece_b = two_pieces()
    labelled_drill(0, PIECE_A, piece_a)
    labelled_drill(1, PIECE_A, piece_a)
    labelled_drill(2, PIECE_C, piece_b)
    return piece_a, piece_b


def twin_library() -> tuple[int, int]:
    """Two pieces one note apart, hand-tagged.

    Nothing here can be identified confidently — the best score is high and the
    runner-up is right behind it — so every band stays at "offered", which is what
    the tests about being asked rather than told need. It is also the honest
    picture of a library in one key.
    """
    piece_a, piece_b = two_pieces()
    labelled_drill(0, PIECE_A, piece_a)
    labelled_drill(1, PIECE_A, piece_a)
    labelled_drill(2, PIECE_B, piece_b)
    labelled_drill(3, PIECE_B, piece_b)
    return piece_a, piece_b


def indistinguishable_library() -> tuple[int, int]:
    """Two pieces with the *same* material, hand-tagged.

    This is what "no confident match" has to mean. The one-note-apart pair above used to be
    the example, but Phase 22b's content term does tell those two apart — one note is a
    difference the local features can see and a whole-segment average cannot — so the tests
    that need a segment the matcher must decline use a pair nothing can separate.
    """
    piece_a, piece_b = two_pieces()
    labelled_drill(0, PIECE_A, piece_a)
    labelled_drill(1, PIECE_A, piece_a)
    labelled_drill(2, PIECE_A, piece_b)
    labelled_drill(3, PIECE_A, piece_b)
    return piece_a, piece_b


def drill_sitting(index: int, pitches: list[int]) -> int:
    """A drill that has been read, so its segments exist and have been identified."""
    sitting_id = make_drill(index, pitches)
    store.sitting_detail(sitting_id)
    return sitting_id


def outcomes_for(segment_id: int) -> list[dict]:
    """What has been decided about one segment, oldest first."""
    conn = db.connect(settings.db_path)
    try:
        return [
            dict(row)
            for row in conn.execute(
                "SELECT guessed_piece_id, resolved_piece_id, action, accepted"
                " FROM identification_outcomes WHERE segment_id = ? ORDER BY id",
                (segment_id,),
            )
        ]
    finally:
        conn.close()


# --------------------------------------------------------------------------
# What the matcher writes, and what it only offers
# --------------------------------------------------------------------------


def test_a_confident_match_is_written_as_an_inferred_label(fresh_db):
    piece_a, _piece_b = distinct_library()
    # The same music again, at the same tempo: nothing left to be unsure about.
    sitting_id = make_drill(10, PIECE_A)

    detail = store.sitting_detail(sitting_id)
    segment = detail.segments[0]
    assert segment.piece_id == piece_a
    assert segment.identified_by == "similarity", "marked as a machine guess"
    assert segment.confidence is not None and segment.confidence > 0.9
    assert segment.candidates == [], "a decided segment asks no questions"


def test_a_match_with_twins_is_offered_rather_than_written(fresh_db):
    """Two pieces with the same notes cannot be told apart, and the matcher must say so
    instead of picking one."""
    piece_a, _piece_b = indistinguishable_library()
    other = make_drill(10, PIECE_A)
    detail = store.sitting_detail(other)
    segment = detail.segments[0]
    assert segment.piece_id is None, "nothing was written"
    assert segment.candidates, "but the candidates are there to look at"
    top = segment.candidates[0]
    assert top.piece_id == piece_a
    assert top.band == "suggest"
    assert top.reason is not None and "close" in top.reason
    assert top.pitch_class > 0.9, "the notes do match: that is the problem"


def test_the_content_term_tells_one_note_apart_twins_apart(fresh_db, monkeypatch):
    """The measured win, stated as the thing that was broken.

    PIECE_A and PIECE_B differ by one note. The whole-segment average scored them inside the
    0.10 near-tie margin, so on the owner's library 46 of 54 segments were downgraded for
    having nothing to compare with and the auto band had never once fired. Asking for the
    ranking rather than the decision makes the margin itself visible.
    """
    piece_a, _piece_b = twin_library()
    sitting_id = make_drill(10, PIECE_A)

    # `settings` is a frozen dataclass, so it is replaced rather than mutated — the same way
    # the server-hardening tests narrow a limit. Only the decision is withheld (no decoded
    # probability reaches 1, so nothing is written); the scores are the shipped ones.
    monkeypatch.setattr(
        store, "settings", dataclasses.replace(store.settings, autotag_auto_probability=1.0)
    )
    segment = store.sitting_detail(sitting_id).segments[0]
    assert segment.candidates[0].piece_id == piece_a
    assert segment.candidates[0].margin > 0.10, "clear of the near-tie the average saw"


def test_the_candidates_carry_the_arithmetic_that_produced_them(fresh_db, monkeypatch):
    """The ranking is shown, not only the winner: agreeing with a match means seeing the
    numbers it was made from, and an alternative that differs is what makes that possible."""
    twin_library()
    # One note apart, so the two pieces do differ in score. The decision is withheld so that
    # the ranking is what the payload carries rather than an empty list on a written label.
    monkeypatch.setattr(
        store, "settings", dataclasses.replace(store.settings, autotag_auto_probability=1.0)
    )
    segment = store.sitting_detail(make_drill(10, PIECE_A)).segments[0]

    assert len(segment.candidates) >= 2, "the alternatives come with it"
    for candidate in segment.candidates:
        assert 0.0 <= candidate.score <= 1.0
        assert 0.0 <= candidate.pitch_class <= 1.0
        assert 0.0 <= candidate.tempo <= 1.0
        assert 0.0 <= candidate.register_overlap <= 1.0
        assert candidate.title
    assert segment.candidates[0].score > segment.candidates[1].score


def test_a_manual_label_is_never_overwritten(fresh_db):
    """The one thing auto-tagging must never do: disagree with a person who has
    already answered."""
    piece_a, piece_b = distinct_library()
    sitting_id = make_drill(10, PIECE_A)
    segment_id = segment_of(sitting_id)
    assert store.sitting_detail(sitting_id).segments[0].identified_by == "similarity"
    store.assign_piece(segment_id, piece_b)  # deliberately "wrong"

    with db.transaction() as conn:
        report = store.autotag_sitting(conn, sitting_id)

    assert report.assigned == 0
    detail = store.sitting_detail(sitting_id)
    assert detail.segments[0].piece_id == piece_b
    assert detail.segments[0].identified_by == "manual"
    # And the matcher's guess is on the record as overruled, not quietly replaced.
    assert [row["action"] for row in outcomes_for(segment_id)] == ["changed"]


def test_a_segment_too_short_to_recognise_is_not_guessed_at(fresh_db):
    distinct_library()
    sitting_id = make_drill(10, [60, 62, 64])
    segment = store.sitting_detail(sitting_id).segments[0]
    assert segment.piece_id is None
    assert segment.candidates, "the ranking exists"
    assert segment.candidates[0].band == "none"
    assert segment.candidates[0].reason is not None
    assert "notes" in segment.candidates[0].reason


def test_nothing_is_offered_when_nothing_is_labelled(fresh_db):
    two_pieces()
    sitting_id = make_drill(0, PIECE_A)
    segment = store.sitting_detail(sitting_id).segments[0]
    assert segment.piece_id is None
    assert segment.candidates == [], "there is no reference to match against yet"


def test_the_matcher_does_not_train_on_its_own_guesses(fresh_db):
    """A wrong inference must not become evidence for the same mistake."""
    piece_a, _piece_b = distinct_library()
    sitting_id = make_drill(10, PIECE_A)
    assert store.sitting_detail(sitting_id).segments[0].identified_by == "similarity"

    conn = db.connect(settings.db_path)
    try:
        training = {row["id"] for row in store._labelled_rows(conn)}
        inferred = conn.execute(
            "SELECT id FROM segments WHERE identified_by = 'similarity'"
        ).fetchall()
    finally:
        conn.close()

    assert inferred, "the guess was written"
    assert not ({int(row["id"]) for row in inferred} & training), "but it is not training data"
    conn = db.connect(settings.db_path)
    try:
        assert piece_a in {row["piece_id"] for row in store._labelled_rows(conn)}, (
            "the hand-tagged drills still are"
        )
    finally:
        conn.close()


# --------------------------------------------------------------------------
# Disagreeing
# --------------------------------------------------------------------------


def _inferred_segment(index: int = 10) -> tuple[int, int, int]:
    """A sitting whose single segment carries an inferred label.

    Returns ``(sitting_id, segment_id, guessed_piece_id)``. Built on the distinct
    library, so the guess is confident and the outcome counters start clean.
    """
    piece_a, _piece_b = distinct_library()
    sitting_id = make_drill(index, PIECE_A)
    segment = store.sitting_detail(sitting_id).segments[0]
    assert segment.identified_by == "similarity", "the fixture needs a written guess"
    return sitting_id, segment.id, piece_a


def _offered_segment(index: int = 10) -> tuple[int, int]:
    """A sitting whose single segment is *offered* a piece but not given one."""
    indistinguishable_library()
    sitting_id = make_drill(index, PIECE_A)
    segment = store.sitting_detail(sitting_id).segments[0]
    assert segment.piece_id is None and segment.candidates, "offered, not written"
    return sitting_id, segment.id


def test_rejecting_a_match_clears_it_and_records_the_mistake(fresh_db):
    sitting_id, segment_id, _guess = _inferred_segment()
    store.resolve_identification(segment_id, "reject")

    segment = store.sitting_detail(sitting_id).segments[0]
    assert segment.piece_id is None
    assert segment.identified_by is None
    assert len(outcomes_for(segment_id)) == 1
    assert outcomes_for(segment_id)[0]["action"] == "rejected"

    quality = store.identification_quality()
    assert (quality.rejected, quality.confirmed, quality.changed) == (1, 0, 0)
    assert quality.live_precision == 0.0, "the guess was written and it was wrong"


def test_accepting_a_match_makes_it_yours(fresh_db):
    sitting_id, segment_id, guessed = _inferred_segment()
    store.resolve_identification(segment_id, "accept")

    segment = store.sitting_detail(sitting_id).segments[0]
    assert segment.piece_id == guessed
    assert segment.identified_by == "manual", "a person now owns it"
    assert outcomes_for(segment_id)[0] == {
        "guessed_piece_id": guessed,
        "resolved_piece_id": guessed,
        "action": "confirmed",
        "accepted": 1,
    }

    quality = store.identification_quality()
    assert (quality.confirmed, quality.rejected) == (1, 0)
    assert quality.live_precision == 1.0


def test_changing_a_match_is_an_assignment_and_records_that_the_guess_was_wrong(fresh_db):
    """Replacing an inferred label with another piece is the ordinary assignment
    path — there is no second way to do it — and it still records the overrule."""
    sitting_id, segment_id, guessed = _inferred_segment()
    _first, piece_b = two_pieces()
    assert piece_b != guessed
    store.assign_piece(segment_id, piece_b)

    assert store.sitting_detail(sitting_id).segments[0].piece_id == piece_b
    assert store.sitting_detail(sitting_id).segments[0].identified_by == "manual"
    assert outcomes_for(segment_id)[0]["action"] == "changed"
    assert outcomes_for(segment_id)[0]["accepted"] == 0

    quality = store.identification_quality()
    assert (quality.changed, quality.confirmed) == (1, 0)
    assert quality.live_precision == 0.0


def test_rejecting_something_never_guessed_is_refused(fresh_db):
    piece_a, _piece_b = distinct_library()
    segment_id = labelled_drill(10, PIECE_C, piece_a)
    try:
        store.resolve_identification(segment_id, "reject")
    except store.InvalidRequest as exc:
        assert "no inferred label" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("there was nothing to reject")


def test_declining_an_offered_match_stops_it_being_offered(fresh_db):
    """The player said no to a *suggestion*, which was never written. It must not
    come back on the next reload, and it is not counted as a matcher error."""
    sitting_id, segment_id = _offered_segment()
    store.resolve_identification(segment_id, "dismiss")

    assert store.sitting_detail(sitting_id).segments[0].candidates == []
    assert outcomes_for(segment_id)[0]["action"] == "dismissed"

    quality = store.identification_quality()
    assert quality.dismissed == 1
    assert quality.live_precision is None, "a declined suggestion is not a wrong label"
    assert quality.settled == 0, "and it is not a guess the matcher got wrong"


def test_declining_a_written_label_is_refused(fresh_db):
    _sitting, segment_id, _guess = _inferred_segment()
    try:
        store.resolve_identification(segment_id, "dismiss")
    except store.InvalidRequest as exc:
        assert "reject it instead" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("dismissing a written label should be refused")


@pytest.mark.parametrize("action", ["maybe", "change"])
def test_an_unknown_outcome_is_refused(fresh_db, action):
    """`change` is included deliberately: it used to be an action here and is now
    the assignment path, so it must not quietly linger as a second owner."""
    _sitting, segment_id, _guess = _inferred_segment()
    try:
        store.resolve_identification(segment_id, action)
    except store.InvalidRequest as exc:
        assert "not an identification outcome" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("an unknown action should be refused")


def test_the_piece_dropdown_records_the_same_outcome_as_the_buttons(fresh_db):
    """Two ways to say the same thing must produce one record, or the live accuracy
    figure counts only the mistakes made through one of them."""
    _sitting, segment_id, _guess = _inferred_segment()
    store.assign_piece(segment_id, None)  # the dropdown's "clear"

    assert outcomes_for(segment_id)[0]["action"] == "rejected"
    quality = store.identification_quality()
    assert quality.rejected == 1
    assert quality.live_precision == 0.0


# --------------------------------------------------------------------------
# Measuring it
# --------------------------------------------------------------------------


def test_quality_is_measured_by_hiding_each_label(fresh_db):
    piece_a, piece_b = two_pieces()
    for index in range(0, 6, 2):
        labelled_drill(index, PIECE_A, piece_a)
        labelled_drill(index + 1, PIECE_C, piece_b)
    # Six hand-tagged drills, three of each piece: every one of them is hidden in
    # turn and matched against the other five.

    quality = store.identification_quality()
    assert quality.labelled == 6
    assert quality.evaluated == 6, "every label is tested, not sampled"
    assert quality.skipped == 0
    assert quality.accuracy is not None
    assert quality.correct_top >= 5, f"two obviously different pieces ({quality.correct_top}/6)"
    assert quality.top3_accuracy is not None and quality.top3_accuracy >= quality.accuracy


def test_quality_with_one_label_says_there_is_nothing_to_measure(fresh_db):
    piece_a, _piece_b = two_pieces()
    labelled_drill(0, PIECE_A, piece_a)

    quality = store.identification_quality()
    assert quality.labelled == 1
    assert quality.evaluated == 0
    assert quality.accuracy is None, "no denominator is not the same as zero"
    assert quality.auto_precision is None
    assert quality.notes and "minimum" in quality.notes[0]


def test_quality_counts_the_labels_written_but_not_yet_acted_on(fresh_db):
    distinct_library()
    store.sitting_detail(make_drill(10, PIECE_A))
    store.sitting_detail(make_drill(11, PIECE_A))

    quality = store.identification_quality()
    assert quality.inferred >= 1, "the matcher wrote labels"
    assert quality.confirmed == 0 and quality.settled == 0, "nobody has judged them yet"
    assert quality.live_precision is None


# --------------------------------------------------------------------------
# The backfill pass, and the routes
# --------------------------------------------------------------------------


def test_the_backfill_matches_segments_that_predate_the_matcher(fresh_db):
    """A library full of unlabelled segments from before the matcher existed."""
    piece_a, piece_b = two_pieces()
    # Drilled first, labelled later: there was nothing to compare against at the
    # time, so the segment was left blank — which is the situation the backfill is
    # for, and the reason it exists at all. Both pieces are labelled, because one
    # piece alone can never be a confident match: there is nothing to beat.
    old = make_drill(0, PIECE_A)
    segment_of(old)
    store.assign_piece(segment_of(make_drill(1, PIECE_A)), piece_a)
    store.assign_piece(segment_of(make_drill(2, PIECE_C)), piece_b)

    report = store.autotag_unlabelled()

    assert report.considered >= 1
    assert report.assigned == 1
    assert store.sitting_detail(old).segments[0].identified_by == "similarity"


def test_the_backfill_leaves_what_it_cannot_judge_alone(fresh_db):
    """It writes the confident band only, exactly like the automatic pass, so
    running it can never invent a label the live path would not have written."""
    indistinguishable_library()
    twin = make_drill(10, PIECE_A)
    segment_of(twin)

    report = store.autotag_unlabelled()
    assert report.assigned == 0, "a segment two pieces both explain is not a confident match"
    assert store.sitting_detail(twin).segments[0].piece_id is None


def test_the_autotag_route_reports_what_it_did(client):
    piece_a, piece_b = two_pieces()
    old = make_drill(0, PIECE_A)
    segment_of(old)
    store.assign_piece(segment_of(make_drill(1, PIECE_A)), piece_a)
    store.assign_piece(segment_of(make_drill(2, PIECE_C)), piece_b)

    body = client.post("/api/practice/autotag").json()
    assert body["considered"] >= 1
    assert body["assigned"] == 1


def test_the_offer_route_ranks_a_segment_through_the_api(client):
    """The suggestion is part of the sitting payload, which is what the timeline
    reads — so there is no second request to make it appear."""
    indistinguishable_library()
    sitting_id = make_drill(10, PIECE_A)

    detail = client.get(f"/api/practice/sittings/{sitting_id}").json()
    candidates = detail["segments"][0]["candidates"]
    assert candidates
    assert {"piece_id", "title", "composer_name", "opus", "score", "band", "reason"} <= set(
        candidates[0]
    )
    assert candidates[0]["band"] == "suggest"


def test_a_suggestion_carries_the_catalogue_number(client):
    """"Maybe Sonata 84%" is not a suggestion when the library holds two of them.

    The matcher ranks by sound and knows nothing about titles, so the pieces it is choosing
    between can share one. The opus is what makes the offer answerable.
    """
    conn = db.connect(settings.db_path)
    try:
        first = conn.execute(
            "INSERT INTO pieces (title, opus) VALUES ('Sonata', 'Op. 27 No. 2')"
        ).lastrowid
        second = conn.execute(
            "INSERT INTO pieces (title, opus) VALUES ('Sonata', 'Op. 13')"
        ).lastrowid
        conn.commit()
    finally:
        conn.close()
    labelled_drill(0, PIECE_A, first)
    labelled_drill(1, PIECE_A, first)
    labelled_drill(2, PIECE_A, second)
    labelled_drill(3, PIECE_A, second)
    sitting_id = make_drill(10, PIECE_A)

    candidates = client.get(f"/api/practice/sittings/{sitting_id}").json()["segments"][0][
        "candidates"
    ]
    assert len(candidates) >= 2, "both pieces explain this drill equally well"
    assert {candidate["title"] for candidate in candidates[:2]} == {"Sonata"}
    assert {candidate["opus"] for candidate in candidates[:2]} == {"Op. 27 No. 2", "Op. 13"}


def test_the_identification_routes_round_trip(client):
    _sitting, segment_id, _guess = _inferred_segment()
    rejected = client.post(
        f"/api/practice/segments/{segment_id}/identification", json={"action": "reject"}
    )
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()[0]["piece_id"] is None

    quality = client.get("/api/practice/autotag/quality").json()
    assert quality["rejected"] == 1
    assert quality["live_precision"] == 0.0
    assert quality["settled"] == 1


def test_an_unknown_action_is_a_422_not_a_500(client):
    _sitting, segment_id, _guess = _inferred_segment()
    response = client.post(
        f"/api/practice/segments/{segment_id}/identification", json={"action": "maybe"}
    )
    assert response.status_code == 422


def test_every_labelled_segment_is_a_reference(fresh_db):
    """Phase 22b retired the reference window, and this is the retirement.

    Signatures are pooled per piece, so the reference set costs O(pieces) rather than
    O(labels) and there is no reason to truncate it. Truncating was not free: a piece learned
    a year ago fell out of the window, which is the cliff the phase exists to remove.
    """
    piece_a, piece_b = two_pieces()
    for index in range(4):
        labelled_drill(
            index,
            PIECE_A if index % 2 == 0 else PIECE_C,
            piece_a if index % 2 == 0 else piece_b,
        )

    quality = store.identification_quality()
    assert quality.labelled == 4, "the count is of everything you tagged"
    assert quality.evaluated == 4, "and every one of them is compared against the rest"
    assert quality.skipped == 0
    assert not any("reference window" in note for note in quality.notes)


def test_the_quality_report_says_how_much_it_left_out(fresh_db, monkeypatch):
    """The *work* is still bounded, because leave-one-out is quadratic.

    `autotag_quality_limit` caps how many segments are tested, and the report names the
    number rather than presenting a sample as the whole — the same promise the retired
    reference window made, kept where it still means something.
    """
    piece_a, piece_b = two_pieces()
    for index in range(4):
        labelled_drill(
            index,
            PIECE_A if index % 2 == 0 else PIECE_C,
            piece_a if index % 2 == 0 else piece_b,
        )

    # `settings` is a frozen dataclass, so it is replaced rather than mutated —
    # the same way the server-hardening tests narrow a limit.
    monkeypatch.setattr(
        store, "settings", dataclasses.replace(store.settings, autotag_quality_limit=2)
    )

    quality = store.identification_quality()
    assert quality.labelled == 4, "the count is of everything you tagged"
    assert quality.evaluated == 2, "the work is bounded by the evaluation cap"
    assert quality.skipped == 2
    assert any("newest 2" in note for note in quality.notes)


# --------------------------------------------------------------------------
# The reference material is cached, and the database owns the invalidation
#
# Deriving it is a pass over every labelled segment's notes — about a second on the
# owner's library — producing an answer that changes only when a label or a boundary
# does. The tests below are the invalidation contract: a label written by *any* path
# must be visible to the next read, and a write that is not an input to the derived
# material must not throw it away.
# --------------------------------------------------------------------------


def _references():
    """The cached material, read on its own connection the way a request would."""
    conn = db.connect(settings.db_path)
    try:
        return store.cached_references(conn)
    finally:
        conn.close()


def test_reading_the_references_twice_rebuilds_them_once(fresh_db) -> None:
    distinct_library()
    first = _references()
    second = _references()
    assert second[0] is first[0], "the examples were rebuilt with nothing changed"
    assert second[2] is first[2], "and so were the pooled signatures"


def test_labelling_a_segment_adds_it_to_the_cached_references(fresh_db) -> None:
    piece_a, _piece_b = distinct_library()
    before = _references()

    labelled_drill(9, PIECE_A, piece_a)

    after = _references()
    assert len(after[0]) == len(before[0]) + 1, "the new label must reach the training set"
    assert after[0] is not before[0], "and must not be served from the stale list"


def test_relabelling_a_segment_invalidates_the_cached_references(fresh_db) -> None:
    """The case a count- or id-keyed cache misses: the rows are the same, the label is not."""
    piece_a, piece_b = two_pieces()
    segment_id = labelled_drill(0, PIECE_A, piece_a)
    before = _references()

    store.assign_piece(segment_id, piece_b)

    after = _references()
    assert {example.piece_id for example in before[0]} == {piece_a}
    assert {example.piece_id for example in after[0]} == {piece_b}


def test_one_label_change_re_derives_only_that_segment(fresh_db, monkeypatch) -> None:
    """A miss must cost what moved, not the size of the training set.

    Phase 24 made the *trigger* exact, but the miss path still started over: one relabelled
    segment re-read every labelled sitting and re-derived all of them, which is ~1,010 ms of
    database reads and ~700 ms of arithmetic on the owner's library to apply a one-row change.

    Counted, not timed — a duration assertion passes on a fast machine with the bug present.
    The read that the fix introduces is the range query on `idx_events_sitting`, so what this
    asserts is that exactly one segment's notes were read, and that the whole-sitting read the
    old path performed did not run at all.
    """
    piece_a, piece_b = two_pieces()
    segment_id = labelled_drill(0, PIECE_A, piece_a)
    _references()  # warm, so the relabel below is a version miss with a usable base entry

    calls: list[tuple[str, int]] = []

    def range_read(conn, sitting_id, start_ms, end_ms):
        calls.append(("range", int(sitting_id)))
        return original_range(conn, sitting_id, start_ms, end_ms)

    def whole_sitting(conn, rows):
        calls.append(("sitting", len(rows)))
        return original_sitting(conn, rows)

    original_range = store._notes_in_range
    original_sitting = store._notes_for_segments
    monkeypatch.setattr(store, "_notes_in_range", range_read)
    monkeypatch.setattr(store, "_notes_for_segments", whole_sitting)

    store.assign_piece(segment_id, piece_b)
    _references()

    assert [kind for kind, _ in calls].count("range") == 1, (
        "one changed segment must read one segment's notes; it read "
        f"{[kind for kind, _ in calls].count('range')} segment(s)"
    )
    assert not [kind for kind, _ in calls if kind == "sitting"], (
        "the whole-sitting read must not run for a one-segment change"
    )


def test_the_range_read_returns_the_slice_a_whole_sitting_read_would(fresh_db) -> None:
    """The property the whole fix rests on, pinned directly rather than assumed.

    The incremental path replaces `_notes_for_segments` (a whole-sitting read, then a binary
    search per segment) with a bounded range query. That is only legitimate if the two return
    the same notes, in the same order, for the same segment — inclusive bounds, the index's own
    ORDER BY, and the same Note fields. If they ever diverge, the incremental answer drifts from
    a rebuild and the equivalence tests above start failing for a reason that would otherwise
    look like a pool bug.
    """
    piece_a, piece_b = two_pieces()
    first = labelled_drill(0, PIECE_A, piece_a)
    second = labelled_drill(1, PIECE_C, piece_b)

    conn = db.connect(settings.db_path)
    try:
        rows = store._labelled_rows(conn)
        sliced = store._notes_for_segments(conn, rows)
        for row in rows:
            direct = store._notes_in_range(
                conn, int(row["sitting_id"]), int(row["start_ms"]), int(row["end_ms"])
            )
            assert direct == sliced[int(row["id"])], (
                f"segment {row['id']}: the range read differs from the whole-sitting slice"
            )
            assert direct, "an empty slice would make this comparison vacuous"
    finally:
        conn.close()
    assert {first, second} == {int(row["id"]) for row in rows}


def test_answering_a_practice_kind_keeps_the_cached_references(fresh_db) -> None:
    """A kind is not an input to a fingerprint or a content feature, so it may not evict."""
    piece_a, _piece_b = two_pieces()
    segment_id = labelled_drill(0, PIECE_A, piece_a)
    before = _references()

    store.set_practice_kind(segment_id, "set", "slow")

    after = _references()
    assert after[0] is before[0], "a practice kind must not throw the references away"


def _full_rebuild():
    """The same triple, derived from scratch, as the answer to be equal to."""
    store.forget_references()
    return _references()


def test_the_incremental_references_equal_a_full_rebuild(fresh_db) -> None:
    """The incremental path is required to be *equal* to starting over, not merely close.

    A drifting cache is a silently wrong matcher, so this walks the four write shapes that can
    move a reference and compares the incremental triple against `forget_references()` plus a
    full rebuild — including the `pooled` and `local` **key sets** and the `examples` list
    element for element in order. `rank` and `identify` see a list, not a set, so an order
    difference is a real difference.
    """
    piece_a, piece_b = two_pieces()
    first = labelled_drill(0, PIECE_A, piece_a)
    second = labelled_drill(1, PIECE_A, piece_a)
    third = labelled_drill(2, PIECE_C, piece_a)
    _references()  # warm, so each step below is a version miss against a base entry

    def agree(describe: str) -> None:
        incremental = _references()
        rebuilt = _full_rebuild()
        assert incremental[0] == rebuilt[0], f"{describe}: the examples differ from a rebuild"
        assert incremental[1] == rebuilt[1], f"{describe}: the local features differ"
        assert incremental[2] == rebuilt[2], f"{describe}: the pooled signatures differ"
        assert set(incremental[1]) == set(rebuilt[1]), f"{describe}: local key sets differ"
        assert set(incremental[2]) == set(rebuilt[2]), f"{describe}: pooled key sets differ"

    labelled_drill(3, PIECE_B, piece_b)  # add a label
    agree("adding a label")

    store.assign_piece(third, piece_b)  # relabel to another piece
    agree("relabelling to another piece")

    store.split_segment(second, 1_000)  # change a boundary
    agree("changing a boundary")

    conn = db.connect(settings.db_path)
    try:
        conn.execute("DELETE FROM segments WHERE id = ?", (first,))  # delete a labelled segment
        conn.commit()
    finally:
        conn.close()
    agree("deleting a labelled segment")


def test_moving_a_label_between_pieces_moves_its_contribution_only(fresh_db) -> None:
    """The O(1) pool adjustment: subtract from the old piece, add to the new one, nothing else."""
    piece_a, piece_b = two_pieces()
    mover = labelled_drill(0, PIECE_A, piece_a)
    stayer = labelled_drill(1, PIECE_C, piece_a)
    _references()

    conn = db.connect(settings.db_path)
    try:
        features = store._segment_features(conn, store._labelled_rows(conn))
    finally:
        conn.close()
    assert features[mover], "a segment with no features would make this prove nothing"

    store.assign_piece(mover, piece_b)
    _examples, local, pooled = _references()

    assert local[stayer] == features[stayer], "an untouched segment's features were disturbed"
    expected_old = collections.Counter(features[stayer])
    expected_new = collections.Counter(features[mover])
    assert pooled[piece_a] == expected_old, "the old piece kept the moved segment's features"
    assert pooled[piece_b] == expected_new, "the new piece did not gain exactly that segment"


def test_a_piece_that_loses_its_last_label_leaves_the_pooled_signatures(fresh_db) -> None:
    """`Counter.subtract` leaves zero-valued keys, and an *empty* piece is not inert.

    `shingles.idf` counts each key of the pooled map as a document, so a piece left behind as an
    empty Counter shifts every IDF weight — and therefore every score — silently and
    library-wide. The key set must be exactly what a full rebuild would produce, which is why
    this compares key sets rather than only the counters.
    """
    piece_a, piece_b = two_pieces()
    only = labelled_drill(0, PIECE_A, piece_a)
    labelled_drill(1, PIECE_C, piece_b)
    _references()

    store.assign_piece(only, piece_b)  # piece_a loses its only label
    _examples, _local, pooled = _references()

    assert piece_a not in pooled, "a piece with no labels left must leave the pooled signatures"
    assert set(pooled) == set(_full_rebuild()[2]), (
        "the pooled key set must match a full rebuild, or every IDF weight shifts"
    )


def test_a_cold_cache_still_builds_from_scratch(fresh_db) -> None:
    """No base entry is the cold case, not an error, and it must produce the whole answer."""
    piece_a, _piece_b = two_pieces()
    labelled_drill(0, PIECE_A, piece_a)
    labelled_drill(1, PIECE_C, piece_a)

    store.forget_references()
    examples, local, pooled = _references()

    assert len(examples) == 2, "a cold read must build the full reference set"
    assert set(local) == {example.segment_id for example in examples}
    assert set(pooled) == {piece_a}


def _version() -> int:
    """The database's own counter, which is what the cache is keyed on."""
    conn = db.connect(settings.db_path)
    try:
        return store._reference_version(conn)
    finally:
        conn.close()


def _finished_workout_over(started_ms: int, ended_ms: int) -> None:
    """A finished workout the tag-from-workout pass will find, inserted directly."""
    conn = db.connect(settings.db_path)
    try:
        conn.execute(
            "INSERT INTO workouts (started_ms, ended_ms, local_date, completed)"
            " VALUES (?, ?, '2023-11-15', 1)",
            (started_ms, ended_ms),
        )
        conn.commit()
    finally:
        conn.close()


def test_segmenting_a_sitting_does_not_rebuild_the_references(fresh_db, monkeypatch) -> None:
    """The first click on a fresh sitting must not throw the training set away.

    `ensure_segments` inserts its new segments *unlabelled*, and the pass that runs straight
    after it tags them from whatever workout overlaps them — which rewrites `identified_by`
    on rows that carry no piece at all. Neither write can change what `_labelled_rows`
    returns, yet both used to bump the counter the cache is keyed on, so segmenting a sitting
    rebuilt the very material the segmentation was about to read. Measured on the owner's
    library that rebuild was ~985 ms of a 1,755 ms first click.

    Counted, not timed: how many times the references were derived, not how long it took.
    """
    distinct_library()

    # A running server has the cache warm; the one-off first build is not what this is about.
    conn = db.connect(settings.db_path)
    try:
        store.cached_references(conn)
    finally:
        conn.close()

    rebuilds = {"n": 0}
    original = store.references_from

    def counted(conn, rows):
        rebuilds["n"] += 1
        return original(conn, rows)

    monkeypatch.setattr(store, "references_from", counted)

    # A fresh sitting, with a finished workout overlapping it, so that the tagging pass which
    # rewrites `identified_by` genuinely runs. Without it this test would only exercise the
    # unlabelled insert.
    index = 20
    base = BASE_MS + index * STEP_MS
    _finished_workout_over(base - 1_000, base + 5_000)
    sitting_id = make_drill(index, PIECE_A)

    segments = store.ensure_segments(sitting_id)
    assert segments, "the sitting must actually be segmented, or this proves nothing"

    conn = db.connect(settings.db_path)
    try:
        # `workout_id`, not `identified_by`: the tagging pass writes both, and the matcher
        # that runs after it may legitimately overwrite `identified_by` when the segment
        # matches a reference confidently. The tag is what has to have happened.
        tagged = conn.execute(
            "SELECT COUNT(*) FROM segments WHERE sitting_id = ? AND workout_id IS NOT NULL",
            (sitting_id,),
        ).fetchone()[0]
    finally:
        conn.close()
    assert tagged, "the workout tagging pass must have run, or this proves nothing"

    assert rebuilds["n"] == 0, (
        "segmenting an unlabelled sitting must not rebuild the references; it derived them "
        f"{rebuilds['n']} time(s)"
    )


def test_writes_that_are_not_reference_changes_keep_the_cached_references(fresh_db) -> None:
    """Only the reference set invalidates.

    An unlabelled segment entering, being cut, or leaving is invisible to the derived
    material — and so is a machine guess written onto one, which sets `piece_id` *and*
    `identified_by = 'similarity'` and so is still not training data.
    """
    piece_a, _piece_b = two_pieces()
    labelled_drill(0, PIECE_A, piece_a)
    before = _references()
    version = _version()

    conn = db.connect(settings.db_path)
    try:
        sitting_id = int(conn.execute("SELECT sitting_id FROM segments LIMIT 1").fetchone()[0])
        cursor = conn.execute(
            "INSERT INTO segments (sitting_id, start_ms, end_ms) VALUES (?, ?, ?)",
            (sitting_id, 30_000, 40_000),
        )
        inserted = int(cursor.lastrowid)
        conn.execute("UPDATE segments SET start_ms = ? WHERE id = ?", (30_500, inserted))
        conn.execute(
            "UPDATE segments SET piece_id = ?, identified_by = 'similarity' WHERE id = ?",
            (piece_a, inserted),
        )
        conn.execute("DELETE FROM segments WHERE id = ?", (inserted,))
        conn.commit()
    finally:
        conn.close()

    assert _version() == version, "a write the material cannot see must not invalidate it"
    assert _references()[0] is before[0], "and must not throw the cached material away"


def test_every_reference_change_still_invalidates(fresh_db) -> None:
    """The direction that must not be narrowed: a stale matcher is a silent wrong answer.

    Labelling, unlabelling, moving a reference's window, inserting one (the restore path)
    and deleting one all change what `_labelled_rows` returns, so each must move the counter.
    """
    piece_a, _piece_b = two_pieces()
    segment_id = labelled_drill(0, PIECE_A, piece_a)
    other = labelled_drill(1, PIECE_C, piece_a)

    def invalidates(describe: str, mutate) -> None:
        before = _version()
        mutate()
        assert _version() > before, f"{describe} must invalidate the cached references"

    invalidates("unlabelling a reference", lambda: store.assign_piece(segment_id, None))
    invalidates("labelling a segment", lambda: store.assign_piece(segment_id, piece_a))
    invalidates("moving a reference's window", lambda: store.split_segment(other, 1_000))

    def insert_a_reference() -> None:
        conn = db.connect(settings.db_path)
        try:
            sitting_id = int(
                conn.execute(
                    "SELECT sitting_id FROM segments WHERE id = ?", (other,)
                ).fetchone()[0]
            )
            conn.execute(
                "INSERT INTO segments (sitting_id, start_ms, end_ms, piece_id)"
                " VALUES (?, ?, ?, ?)",
                (sitting_id, 60_000, 70_000, piece_a),
            )
            conn.commit()
        finally:
            conn.close()

    invalidates("inserting a reference (the restore path)", insert_a_reference)

    def delete_a_reference() -> None:
        conn = db.connect(settings.db_path)
        try:
            conn.execute(
                "DELETE FROM segments WHERE start_ms = 60000 AND piece_id = ?", (piece_a,)
            )
            conn.commit()
        finally:
            conn.close()

    invalidates("deleting a reference", delete_a_reference)


def test_init_db_forgets_the_cached_references(fresh_db) -> None:
    """The path may hold a different database afterwards, so nothing may survive it."""
    distinct_library()
    conn = db.connect(settings.db_path)
    try:
        before = store.cached_references(conn)
        db.init_db(settings.db_path)
        after = store.cached_references(conn)
    finally:
        conn.close()
    assert after[0] is not before[0]


def test_every_label_is_a_reference_however_lopsided_the_library(fresh_db) -> None:
    """Phase 22b retired the reference window as a *correctness* boundary, not a speed one.

    A newest-N cap evicts a piece outright once another piece is practised more often, and a
    piece that has fallen out cannot be recognised — nor can it be anyone's runner-up, which
    is how the auto band stopped firing entirely on the owner's library. This pins the
    decision through `cached_references`, the material every live path reads, so re-adding a
    cap at `_labelled_rows` or at any caller fails here rather than silently trimming the
    matcher's knowledge.
    """
    piece_a, piece_b = two_pieces()
    labelled_drill(0, PIECE_C, piece_b)  # the quiet piece, and the older label
    for index in range(1, 31):
        labelled_drill(index, PIECE_A, piece_a)  # thirty newer labels of one piece

    conn = db.connect(settings.db_path)
    try:
        examples, _local, _pooled = store.cached_references(conn)
    finally:
        conn.close()

    assert len(examples) == 31, "every segment a person labelled is a reference"
    assert {example.piece_id for example in examples} == {piece_a, piece_b}, (
        "a cap would evict the quiet piece and leave the busy one as its own runner-up"
    )


def _unlabelled_sitting(index: int, segments: int) -> int:
    """One sitting whose notes are cut into `segments` unlabelled pieces."""
    sitting_id = make_drill(index, PIECE_A * 3)
    conn = db.connect(settings.db_path)
    try:
        span = int(
            conn.execute(
                "SELECT MAX(onset_ms + duration_ms) FROM note_events WHERE sitting_id = ?",
                (sitting_id,),
            ).fetchone()[0]
        )
        conn.execute("DELETE FROM segments WHERE sitting_id = ?", (sitting_id,))
        for position in range(segments):
            conn.execute(
                "INSERT INTO segments (sitting_id, start_ms, end_ms, piece_id, identified_by)"
                " VALUES (?, ?, ?, NULL, NULL)",
                (sitting_id, span * position // segments, span * (position + 1) // segments),
            )
        conn.commit()
    finally:
        conn.close()
    return sitting_id


def test_reading_a_sitting_does_not_read_its_notes_once_per_open_section(
    fresh_db, monkeypatch
) -> None:
    """The cost that made an edit slow exactly while an unlabelled section remained.

    Each suggestion asked about a segment by *sitting*, so the query returned every note in the
    sitting and kept one segment's share — meaning a sitting read its own notes once for every
    open section, on every edit's re-read of the detail. Once the last section was labelled the
    pass returned early and the slowness vanished, which is the report this guards.

    Counted rather than timed, so the assertion cannot pass by running on a quiet machine: the
    number of note reads must not depend on how many sections are still open.
    """
    piece_a, _piece_b = two_pieces()
    for index in range(4):
        labelled_drill(index, PIECE_A, piece_a)

    small = _unlabelled_sitting(50, 2)
    large = _unlabelled_sitting(60, 8)

    calls = {"n": 0}
    original = store._notes_for_segments

    def counted(conn, rows):
        calls["n"] += 1
        return original(conn, rows)

    # Warm the reference cache first. A cold first read legitimately costs one extra note read
    # to build the references, and this test is about the per-open-section cost, not that one.
    conn = db.connect(settings.db_path)
    try:
        store.cached_references(conn)
    finally:
        conn.close()

    monkeypatch.setattr(store, "_notes_for_segments", counted)

    store.sitting_detail(small)
    after_small = calls["n"]
    store.sitting_detail(large)
    after_large = calls["n"] - after_small

    assert after_small == after_large, (
        "the note read must not grow with how many sections are open: "
        f"2 sections cost {after_small} reads, 8 cost {after_large}"
    )


def test_opening_a_sitting_derives_the_share_weights_once(fresh_db, monkeypatch) -> None:
    """The other per-section derivation, and the same shape of cost.

    `shingles.idf` says how much each feature tells the pieces you have labelled apart. It
    depends on which pieces exist, not on the section being identified, and it walked every
    piece's features once per unlabelled section — 49 times over on the sitting that took 1.05 s
    to open. Counted rather than timed, so the assertion cannot pass by running on a quiet
    machine: the number of derivations must not grow with how many sections are still open.
    """
    piece_a, _piece_b = two_pieces()
    for index in range(4):
        labelled_drill(index, PIECE_A, piece_a)

    small = _unlabelled_sitting(50, 2)
    large = _unlabelled_sitting(60, 8)

    calls = {"n": 0}
    original = store.shingles.idf
    # Warm the reference cache and the passages first: a cold first read legitimately derives
    # things this test is not counting.
    store.sitting_detail(small)
    store.sitting_detail(large)

    def counted(signatures):
        calls["n"] += 1
        return original(signatures)

    monkeypatch.setattr(store.shingles, "idf", counted)

    store.sitting_detail(small)
    after_small = calls["n"]
    store.sitting_detail(large)
    after_large = calls["n"] - after_small

    assert after_small == after_large, (
        "the share weights must not be derived again per open section: "
        f"2 sections cost {after_small} derivations, 8 cost {after_large}"
    )


def make_sitting(index: int, drills: list[list[int]], *, gap_ms: int = 30_000) -> int:
    """One sitting holding several drills, spread far enough to be separate segments.

    Thirty seconds is past the eight-second segment gap and well short of the five-minute
    sitting gap, which is exactly the shape of practising: a run at one thing, a pause,
    then the next.
    """
    base = BASE_MS + index * STEP_MS
    events = []
    cursor = 0
    for pitches in drills:
        for position, pitch in enumerate(pitches):
            events.append(
                WireNote(
                    epoch_ms=base + cursor + position * 250,
                    pitch=pitch,
                    velocity=70,
                    duration_ms=200,
                    channel=0,
                )
            )
        cursor += gap_ms
    result = store.ingest(EventBatch(tz_offset_minutes=0, events=events))
    assert result.sitting_id is not None
    return result.sitting_id


def test_the_sitting_writes_the_label_one_segment_would_only_offer(fresh_db) -> None:
    """A segment too mixed to name alone is still nameable inside its sitting.

    The mixed drill is mostly one piece with a handful of the other's notes, so on its own
    the decode only offers it (0.98 of the way to a written label). Next to a drill that is
    unmistakably the first piece, the sitting is the evidence the segment lacked — and the
    label is written, which is the coverage the sequence pass buys.
    """
    piece_a, _piece_b = distinct_library()
    # Measured: alone this decodes to 0.9835 (offered), beside PIECE_A to 0.9981 (written).
    mixed = [60, 62, 64, 65, 67, 48, 52, 55]

    alone = store.sitting_detail(make_sitting(10, [mixed])).segments
    assert [segment.piece_id for segment in alone] == [None], "alone, it is only offered"

    together = store.sitting_detail(make_sitting(11, [PIECE_A, mixed])).segments
    assert [segment.piece_id for segment in together] == [piece_a, piece_a], (
        "the neighbour's piece is the answer the mixed segment could not reach alone: "
        + str([(segment.piece_id, segment.candidates[:1]) for segment in together])
    )


def test_a_short_fragment_is_offered_even_when_the_sitting_is_sure(
    fresh_db, monkeypatch
) -> None:
    """The calibration, not the decode's own confidence, decides a short segment.

    The same mixed drill the test above sees written is used here, so the sitting really is
    sure of it. Told the segment has the shape the measurement distrusts — a short fragment
    in a crowded library — that certainty must become an offer: a written label is a promise
    about how often it is right, and for that shape the number is not.
    """
    distinct_library()
    mixed = [60, 62, 64, 65, 67, 48, 52, 55]
    monkeypatch.setattr(
        store.calibration,
        "auto_probability",
        lambda *, notes, pieces, base: None,
        raising=True,
    )
    sitting = store.sitting_detail(make_sitting(13, [PIECE_A, mixed])).segments
    assert [segment.piece_id for segment in sitting] == [None, None], (
        "a shape the calibration refuses must not be written: "
        + str([(segment.piece_id, segment.candidates[:1]) for segment in sitting])
    )
    assert sitting[1].candidates[0].band == "suggest"


def test_a_real_piece_change_inside_a_sitting_survives_the_sequence(fresh_db) -> None:
    """The failure mode of smoothing, stated as its own test: a sitting that really does
    change piece must change labels, or the model would quietly relabel your practice."""
    piece_a, piece_b = distinct_library()
    sitting_id = make_sitting(12, [PIECE_A, PIECE_C])
    labels = [segment.piece_id for segment in store.sitting_detail(sitting_id).segments]
    assert labels == [piece_a, piece_b]



def test_the_accuracy_report_reads_the_sitting_as_a_sequence(fresh_db) -> None:
    """The report has to measure the scorer that writes labels.

    Same mixed drill as above, hand-labelled this time: leave-one-out on its own would only
    offer it, so a report that scored the per-segment band would claim the app writes less
    than it does. The sitting's other segment is the evidence, and both the accuracy and the
    coverage must count it.
    """
    piece_a, piece_b = two_pieces()
    # Two drills per piece: one alone in its piece cannot be found by leave-one-out, because
    # hiding it also hides the only example that piece had.
    labelled_drill(0, PIECE_A, piece_a)
    labelled_drill(1, PIECE_A, piece_a)
    labelled_drill(2, PIECE_C, piece_b)
    labelled_drill(3, PIECE_C, piece_b)
    mixed = [60, 62, 64, 65, 67, 52, 55, 57]
    sitting_id = make_sitting(11, [PIECE_A, mixed])
    for segment in store.sitting_detail(sitting_id).segments:
        store.assign_piece(segment.id, piece_a)

    quality = store.identification_quality()
    assert quality.evaluated == 6
    assert quality.correct_top == quality.evaluated
    assert quality.auto_attempted == quality.evaluated, (
        "every labelled segment should be written by the sequence, not just offered: "
        f"{quality.auto_attempted} attempted of {quality.evaluated}"
    )
    assert quality.auto_correct == quality.auto_attempted


def test_a_segment_two_pieces_explain_equally_is_offered_not_silenced(fresh_db) -> None:
    """A tie is an offer, not a write and not silence.

    The same material is tagged once as each of two pieces, so the third instance is
    explained exactly as well by both. The sitting's decode lands a hair under the prompt
    probability on a split like that, and the per-segment band said "too close to another
    piece" — the player must still be shown both answers, because nothing is written either
    way and only the player can tell them apart.
    """
    piece_a, piece_b = two_pieces()
    labelled_drill(0, PIECE_A, piece_a)
    labelled_drill(1, PIECE_A, piece_b)
    sitting_id = make_sitting(11, [PIECE_A])

    segments = store.sitting_detail(sitting_id).segments
    assert len(segments) == 1
    segment = segments[0]
    assert segment.piece_id is None, "a tie must never be written"
    assert segment.candidates, "and it must still be offered"
    assert segment.candidates[0].band == "suggest", segment.candidates[:1]
    assert "close" in (segment.candidates[0].reason or "")


# --------------------------------------------------------------------------
# Open-set UNKNOWN, TECHNIQUE, unified eligibility, and unified quality
# --------------------------------------------------------------------------


def test_open_set_unknown_suppresses_unfamiliar_sitting_even_above_prompt_floor(
    fresh_db, monkeypatch
) -> None:
    """When UNKNOWN beats every repertoire piece, a score between prompt and unknown_score
    is neither auto-written nor promoted to 'suggest'."""
    distinct_library()
    # Unfamiliar high chromatic/whole-tone run that shares little with PIECE_A or PIECE_C.
    unfamiliar = [73, 75, 78, 80, 82, 85, 87, 90]
    # Force autotag_unknown_score high enough to beat whatever weak match unfamiliar gets,
    # while ensuring autotag_score_prompt is low enough that single-segment identify would
    # otherwise say "suggest".
    monkeypatch.setattr(
        store,
        "settings",
        dataclasses.replace(
            store.settings,
            autotag_score_prompt=0.20,
            autotag_unknown_score=0.95,
        ),
    )
    sitting_id = make_sitting(10, [unfamiliar])
    segment = store.sitting_detail(sitting_id).segments[0]
    assert segment.piece_id is None
    assert segment.disposition is None
    assert segment.technique_suggested is False
    assert segment.candidates, "ranked alternatives still exist for inspection"
    assert segment.candidates[0].band == "none"


def test_eligibility_is_unified_across_autotag_and_candidates(fresh_db) -> None:
    """Manual, workout, similarity, disposed, and outcome-recorded segments are skipped
    uniformly by `autotag_sitting`, `autotag_unlabelled`, and `candidates_for_sitting`."""
    piece_a, _piece_b = distinct_library()
    # Create a sitting with 5 identical PIECE_A segments that we place in each settled state.
    sitting_id = make_sitting(10, [PIECE_A, PIECE_A, PIECE_A, PIECE_A, PIECE_A])
    raw_segments = store.ensure_segments(sitting_id)
    assert len(raw_segments) == 5

    # Reset all 5 to blank first (ensure_segments ran autotag_sitting above).
    conn = db.connect(settings.db_path)
    try:
        ids = [s.id for s in raw_segments]
        conn.execute(
            "UPDATE segments SET piece_id = NULL, confidence = NULL, identified_by = NULL,"
            " disposition = NULL, workout_id = NULL WHERE sitting_id = ?",
            (sitting_id,),
        )
        # 1: disposition set (even with identified_by NULL)
        conn.execute("UPDATE segments SET disposition = 'technique' WHERE id = ?", (ids[0],))
        # 2: identified_by = 'manual' (without piece_id, defensive guard)
        conn.execute("UPDATE segments SET identified_by = 'manual' WHERE id = ?", (ids[1],))
        # 3: workout_id <> 0 (without identified_by)
        workout_id = int(
            conn.execute(
                "INSERT INTO workouts (started_ms, ended_ms, local_date, completed)"
                " VALUES (1000, 2000, '2023-11-15', 1)"
            ).lastrowid
        )
        conn.execute("UPDATE segments SET workout_id = ? WHERE id = ?", (workout_id, ids[2]))
        # 4: identified_by = 'similarity' (without piece_id)
        conn.execute("UPDATE segments SET identified_by = 'similarity' WHERE id = ?", (ids[3],))
        # 5: identification_outcomes entry (dismissed)
        conn.execute(
            "INSERT INTO identification_outcomes (segment_id, action, accepted)"
            " VALUES (?, 'dismissed', 0)",
            (ids[4],),
        )
        conn.commit()

        assert store.candidates_for_sitting(conn, sitting_id) == {}
        assert store.autotag_sitting(conn, sitting_id).considered == 0
    finally:
        conn.close()

    report = store.autotag_unlabelled()
    assert report.considered == 0
    assert report.assigned == 0
    # None of the settled segments got overwritten with piece_a.
    conn = db.connect(settings.db_path)
    try:
        assigned = conn.execute(
            "SELECT COUNT(*) FROM segments WHERE sitting_id = ? AND piece_id = ?",
            (sitting_id, piece_a),
        ).fetchone()[0]
    finally:
        conn.close()
    assert assigned == 0


def test_ignored_segments_are_excluded_from_hmm_chain(fresh_db) -> None:
    """An ignored segment in the middle of a sitting neither receives suggestions nor
    interrupts repertoire context across it."""
    piece_a, _piece_b = distinct_library()
    mixed = [60, 62, 64, 65, 67, 48, 52, 55]
    sitting_id = make_sitting(10, [PIECE_A, PIECE_C, mixed])
    segments = store.ensure_segments(sitting_id)
    assert len(segments) == 3

    # Clear autotag labels and mark the middle segment (PIECE_C) as ignored.
    conn = db.connect(settings.db_path)
    try:
        conn.execute(
            "UPDATE segments SET piece_id = NULL, confidence = NULL, identified_by = NULL"
            " WHERE sitting_id = ?",
            (sitting_id,),
        )
        conn.commit()
    finally:
        conn.close()
    store.set_disposition(segments[1].id, "ignored")

    store.autotag_unlabelled()
    detail = store.sitting_detail(sitting_id)
    assert detail.segments[0].piece_id == piece_a
    assert detail.segments[1].disposition == "ignored"
    assert detail.segments[1].piece_id is None
    assert detail.segments[1].candidates == []
    assert detail.segments[1].technique_suggested is False
    # With the ignored segment excluded from the chain, PIECE_A sits directly next to mixed
    # and carries it past the auto threshold.
    assert detail.segments[2].piece_id == piece_a


def test_technique_winner_offers_technique_and_suppresses_repertoire_candidates(
    fresh_db,
) -> None:
    """Under Q2=A, when TECHNIQUE wins in `sequence.decode()`, repertoire auto-tags and
    candidates are suppressed, `segments.disposition` stays NULL, and `technique_suggested`
    is True on `SegmentSummary` in `sitting_detail`."""
    distinct_library()
    # A chromatic scale exercise distinct from both PIECE_A and PIECE_C.
    scale_exercise = [72, 73, 74, 75, 76, 77, 78, 79, 80, 81, 82, 83]
    tech_sitting = make_drill(5, scale_exercise, spacing_ms=150)
    tech_seg_id = segment_of(tech_sitting)
    store.set_disposition(tech_seg_id, "technique")

    # Play the same exercise unlabelled alongside PIECE_A.
    sitting_id = make_sitting(12, [PIECE_A, scale_exercise])
    detail = store.sitting_detail(sitting_id)
    repertoire_seg, tech_candidate_seg = detail.segments

    assert repertoire_seg.piece_id is not None
    assert repertoire_seg.technique_suggested is False

    assert tech_candidate_seg.piece_id is None
    assert tech_candidate_seg.disposition is None
    assert tech_candidate_seg.identified_by is None
    assert tech_candidate_seg.candidates == []
    assert tech_candidate_seg.technique_suggested is True


def test_pinned_technique_segment_anchors_adjacent_technique_without_writing_disposition(
    fresh_db,
) -> None:
    """A pinned `disposition = 'technique'` segment anchors an adjacent technique segment in
    the HMM chain and never leaks into `SegmentCandidate.piece_id`."""
    distinct_library()
    scale_a = [72, 73, 74, 75, 76, 77, 78, 79, 80, 81, 82, 83]
    ref_sitting = make_drill(5, scale_a, spacing_ms=150)
    store.set_disposition(segment_of(ref_sitting), "technique")

    sitting_id = make_sitting(12, [scale_a, scale_a])
    segs = store.ensure_segments(sitting_id)
    store.set_disposition(segs[0].id, "technique")

    detail = store.sitting_detail(sitting_id)
    pinned_seg, unlabelled_seg = detail.segments
    assert pinned_seg.disposition == "technique"
    assert pinned_seg.technique_suggested is False
    assert unlabelled_seg.disposition is None
    assert unlabelled_seg.piece_id is None
    assert unlabelled_seg.candidates == []
    assert unlabelled_seg.technique_suggested is True


def test_identification_quality_uses_unified_sequence_verdict_and_calibration(
    fresh_db, monkeypatch
) -> None:
    """`identification_quality()` must apply `_sequence_verdict` + `calibration.auto_probability`
    with `pieces` strictly counting real repertoire pieces."""
    piece_a, piece_b = two_pieces()
    labelled_drill(0, PIECE_A, piece_a)
    labelled_drill(1, PIECE_A, piece_a)
    labelled_drill(2, PIECE_C, piece_b)
    labelled_drill(3, PIECE_C, piece_b)

    seen_pieces: list[int] = []

    def refuse_auto(*, notes: int, pieces: int, base: float):
        seen_pieces.append(pieces)
        return None

    monkeypatch.setattr(store.calibration, "auto_probability", refuse_auto, raising=True)

    quality = store.identification_quality()
    assert quality.evaluated == 4
    assert seen_pieces == [2, 2, 2, 2]
    assert quality.auto_attempted == 0, (
        "calibration refusal must downgrade 'auto' to 'suggest' in quality report too"
    )
    assert quality.offered_attempted == 4
    assert quality.offered_correct == 4


def _make_timed_sitting(
    index: int, segments: list[list[tuple[int, int]]], *, gap_ms: int = 30_000
) -> int:
    """One sitting of explicit ``(offset_ms, pitch)`` segments, supporting chords and tempos."""
    base = BASE_MS + index * STEP_MS
    events: list[WireNote] = []
    cursor = 0
    for timed_pitches in segments:
        last_offset = 0
        for offset_ms, pitch in timed_pitches:
            events.append(
                WireNote(
                    epoch_ms=base + cursor + offset_ms,
                    pitch=pitch,
                    velocity=70,
                    duration_ms=110,
                    channel=0,
                )
            )
            last_offset = max(last_offset, offset_ms)
        cursor += last_offset + gap_ms
    result = store.ingest(EventBatch(tz_offset_minutes=0, events=events))
    assert result.sitting_id is not None
    return result.sitting_id


def _timed_piece(pitches: list[int], *, spacing_ms: int = 250) -> list[tuple[int, int]]:
    return [(pos * spacing_ms, pitch) for pos, pitch in enumerate(pitches)]


_NEGATIVE_CONTROLS: list[tuple[str, list[tuple[int, int]]]] = [
    (
        "random_playing",
        [
            (pos * 120, pitch)
            for pos, pitch in enumerate(
                [87, 89, 87, 95, 54, 53, 95, 90, 53, 42, 87, 68, 48, 41, 35, 80]
            )
        ],
    ),
    (
        "chromatic_thirds",
        [
            (pos * 140, pitch)
            for pos, base in enumerate(range(36, 49))
            for pitch in (base, base + 3)
        ],
    ),
    (
        "f_sharp_major_scale",
        [
            (pos * 140, pitch)
            for pos, pitch in enumerate(
                [
                    42, 44, 46, 47, 49, 51, 53, 54, 56, 58, 59, 61, 63, 65, 66,
                    65, 63, 61, 59, 58, 56, 54, 53, 51, 49, 47, 46, 44, 42,
                ]
            )
        ],
    ),
    (
        "bb_minor_scale",
        [
            (pos * 140, pitch)
            for pos, pitch in enumerate(
                [
                    46, 48, 49, 51, 53, 54, 56, 58, 60, 61, 63, 65, 66, 68, 70,
                    68, 66, 65, 63, 61, 60, 58, 56, 54, 53, 51, 49, 48, 46,
                ]
            )
        ],
    ),
]


@pytest.mark.parametrize(("kind", "timed_notes"), _NEGATIVE_CONTROLS)
def test_negative_controls_stay_untagged_standalone_under_calibrated_unknown_score(
    fresh_db, kind: str, timed_notes: list[tuple[int, int]]
) -> None:
    """With shipped ``autotag_unknown_score``, standalone random playing, chromatic thirds,
    and unfamiliar scales are neither auto-tagged nor offered as suggestions."""
    distinct_library()
    sitting_id = _make_timed_sitting(10, [timed_notes])
    segment = store.sitting_detail(sitting_id).segments[0]
    assert segment.piece_id is None, f"{kind} must not be auto-tagged"
    assert segment.identified_by is None
    assert segment.disposition is None
    assert segment.technique_suggested is False
    assert segment.candidates and segment.candidates[0].band == "none", (
        f"{kind} must stay suppressed below UNKNOWN, got {segment.candidates[:1]}"
    )


@pytest.mark.parametrize(("kind", "timed_notes"), _NEGATIVE_CONTROLS)
def test_negative_controls_inside_1piece_sitting_stay_untagged_while_piece_is_tagged(
    fresh_db, kind: str, timed_notes: list[tuple[int, int]]
) -> None:
    """A negative control flanked by a repertoire piece in a 1-piece sitting is not
    pulled into the surrounding piece, while the surrounding repertoire still tags."""
    piece_a, _piece_b = distinct_library()
    sitting_id = _make_timed_sitting(
        10, [_timed_piece(PIECE_A), timed_notes, _timed_piece(PIECE_A)]
    )
    first, middle, third = store.sitting_detail(sitting_id).segments
    assert first.piece_id == piece_a
    assert third.piece_id == piece_a
    assert middle.piece_id is None, f"{kind} in 1-piece sitting must not be auto-tagged"
    assert middle.identified_by is None
    assert middle.technique_suggested is False
    assert middle.candidates and middle.candidates[0].band == "none"


@pytest.mark.parametrize(("kind", "timed_notes"), _NEGATIVE_CONTROLS)
def test_negative_controls_inside_multipiece_sitting_stay_untagged(
    fresh_db, kind: str, timed_notes: list[tuple[int, int]]
) -> None:
    """In a multi-piece sitting, negative controls remain untagged while both repertoire
    pieces around them are tagged to their respective pieces."""
    piece_a, piece_b = distinct_library()
    sitting_id = _make_timed_sitting(
        10, [_timed_piece(PIECE_A), timed_notes, _timed_piece(PIECE_C)]
    )
    first, middle, third = store.sitting_detail(sitting_id).segments
    assert first.piece_id == piece_a
    assert third.piece_id == piece_b
    assert middle.piece_id is None, f"{kind} in multi-piece sitting must not be auto-tagged"
    assert middle.identified_by is None
    assert middle.technique_suggested is False
    assert middle.candidates and middle.candidates[0].band == "none"


def _spy_identify(monkeypatch) -> dict[str, int]:
    """Count calls to ``autotag.identify`` without altering its behavior."""
    counts = {"calls": 0}
    original = autotag.identify

    def counted(*args, **kwargs):
        counts["calls"] += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(autotag, "identify", counted)
    return counts


def test_identification_quality_second_call_uses_cache_with_zero_identify_calls(
    fresh_db, monkeypatch
) -> None:
    distinct_library()
    counts = _spy_identify(monkeypatch)

    first = store.identification_quality()
    assert counts["calls"] > 0

    counts["calls"] = 0
    second = store.identification_quality()
    assert counts["calls"] == 0, "second call must hit _QUALITY_CACHE without running identify"
    assert second == first
    assert second is not first, "must return a fresh IdentificationQuality instance"


def test_identification_quality_live_counters_update_with_zero_identify_calls(
    fresh_db, monkeypatch
) -> None:
    distinct_library()
    # Unfamiliar notes stay unlabelled so `initial.inferred == 0` and `to_dismiss` can be dismissed.
    unfamiliar = [87, 89, 87, 95, 54, 53, 95, 90, 53, 42, 87, 68, 48, 41, 35, 80]
    to_dismiss = segment_of(make_drill(10, unfamiliar))

    initial = store.identification_quality()
    assert initial.inferred == 0
    assert initial.rejected == 0
    assert initial.dismissed == 0

    # Writing an inferred 'similarity' label (via autotag on a matching drill) must surface
    # in `inferred` immediately without invalidating or re-running `identify`.
    to_infer = segment_of(make_drill(11, PIECE_A))

    counts = _spy_identify(monkeypatch)
    after_inferred = store.identification_quality()
    assert counts["calls"] == 0
    assert after_inferred.inferred == 1
    assert after_inferred.evaluated == initial.evaluated
    assert after_inferred.correct_top == initial.correct_top

    store.resolve_identification(to_infer, "reject")
    after_reject = store.identification_quality()
    assert counts["calls"] == 0
    assert after_reject.inferred == 0
    assert after_reject.rejected == 1

    store.resolve_identification(to_dismiss, "dismiss")
    after_dismiss = store.identification_quality()
    assert counts["calls"] == 0
    assert after_dismiss.dismissed == 1
    assert after_dismiss.rejected == 1


def test_identification_quality_cache_invalidates_on_label_forget_and_settings(
    fresh_db, monkeypatch
) -> None:
    piece_a, piece_b = distinct_library()
    extra_seg = labelled_drill(10, PIECE_A, piece_a)
    store.identification_quality()

    counts = _spy_identify(monkeypatch)

    # 1) Adding a manual label bumps reference_state.version and invalidates.
    labelled_drill(11, PIECE_C, piece_b)
    store.identification_quality()
    assert counts["calls"] > 0

    # 2) Changing an existing manual label bumps reference_state.version and invalidates.
    counts["calls"] = 0
    store.assign_piece(extra_seg, piece_b)
    store.identification_quality()
    assert counts["calls"] > 0

    # 3) Calling forget_references() clears _QUALITY_CACHE and recomputes.
    counts["calls"] = 0
    store.forget_references()
    store.identification_quality()
    assert counts["calls"] > 0

    # 4) Changing settings.autotag_unknown_score invalidates and recomputes.
    counts["calls"] = 0
    monkeypatch.setattr(
        store,
        "settings",
        dataclasses.replace(
            store.settings,
            autotag_unknown_score=store.settings.autotag_unknown_score + 0.05,
        ),
    )
    store.identification_quality()
    assert counts["calls"] > 0


def test_identification_quality_without_reference_state_does_not_cache(
    fresh_db, monkeypatch
) -> None:
    distinct_library()
    conn = db.connect(settings.db_path)
    try:
        conn.execute("DELETE FROM reference_state")
        conn.commit()
        assert store._reference_version(conn) == -1
    finally:
        conn.close()

    counts = _spy_identify(monkeypatch)

    first = store.identification_quality()
    first_calls = counts["calls"]
    assert first_calls > 0
    assert str(settings.db_path) not in autotag._QUALITY_CACHE

    counts["calls"] = 0
    second = store.identification_quality()
    assert counts["calls"] == first_calls, "version == -1 must never serve from cache"
    assert str(settings.db_path) not in autotag._QUALITY_CACHE
    assert second == first
