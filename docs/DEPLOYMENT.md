# Deployment, backup, and moving machines

The app is designed to run as **one process on the piano machine**. That is not a
preference — Web MIDI requires a secure context, and `http://192.168.1.50` is not
one: Chrome will not hand a remote LAN page access to MIDI inputs. `localhost` is,
so the machine with the USB cable to the piano is the machine that runs the
backend.

```
piano machine                    dev machine / phone
┌──────────────────────────┐
│ uvicorn + built SPA      │◀── browser, plain HTTP over the LAN
│ ~/.local/share/piano-…   │    (viewing only: no MIDI, so no secure context needed)
│   piano.db (+ -wal/-shm) │
│   media/                 │
└──────────────────────────┘
```

## Running it on the piano machine

```bash
cd frontend && npm ci && npm run build      # produces frontend/dist
cd ../backend
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Then open `http://localhost:8000` **on that machine**. `--host 0.0.0.0` is only
needed if you also want to browse the log from another device; the capture side
works fine with `127.0.0.1`.

Two operational notes:

- **One tab.** MIDI reaches every listening tab, so two tabs both capturing would
  log the same notes twice. A single app owning capture removes the *code* path for
  that (there is one capture client), but two open tabs are still two clients.
- **The API must be up before the page.** Capture queues failed batches and
  retries, so a restart mid-sitting costs nothing; but a page loaded while the API
  is down shows the error banner until you press Retry.

## The planted notebook, as a LAN server

The single-machine setup above is the short version. This one is for the actual
target: a machine that lives with the piano, runs the API and headless MIDI capture
as services, and is read from somewhere else (with an optional local Chromium kiosk
for interactive sight-reading or legacy browser capture).

```
machine at the piano (authoritative)         main computer / phone
┌───────────────────────────────────┐
│ piano-ecosystem.service           │◀── http://piano.local:8000
│   uvicorn 0.0.0.0:8000 + SPA      │    viewing, uploads, playback,
│   ~/.local/share/piano-ecosystem/ │    tagging — no MIDI, so plain HTTP
│     piano.db (+ -wal/-shm), media/│
│ piano-midi-capture.service        │  ← headless ALSA MIDI capture (no GUI needed)
│ kiosk (optional autostart)        │
│   chromium --kiosk localhost:8000 │  ← interactive sight-reading / legacy Web MIDI
└───────────────────────────────────┘
```

`sudo ./deploy/install.sh` sets all of it up; [`../deploy/README.md`](../deploy/README.md)
is the checklist. The parts worth understanding rather than copying:

| Piece | Why it is there |
| --- | --- |
| `piano-midi-capture.service` | headless ALSA sequencer capture (`python -m app.practice.midi_capture`) — logs notes and CC64 sustain directly to `/api/practice/events` with no GUI or browser required, and reports `origin: "alsa"`. By default it ignores software/virtual ALSA ports (e.g. `RtMidi` / user-space clients `>= 128`) and captures only 0-indexed MIDI channel `0` (MIDI channel 1), configurable via `SRT_MIDI_PORT` and `SRT_MIDI_CHANNELS` in `/etc/piano-ecosystem.env`. When active, any open browser tab automatically defers passive logging to avoid duplicate notes while keeping Web MIDI available for sight-reading and playback |
| Kiosk at `http://localhost:8000` | optional on headless servers: Web MIDI needs a secure context. `piano.local` is not one, so local browser sight-reading or legacy browser capture uses localhost and the main computer reads through the LAN name |
| Kiosk started by **XDG autostart** | not a systemd user unit. `sudo -u user systemctl --user` fails with `Failed to connect to bus: No medium found`, because sudo drops `XDG_RUNTIME_DIR`/`DBUS_SESSION_BUS_ADDRESS` and a machine may have no user session at all. Autostart needs no bus and works on Cinnamon, MATE and XFCE |
| A Chromium-family browser, which Mint does not ship | Firefox has no Web MIDI. On Mint, Chromium is a flatpak (`org.chromium.Chromium`); Chrome, Brave, Vivaldi and Edge also work. `/etc/chromium/policies` is Chromium's own path — **Ubuntu and Mint packages read `/etc/chromium-browser/policies`** — so the installer picks by detected browser |
| `MidiAllowedForUrls` policy | grants the MIDI permission with no prompt on builds that gate Web MIDI behind one — nobody is sitting there to click Allow. Current Chromium defines no MIDI policy at all, so there the line is inert rather than harmful |
| `AudioCaptureAllowedUrls` + `AudioCaptureAllowed: false` | the first auto-grants the microphone to the notebook's own origin. The second is what makes that a list rather than a question: left unset, Chromium prompts for every *other* origin, and on a kiosk nobody is there to answer; set false, the listed URLs keep their grant and every other origin is refused without a prompt. The first name has no `ForUrls` form: spelling it `AudioCaptureAllowedForUrls` by analogy with the MIDI policy above leaves the list empty, and with prompts off that refuses the microphone to every origin including the notebook's own |
| `HighEfficiencyModeEnabled: false` | stops Memory Saver *discarding* the capture tab. Throttled timers are harmless: every note carries its own absolute timestamp, so a late batch still lands in the right sitting |
| `snd_seq` in `modules-load.d` | Web MIDI enumerates the ALSA sequencer; without it the browser reports **no MIDI devices at all**, which looks exactly like broken hardware. `/api/host` reports `sequencer` so the two are distinguishable |
| `logind` drop-in | a closed lid must not suspend the machine that is doing the logging |
| `deploy/NetworkManager/conf.d/90-piano-wifi-powersave-off.conf` | installs `wifi.powersave = 2` into `/etc/NetworkManager/conf.d/` when NetworkManager is present, so Wi-Fi power-save does not stall LAN requests while the lid is closed. `deploy/install.sh` reloads NetworkManager with `systemctl reload NetworkManager` (never `restart`, so active Wi-Fi/SSH sessions stay up); takes effect on the next Wi-Fi reconnect or reboot (or `nmcli connection reload` and reconnect) when per-connection powersave is unset. Guarded by `deploy/install.test.sh` and `backend/tools/falsifications/re_enable_wifi_powersave.sh` |
| `SRT_MAX_UPLOAD_MB` (512) | enforced while writing, so a mis-drag from another machine cannot fill the notebook's disk |

### Reaching it from another machine

The notebook serves plain HTTP on port 8000, so anything that resolves to it works.
In order of how little you have to remember:

| URL | Works when | Cost |
| --- | --- | --- |
| `http://<ip>:8000` | always | the IP changes unless the router reserves it |
| `http://<hostname>.local:8000` | `avahi-daemon` runs on the notebook, and the *client* resolves mDNS | zero configuration; macOS and Linux do; Windows 10+ usually does, not always |
| `http://<shortname>:8000` | your router registers DHCP hostnames in local DNS | depends on the router |
| `http://piano:8000` | you add `192.168.1.x piano` to the client's `hosts` file, or a DNS entry on the router | one file per client, survives IP changes |

**The IP is the one that always works**, so make it stop moving: give the notebook a
**DHCP reservation** (a "static lease") in the router, keyed on its MAC address. That
is one setting, it survives reinstallations, and it makes every other option optional.
`sudo ./deploy/install.sh --check` prints the addresses this machine actually has —
and deliberately prints nothing for `.local` when avahi is not running, because an
address that does not work is worse than no address.

Two things that catch people out:

- **On the notebook itself, always use `http://localhost:8000`, never its IP.** Web
  MIDI requires a secure context, and `http://192.168.1.x` is not one — Chrome will
  refuse MIDI even on the machine the piano is plugged into. The app will also show
  the "viewing from another machine" banner and disable the destructive controls,
  because as far as the server is concerned the request did not come from loopback.
- **Opening the port.** Mint ships `ufw` installed but inactive. If the main computer
  cannot connect at all, check `sudo ufw status` on the notebook and allow 8000 from
  your network; the installer does this when a firewall is present.
- **Wi-Fi power-save.** `deploy/install.sh` installs
  `deploy/NetworkManager/conf.d/90-piano-wifi-powersave-off.conf` (`wifi.powersave = 2`)
  into `/etc/NetworkManager/conf.d/` and runs `systemctl reload NetworkManager` (never
  `restart`, which is unsafe over SSH). It takes effect on the next Wi-Fi reconnect or
  reboot (or `nmcli connection reload` followed by reconnecting) when per-connection
  powersave is unset.

### What the LAN may do

No accounts, but the irreversible actions are refused off the piano machine
(ECOSYSTEM.md D8). The rule is *would this discard data*:

| Refused away from the notebook | Still fine over the LAN |
| --- | --- |
| deleting a piece, composer, journal entry or recording; resetting the profile; restoring a backup with `mode="replace"`; re-segmenting with `confirm=true` | viewing statistics, listening to recordings, uploading recordings, editing pieces and composers, tagging segments, splitting and merging, merge-imports, unlabelled re-segmenting |

A refusal is a 403 whose message names `http://localhost:8000`, and the same controls
are disabled in the interface with the reason in their tooltip, so the rule is
visible before it is hit. Note the check is on the *socket peer*
(`request.client.host` via `ipaddress`): if a reverse proxy is ever put in front, that
address becomes the proxy's and the check must move to a trusted header.

### Kiosk troubleshooting

| Symptom | Cause |
| --- | --- |
| `Failed to connect to bus: No medium found` | something ran `systemctl --user` under sudo. The installer no longer does; if you hit it by hand, use the autostart file instead |
| The kiosk never appears after login | no browser installed (`bash deploy/install.sh --check`), or automatic login is off. Check `~/.local/state/piano-kiosk.log` |
| MIDI permission dialog appears once | the browser is a flatpak and cannot read `/etc/chromium`, or a policy file landed in the wrong directory for the package. Click Allow once: the kiosk has its own profile and remembers it |
| The page loads but no notes are logged | `/api/host` → `sequencer: false` means `snd_seq` is not loaded; kill the live view and check the clients list too |

### Is the notebook actually logging?

Two independent signals, both visible from any machine under Progress › Log:

- **Capture** — the origin that last checked in (`"alsa"` for the headless service,
  or `"localhost:8000"` for the browser) and how long ago the last note arrived. The
  heartbeat is ephemeral (in memory, 15 s cadence, treated as gone after 60 s) and
  carries only liveness; the note timestamp comes from the database, so it is a fact
  rather than a client's claim. Remote LAN browsers viewing the log do not overwrite
  an active capture heartbeat.
- `curl -s localhost:8000/api/host` — `sequencer: true` plus `CASIO` in `clients`
  means the server can see the piano through ALSA. Only `System` and `Midi Through`
  means it cannot: either the piano is off, or `snd_seq` is missing.

## Where the data lives

| Path | What |
| --- | --- |
| `~/.local/share/piano-ecosystem/piano.db` | Every table: library, journal, media rows, sittings, note events, **pedal events**, segments, workouts, ratings |
| `~/.local/share/piano-ecosystem/media/` | Recordings (`.ogg`/`.mp4`) and scores (`.pdf`/`.musicxml`), named by content hash |
| `~/.local/share/piano-ecosystem/piano/` | The one-time sampled piano, 30 mp3s, 2 MB, served at `/piano/…` |

Scores live in the same directory as recordings. They are small — a PDF or a
MusicXML file is kilobytes next to a recording's megabytes — so they are not what
makes a copy slow, and they are in no way separable from it: a media row without
its file shows up as *missing* in both cases.

Override with `SRT_DB_PATH` and `SRT_MEDIA_DIR` (see [`ENGINEERING.md`](ENGINEERING.md) §8,
*Configuration*). The legacy `~/.local/share/piano-progress/` directory is only ever read,
by the one-time importer, and is never written.

## Backup

**The database is in WAL mode**, so `piano.db` alone is not a complete backup: the
most recent commits may live in `piano.db-wal` until a checkpoint. Two safe
routes, and one tempting one that is not safe.

1. **JSON export (recommended for anything you care about).** Log → *Export &
   backup* → *Download backup*. One self-describing JSON file with every table and
   row counts, safe to copy anywhere, and it crosses schema versions with a
   version check that refuses a document it cannot honour.

   ```bash
   curl -s http://localhost:8000/api/backup/export -o backup-$(date +%F).json
   ```

2. **File copy of the whole data directory** (database *and* media), with the
   server stopped, or after an explicit checkpoint:

   ```bash
   sqlite3 ~/.local/share/piano-ecosystem/piano.db "PRAGMA wal_checkpoint(TRUNCATE);"
   cp -a ~/.local/share/piano-ecosystem ~/backups/piano-ecosystem-$(date +%F)
   ```

3. **Not safe:** copying `piano.db` while the app runs and ignoring `-wal`/`-shm`.
   That is a silently truncated backup — it restores, and it is missing the last
   session.

**What a power cut can and cannot cost.** Connections run `synchronous = NORMAL`, which is the
setting SQLite recommends alongside WAL: **the file cannot be corrupted by losing power**, and a
crash of the app itself loses nothing. What it does not promise is the last few commits — pull the
plug mid-session and the most recent writes may be gone, along with whatever the browser had not
flushed yet. That trade was taken deliberately, because `FULL` fsyncs the write-ahead log on every
COMMIT — measured at 1.165 ms against 0.012 ms here, and a plain piece *read* commits twice. The
machine is a notebook on a shelf, not a server with a UPS. If you would rather have the stronger
guarantee, set the pragma back to `FULL` in `backend/app/db.py`; the test
`test_a_commit_does_not_fsync_the_write_ahead_log` will then fail on purpose, which is the signal
that you are changing a documented decision rather than fixing a bug.

**The notebook also backs itself up nightly.** `deploy/install.sh` installs and enables
`piano-backup.timer`, which runs the same JSON export at 03:10 with `Persistent=true`, so a machine
that was off at that hour still backs up on the next boot. `SRT_BACKUP_DIR` says where and
`SRT_BACKUP_KEEP` (14) bounds how many days are kept. It is a convenience, not a substitute for
copying an export somewhere else: it lives on the same disk as the database it protects.

**A backup is versioned, and the pedal stream changed what a move costs in one.** `BACKUP_VERSION`
is 2: the sustain pedal travels as base64 chunks — 6.9 MB of records, about 9.2 MB once base64
encodes them, for the owner's 1.15 million moves, against **97.6 MB** that the same moves occupy as
`pedal_events` rows in a version-1 export, which was more than every note in the file put together.
A version-1 document still imports: its `pedal_events` rows are re-encoded into the stream on the
way in, and the local test fixture is exactly such a document, so that path is exercised on every
run.

**That first start after the pedal change rewrote data, and it needs room.** The conversion
replaces 1,151,770 rows with packed chunks inside one transaction, then runs a single `VACUUM`,
because SQLite leaves the dropped table's pages on a freelist instead of shrinking the file. The
vacuum needs free space equal to the database, so take the backup the installer writes anyway and
check `df` on the notebook first; on the owner's 188 MB file it takes seconds. If the disk cannot
hold it the app still starts and prints `run VACUUM by hand when there is free space` to the
journal — `journalctl -u piano-ecosystem | grep -i vacuum` — and the file keeps its old footprint
until someone does.

Both routes are **streamed**: the server writes the document a row at a time rather than holding it
in memory, so a backup costs about one row of memory however large the library grows. A run in
progress appears as `piano-ecosystem-<date>.json.part` and is renamed into place when it finishes —
a `.part` file left behind is an interrupted run, and is safe to delete.

A useful habit: the JSON export is small (no audio), so it can go somewhere
versioned or synced. The recordings are the heavy part and almost never change;
copy `media/` with `rsync -a` and it will only move new files.

## Restoring, and moving to a new machine

On the new machine:

```bash
# 1. code and build as above
# 2. database
cp ~/backups/piano-ecosystem/piano.db ~/.local/share/piano-ecosystem/
# 3. recordings
rsync -a ~/backups/piano-ecosystem/media/ ~/.local/share/piano-ecosystem/media/
# 4. start it, and check the counts
curl -s http://localhost:8000/api/health
```

Or restore from a JSON document in the browser: **Log → Export & backup →**
choose the file → *Add what is missing* (never deletes local rows) or *Replace
everything* (empties every table first; two clicks, on purpose). The media rows
travel in the document, so after importing, copy `media/` and every recording
becomes playable again — until then they read as *pending*, not *missing*, which
is the difference between "not copied yet" and "lost".

Migrating from the two older apps is separate and one-time: **Repertoire →
Import from piano-progress** copies the library and recordings from the Rust
app's database, and the same button imports the standalone practice-logger's
practice history. Both are idempotent and never write the source, so they can be
re-run while you still use the old apps.

## Troubleshooting

| Symptom | Cause |
| --- | --- |
| "No MIDI device connected" | The page is not on `localhost`/HTTPS, or the piano is off/USB unplugged. MIDI works in Chrome, Edge and Opera; not Safari. |
| Capture shows "Not reaching the API — retrying" | The backend is down or on another port. Batches are held and resent; nothing is lost until the tab closes. |
| A recording reads *pending* | Its row came across but the file has not been copied. Import with copying on, or copy `media/`. |
| The waveform says the recording is too large to decode | Over 64 MB. It plays normally; only the picture is declined, because decoding expands the whole file into raw samples in the browser. |
| A sitting does not appear on the dashboard straight away | It appears when it closes: a segment boundary follows the passage's own pulse — a 2 s floor, 2.5× that pulse, a 30 s ceiling (`SRT_SEGMENT_*`) — while the sitting itself closes after five minutes of silence, or *at once* if the piano is switched off. If it never appears, check the capture tile's "last note" — a heartbeat that has gone quiet means the kiosk stopped capturing. |
| Playback comes out of the wrong thing | The device bar's *Playback* chooses between the piano itself (MIDI out), the sampled piano and the synthesiser. *Through the piano* appears only when an output is present and is chosen by device fingerprint, not by port order. |
| The synthesiser *and* the sampled piano are silent, but the piano plays | The machine's own audio, not the app. The device bar shows `audio ok` when the browser's audio context is running, which puts the problem below the browser: a machine with no sound card, or with no sound server running for that user (common on a server-class box), gives a context that runs happily and plays into nothing. Check `pactl info` and `aplay -l`, then use *Through the piano*, which needs no speakers at all. |
| Everything from the browser is silent, piano included | The site may be muted: right-click the tab → *Unmute site*. The kiosk profile remembers it across restarts, which is why it survives a reboot and looks like a broken app. |
| The sampled piano plays as the synthesiser | The device bar says *samples failed to load* when the sample set cannot be decoded — the files are there but unreadable. Re-install with `curl -s -X POST localhost:8000/api/audio/piano`; if it persists, the status payload names the directory to check. |
| No sound at all, and the audio pill says `suspended` | The browser may only start audio after a click. Click anywhere in the page — the pill should turn to `audio ok` — or press *Test* next to the instrument choice. |
| A note hangs on the piano after stopping | It should not: Stop sends note-off and then all-notes-off on every channel, twice. If one still hangs, the piano is holding a note the app never sent — press its own panic/reset, and note which note it was. |
| The matcher fills in a piece you did not play | It is marked *guessed* and one click from being corrected; "Not this" removes it. Loosening or tightening `SRT_AUTOTAG_MIN_MARGIN` (default 0.10) trades how often it writes a label unasked against how often that label is right. |
| Nothing is ever recognised | Fewer than two segments are tagged by hand, or every match is too close to call. Tag a few by hand — they are the reference — and the *Recognising what you played* panel will say which it is. |
| Two tabs open | Each tab captures; the same notes would be logged twice. Keep one. |
| Streak looks wrong after travelling | `local_date` is written from the browser's UTC offset *at the time of playing*, which is deliberate: it cannot be recovered later. |
