# `tr8-capture` — MCP server for automated hardware capture (TR-8 target)

A host-side MCP server that drives a **Roland TR-8** over MIDI and records its audio
output, producing one-hit WAV files and manifest rows that are **byte-for-byte
indistinguishable from a manual capture** per `capture-guide.md`. Because the output
lands in `references/<voice>/` with a correct `manifest.csv` row, the existing
regime-C fitter and `ship_asset` loader pick it up unchanged — no engine code knows or
cares that a robot recorded it.

It sits beside the `dsp-harness` server (architecture.md §"Build & tooling"): `dsp-harness`
closes the *render→analyse→adjust* loop; `tr8-capture` closes the *acquire the oracle*
loop. Together they make regime C autonomous after the cables are wired once.

---

## 0. The thing you must decide before any of this is worth building

**A TR-8 is not a TR-909.** The TR-8's 909 kit is Roland's *ACB (Analog Circuit
Behavior) model* of the 909 — itself a digital emulation. Calibrating your emulation
against it means fitting one model to another model, not to "a specific real unit" the
way the spec and calibration docs assume (spec §11, calibration §0 regime C). That is a
legitimate choice — it's the hardware you have, and the TR-8's 909 voices are well
regarded — but it has concrete consequences you should accept deliberately, not by
default:

1. **The mandatory sampled voices lose their entire rationale.** `capture-guide.md` §4
   and spec §6.1–6.2 make hi-hat/crash/ride mandatory *because* a real 909 plays back
   6-bit companded ROM through a ~15 kHz reconstruction filter, and "the 6-bit
   quantization grit, the DAC nonlinearity, and the output filtering are already baked
   into the recording." **None of that is true of a TR-8 capture** — you'll capture
   Roland's ACB rendering, which has neither the 6-bit floor nor the authentic ROM. The
   capture-integrity check (calibration §6.6 / spec §11.4: "assert ~15 kHz rolloff and
   6-bit quantisation floor") will *not* pass against TR-8 audio, and shouldn't — there's
   nothing to assert. You still get a working hi-hat/crash/ride (unblocking the engine),
   but it's a TR-8-flavoured one. The product would sound like a TR-8's 909, not a 909.

2. **The TR-8 changed several control *semantics*, and the project has decided to adopt
   the TR-8's control surface (spec §1/§9): every voice gains the TUNE/DECAY the TR-8
   exposes, while the DSP stays 909-circuit-based.** What this tool must do per case:
   - **Cymbals have an independent `DECAY` CC** (CC84 crash, CC87 ride). On a real 909
     the cymbal envelope length is *address-DAC coupled to tune* with **no decay control**
     (spec §6.3). The emulation now **adds an independent DECAY control** (decoupled from
     tune, layered on the varispeed) — so this CC is **captured and fit**, not pinned:
     sweep it (`crash_decay_min/max`, `ride_decay_min/max`) while TUNE is held, and sweep
     TUNE while DECAY is held, so the fit sees both axes independently. The old "prove
     varispeed couples tune→decay" oracle becomes a *neutral-decay* check only (calibration
     §6.6); the tune captures (`tmin/tmax`) now validate the **pitch** path.
   - **CH and OH have independent `TUNE`/`DECAY`/`LEVEL`** (CC61/62/63, CC80/81/82). On a
     909 the hat is **one shared source**, CH/OH differing only by decay (spec §6.3). The
     emulation keeps the shared-source pipeline but **adds independent CH/OH TUNE**
     (resample the one dry texture at per-hat rates). Capture the long open-hat source as
     before; the `hat_closed_center` *validate* set compares against the TR-8's
     separately-modeled CH, so expect more divergence than against a 909.
   - **Rim and clap expose `TUNE`+`DECAY`** (CC55/56, CC58/59). The 909 rim/clap are
     `LEVEL`-only (spec §4.4–4.5); the emulation now **adds these controls** and the
     manifest has columns for them, so they are **captured and fit** (`rim_tune_*`,
     `rim_decay_*`, `clap_tune_*`, `clap_decay_*`) — no longer pinned-and-ignored.
   - **Per-voice `COMP` on BD and SD** (CC22, CC27) is **deliberately not modelled** in the
     emulation (spec §9). It is neutralized at capture and never fit. **Global FX** (delay,
     reverb, scatter, shuffle, external-in) are likewise neutralized so they never bake
     coloration into a reference.

3. **The snare `TONE` axis has no dedicated TR-8 CC — but confirm by measurement, not by
   the missing label.** The 909 snare has TUNE/TONE/SNAPPY (spec §4.2); the TR-8 SD map is
   TUNE(25)/SNAPPY(26)/COMP(27)/DECAY(28)/LEVEL(29) — no CC *named* TONE. A missing label
   is not proof the *function* is absent (it may be fixed, or folded into SNAPPY), so run
   `probe_param` across the SD CCs and measure the drum↔snappy spectral balance: if SNAPPY
   (or another CC) moves that balance the way 909 TONE does, capture *that* sweep in place
   of `snare_tone_*`. If nothing moves it, TONE is fixed on this box and `snare_tone_min/max`
   fall back to regime B (spec numbers) only. Meanwhile the TR-8's **DECAY(28) is a real
   added control** and *is* captured (`snare_decay_*`); COMP(27) is neutralized, not modelled.

4. **Round-robin variation may be weak or absent.** Capture-guide §1 wants 6–8 *genuine*
   round-robins because real hits differ (clock jitter + analog VCA variance), and
   calibration §6.6 asserts "pairwise cross-correlation below 1, above a floor." A digital
   ACB voice may render near-identical hits, failing the "< 1.0" side. If so, the engine's
   synthetic per-hit variance (spec §10) has to carry the "alive" quality entirely — which
   is fine, but you want to *know*, so the tool measures it (`probe_roundrobin`).

5. **No individual outputs.** The original TR-8 (unlike the TR-8S you noted you don't
   have) has only MAIN OUT L/R + phones — there are no per-voice jacks, yet capture-guide
   §1/§6.2 are emphatic: "individual per-voice output jacks… never capture from the main
   mix." The workaround is clean: **isolate by scheduling.** Trigger exactly one voice,
   let it ring out fully, then the next. Nothing else is sounding, so the main bus carries
   only that voice — zero bleed. The remaining concern is *master-bus coloration*, which
   on a TR-8 with all FX/comp neutralized is minimal. See §2 for an even cleaner path via
   USB audio.

**None of this is fatal.** It makes your oracle "a pristine, perfectly repeatable TR-8
909 kit" instead of "a real 909," and it disqualifies a few specific sets/validations.
The tool below is built to (a) get the maximum honest value out of the TR-8 and (b)
*report* every place the TR-8 diverges from the docs' assumptions, so you never silently
treat a TR-8 artifact as 909 ground truth (calibration §0's core warning).

---

## 1. Physical / logical setup

- **MIDI:** the TR-8 is class-compliant USB-MIDI — the host opens its port directly, no
  interface needed. All control is CC + Note-On on **channel 10** (chart default).
- **Audio — two options:**
  - **(Recommended) USB audio.** The TR-8 presents itself as a USB audio device; capture
    its stream digitally — no A/D, no analog gain staging, no interface coloration, native
    device rate. *Probe the channel count first* (`list_devices`): if it exposes the mix
    only, you still isolate by scheduling; confirm whether the stream is pre- or
    post-master-FX (it should be post, so neutralization in §3 still matters).
  - **(Fallback) Analog MAIN OUT → audio interface line-in**, 24-bit, per capture-guide
    §6.2. Use this if the USB stream is unsuitable (e.g. carries FX you can't bypass).
- **Sample rate.** Capture at **24/96** per the guide for clean downstream resampling,
  but note the TR-8 is a ~48 kHz-class device (verify): 96 kHz is headroom, not extra
  bandwidth — don't expect content above the box's internal limit. Honour the guide's
  "no denoise / no NR / no normalisation that touches the noise floor / long silent tails"
  rules: the server applies **zero** input processing.

---

## 2. Machine neutralization (the "known clean state")

Run before every capture batch; idempotent. Sends a fixed CC set so nothing colours the
reference. Values assume CC=0 is the no-effect end — **verify the COMP and SCATTER
no-effect positions empirically** (see open questions §8).

| Purpose | CC | Set to |
|---|---|---|
| Delay level / time / feedback | 16 / 17 / 18 | 0 / 0 / 0 |
| Reverb level / gate / time | 91 / 90 / 89 | 0 / 0 / 0 |
| Scatter switch / depth / type | 70 / 69 / 68 | 0 / 0 / 0 |
| Shuffle | 9 | 0 |
| External-in level / sidechain | 12 / 13 | 0 / 0 |
| BD COMP / SD COMP | 22 / 27 | 0 (verify = bypass) |
| ACCENT (global depth) | 71 | per-set (see §5) |

Scatter especially must be off — it re-triggers/re-orders steps and would destroy
round-robin isolation.

---

## 3. Parameter & trigger mapping (from the chart)

**Knob token → CC value** (capture-guide §2 clock positions):

| Token | min | `9` | `12` | `3` | max |
|---|---|---|---|---|---|
| CC value | 0 | 32 | 64 | 95 | 127 |

The manifest also accepts normalized 0.0–1.0 (dev-ui-spec) → `round(value*127)`. With
MIDI you log the **exact CC** sent, which is *more* precise than a clock-position estimate
— capture-guide §intro already says logging the value you used matters more than hitting an
exact position, so this is strictly better.

**Note numbers (channel 10):** kick 36, snare 38, tom_low 43, tom_mid 47, tom_high 50,
rim 37, clap 39, CH 42, OH 46, crash 49, ride 51.

**Per-voice manifest-column → CC, with gaps called out:**

| Voice | TUNE | ATTACK | DECAY | TONE | SNAPPY | LEVEL | Neutralize / pin |
|---|---|---|---|---|---|---|---|
| kick | 20 | 21 | 23 | – | – | 24 | COMP 22→0 |
| snare | 25 | – | *28* | **none** | 26 | 29 | COMP 27→0 (not modelled); capture+fit DECAY 28 (added); TONE→probe |
| tom_low | 46 | – | 47 | – | – | 48 | – |
| tom_mid | 49 | – | 50 | – | – | 51 | – |
| tom_high | 52 | – | 53 | – | – | 54 | – |
| rim | *55* | – | *56* | – | – | 57 | capture+fit TUNE 55, DECAY 56 (added) |
| clap | *58* | – | *59* | – | – | 60 | capture+fit TUNE 58, DECAY 59 (added) |
| hat (OH) | *80* | – | *81* | – | – | 82 | OH DECAY→max for longest tail; TUNE captured (independent) |
| hat (CH) | *61* | – | *62* | – | – | 63 | (validate only; independent CH TUNE/DECAY) |
| crash | 83 | – | *84* | – | – | 85 | capture+fit DECAY 84 (added, decoupled — see §0) |
| ride | 86 | – | *87* | – | – | 88 | capture+fit DECAY 87 (added) |

*Italic* = a CC the TR-8 has that the **original 909 lacked**. The project adopts the
TR-8's control surface (spec §1/§9), so these are now **added controls — captured and
fit**, not pinned (the sole exception is COMP, which is neutralized and never modelled).
**bold none** = no dedicated CC; **probe by measured function** before concluding a set is
unmappable (snare TONE may be fixed or folded into SNAPPY — §0(3)).

**Accent.** capture-guide §2: `accent=on` ⇒ programmed-with-accent + global ACCENT at
~3 o'clock (~75% ⇒ CC71≈95). Over MIDI, per-hit accent is most likely **note velocity**
(chart shows velocity Note-On is received) — but whether velocity reproduces the 909
"brighter+punchier, not just louder" character, or merely scales level, is unknown on the
TR-8 and **must be probed** (`probe_accent`, §7). The tool encodes accent-off / accent-on
as (velocity, ACCENT-CC) pairs determined by that probe, not by assumption.

---

## 4. MCP tool surface (`tr8-capture` server)

Typed JSON in/out, same philosophy as `dsp-harness` (calibration §9): the agent branches
on structured results, never scrapes stdout.

```
list_devices()
  -> { midi_outs:[{id,name}], audio_ins:[{id,name,channels,default_rate}] }

init_session({ midi_out, audio_in, sample_rate=96000, bit_depth=24,
               midi_channel=10, references_dir })
  -> { session_id }

neutralize()                              # §2 clean-state CC dump
  -> { sent:[{cc,value}], notes:[...] }

set_voice_params({ voice, params:{TUNE?,ATTACK?,DECAY?,TONE?,SNAPPY?,LEVEL?}, accent })
  -> { sent:[{cc,value}], unmapped:[{param,reason}] }   # e.g. snare TONE -> unmapped

trigger({ voice, accent, count=1, interval_ms })        # fire note(s)
  -> { fired:[{note,velocity,t_ms}] }

capture_set({ manifest_row })             # the workhorse — see §5 state machine
  -> { set_id, files:[path...],
       measured:{ peak_dbfs, est_decay_s, rr_corr_matrix, hf_corner_hz, noise_floor_db },
       warnings:[...] }                   # warnings carry every §0 divergence it detects

run_manifest({ manifest_path, filter? })  # iterate rows -> capture_set each
  -> { report_path, sets:[{set_id,status,warnings}], unmappable_sets:[...] }

# --- probes: turn TR-8 unknowns into measured facts ---
measure_latency()        -> { midi_to_audio_ms }        # window sizing / null alignment
calibrate_input_level({voice}) -> { peak_dbfs, headroom_db, clipping:bool, advice }
probe_accent({voice})    -> { control:"velocity"|"accent_cc"|"both",
                              centroid_delta, thd_delta, rms_delta,
                              recommended:{velocity_off,velocity_on,accent_cc} }
probe_param({voice, cc}) -> { feature_moved:"fundamental"|"decay_tau"|"centroid"
                                            |"band_balance"|"level"|"none",
                              monotonic:bool, delta_summary }
                              # sweep ONE cc, report which measured feature it moves.
                              # Generalizes probe_accent: build the manifest-column -> CC
                              # map by MEASURED FUNCTION, not by label (a missing/matching
                              # name proves nothing). Resolves snare TONE (does SNAPPY move
                              # the drum/snappy band_balance?) and confirms each added
                              # TUNE/DECAY actually moves pitch/decay before fitting.
probe_roundrobin({voice}) -> { pairwise_corr:[[...]], verdict:"varies"|"near-identical" }
verify_capture_integrity({wav}) -> { hf_corner_hz, quant_floor_db, looks_scrubbed:bool }

close_session()
```

`verify_capture_integrity` deliberately **reports** rolloff/quantization rather than
asserting the 909 targets — against a TR-8 it tells you *how far* the asset is from
authentic 6-bit, which is exactly the §0(1) decision surfaced as a number.

---

## 5. `capture_set` state machine

```
input: one manifest row {set_id, voice, role, hits, tune, attack, decay, tone,
                         snappy, level, accent, notes}

1. neutralize()
2. set_voice_params(voice, row params)         # collect any unmapped -> warnings
   - sampled voices: LEVEL token from row (guide uses LEVEL `3` ≈ CC95);
     analog voices: LEVEL `12` ≈ CC64. OH: force DECAY=max for the long source.
3. settle delay (~150 ms) so param smoothers / COMP settle
4. window-size probe: fire ONE hit, measure decay to noise floor,
   set window = decay + guard (1–2 s tail per guide §1)
5. for NN in 1..hits:
     - trigger(voice, accent=row.accent, count=1)
     - record window  (no input processing; 24-bit)
     - onset-detect (energy threshold above measured noise floor)
     - slice with small pre-roll + the FULL tail
     - write references/<voice>/<set_id>_<NN>.wav
     - enforce inter-hit spacing >= window so tails never overlap / choke
6. measure: peak_dbfs (assert no clip), est_decay_s, pairwise RR correlation,
   hf_corner_hz, noise_floor_db
7. append/update the manifest row (echo the EXACT CCs sent in notes)
8. emit warnings for every §0 divergence detected (unmapped params, decoupled
   cymbal decay, near-identical RR, scrubbed-looking HF, etc.)
```

Long-tail voices (open hat, crash, ride) get large auto-sized windows from step 4 — no
hand-tuned timeouts. Round-robins are *genuine separate hits* (guide §1), never copies.

---

## 6. The autonomous loop this unlocks

```
human: wire USB-MIDI + audio once, run probes once
  │
  ▼
run_manifest  ──►  references/<voice>/*.wav  +  manifest.csv
  │                         │
  │                         ▼   (auto-fires, calibration §10)
  └────────►  dsp-harness: tune  ──►  render ──► features ──► compare(capture, render)
                                        ▲                          │
                                        └──────── adjust ──────────┘
```

The human input shrinks to "record once" (now: "run the batch once"). Regime A/B already
run unattended; this makes regime C's *acquisition* unattended too. The one human gate
(golden blessing, calibration §8) and the taste/legal sign-offs (calibration §10) are
unchanged.

---

## 7. Probes — resolve before trusting any capture

Run these once per session/firmware, in order; they convert the §0/§3 unknowns into
logged facts the capture loop relies on:

1. `measure_latency` — for window sizing and any future null alignment.
2. `calibrate_input_level` (analog path only) — fire the hottest voice (accented kick),
   set interface gain so transients sit ~-6…-12 dBFS, **fixed thereafter** so relative
   voice levels are preserved (guide §1 "conservative gain staging").
3. `probe_accent` — sweep velocity and ACCENT CC71 independently; measure centroid + THD +
   RMS deltas. Decide which control gives "brighter & grittier" vs only louder (spec
   §2.3, §11.5) and lock the accent-on/off encoding. If *neither* adds brightness, record
   that — it means the TR-8's accent is level-only and the engine's accent character is a
   pure regime-B target on this hardware.
4. `probe_param` — for each added/ambiguous control, sweep its CC and record which feature
   moves (pitch / decay_tau / centroid / band-balance / level). Build the manifest-column →
   CC map from this, **by measured function not by label**: confirm rim/clap/snare/cymbal
   TUNE and DECAY each move the intended feature monotonically before fitting them, and
   settle the snare-TONE question (does any SD CC move the drum↔snappy balance?). Skip or
   re-route any column whose CC doesn't move what its name claims.
5. `probe_roundrobin` — confirm whether RR hits actually differ (§0(4)).
6. `verify_capture_integrity` on a hat/crash capture — quantify the gap from authentic
   6-bit/15 kHz (§0(1)).

---

## 8. Open questions (verify, don't assume)

- **COMP / SCATTER no-effect CC value** — assumed 0; confirm against the panel.
- **USB audio channel count & FX tap point** — does the stream carry master FX? Is it
  stereo-only? Determines USB-vs-analog choice (§1).
- **Velocity → accent mapping** — resolved by `probe_accent`; do not ship captures until
  it's known.
- **TR-8 internal sample rate** — for the 96 kHz headroom note (§1).
- **Cymbal/hat decay coupling** — confirm via `probe_param` that the TR-8 decouples tune
  from decay (§0(2)). The emulation **adds an independent decay control to match**, so
  capture both axes (tune sweep at fixed decay, decay sweep at fixed tune) and reframe the
  909 coupling check to the *neutral-decay* case only (calibration §6.6) — don't drop it.

---

## 9. Dependencies & where it runs

Runs **host-side** on the machine wired to the TR-8 (like `dsp-harness`), not in any
sandbox. Python, reusing the analysis stack (numpy/scipy/soundfile) already mandated for
`analysis/` (calibration §2.2):

- MIDI: `mido` + `python-rtmidi`
- Audio I/O: `sounddevice` (PortAudio) for capture; `soundfile` to write 24-bit WAV
- Onset/slice/metrics: numpy/scipy (+ reuse `analysis/` extractors for decay τ, HF
  corner, correlation, peak/RMS)
- MCP: wrap as a server exposing the §4 tools

Keep capture (this server) and analysis in the same languages already in the repo so the
RR-correlation / integrity metrics here are the *same* code the calibration suite uses.
