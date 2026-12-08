# Engineering notes

The difficulty model, the adaptive engine, the scorer, the timing model, and the integration
behaviours that are not obvious from the code. The [README](../README.md) is the front page;
[FEATURES.md](FEATURES.md) covers user-facing behaviour; [PERFORMANCE.md](PERFORMANCE.md) owns what
a backend change is allowed to cost.

- [1. Architecture](#1-architecture)
- [2. The API contract](#2-the-api-contract)
- [3. Difficulty model](#3-difficulty-model)
- [4. The adaptive engine](#4-the-adaptive-engine)
- [5. Scoring](#5-scoring)
- [6. Timing](#6-timing)
- [7. Notation rendering: integration notes](#7-notation-rendering-integration-notes)
- [8. Configuration](#8-configuration)
- [9. Known limitations](#9-known-limitations)

---

## 1. Architecture

Three layers, with a deliberate separation of responsibility:

| Layer | Location | Responsibility |
| --- | --- | --- |
| Client | `frontend/src` | Render notation, capture MIDI, run the metronome, display feedback |
| API | `backend/app/main.py` | Serve exercises as MusicXML, score performances |
| Storage | `backend/app/store.py` + SQLite | Profiles, skill ratings, exercise library, attempt history |

The client makes **no musical judgements of its own**. Every score comes from the API. That is
what makes the generator and the scorer replaceable without touching the browser.

Technology: Python 3.11 / FastAPI / SQLite / music21 on the server; Svelte 5 / TypeScript / Vite
in the browser, with OpenSheetMusicDisplay for engraving and Tone.js for audio.

**Recognition is five terms, and the weights belong to the code.** `backend/app/practice/similarity.py`
scores a segment against every labelled example on its pitch-class profile, its tempo as a ratio, its
register overlap, its two hands compared separately, and the interval classes between consecutive
attacks (`DEFAULT_WEIGHTS`, 0.75 / 0.10 / 0.15 / 0.10 / 0.05, measured in
[ECOSYSTEM.md](ECOSYSTEM.md) Phase 22e). They are constants, not settings: they are a statement about
the arithmetic, and the sweeps that choose them live in `backend/tools/measure_autotag.py`. Adding a
sixth term means re-measuring the comparison cost in [PERFORMANCE.md](PERFORMANCE.md) § 1.15 — every
comparison is inside the loop the open of a sitting pays for.

**A probability is only worth what its evidence is.** `backend/app/practice/calibration.py` owns one
question the band above cannot answer on its own: how often a decode of *this* shape is right. It is
three constants over two axes — segment length and how many pieces could explain it — raised from the
measurement in `backend/tools/calibrate_bands.py`, not from a setting. A crowded library never writes a
fragment under 12 notes (measured 71.2% precise at the configured 0.99, and no threshold reaches more
than about 76%), needs 0.995 under 25 notes, and keeps the configured probability above that; a small
library is untouched, because a ten-note drill against three pieces is still likely unique. It can
lower a write to an offer and never raise one, so the store consults it after the decode has spoken and
before the band is trusted. Constants rather than settings for the same reason the weights are: this is
a statement about the arithmetic, and a library that wants more caution already has
`SRT_AUTOTAG_AUTO_PROBABILITY` to say so.

**Storage is rows except where a row costs more than its fact.** The sustain pedal's raw CC64 stream
is packed — 6-byte records in chunks of at most 512, never split inside one millisecond — because a
continuous controller writes about fifteen values a second and a row plus two indexes cost 51 bytes
each. `backend/app/practice/pedal_stream.py` owns the codec, the chunk invariant and the dedupe rule;
`store.sitting_notes` and `store._refresh_metrics` are its only readers. See
[PERFORMANCE.md](PERFORMANCE.md) § 1.12 before changing it.

## 2. The API contract

Two endpoints carry the whole interaction:

- `GET /api/exercise/next` → MusicXML plus the expected-note timeline
- `POST /api/score` → played notes in, per-note feedback and sub-scores out

`/api/exercise/next` takes five optional overrides, all of them a deliberate choice by the player
rather than something derived from a rating: `skill` (force a dimension), `bars` (1–16), `key` (used
by the repertoire bridge, so an exercise can be written in the key of the piece being studied),
`level=N` (every dimension at N — a pin, so it can raise a level as well as lower it, unlike the
`max_level` parameter `plan_exercise` accepts and nothing passes) and `hands=RH|LH|both`.

`hands` exists because the hand is otherwise a *consequence* of the difficulty: `TEXTURE_LEVELS` gives
`("RH",)` at level 1, `("LH",)` at 2 and `("RH", "LH")` at 3–10, so the bass clef was readable only at
one difficulty. `both` is honoured even at levels 1 and 2, where `select_pattern` finds no candidate
above the level's floor and falls through to `sustained_root`.

Both pins are recorded in the exercise's `params_json`, and both are part of
`find_reusable_exercise`'s key: two requests differing only in hand produce an identical level
profile, and a pinned exercise **is not rated** (`record_performance` holds the ratings and writes no
`rating_events` row), so a pinned row served for an ordinary request would silently stop the attempt
counting.

Everything else — `/api/calibration/next`, `/api/stats`, `/api/profile` — is convenience on top.

The practice log has its own surface under `/api/practice` — ingest, sittings, segments, analytics —
and one field on it is worth recording here, because it is the contract between the browser and the
background worker:

`GET /api/practice/sittings/{id}` answers `"preparing": true` with an empty `segments` list when the
server is already preparing that sitting in the background (Phase 24). The client asks again a
moment later. When nothing is scheduled the same route materialises the sitting itself, exactly as
it always did — so the field reports a state, it never becomes a requirement on the caller.

`GET /api/practice/analytics/rhythm?days=90` is the *shape* of practice rather than its content, and
it is a separate route from `analytics/summary` on purpose. The Log polls the summary every 20 s
(`docs/PERFORMANCE.md` § 1.7); a weekly decomposition is read once when its view opens,
so folding it into the polled payload would pay for it continuously to show it occasionally. Its
cost scales with the **sittings and measured segments inside the window**, never with
`note_events`: it groups `sittings` by Monday-first week (`date(local_date, 'weekday 0', '-6 days')`
— SQLite's `weekday 0` is Sunday, so the shift is what makes the week Monday-first) and by
`ROW_NUMBER() OVER (PARTITION BY local_date …)`, which is what separates the day's first sitting
from the rest; the technique half is one join to `segment_metrics`, with the pedal aggregates gated
on `pedal_basis IS NOT NULL` so imported segments with no pedal are not counted as "pedal up". The
technique figures are means **across measured segments**, not minutes-weighted, so they describe how
a typical segment went rather than how a typical minute went; `restarts_per_minute` and
`blurs_per_minute` are the rate forms, and only they are time-weighted. Weeks
with no practice inside the window are reported as zeros rather than skipped — a gap in the chart is
information — and `elapsed_days` is the service's own honesty about a window longer than the record,
so adherence is never computed against days that could not have been practised.

The same read buckets minutes by **hour of the player's day**. `sittings.tz_offset_minutes` is
written once, with the `local_date` it produced, because the two are one decision: the offset that
turned an instant into a calendar day is the only one that can still describe an evening after a
DST change the host clock has since forgotten. Sittings recorded before the column existed carry
`NULL` and use the caller's offset, sent as `tz_offset_minutes`; a zero there would be a confident
lie that reads every evening as UTC. A sitting that crosses an hour is split at the boundary, so
the 24 buckets add up to the window's minutes.

`GET /api/practice/analytics/portrait?days=90` is the note-level read and is deliberately a
*different* route from the rhythm one: it is four scans of the window's notes, ~3 s on the owner's
million-note library, and the Progress tab must not pay that to draw its tiles. It is fetched after
them, given its own cache keyed on the inputs it is a function of — notes are append-only, so their
count and highest id name the set, together with the sittings' and the window — and reports
register, touch, texture, travel and interval regularity. The `keyboard` field is the register
profile (`register` is a reserved attribute name on a Pydantic model).

Every payload that names a library piece carries the three fields that name it, because a title
alone does not identify one: `SegmentSummary.piece_title`/`composer_name`/**`piece_opus`**,
`PracticePassageOut.piece_opus`, `SegmentCandidate.opus` (`title`/`composer_name` unprefixed there,
matching the rest of that shape), `PiecePractice.opus`/`NeglectedPiece.opus` on
`/api/practice/analytics/summary`, and `JournalEntry.piece_opus` on the cross-piece
`/api/repertoire/journal` feed. All of them are additive with a `None` default, so a reader that
predates them still holds. The browser composes the label in one place —
`frontend/src/lib/pieceLabel.ts` — which is also where the guarantee lives that no two labels in one
list are the same string; see `docs/FEATURES.md` § 6.

`pieces.opus` has one canonical form on the way in, and the rule is **hardcoded, not a tunable**
(`backend/app/repertoire/opus.py`): `Op. 27 No. 2`, a period after the abbreviation and after
nothing else, an upper-case leading catalogue initial. The library this app was built from held the
same catalogue number four ways (`Op 10. No. 4`, `Op 10. No. 3`, `Op . 78`, `w264`) and twice in two
cases (`w264` beside `W264`), which is what the rule removes. It is applied in the store
(`create_piece`/`update_piece`) and in the legacy importer, which writes through a table-generic
upsert rather than through the store; a database restored from an old backup is tidied by the
startup migration instead, because that writer is generic on purpose. `migrate` therefore also
rewrites the values already stored — idempotently, so a canonical library reports nothing — and
that is a *data* migration: **`SCHEMA_VERSION` did not move**, because an older build reads these
rows exactly as it did.

`POST`/`PATCH /api/repertoire/pieces` answers **422** for an opus that contains no digit, with the
message from the same module. A value that is present but distinguishes nothing (`Sonata`, `Op.`) is
worse than an empty field: it looks like information and cannot tell two pieces apart. The client
mirrors the rule for the editor's live preview (`frontend/src/lib/pieceOpus.ts`) so the answer
arrives before a save; the server remains the authority.

## 3. Difficulty model

Nine independent skills, each on a level from 1 to 10. `backend/app/skills_data.py` is the single
source of truth, and it asserts at import time that every parameter table defines all ten levels.

| Skill | Level 1 | Level 10 |
| --- | --- | --- |
| Key signatures | C major | minor keys with 3+ accidentals |
| Meter | 4/4 | alternating irregular meters |
| Rhythm | quarters/halves | mixed tuplets and syncopation |
| Intervals | steps only | fully disjunct |
| Hand position | five-finger RH | free position changes |
| Texture | right hand alone | dense writing with a stride or wide bass |
| Accidentals | diatonic only | highly chromatic |
| Tempo | 50–60 BPM | 160–200 BPM |
| Articulation | legato, no marks | full expressive marking set |

Level 10 is *dense*, not four-voice: `generator.py` collapses `three_voices` into one inner voice,
so no more than two voices are ever written.

Each exercise is generated from a level per skill, then tagged with them.

## 4. The adaptive engine

Elo, with one twist that matters.

- Each **skill** has a rating; each **exercise** has a difficulty.
- Each skill is scored against the Elo implied by **its own level** in the exercise — *not* the
  exercise's blended difficulty. Otherwise a hard rhythm in an otherwise easy piece would drag
  every unrelated skill rating down.
- The targeted skill moves at the full `K`; the others at half `K`.

**The twist.** A learner's Elo is the difficulty at which they score 50%, so selecting exercises
*at* the rating would hold them at a 50% success rate — demoralising, and nowhere near the
70–85% zone the design targets. The selector deliberately aims below the rating:

```
offset = 400 · log10(1/target − 1)      # target = 0.78  →  offset ≈ −220
```

A rating of 1000 therefore receives exercises around Elo 780. `SRT_TARGET_SUCCESS_RATE` tunes
this. A simulation in `backend/tests/test_adaptive.py` walks a learner with a fixed true ability
and asserts that the served difficulty converges into the 70–85% band.

**The base anchor.** The other half of that arithmetic is `SRT_ELO_BASE`, the Elo of the easiest
material, and it must sit low enough that the offset still lands inside the ten-level ladder. An
earlier value of 600 did not: level 2 was unreachable below a rating of 870, so every learner
below that was served level 1 indefinitely — 270 points of ability collapsed into one level of
material and the exercises never became harder. `480` is the value that satisfies all three
constraints simultaneously:

| Constraint | Rationale |
| --- | --- |
| 780 must be a level boundary | the line above is then exact rather than approximate: 780 = 480 + 3 × 100 |
| an unrated learner (700) stays on level 1 | level 1 covers ratings up to 480 + 220 + 50 = 750 |
| as early as possible otherwise | it is the smallest such value, so each level opens 100 rating points above the last |

## 5. Scoring

For each expected note, within a ±200 ms window:

- **Pitch** — greedy nearest-first matching on equal pitch, then precision, recall and F1. Extra
  notes cost precision; missing notes cost recall. Written over *lists* of notes, so chords are
  handled natively.
- **Rhythm** — mean absolute onset error and its spread, converted to beats at the exercise's
  tempo.
- **Continuity** — hesitations (a gap more than 500 ms longer than notated) and tempo
  instability. This uses a separate, much wider matching window, because a hesitation is *late*,
  not *wrong*: reusing the tight pitch window made stalls invisible.

Overall = 0.5·pitch + 0.3·rhythm + 0.2·continuity, and the weights and the pass mark are
`SRT_WEIGHT_*` and `SRT_PASS_THRESHOLD` in `backend/app/config.py`.

Not every threshold is so configurable. Four are hardcoded in `scoring/engine.py`, and moving any
of them is a code change rather than a setting: `WRONG_PITCH_FRACTION` (a wrong pitch counts as
fully wrong), the rhythm blend `0.7·accuracy + 0.3·steadiness`, the continuity blend
`0.6·hesitation + 0.4·stability`, and the stability scale `pstdev(ratios) / 0.35`. They are named
here because a reader who trusts "every threshold is a config knob" will go looking for a knob that
does not exist.

**Hand attribution.** MIDI does not report which hand played a note, so the hand is derived from
the notation: the generator emits the right hand as part 1 and the left as part 2, and each
expected note carries its hand. Feedback is reported per hand.

**Latency.** *Setup › Timing › Calibrate by playing…* measures round-trip delay by having the
player perform alongside a metronome and taking the median offset; the scorer subtracts it.
Calibration is suggested but never applied automatically, because it changes what the scorer
subtracts and so affects comparability with past scores.

## 6. Timing

Two clocks, deliberately kept apart:

- **Audio** — clicks are scheduled ahead through Tone.js so the Web Audio clock stays accurate.
- **Capture** — onsets are measured with `performance.now()`, the same clock the MIDI timestamps
  use.

Metronome clicks are scheduled from the audio clock; the beat indicator and recorded onsets both
come from `performance.now()`, so what is seen and what is captured agree with what was heard.
The count-in length follows the first bar's meter, and per-bar meter is served by the API
(`measures[]`), so mixed-meter exercises count in correctly.

## 7. Notation rendering: integration notes

Behaviours of OpenSheetMusicDisplay that are not obvious from its documentation. They are
commented at the call site in `frontend/src/lib/score.ts` and summarised here so they are not
rediscovered.

- **`Pitch.getHalfTone()` is not a MIDI number.** It returns `12 × (MusicXML octave) +
  fundamental`, exactly one octave below MIDI. A written C4 comes back as 48. The renderer adds
  12, and warns to the console if fewer notes correlate than the exercise contains.
- **`autoResize` wipes per-note colours.** The resize observer re-renders on ordinary layout
  shifts — the results panel appearing is sufficient — and a re-render rebuilds the SVG.
  `autoResize` is therefore disabled and the renderer owns layout, re-rendering only when the
  *width* changes.
- **`darkMode` does not colour noteheads.** It lightens the music but leaves
  `defaultColorNotehead` at black, producing black noteheads on a black page. Explicit ink
  colours are passed for music, noteheads, stems and rests.
- **Noteheads carry no class of their own** — they are plain `<path>` elements — so any check on
  notation colour must measure the painted `fill` rather than select on a class.
- **`render()` appends rather than replaces.** Calling it twice stacks two complete scores and
  the container height becomes their sum. Every re-render clears first, and renders are
  serialized.
- **No courtesy time signature at system breaks.** OSMD reprints the clef but not the time
  signature and exposes no rule for it. Meter changes are rendered correctly; a constant meter
  across systems is shown once.
- **Layout can oscillate.** Growing content can toggle the page scrollbar, which changes the
  available width, which re-wraps the music. `scrollbar-gutter: stable` plus a coarse resize
  threshold breaks the loop.
- **The height budget must be measured in the layout that has to fit, and the fit must not create
  the chrome it fits around.** Two measured traps, both at `focus` mode on a 1280x600 window:
  `heightBudget()` subtracted a constant (150 px) from the viewport while the score actually
  started 290 px down, so the app fitted 16 bars to 450 px, reported `fits`, and drew its last
  system 45 px below the fold — the failure the whole mechanism exists to prevent. It is now
  measured from the score's own position at the start of a run, the only moment the performance
  layout exists and there are no note colours to lose; `setMaxHeight(..., force)` bypasses the 8 px
  resize tolerance, because a tolerance for drag jitter must not decide whether the score fits.
  And the fit loop stopped when its *zoom* converged while reporting a *height* verdict, so it could
  finish a fraction of a pixel over budget and refuse a length it had just rendered: it now aims 2%
  inside the budget (`FIT_MARGIN`) and stops on the height. The "scaled to N%" note is collapsed
  during a run for the same reason — it appears because the score was scaled, so it was taking back
  the room it had been given.
- **A tempo marking is not a beat.** Tempo is quarter notes per minute; the beat is whatever the
  meter says — a dotted quarter in 6/8, a half note in cut time. Treating seconds-per-quarter as
  seconds-per-beat made the metronome, the count-in and the end-of-run timer wrong in every
  compound meter.
- **Two note-naming schemes meet at the sampler and are not interchangeable.** The sample files
  use `Ds4`, because a `#` in a URL begins a fragment and `D#4.mp3` would fetch `D`. Tone.js
  requires `D#4`. Using the wrong one leaves the sampled piano silent and falls back to the
  synthesiser, so the Setup panel reports a sample failure rather than leaving it to be guessed.
- **A part's identity is not its staff position.** The renderer has to know which hand a staff
  belongs to, and the answer is on the part, not on the index: `GraphicalMeasure.ParentStaff` →
  `Staff.ParentInstrument` carries the MusicXML part id (`IdString`) and name (`Name`). Reading
  `staffIndex` instead is right for a two-hand exercise and for a right-hand-alone one, and wrong
  for a left-hand-alone one — a single part named "Left Hand" on staff index 0 — which cost every
  note its colour at texture level 2 for as long as the level has existed. The authority is
  `music/expected.py`; the browser mirrors its rule rather than re-deciding it.
- **A notehead is a group, and painted colours are not one path per note.** VexFlow puts
  `vf-notehead` on a `<g>` and paints the glyph on the `<path>` inside it, so the group's own
  computed `fill` is black whatever colour the note is — measuring it reports a working score as
  uncoloured. Counting every filled `path` fails the other way: `setColor` is called with
  `applyToLedgerLines` and `applyToTies`, so ledger lines and ties are painted too, and a bass-clef
  part has far more painted paths than notes (27 for 14). Assert on the `<path>` inside each
  `.vf-notehead`; the harness's `NOTEHEAD_FILL_COUNTS` is that measurement.

## 8. Configuration

Every environment variable is optional.

| Variable | Default | Meaning |
| --- | --- | --- |
| `SRT_DB_PATH` | `~/.local/share/piano-ecosystem/piano.db` | SQLite file for the whole ecosystem |
| `SRT_MEDIA_DIR` | `~/.local/share/piano-ecosystem/media` | Recordings, content-hashed |
| `SRT_LEGACY_DB` | `~/.local/share/piano-progress/piano.db` | The Rust application's database, read once by the importer |
| `SRT_TARGET_SUCCESS_RATE` | `0.78` | Target success rate (sets the selection offset) |
| `SRT_PASS_THRESHOLD` | `80` | Score required to pass |
| `SRT_MATCH_WINDOW_S` | `0.200` | Pitch matching window |
| `SRT_CONTINUITY_WINDOW_S` | `1.500` | Window for hesitation detection |
| `SRT_HESITATION_MS` | `500` | Extra gap that counts as a hesitation |
| `SRT_ELO_BASE` | `480` | Elo of the easiest material — see §4 |
| `SRT_ELO_PER_LEVEL` | `100` | Elo between one level and the next |
| `SRT_DEFAULT_RATING` | `700` | Where an uncalibrated learner starts |
| `SRT_ELO_K` | `32` | Rating step |
| `SRT_EXERCISE_BARS` | `4` | Bars per exercise |
| `SRT_WORKOUT_LENGTH` | `8` | Exercises in a workout. Was `SRT_SESSION_LENGTH`, a name nothing read; the old name is not read now either |
| `SRT_SITTING_GAP_S` | `300` | Silence that closes a sitting |
| `SRT_SEGMENT_GAP_S` | `8` | Silence after which a *take* being recorded is cut. Superseded for segmenting a stored sitting by Phase 22a's adaptive rule below; measured against a real session; see [FEATURES.md](FEATURES.md) §6 |
| `SRT_SEGMENT_FLOOR_MS` | `2000` | Phase 22a: the shortest pause that can be a segment boundary |
| `SRT_SEGMENT_PULSE_MULTIPLIER` | `2.5` | Phase 22a: how many times the passage's own pulse a pause must be to cut |
| `SRT_SEGMENT_CEILING_MS` | `30000` | Phase 22a: past this, a pause is a break whatever the pulse says |
| `SRT_SEGMENT_MIN_NOTES` | `8` | Phase 22a: below this, a group is absorbed into its neighbour |
| `SRT_SEGMENT_MAX_MS` | `120000` | Phase 22a: above this, a group is split at its largest internal pauses |
| `SRT_RESTART_GAP_MS` | `3000` | Mid-segment silence counted as a restart |
| `SRT_ATTACK_WINDOW_MS` | `50` | Notes closer than this are one attack, for tempo |
| `SRT_BACKGROUND_JOBS` | `true` | Phase 24: prepare a finished sitting on a background thread instead of on the read that first opens it. `0` is the old behaviour, not a degraded one — a read that finds no work scheduled still does the work itself. The test suite sets `0` |
| `SRT_JOB_SWEEP_S` | `20` | Phase 24: how often the runner looks for a finished sitting nobody has asked for yet — one closed by the silence gap rather than by the piano going away, a backlog after a restart, or a job stranded by a crash |
| `SRT_AUTOTAG_SCORE_AUTO` | `0.85` | Score at or above which a match is written without asking |
| `SRT_AUTOTAG_MIN_MARGIN` | `0.10` | Required lead over the runner-up. `0.05` roughly doubles the labels written, at about a 3% measured error rate |
| `SRT_AUTOTAG_SCORE_PROMPT` | `0.55` | Score at or above which a match is offered |
| `SRT_AUTOTAG_MIN_NOTES` | `8` | Below this many notes a segment is not recognised at all |
| `SRT_AUTOTAG_CONTAINMENT_WEIGHT` | `0.25` | Phase 22b: how much of a match's score comes from local content rather than from the whole-segment average. Chosen by the sweep in `tools/measure_autotag.py` |
| `SRT_AUTOTAG_SEQUENCE_SWITCH` | `0.10` | Phase 22d: the chance a sitting moves to another piece between two segments, shared over the pieces not currently believed. Measured on the owner's library at 42 changes in 412 adjacent pairs (10.2%); higher lets a real change through, lower makes the sitting stickier |
| `SRT_AUTOTAG_SEQUENCE_TEMPERATURE` | `0.02` | Phase 22d: how confidently one segment's candidate scores speak. Scores are 0–1 and margins are ~0.03, so 0.02 is what makes a small lead decisive inside a sitting; it is a softmax temperature applied to the scores as they are, never a re-scoring |
| `SRT_AUTOTAG_AUTO_PROBABILITY` | `0.99` | Phase 22d: probability at or above which the sitting's decode is written without asking. Chosen against 93.5% coverage at 100% precision, versus 58.5% at 100% for the per-segment band; `1.0` writes nothing, which is how the tests withhold the decision. 22f raises the effective bar by segment length in a crowded library (`calibration.py`) and never lowers it, because a short fragment's decode measured 71.2% precise at this number |
| `SRT_AUTOTAG_PROMPT_PROBABILITY` | `0.50` | Phase 22d: probability at or above which a decode is *offered* rather than written |
| `SRT_MAX_UPLOAD_MB` | `512` | Largest recording accepted by the upload endpoint |
| `SRT_PIANO_DIR` | `<data dir>/piano` | Where the one-time sampled piano is kept and served from |
| `SRT_BACKUP_DIR` | `<data dir>/backups` | Where the nightly JSON exports are written |
| `SRT_BACKUP_KEEP` | `14` | How many daily backups to keep |
| `SRT_FRONTEND_DIST` | `<repo>/frontend/dist` | The built client the API serves |
| `SRT_USER` | `local` | The single profile's display name |
| `SRT_ELO_K_CALIBRATION` | `56` | Rating step during calibration — larger than the steady-state `SRT_ELO_K`, so a few answers move the seed fast |
| `SRT_RHYTHM_TOLERANCE_BEATS` | `0.50` | How far a note may sit from its beat and still count as on time |
| `SRT_WEIGHT_PITCH` | `0.50` | Overall-score weight on pitch |
| `SRT_WEIGHT_RHYTHM` | `0.30` | Overall-score weight on rhythm |
| `SRT_WEIGHT_CONTINUITY` | `0.20` | Overall-score weight on continuity |
| `SRT_CALIBRATION_LENGTH` | `8` | Exercises in a calibration run |
| `SRT_AUTOTAG_QUALITY_LIMIT` | `400` | Segments read when the matcher reports its own accuracy |
| `SRT_API_TARGET` | `http://127.0.0.1:8000` | Dev-server proxy target — read by `frontend/vite.config.ts`, not by `config.py` |
| `SRT_API_URL` | `http://127.0.0.1:8000` | API base URL used by the headless ALSA MIDI capture daemon (`app.practice.midi_capture`) |
| `SRT_MIDI_PORT` | `""` | Optional ALSA port substring filter for `app.practice.midi_capture`; empty listens on hardware ports only (ignoring system/silent ports and user-space software clients) |
| `SRT_MIDI_CHANNELS` | `"0"` | 0-indexed MIDI channels captured by `app.practice.midi_capture` (`"0"`, `"0,2"`, `"0-2"`, or `"all"` for all 16 channels) |

## 9. Known limitations

- **Browser support.** Web MIDI requires Chrome, Edge or Opera on desktop. Safari and Firefox are
  limited; the interface detects this and reports it rather than failing silently.
- **Tempo is constant per exercise.** No ritardando or tempo changes, which keeps the beat grid
  exact.
- **Polyphony is approximated at the top of the range.** Textures 1–6 are generated properly;
  7–10 (inner voices, imitation, dense writing) are deliberate simplifications. Scoring handles
  them correctly — only the composition is simplified.
- **Generated music is generated music.** It is musical and correctly notated, but a curated
  library can be substituted behind the same API.
- **No authentication.** One local profile, by design. `POST /api/profile/reset` clears it.
- **Startup cost.** Importing music21 takes a second or two; exercises themselves generate in
  roughly 20 ms.
- **Half-pedalling is approximated in the browser instruments, exactly on the piano.** The piano is sent
  the recorded CC64 curve, so its own damper performs the half-pedal. The sampled piano and the FM voice
  have no damper, so a note released with the pedal part-way down rings on for
  `(depth / 64) * 1.5 s` — an approximation, not a measurement, and it is labelled as one where it is
  made (`playback.ts`, `HALF_PEDAL_RING_S`). The *analysis* still counts a press only at 64 and above:
  MIDI's rule for a switch controller is what makes an on/off pedal work at all, and `partial_ratio` in
  `practice/pedal.py` reports the band separately rather than moving the threshold.
- **The LAN surface is read-mostly, not read-only.** With no authentication, anyone who can reach
  the port can read every table and can run a `merge`-mode backup import. Only the irreversible
  paths — delete, profile reset, re-segment with `confirm`, and `replace`-mode import — are refused
  off the loopback address. See [`DEPLOYMENT.md`](DEPLOYMENT.md) § *What the LAN may do*.
