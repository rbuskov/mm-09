# tr8-capture

An MCP server that drives a **Roland TR-8** over USB-MIDI (channel 10) and records
its audio into one-hit WAV reference captures plus a `manifest.csv` row — the
automated, host-side counterpart to a manual *regime-C acquisition* for the TR-909
emulation project. Output is byte-compatible with hand-made captures: `references/<voice>/<set_id>_NN.wav` + one manifest row per set.

It sits beside the existing `dsp-harness` server and exposes a typed-JSON tool
surface; the calling agent branches on the **structure** of each result, never on
scraped prose.

---

## ⚠️ Read this first — the TR-8 is not a 909 (design §0)

The TR-8 is an **ACB model**, not the original analog/ROM hardware. That changes
what a capture means, and the server encodes these divergences as warnings rather
than silently pretending otherwise:

1. **No 6-bit ROM grit.** Sampled voices (hat, crash, ride) carry the TR-8's ACB
   rendering, *not* authentic 909 ROM character. `verify_capture_integrity` is
   therefore **report-only** — it quantifies the gap from 6-bit, it never asserts.
2. **The TR-8 adds TUNE/DECAY controls the 909 lacked** (snare decay, rim/clap
   tune+decay, decoupled cymbal decay, per-hat tune+decay). These are *captured
   and fit*, not pinned to a 909 oracle. The server warns whenever an added
   control is in play.
3. **Snare has no TONE CC.** Probe by **function**: the SNAPPY control moves the
   drum↔snappy band balance and stands in for the missing TONE. `probe_param`
   detects this and tells you which CC to re-route.
4. **Round-robin may be weak.** ACB can render near-identical hits; the engine's
   synthetic per-hit variance has to carry the "alive" quality. `probe_roundrobin`
   reports the real verdict.
5. **COMP is neutralized, never modelled.** Captures are taken with the voice
   compressors off; you get a reminder each time.
6. **No per-voice outputs.** Voices are isolated by **scheduling** one hit at a
   time, not by separate jacks.

If you only remember one thing: **simulated captures are never shippable**, and
the server flags every one of them (`.SIMULATED` sidecar + a warning on every
result).

---

## Install

```bash
# core (analysis + MCP, simulation works with just these)
pip install -r requirements.txt
# or, editable with the hardware extras for REAL captures:
pip install -e ".[hardware]"
```

Core deps: `mcp`, `numpy`, `scipy`, `soundfile`.
Hardware deps (real captures only): `mido`, `python-rtmidi`, `sounddevice`
(the latter needs PortAudio on the host).

---

## Wiring the hardware (once)

1. **MIDI:** connect the TR-8 over USB. It listens on **channel 10**. Confirm it
   appears in `list_devices()` under `midi_outs`.
2. **Audio:** route the TR-8's USB audio (or its main outs through your interface)
   to an input that shows up under `audio_ins`. Capture at **24-bit / 96 kHz** with
   **zero processing** — no EQ, no compression, no noise reduction, no normalize.
3. **Tap point (open question §8):** confirm whether the USB-audio stream is
   **pre- or post-master-FX**, and how many channels it carries, *before* you
   trust a capture. `list_devices()` reminds you of this.
4. Run `calibrate_input_level()` and set interface gain so the hottest voice
   (accented kick) peaks around **−6 to −12 dBFS** — never clipping.

No TR-8 to hand? Run everything against the simulation backend
(`init_session(simulate=true)`) to exercise the full logic. The synthesized audio
is deliberately *not* a convincing TR-8 — it exists to validate control flow, not
to be shipped.

---

## Workflow

Probe **once** to learn this unit's behavior, then capture in bulk from a manifest.

```text
list_devices                      # find the TR-8 MIDI out + audio in
init_session(references_dir=…)    # open MIDI + audio, start a session
measure_latency                   # MIDI→audio offset, for window sizing
calibrate_input_level             # set interface gain (real path only)
probe_accent                      # is accent brighter/grittier, or only louder?
probe_param(voice, cc)            # which feature does a CC actually move?
probe_roundrobin(voice)           # do hits genuinely differ?
# …then drive the bulk capture:
run_manifest(manifest_path)       # capture_set every row, write a JSON report
verify_capture_integrity(wav)     # report HF rolloff + quant floor (never asserts)
close_session
```

`capture_set` is the workhorse and runs the full state machine (design §5):
neutralize all FX/comp → set the voice's params → settle → auto-size the capture
window → record N genuine round-robin hits → slice → write WAVs → measure
(peak, decay, RR verdict, HF corner, floor) → upsert the manifest row with the
**exact CCs sent** echoed into the notes.

A manifest row / `capture_set` input looks like:

```text
set_id, voice, role, hits, tune, attack, decay, tone, snappy, level, accent, notes
```

`role` is one of `ship_asset`, `fit`, `validate`. Empty knob columns are left at
neutral defaults; sampled voices default LEVEL to token `3`, analog voices to `12`.

---

## Tool surface (design §4)

| Tool | Purpose |
|---|---|
| `list_devices` | Enumerate MIDI outs / audio ins (+ tap-point reminder). |
| `init_session` | Open MIDI+audio; `simulate=true` for a hardware-free run. |
| `neutralize` | Zero delay/reverb/scatter/shuffle/ext-in and voice comps. |
| `set_voice_params` | Send a voice's TUNE/ATTACK/DECAY/TONE/SNAPPY/LEVEL + accent. |
| `trigger` | Fire a voice N times (for manual checks). |
| `capture_set` | Full capture state machine for one manifest row. |
| `run_manifest` | Iterate a manifest (optional substring filter) → capture each. |
| `measure_latency` | MIDI→audio latency in ms. |
| `calibrate_input_level` | Advise interface gain from the hottest voice. |
| `probe_accent` | Velocity vs ACCENT CC: brighter/grittier or only louder? |
| `probe_param` | Sweep one CC; report which measured feature moves. |
| `probe_roundrobin` | Confirm hit-to-hit variation. |
| `verify_capture_integrity` | Report-only HF + quantization gap from 6-bit. |
| `close_session` | Close MIDI + audio. |

Every result is JSON with a `warnings` list. Divergences from §0, simulation, and
clipping all surface there.

---

## Registering the MCP server

Run it over stdio:

```bash
python -m tr8_capture        # or: tr8-capture  (console entry point)
```

Register it next to `dsp-harness` in your MCP client config, e.g.:

```json
{
  "mcpServers": {
    "tr8-capture": {
      "command": "python",
      "args": ["-m", "tr8_capture"]
    }
  }
}
```

---

## Layout

```text
tr8_capture/
  maps.py       voice→CC / note / token tables, neutralization set, added-control list
  analysis.py   numpy/scipy feature extractors (decay τ, fundamental, centroid, HF, RR, …)
  backends.py   real (mido / sounddevice) + simulation MIDI/audio backends
  manifest.py   read / normalize / upsert manifest.csv rows
  session.py    stateful capture core (the §5 state machine + probes)
  server.py     FastMCP tool surface (§4)
```
