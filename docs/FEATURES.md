# Feature reference

Detailed behaviour of Opus Note. The [README](../README.md) is the front page; this document
is the reference for what each feature does and the decisions behind it.

- [1. MIDI input](#1-midi-input)
- [2. Pedal control](#2-pedal-control)
- [3. Two hands and the left-hand library](#3-two-hands-and-the-left-hand-library)
- [4. Exercise length and Focus mode](#4-exercise-length-and-focus-mode)
- [5. The library](#5-the-library)
- [6. Practice log](#6-practice-log)
- [7. Progress](#7-progress)
- [8. Playback](#8-playback)
- [9. Health, backup and export](#9-health-backup-and-export)
- [10. Appearance](#10-appearance)
- [11. Viewing from another machine](#11-viewing-from-another-machine)

---

## 1. MIDI input

The application connects to a class-compliant MIDI keyboard automatically on load, and again
when a keyboard is switched on later, so a machine left running picks it up without
interaction. **Connect MIDI** is required only the first time, to grant the browser MIDI
access.

Selection is by evidence rather than position. On Linux, ALSA always exposes a virtual
`Midi Through Port-0` alongside the real device; it is a valid Web MIDI input that never
carries a note, and selecting by index chooses it roughly half the time. The Setup panel
therefore lists every input with what has actually been heard from it — `17 notes · last 4 s
ago`, or `no notes yet` — and reports which one is in use (`Auto · CASIO USB-MIDI MIDI 1`).

- **Automatic by default.** `Use only this` pins a device when certainty is preferred, and
  the choice survives a reload. `Back to automatic selection` reverses it.
- **Echoes are discarded, not ports ignored.** Every hardware port stays attached, and a note reported
  twice within 30 ms by two different ports is counted once, so a keyboard that splits zones
  across ports loses nothing.
- **Software ports and bot channels are filtered out.** Both headless ALSA capture and browser Web MIDI
  ignore user-space software/virtual MIDI ports (such as `RtMidi` accompaniment or self-playing bots)
  unless explicitly pinned or overridden, and default to 0-indexed MIDI channel `0` (MIDI channel 1)
  so partner/bot notes on other channels do not enter the practice log.
- Development note: use `localhost` rather than `127.0.0.1` for the Vite dev server, since
  that is where it binds and Web MIDI requires a secure context.

## 2. Pedal control

The PX-870 has three pedals. The sostenuto is barely used musically, which makes it the one
viable hands-free switch, and the Setup panel binds **three gestures** on it — a press, a double
press and a press and hold — each to one action or to nothing:

| Gesture | Ships bound to |
| --- | --- |
| press | flag the place for review |
| double press | start or finish a workout |
| press and hold | arm or stop take recording |

The list also offers *finish the sitting*, which ships unbound. One action occupies one gesture, so
choosing an action for a gesture takes it from whichever gesture held it.

**The safest action takes the easiest gesture.** A press is the one a player is most likely to fire
by accident, so it carries the flag — a place in the log to come back to, drawn on a sitting's
timeline strip beside the pedal-blur hairlines. Stopping a take is the only action that can destroy
work, so it waits behind a deliberate hold.

The damper and the soft pedal are deliberately unbound, and no setting changes that. Both are
*played*, so a press mid-phrase would fire a command during ordinary pedalling: the soft pedal was
bound to take recording once, and the owner reported that tapping it stopped the recording. The
damper previously carried a double-tap gesture that toggled a workout, retired for the same reason.

Three invariants govern the gestures:

- The sostenuto is the only controller read, so no played pedal can carry one.
- They are **inert during a scored attempt** — every action, the flag included — so a stray pedal
  cannot disturb a run.
- Nothing is ever bound to a controller message the instrument has not been observed to send.
  The Setup panel reports which controllers the piano has actually sent, because a gesture
  bound to a message the instrument never emits is a feature that silently does not exist.

Which action each gesture carries is a preference, kept in the browser, and it is validated when it
is read: an action name this build does not recognise falls back to the default for that one gesture
rather than leaving a pedal silently doing nothing.

## 3. Two hands and the left-hand library

From texture level 3 upward, exercises are written on a grand staff and both hands are read
together. The left hand is drawn from a library of **18 named accompaniment figures**:

| Family | Figures |
| --- | --- |
| Sustained | held root, root-and-fifth, block chords |
| Pulse | root-fifth "boom-chick", march bass, waltz bass, stride bass, tenths |
| Broken chord | Alberti bass, compound (6/8) form, ascending broken chords, wide arpeggios, broken octaves |
| Independent | walking bass, free left-hand line, countermelody, canon |
| Shared rhythm | hands in similar rhythm (mirror) |

The figure is chosen from the meter and the texture level — a waltz bass never appears in
4/4 — and every figure is unit-tested for exact bar fill, register and diatonicism. The
exercise header names the figure in use.

Figures need harmonic material to outline, so a small diatonic progression engine supplies one
chord per bar (I–V at the beginner end, through vi and ii and inversions later) and always
cadences onto the dominant then the tonic. When both hands play, the melody's downbeats are
anchored to the chord; a solo line is left free because it has nothing to clash with.

## 4. Exercise length and Focus mode

The **Bars** control selects 4, 8, 12 or 16 bars. Length is a preference rather than part of
difficulty, so `difficulty_elo` continues to mean one thing.

The governing rule for sight-reading is that **the music must never scroll during a
performance** — looking away is the failure the application exists to train against. Three
mechanisms enforce it:

- The engraving scales down, to a floor of 55%, until the whole exercise fits.
- While a run is in progress the surrounding chrome collapses, so nothing competes with the
  score for height.
- **Focus** hides the header and the device bar outright, which is the correct choice in a small
  window. The note strip and the "scaled to N%" note are hidden by the *run* rather than by Focus,
  for the same reason — and the second one had to be, because it appears precisely because the
  score was scaled, so leaving it up took back the room the scale had just been given.

What "fits" means is measured rather than assumed: at the start of a run the room above the score
is read from the score's own position, so a length the application says is readable is readable.

If a length cannot fit even at minimum zoom, the application says so and offers a shorter one
rather than presenting a score that scrolls.

**Count-in and click.** Setup offers a count-in of none, one bar or two bars, and a click
volume beside it. Both are remembered, and the transport reports how many beats the count-in
actually used. The count-in length follows the first bar's meter rather than assuming 4/4.

**The count-in is not scored.** A note struck while following the clicks arrives before beat 1
and is left out of the attempt, so warming up over the count-in costs nothing: it cannot be
counted as an extra note, and it cannot claim a note the exercise asked for. Notes are measured
from beat 1 precisely so that a note played *slightly* early is scored as early rather than
silently fitted; the boundary is beat 1 itself, not a tolerance around it. Length is kept for
every note, including a key struck again before the first strike was released — a repeated note
is the case where the two releases are easiest to attribute to the wrong strike.

**Deliberate practice: pinning the difficulty and the hand.** Left alone, the difficulty comes from
the ratings, and it also decides which hand you read — level 1 is the right hand, level 2 the left,
and 3 upward both. That coupling was the defect: reading the bass clef was possible only by being
rated at level 2, and the only way out of it was to be rated higher. Setup therefore offers
**Difficulty** (from my ratings, or level 1–10) and **Hands** (from the difficulty, right, left or
both), independently, so easy material in the bass clef and hard material in the right hand are both
available. Either can be let go from the × beside it in Practice, and both are remembered.

A pinned exercise **is scored and logged, and does not change the ratings** — you chose the
material, so it is not an assessment of you. The results panel says *not rated · you pinned it*
rather than leaving an unexplained absent change. The reason is arithmetic: a perfect run at pinned
level 1 against a rating of 900 is still worth about +2.6 under Elo, so twenty runs of easy
bass-clef drilling would move the rating about 50 points while you did easier work than usual —
and the rating is what chooses the automatic material.

## 5. The library

The **Library** section owns composers, pieces, the journal written about them, and the
associated media. It is the successor to a separate Rust desktop application; see
[ECOSYSTEM.md](ECOSYSTEM.md) for why the ecosystem is one web application rather than three
programs sharing a file.

**Pieces.** Browse grouped by composer or difficulty, filter, and read the journal and
recording catalogue for any piece. Each piece reports its *sight-reading fit* — the key and
starting level the exercise generator would use for it. A piece's status can be set to
*paused*, which removes it from the *Neglected* list: the status is the user's decision and
the list does not argue with it. The library can be sorted by last played or by time invested,
several pieces can be selected and re-statused at once, and filters and sort order are
remembered.

A new piece is created from the editor, which takes a title, opus, key, difficulty, status and
description, and can create a **composer inline** (`+ new composer…` in the composer list), so a
fresh installation needs nothing else. From a piece's detail view it is also possible to add
journal entries, edit the piece, attach a score, upload a recording, or delete it.

**The catalogue number is tidied, and refuses to be meaningless.** It is what tells two pieces
with the same title apart — two Chopin waltzes are both *Waltz* — so the library keeps one form
of it: `Op` and `No` carry a period and a space (`Op. 27 No. 2`), a period after the number is
not the abbreviation's period, and a catalogue initial is upper case (`w264` becomes `W264`).
Typing `Op 10. No. 4` shows *Saved as Op. 10 No. 4* while the field is still being filled in,
and leaving the field writes that form into it, so the screen matches what the library stores.
A value with no number in it (`Sonata`, `Op.`) is refused beside the field, and the *Add piece*
button stays disabled until it is fixed: it would look like information and could not
distinguish anything. A value the rule does not recognise is left alone apart from its spacing,
because there is no second copy of what was typed.

**Journal.** Entries carry tags and two ratings — how hard it felt and how well it went. The
feed can be filtered by tag, where a tag matches the label written rather than a word in the
prose. An entry can point at the recording it concerns; deleting the recording leaves the
prose intact.

**Passages.** A passage is a bar range and a note ("bars 12–14, the left-hand leaps"), with a
*Worked on it* action that stamps the date so untouched passages stay at the top. The
application cannot find these — it cannot see the score — but a passage can record that it
was seeded from a recording's A/B loop.

**Scores.** A PDF is shown in the browser's own viewer; MusicXML is engraved in the
application by the same renderer the exercises use. Neither is re-encoded: the file attached
is the file read. Both are validated on upload, so a `.pdf` that is not a PDF, or an XML file
that is not MusicXML, is refused before it can become a blank frame at the piano. A compressed
`.mxl` must be unzipped first. Scores are counted separately from recordings throughout.

**Recordings.** Each recording receives a waveform and an A/B loop. The peaks are decoded in
the browser, and clicking the picture moves the playhead. Markers are saved with the recording
rather than in the browser, so the same passage is available on the other machine. A recording
over 64 MB is not decoded for a picture, but still plays.

**Takes.** *Record takes* captures the piano while it is played — mono Opus at approximately
14 MB per hour, a convenience rather than an archive; the piano's own recording to a USB stick
remains the one to keep. A take opens on the first note and closes after the silence the server
treats as a segment boundary, so silence is not stored. It is attached to the passage it was
played in, which is decided once a playing has closed. Two takes can be compared side by side,
and either can be played at 0.85×, 0.7× or 0.5× — slower at the same pitch. A machine with no
audio input reports that instead of arming a switch that records nothing. Nothing is deleted
automatically; the System panel reports how much captured audio exists.

**Importing from `piano-progress`.** The one-click importer reads that database read-only and
can be run again to pick up changes while the older application is still in use. It refuses a
missing file or a database of the wrong shape rather than importing nothing quietly. Each
recording is reported as *in library*, *not copied yet* (still streamed from the old
directory), or *file missing*.

```bash
curl -X POST http://127.0.0.1:8000/api/repertoire/import \
     -H 'Content-Type: application/json' -d '{"copy_media": false}'
```

Recordings are copied into the ecosystem media directory by default; `"copy_media": false` skips
that step when the copy would be large.

The same button also imports **practice history**, which is a separate endpoint because it is a
separate application's data with its own shape:

```bash
curl -X POST http://127.0.0.1:8000/api/practice/import-legacy
```

It reports the sittings, note events and segments imported, and either import can be re-run alone.

## 6. Practice log

Everything played is logged without any action, once a MIDI device is connected: capture is a
standing switch rather than a per-sitting button. Notes are sent every two seconds, and whatever the
page is still holding when it goes away is handed to the browser to deliver after the document is
gone, so a reload, a kiosk restart or a power cut does not take the tail of the sitting with it. The server groups notes into **sittings** by
silence and into **segments** at the pauses the passage itself calls for, which is normally one piece
per segment.
Nothing is recomputed behind the user's back: a boundary moved by hand stays moved.

**A finished sitting is prepared before you open it.** The segmentation, its measurements, the search
for the pieces you played and the practice-kind offers all happen on a background worker as soon as
the sitting ends — when the piano goes away, when the silence gap runs out, or at the next start if
that was missed. Opening a sitting is therefore a read: if the work is still in flight the timeline
says *Preparing this sitting…* and fills in a moment later, instead of the click waiting for it.
Nothing about the result changes either way; with background preparation switched off
(`SRT_BACKGROUND_JOBS=0`) the read prepares the sitting itself, exactly as it did before.

- **Segments are cut where the playing turns over, not at one fixed silence.** A pause becomes a
  boundary when it is long *for what was being played*: at least `SRT_SEGMENT_FLOOR_MS` (2 s) and
  `SRT_SEGMENT_PULSE_MULTIPLIER` (2.5) times the passage's own pulse, with `SRT_SEGMENT_CEILING_MS`
  (30 s) as the ceiling. A group too short to be worth keeping is absorbed into its neighbour, and
  one too long is split at its largest internal pauses. Measured on the owner's own ten hours, the
  fixed 8-second rule it replaced fired only 60 times across 238,648 note transitions.
- **The Log view** shows today, the streak, a calendar (30 days by default, with 7, 30 and 90-day
  choices), time per piece, neglected
  pieces, and the sitting timeline. A segment can be tagged with a piece, split at a typed
  position (a clock value such as `1:30:12`, or seconds), merged with a neighbour, or
  re-segmented. Re-segmenting is the only destructive action and asks first when segments
  carry labels.
- **Every piece is named, not just titled.** A picker that offers the title alone identifies
  nothing, because the library can hold two Beethoven sonatas and both are "Sonata". So a piece
  reads `Sonata · Beethoven · Op. 27 No. 2` — in the segment and passage pickers, on the session
  and passage headings, on the matcher's *Maybe* row, on the timeline strip's tooltip, in the
  command palette, in the cross-piece journal feed, and in the Log's time-per-piece and neglected
  lists. Where two rows would still
  read alike — the opus was never filled in, or two rows genuinely duplicate one another — the
  label gains the key and then the library number, so no two options in one list are ever the same
  string. The composer and the opus were already in the data and already shown in the Repertoire
  list; what was missing was the log using them where a choice is being made.
- **The strip is read by colour, and pressed to move through the sitting.** Every labelled
  segment is drawn in its piece's own colour, derived from the piece itself so that a piece is
  the same colour in every sitting, and no two pieces of one sitting share one. A swatch beside
  the name on the session, passage and attempt rows is the key to it, so the colour is a
  shortcut to a name rather than a thing to memorise. A press on the strip moves the playhead to
  that point, scrolls the attempt list to the matching row, and leaves the page where it is.
  What it does to the sound follows the sound: with nothing playing it stays silent, so the
  strip can be used to look around; while something is playing the press carries the playback
  with it — that is how you skip through a long sitting — and a press that leaves the passage
  being played hands over to the passage you pressed. Dragging scrubs and resumes once on
  release, the clock ruler under the strip says what you are aiming at, and the transport
  controls — *Play the sitting*, *▶ From here*, `« segment` / `segment »`, `« 30 s` / `30 s »`
  and an attempt's *▶ notes* — make a sound starting from the playhead.
- **How time was spent** is a second axis from what was played. Each segment can be marked
  run-through, slow, section, hands-separate, from memory, warm-up or other, and the split of
  logged minutes adds up because uncharacterised segments keep their own bucket. The
  application may *offer* *slow* or *section* as a question with Yes/No; an offer counts for
  nothing until answered, never overwrites a chosen kind, and hands-separate is never guessed,
  because a register balance is not a measurement of the hands.
- **Workouts** are declared rather than inferred: *Start workout* … *Finish workout*.
  Everything inside the window is labelled sight-reading rather than mistaken for ordinary
  practice, and a finished workout links to the sitting it occurred in. Progress and Log then
  separate "how long did I play" from "how much deliberate sight-reading did I do". A workout
  can be started from any section.
- **A sitting ends when the piano does.** Switching the instrument off is taken as "I am done",
  so the sitting closes immediately rather than five minutes later. Turning it off mid-playing
  is not treated as a boundary — the server waits out a second and a half of silence first — so
  a USB interruption does not split a session. The Log refreshes itself while open — and only
  while somebody is looking at it: a tab in the background stops asking, and returning to it
  catches up at once rather than waiting out the interval. A refresh never runs twice at once, and
  an open sitting is re-read only when its note count, length or segment count has moved, so a slow
  disk makes the log wait rather than pile requests on top of each other.
- **Piece recognition.** Tagging a segment by hand makes it a reference; the next time similar
  material is played, the timeline offers the piece it believes it was, with the confidence and
  the arithmetic behind it — including the two hands compared separately and the shape between
  notes, which is what lets a one-hand drill match the passage it is instead of resembling the whole
  piece. A sufficiently confident match is filled in automatically and
  marked *guessed*, with *It's right* and *Not this* beside it. Nothing is applied without a
  way to disagree, and correcting a guess is what teaches the matcher that two pieces sound
  alike. The whole sitting is read as one sequence, not one segment at a time: a run of drills from
  a single piece can therefore name a segment that is too mixed to name on its own, while a genuine
  change of piece inside a sitting is kept — measured on the owner's library, 93.5% of tagged
  segments are written that way at 100% precision, where the segment alone reached 58.5%. The
  **Recognising what you played** panel reports accuracy on the user's own library by hiding each
  tagged segment in turn *and reading the rest of its sitting*, so its figure is the one the app
  actually achieves, and it reports how often automatically written labels survived review. When the
  sitting contradicts a segment, the row says so (*the rest of the sitting points here*) and both
  answers stay one click away. One-hand drilling is the case it finds hardest, and the panel says so.
- **Half-pedalling is measured.** The segment row reports the share of its span the pedal spent
  part-way down, beside the share it spent fully down; the two are disjoint, so a segment that was 20%
  pedalled and 30% half-pedalled was doing something for half of it. A continuous pedal has a third state
  and the log now shows it instead of rounding it to "released".
- **Pedal blur.** A blur is an attack that brought new harmony over notes the pedal was already
  holding. The count is reported with clock times, so "nine" is something that can be located
  in a long sitting. The rule is observed from the pitches rather than from a score. A position is
  measured **from the start of the sitting**, which is the axis the timeline strip is drawn on, so
  the marker and the clock time name the moment the blur happened rather than that moment plus the
  segment it is in. They used to do the latter: a blur in the second of three segments was drawn a
  whole segment-length too late, which could put its hairline outside its own segment and, on a
  short sitting, past the end of the strip altogether.

Per piece, the Repertoire detail shows measured minutes from MIDI beside the minutes written in
the journal. They are deliberately not summed, because a session can be both measured and
written down, and adding them would count it twice.

**Edits apply immediately.** Labelling, splitting, merging and re-tagging apply the server's own
answer as it arrives and refresh only the totals. Reads about the library rather than about the
edit — the matcher's measured accuracy, machine health, the week's ratings — load when the view
opens instead of after every click, which is where a one-second stall per label came from.

`median_tempo` is a **note rate** over attack clusters — chords count as one attack, so they do
not read as infinite BPM. It is comparable with itself over time, not an absolute metronome
reading.

## 7. Progress

- **Rating over time.** Every rating change is recorded, so each skill has a curve rather than a
  single number. The Elo engine adjusts all nine dimensions on every attempt — except a pinned
  exercise, which is deliberately unrated — so each point
  records whether its skill was that attempt's *focus*; the chart draws the whole line and
  reports how many points were focus attempts.
- **Recent exercises.** Selecting a row opens that attempt: its sub-scores, its counts, and the
  same player a fresh result receives — the performance, or the exercise as written, either hand.
- **This week.** Minutes over the last seven days, workouts and streak, the most improved skill,
  and the piece neglected longest.
- **The shape of practice (Rhythm).** A third view answers *how* the time was spent rather than
  what was played. Week by week — Monday to Sunday — it splits the minutes into the day's **first
  sitting** and everything that came after it, because those two behave differently: one is the
  visit to the piano, the others are what happens after you have already sat down. Beside that:
  how many days of the window were practised (against the days the record actually covers, not
  the whole window), the median and longest session, how many days held one, two, three or four
  or more sittings, which weekdays carry the practice, and the technique averages the segments
  already measure — note rate, touch, the two hands, restarts per minute and pedal blur. The
  window is 4 weeks, 3 months or a year, and each is a fresh request rather than a filter over
  one preloaded list. The same view answers **when**: minutes by hour of the player's own day
  (a 21:00 evening stays at 21:00 for a reader in another timezone, and a sitting that crosses
  an hour is split at it), plus how strongly the daily minutes line up with themselves one,
  seven and fourteen days earlier — a description of the habit's rhythm, with empty days
  counted as zeros.
- **The portrait (Rhythm).** A second read over the window's notes describes what the playing
  *used*: the keys and octaves it visited, the range and its centre of gravity, how far the
  hands travelled (in semitones, and in metres at the 17 cm an octave a standard key span
  implies), how many notes sound at once (onsets within 40 ms are one attack), how varied the
  touch was (distinct velocities, the entropy of the velocity histogram, a velocity-ratio
  dynamic range), and how regular the intervals were inside phrases. It is loaded after the
  tiles because it is a pass over every note in the window, and it is descriptive rather than a
  mark — the panel says so.

**Every screen has an address.** `#/repertoire/piece/12`, `#/log/sitting/34` and
`#/stats/attempt/56` can be pasted between machines, and Back works. `/` or `Ctrl`/`Cmd`+`K`
opens a search over the library, the journal and recent sittings, and `1`–`3` switch sections.
Progress holds three views, **Ratings**, **Log** and **Rhythm**.

## 8. Playback

Two players exist because two different things are worth hearing.

- **After an attempt**, the results panel offers *Play yours*, *Play as written*, or either hand
  alone. Written notes are played at the tempo used for the count-in, and played notes carry the
  hands the scorer matched them to.
- **In the Log**, a sitting or a single segment can be played back from the notes themselves.
  The timeline strip is a transport that follows the sound. Pressing or dragging it moves the
  playhead and brings the matching attempt into view; with nothing playing that is all it does,
  which is how you look around without making a noise, and while something plays the press
  carries the sound to that point, so skipping through a long sitting is one press or one drag
  instead of a run of 30-second buttons. Leaving the passage being played hands over to the one
  you pressed. The clock ruler under the strip labels the scale, `« segment` / `segment »` step
  whole passages, arrow keys move five seconds and Page Up/Down five minutes, and *▶ From here*
  starts from a playhead you placed while stopped. Notes are fetched on demand, because a long
  sitting contains thousands, and a press with the falling notes open fetches them so the view
  can show where it landed.

Three instruments are available, chosen in the Setup panel:

| Instrument | What it is | When it suits |
| --- | --- | --- |
| Through the piano | Notes are sent to a MIDI **output** to the instrument itself | Wherever a piano is connected. The only genuinely real piano sound, and it costs nothing |
| Sampled piano | The Salamander Grand Piano (a Yamaha C5), 30 samples | A viewer with no piano attached, or when the room should not be heard |
| Synthesiser | An FM voice built from Tone.js oscillators | Before the samples are installed, and as the fallback when nothing else is available |

The sampled piano is a one-time 2 MB download, fetched by the backend and served from the local
machine thereafter, so nothing at play time touches the network. A **Test** button plays a short
chord through the selected instrument, which distinguishes "the application is not playing" from
"this machine is not making sound".

The device bar reports the browser's audio state beside the instrument. A state of `suspended`
means the browser is waiting for a click before it will produce sound, and `audio ok` means the
application is playing into a machine whose speakers, sound server or tab-mute setting are
somebody else's problem. This readout is deliberately kept in the always-visible bar, because a
suspended audio context produces silence and reports no error anywhere else. The browser suite
measures the master output rather than trusting these readouts, since a "playing" indicator, a
running context and an advancing position are all compatible with a performance nobody can hear.

Recorded playback is faithful in *timing and touch*: every onset, duration and velocity is the
one the playing produced, because a note's length is measured at its release. The sustain pedal
is preserved as the *position* it was played at, not as a switch: the recorded CC64 curve is sent back
out to the piano, which damps it exactly as it did when you played it, so a chord released with the
pedal half down rings on partly and dies away. The browser's sampled piano has no damper to half-lift,
so there the same position becomes a proportional tail rather than an exact one — the piano is the only
instrument that can be faithful here. In the passive log the two hands
cannot be separated, because the piano sends them on a single MIDI channel; a scored attempt can
separate them, because the exercise knows which hand each note belongs to.

**Falling notes.** A piano-roll view draws a keyboard along the bottom with notes falling onto
it, held notes drawn as long as they sound. It follows the playhead, so it is also a way to see a
hesitation that is hard to hear.

**Stop means stop.** There is a single player for the whole application, so nothing can play over
the top of anything else, and stopping cancels notes that were scheduled but had not sounded, as
well as sending note-off and all-notes-off to the instrument.

## 9. Health, backup and export

- **Nightly backups.** `python -m app.backup` writes `piano-ecosystem-<date>.json` into
  `SRT_BACKUP_DIR` and keeps the newest `SRT_BACKUP_KEEP` (14 by default). The installer enables
  a systemd timer at 03:10 with `Persistent=true`. The same code backs the *Download backup*
  action.
- **A System panel** reports database size and WAL state, recordings present, pending or missing,
  backups kept and the age of the newest, whether ALSA's sequencer is present, and which clients
  it can see — which is how "the piano is off" is distinguished from "the kernel module is
  missing".
- **Latency is suggested, never applied silently.** After a few attempts the device bar offers
  *Use N ms* when measured timing has been consistently early or late. Accepting it is a
  deliberate click, because it changes what the scorer subtracts and would make past scores
  incomparable.
- **Export.** *Progress › Log → Export & backup* downloads one JSON document containing every
  table: library, journal, media rows, sittings, note events, segments, workouts and ratings.
  Recording *files* are not included; the media directory is copied alongside. Restoring defaults
  to *add what is missing*, which never deletes local work; *replace everything* empties every
  table first and requires two clicks.

See [DEPLOYMENT.md](DEPLOYMENT.md) for running on the piano machine, WAL-aware backup and moving
between machines, and [`deploy/README.md`](../deploy/README.md) for the installed setup: a systemd
service, a Chromium kiosk at `localhost` (Web MIDI requires a secure context), the policy that
grants MIDI without a prompt, and the loopback boundary that keeps deletions on the piano machine.

## 10. Appearance

The **Appearance** control offers two independent choices:

- **Interface** — Auto (following the operating system), Light or Dark. Persisted, and applied by
  an inline script before first paint so a dark reload never flashes white.
- **Sheet music** — Themed, or always paper-white. Inverted notation divides readers, so it is a
  choice rather than a rule; the notation can be dark while the chrome is light, or the reverse.

The score's paper colour is deliberately independent of the chrome's theme, and the accent colour
lives in exactly one place (`frontend/src/app.css`), from which the chart palette is derived.

## 11. Viewing from another machine

The application can be opened from any machine on the LAN — for reading the library, reviewing
progress, or playing along with an exercise on a second device. Because the API is served over
the network rather than only on loopback, one boundary is enforced: **deletions are permitted
only on the piano machine.**

The interface reports the situation rather than disabling controls silently. A viewer page shows
the address it is being viewed from and states plainly that practice and calibration are not
available there; a delete control is disabled with an explanation of where it can be performed.
A viewer can never mistake a refused action for a broken one.

The panel also distinguishes a missing ALSA sequencer from a piano that is simply switched off,
which are otherwise indistinguishable symptoms with different causes.

See [DEPLOYMENT.md](DEPLOYMENT.md) for the loopback boundary and the kiosk configuration that
implements it.

## 12. Calibration

A first run has no rating to select from, so calibration asks a short, fixed ladder of one exercise
per dimension and uses the answers to seed the Elo ratings. The ladder is **eight steps**, walking
up in level so a few attempts locate a starting point rather than thirty (`adaptive/selector.py`):

| Step | Skill | Level |
| --- | --- | --- |
| 1 | Rhythm | 1 |
| 2 | Key signatures | 2 |
| 3 | Intervals | 2 |
| 4 | Hand position | 2 |
| 5 | Texture | 2 |
| 6 | Meter | 3 |
| 7 | Accidentals | 3 |
| 8 | Articulation | 3 |

`GET /api/calibration/next` serves each step, `SRT_CALIBRATION_LENGTH` sets how many, and
`SRT_ELO_K_CALIBRATION` (56, larger than the steady-state 32) makes the seeded ratings move fast on
little evidence. `CalibrationView.svelte` is the interface, and a calibrated player can run it again
to re-seed.
