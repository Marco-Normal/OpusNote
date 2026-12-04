"""The sequence pass, on its own.

`test_similarity.py` asks what a single segment is most like. This asks the next
question: what the *sitting* is most likely to have been, given that a sitting is
usually one piece taken section by section. The interesting cases are the ones where
the sequence disagrees with the segment — and the ones where it must not, because the
player really did switch piece.

Arithmetic only: no database, no settings. The wiring is tested in `test_autotag.py`,
where the claim "the sitting's own order is evidence" has to survive being part of a
page load.
"""

from __future__ import annotations

import pytest

from app.practice.sequence import Fragment, Option, band, decode

#: Comfortably above any `min_notes` these tests use, so only the tests about notes
#: actually exercise it.
NOTES = 30


def fragment(key: int, **scores: float) -> Fragment:
    """One segment, keyed, with each keyword as a piece id: ``fragment(1, **{"2": 0.7})``."""
    return Fragment(
        key=key,
        options=tuple(Option(piece_id=int(piece), score=score) for piece, score in scores.items()),
        notes=NOTES,
    )


def decode_one(fragments, *, switch: float = 0.2, temperature: float = 0.1):
    return decode(list(fragments), switch=switch, temperature=temperature)


# --------------------------------------------------------------------------
# The model
# --------------------------------------------------------------------------


def test_a_single_segment_has_no_sequence_to_learn_from():
    beliefs = decode_one([fragment(1, **{"2": 0.9, "3": 0.5})])
    assert len(beliefs) == 1
    belief = beliefs[0]
    assert belief.chosen == 2
    # Softmax of the two scores at temperature 0.1: exp(4) / (exp(4) + 1).
    assert belief.confidence == pytest.approx(0.982_013_8, abs=1e-6)
    assert sum(belief.probabilities.values()) == pytest.approx(1.0)


def test_every_position_sums_to_one():
    beliefs = decode_one(
        [fragment(1, **{"2": 0.7, "3": 0.4}), fragment(2, **{"2": 0.3, "3": 0.8})]
    )
    for belief in beliefs:
        assert sum(belief.probabilities.values()) == pytest.approx(1.0, abs=1e-9)
        assert belief.key in (1, 2)


def test_the_sitting_overrules_one_weak_segment():
    # The middle segment on its own is a slightly better match for piece 3, but the two
    # around it are both piece 2 — and a sitting is usually one piece.
    beliefs = decode_one(
        [
            fragment(1, **{"2": 0.85, "3": 0.40}),
            fragment(2, **{"2": 0.72, "3": 0.76}),
            fragment(3, **{"2": 0.85, "3": 0.40}),
        ]
    )
    assert [belief.chosen for belief in beliefs] == [2, 2, 2]


def test_the_sequence_does_not_hide_a_real_switch():
    # Two segments on piece 2, then two on piece 3, each with a clear margin. A player
    # changes piece mid-sitting, and smoothing that away would be a lie about the log.
    beliefs = decode_one(
        [
            fragment(1, **{"2": 0.92, "3": 0.18}),
            fragment(2, **{"2": 0.90, "3": 0.20}),
            fragment(3, **{"2": 0.20, "3": 0.90}),
            fragment(4, **{"2": 0.18, "3": 0.92}),
        ]
    )
    assert [belief.chosen for belief in beliefs] == [2, 2, 3, 3]


def test_a_strong_switch_survives_a_stubborn_prior():
    # The switch price must be a price, not a veto: at the default prior, evidence this
    # lopsided still moves the answer.
    beliefs = decode_one(
        [
            fragment(1, **{"2": 0.95, "3": 0.05}),
            fragment(2, **{"2": 0.05, "3": 0.95}),
        ],
        switch=0.05,
    )
    assert [belief.chosen for belief in beliefs] == [2, 3]


def test_an_ambiguous_segment_between_two_pieces_says_so():
    # Nothing in the middle segment separates the two, and its neighbours cannot agree:
    # the belt must not turn a coin toss into a claim.
    beliefs = decode_one(
        [
            fragment(1, **{"2": 0.9, "3": 0.2}),
            fragment(2, **{"2": 0.55, "3": 0.55}),
            fragment(3, **{"2": 0.2, "3": 0.9}),
        ],
        switch=0.5,
    )
    middle = beliefs[1]
    assert middle.confidence < 0.9
    assert middle.gap < 0.8


def test_a_segment_the_matcher_could_not_score_follows_its_neighbours():
    # A piece with no labelled references scores nothing. The exposure that gives is a
    # possibility, not a certainty, so the position is decided by the sequence.
    beliefs = decode_one(
        [
            fragment(1, **{"2": 0.9, "3": 0.1}),
            Fragment(key=2, options=(), notes=NOTES),
            fragment(3, **{"2": 0.9, "3": 0.1}),
        ]
    )
    assert beliefs[1].chosen == 2
    assert beliefs[1].probabilities[2] > 0.5


def test_a_tie_between_two_pieces_goes_to_the_smaller_id():
    # Determinism matters more than which one wins: the same sitting must not flip its
    # answer between two page loads.
    beliefs = decode_one([fragment(1, **{"7": 0.6, "3": 0.6})])
    assert beliefs[0].chosen == 3


def test_one_possible_piece_is_certain_and_alone():
    beliefs = decode_one([fragment(1, **{"4": 0.3}), fragment(2, **{"4": 0.6})])
    assert [belief.chosen for belief in beliefs] == [4, 4]
    assert [belief.confidence for belief in beliefs] == [1.0, 1.0]
    assert beliefs[0].runner_up == 0.0


def test_no_fragments_is_no_answer():
    assert decode([], switch=0.2, temperature=0.1) == []


def test_a_fragment_with_no_options_is_still_a_position():
    beliefs = decode([Fragment(key=5, options=()), Fragment(key=6, options=())], switch=0.2, temperature=0.1)
    assert [belief.chosen for belief in beliefs] == [None, None]
    assert beliefs[0].confidence == 0.0


@pytest.mark.parametrize(
    "switch, temperature",
    [(0.0, 0.1), (1.5, 0.1), (0.2, 0.0), (0.2, -0.1)],
)
def test_impossible_parameters_are_refused(switch, temperature):
    with pytest.raises(ValueError):
        decode([fragment(1, **{"2": 0.5, "3": 0.5})], switch=switch, temperature=temperature)


def test_the_notes_floor_is_the_matcher_s_own():
    belief = decode_one([fragment(1, **{"2": 0.9, "3": 0.1})])[0]
    assert band(belief, auto_probability=0.9, prompt_probability=0.5, min_notes=31) == "none"
    assert band(belief, auto_probability=0.9, prompt_probability=0.5, min_notes=30) == "auto"


def test_one_possible_piece_is_offered_not_written():
    # The single-segment matcher's rule: a perfect match with nothing to compare it
    # against has not been checked, so it is a question.
    belief = decode_one([fragment(1, **{"4": 0.9})])[0]
    assert band(belief, auto_probability=0.9, prompt_probability=0.5, min_notes=NOTES) == "suggest"


def test_low_confidence_claims_nothing():
    belief = decode_one([fragment(1, **{"2": 0.5, "3": 0.5})])[0]
    assert belief.confidence == pytest.approx(0.5)
    assert band(belief, auto_probability=0.9, prompt_probability=0.6, min_notes=NOTES) == "none"


def test_thresholds_that_contradict_each_other_are_refused():
    belief = decode_one([fragment(1, **{"2": 0.9, "3": 0.1})])[0]
    with pytest.raises(ValueError):
        band(belief, auto_probability=0.4, prompt_probability=0.5, min_notes=NOTES)


# --------------------------------------------------------------------------
# Open-set UNKNOWN and TECHNIQUE states
# --------------------------------------------------------------------------


def test_open_set_unknown_removes_single_piece_short_circuit():
    low = decode([fragment(1, **{"4": 0.30})], switch=0.10, temperature=0.02, unknown_score=0.62)[0]
    assert low.winner_kind == "unknown"
    assert low.chosen is None
    assert low.unknown_probability > 0.99
    assert set(low.probabilities) == {4}
    assert low.probabilities[4] + low.unknown_probability == pytest.approx(1.0)
    assert band(low, auto_probability=0.99, prompt_probability=0.5, min_notes=NOTES) == "none"

    high = decode([fragment(1, **{"4": 0.90})], switch=0.10, temperature=0.02, unknown_score=0.62)[0]
    assert high.winner_kind == "repertoire"
    assert high.chosen == 4
    assert high.probabilities[4] > 0.99
    # Single real repertoire piece is still offered, never auto-written.
    assert band(high, auto_probability=0.99, prompt_probability=0.5, min_notes=NOTES) == "suggest"


def test_open_set_handles_single_state_without_zero_division():
    unknown_only = decode(
        [Fragment(key=1, options=(), notes=NOTES)],
        switch=1.0,
        temperature=0.02,
        unknown_score=0.62,
    )[0]
    assert unknown_only.winner_kind == "unknown"
    assert unknown_only.chosen is None
    assert unknown_only.probabilities == {}
    assert unknown_only.unknown_probability == pytest.approx(1.0)
    assert unknown_only.technique_probability == 0.0

    tech_only = decode(
        [Fragment(key=1, options=(), notes=NOTES, pinned_non_repertoire="technique")],
        switch=1.0,
        temperature=0.02,
        unknown_score=None,
    )[0]
    assert tech_only.winner_kind == "technique"
    assert tech_only.chosen is None
    assert tech_only.probabilities == {}
    assert tech_only.technique_probability == pytest.approx(1.0)


def test_open_set_unknown_protects_unfamiliar_middle_segment():
    beliefs = decode(
        [
            fragment(1, **{"2": 0.95, "3": 0.10}),
            fragment(2, **{"2": 0.35, "3": 0.25}),
            fragment(3, **{"2": 0.95, "3": 0.10}),
        ],
        switch=0.10,
        temperature=0.02,
        unknown_score=0.62,
    )
    assert beliefs[0].winner_kind == "repertoire" and beliefs[0].chosen == 2
    assert beliefs[1].winner_kind == "unknown" and beliefs[1].chosen is None
    assert beliefs[2].winner_kind == "repertoire" and beliefs[2].chosen == 2


def test_exact_ties_break_against_auto_claiming_repertoire():
    tied_unknown = decode(
        [fragment(1, **{"2": 0.62})],
        switch=0.10,
        temperature=0.02,
        unknown_score=0.62,
    )[0]
    assert tied_unknown.winner_kind == "unknown"
    assert tied_unknown.chosen is None
    assert band(tied_unknown, auto_probability=0.99, prompt_probability=0.4, min_notes=NOTES) == "none"

    tied_tech = decode(
        [Fragment(key=1, options=(Option(2, 0.80),), notes=NOTES, technique_score=0.80)],
        switch=0.10,
        temperature=0.02,
        unknown_score=0.50,
    )[0]
    assert tied_tech.winner_kind == "technique"
    assert tied_tech.chosen is None
    assert band(tied_tech, auto_probability=0.99, prompt_probability=0.4, min_notes=NOTES) == "none"


def test_technique_state_and_pin_in_sequence():
    beliefs = decode(
        [
            Fragment(key=1, options=(), notes=NOTES, pinned_non_repertoire="technique"),
            Fragment(
                key=2,
                options=(Option(2, 0.72), Option(3, 0.20)),
                notes=NOTES,
                technique_score=0.90,
            ),
            Fragment(
                key=3,
                options=(Option(2, 0.95), Option(3, 0.10)),
                notes=NOTES,
                technique_score=0.20,
            ),
        ],
        switch=0.10,
        temperature=0.02,
        unknown_score=0.62,
    )
    assert beliefs[0].winner_kind == "technique"
    assert beliefs[0].technique_probability == pytest.approx(1.0)
    assert beliefs[0].chosen is None

    assert beliefs[1].winner_kind == "technique"
    assert beliefs[1].technique_probability > 0.99
    assert beliefs[1].chosen is None
    assert band(beliefs[1], auto_probability=0.99, prompt_probability=0.5, min_notes=NOTES) == "none"

    assert beliefs[2].winner_kind == "repertoire"
    assert beliefs[2].chosen == 2
    assert set(beliefs[2].probabilities) == {2, 3}
    total = (
        sum(beliefs[2].probabilities.values())
        + beliefs[2].unknown_probability
        + beliefs[2].technique_probability
    )
    assert total == pytest.approx(1.0)


def test_band_counts_only_real_repertoire_pieces():
    # Even with 3 HMM states (1 repertoire + UNKNOWN + TECHNIQUE), len(probabilities) is 1,
    # so `band()` refuses to auto-write and caps at `suggest`.
    belief = decode(
        [
            Fragment(
                key=1,
                options=(Option(7, 0.98),),
                notes=NOTES,
                technique_score=0.10,
            )
        ],
        switch=0.10,
        temperature=0.02,
        unknown_score=0.62,
    )[0]
    assert len(belief.probabilities) == 1
    assert belief.winner_kind == "repertoire"
    assert belief.confidence > 0.99
    assert band(belief, auto_probability=0.99, prompt_probability=0.5, min_notes=NOTES) == "suggest"
