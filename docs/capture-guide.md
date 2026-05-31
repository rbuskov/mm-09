# TR-8 Reference Capture Guide

Everything you need to record off the **calibration target — a Roland TR-8** (the only
hardware available; Roland's ACB model of the 909, a 909 *proxy*, not a real unit) so the
harness can (a) build the sampled voices and (b) auto-fit the analog voices to the TR-8.
Drop the files into `references/<voice>/` following the naming convention below and fill in
`references/manifest.csv`; the fitter keys off the knob positions you log there, so
**logging the settings accurately matters more than hitting an exact clock position.**

> **Automate this with `tr8-capture`.** Because every relevant TR-8 parameter is a MIDI CC,
> the `tr8-capture` MCP server drives the box and records one-hit WAVs + manifest rows
> automatically — you wire it once and run the batch. This guide is still the source of
> truth for *what* to capture and *which knob values* go in the manifest; the tool just
> executes it (and logs the exact CCs it sent, which is more precise than a clock
> position). The manual protocol below remains valid if you'd rather capture by hand.
>
> **TR-8 vs 909 — read this once.** A TR-8 is not a 909. Two consequences run through this
> guide: (1) the **sampled voices have no authentic 6-bit ROM grit** — you capture the
> TR-8's ACB rendering, so the 6-bit/15 kHz integrity check is *report-only* (spec §6.1,
> calibration §6.6); (2) the **TR-8 adds TUNE/DECAY to voices the 909 lacked them on**, so
> those are now controls to capture and fit (rim, clap, snare-decay, independent cymbal
> decay, independent CH/OH hat tune). The TR-8's **COMP is neutralised and never modelled.**

Two tiers:

- **MANDATORY — sampled voices (Hi-Hat, Crash, Ride).** These are PCM playback in
  hardware, so the engine needs real captures; they cannot be synthesised (§6 of
  the spec). Without them there is no hi-hat/crash/ride at all.
- **RECOMMENDED — analog voices (Kick, Snare, Toms, Rim, Clap).** The engine can
  hit the spec's numeric targets without these (regime B), but captures are how
  you match a *particular* unit's timbre, decay slope, and per-hit variance
  (regime C). Record them if you have the unit in front of you — it's cheap.

---

## 1. Recording protocol (applies to every capture)

- **The TR-8 has NO individual per-voice output jacks** — only MAIN L/R, phones, and
  USB audio (plus one assignable pair). So **isolate by scheduling: trigger one voice at a
  time** with all others silent, and record the main out (or USB). `tr8-capture` does this
  automatically (it sends a single note, records, moves on). One voice per pass, zero bleed.
- **24-bit / 96 kHz**, clean transparent line-level A/D (or USB audio direct). The TR-8's
  output bandwidth is limited; 96 kHz is headroom that keeps pitch-up resampling clean.
- **No denoise, no noise reduction, no gating, no normalisation that touches the
  noise floor.** Capture the TR-8's raw output as-is. *(Note: unlike a real 909, a TR-8 has
  no authentic 6-bit quantisation grit to preserve — there's nothing to scrub, but the
  zero-input-processing rule still holds so the asset reflects the box, §6.1.)* A high-pass
  well below the audio band is the only acceptable filtering.
- **Conservative gain staging** — use converter headroom, never clip the
  transients.
- **Long silent tails** — let the full decay ring out; leave ~1–2 s of silence after the
  sound. The harness needs the whole tail to fit decay constants.
- **One hit per file.** If you record a long take, slice it into one-hit files
  named per the convention.
- **Round-robins** — where a set asks for 6–8 hits, play them as *separate* hits
  (not copies). The TR-8's ACB model *does* render hit-to-hit variation, so genuine
  repeats differ — that variation is what keeps repeated steps from sounding
  machine-gunned (§6.2). (Confirm per firmware with the tool's round-robin probe.)
- **Document the unit** in the manifest `notes`: that it's a **TR-8**, its **firmware
  version**, and that COMP was neutralised. This is a 909 *proxy*; the fit inherits its
  ACB character, not a real 909's.

---

## 2. Knob-position notation

TR-8 knobs are continuous (no detents) and are all **MIDI-addressable as CCs**, which is
how `tr8-capture` sets them precisely. Use clock-position tokens in the manifest; the tool
maps them to CC values:

| Token | Position | Approx. | MIDI CC value |
|---|---|---|---|
| `min` | fully counter-clockwise | 0% | 0 |
| `9` | 9 o'clock | ~25% | ~32 |
| `12` | 12 o'clock (centre) | ~50% | 64 |
| `3` | 3 o'clock | ~75% | ~95 |
| `max` | fully clockwise | 100% | 127 |

Per-voice CCs (TR-8, MIDI ch 10): BD TUNE 20 / ATTACK 21 / COMP 22 / DECAY 23 / LEVEL 24;
SD TUNE 25 / SNAPPY 26 / COMP 27 / DECAY 28 / LEVEL 29; toms LT 46–48, MT 49–51, HT 52–54;
RS(rim) 55–57; HC(clap) 58–60; CH 61–63; OH 80–82; crash 83–85; ride 86–88
(TUNE/DECAY/LEVEL each). **COMP (CC 22, 27) is always neutralised and never modelled.**
Map manifest columns to CCs by *measured function* where a name is ambiguous (the tool's
per-parameter probe sweeps a CC and reports which feature moves), not by label alone.

**Accent.** Accent is global on the 909/TR-8 (a per-step property scaled by the global
ACCENT level, CC 71). In the manifest, `accent = off` means the step is programmed without
accent; `accent = on` means programmed with accent and the global ACCENT at **3 o'clock**
(~75%) unless you note otherwise.

**Hi-hat note.** Unlike the real 909 (no hat tune/decay panel controls), the **TR-8 exposes
TUNE, DECAY, and LEVEL independently for CH and OH**. Capture the **open** hat as the shared
source at a known tune (`12`) and longest decay; the engine resamples it per-hat for the
independent CH/OH tune and re-envelopes for the independent CH/OH decay (spec §6.3/§6.4).

---

## 3. Directory layout, naming, and the manifest

```
references/
  manifest.csv
  hat_open/      hat_open_center_01.wav ... _08.wav
  hat_closed/    hat_closed_center_01.wav ...
  crash/         crash_center_01.wav ... ; crash_tmin_01.wav ; crash_tmax_01.wav
  ride/          ...
  kick/          kick_base_01.wav ... ; kick_tune_min_01.wav ...
  snare/  tom_low/  tom_mid/  tom_high/  rim/  clap/
```

Naming: `references/<voice>/<set_id>_<NN>.wav`, with `NN` running `01..hits`.

`manifest.csv` has one row per **set** (the harness expands the `hits` count):

```
set_id, voice, role, hits, tune, attack, decay, tone, snappy, level, accent, notes
```

`role` is one of:

- `ship_asset` — sampled playback source (resampled / dried+re-enveloped at runtime).
- `fit` — drives regime-C parameter fitting for an analog voice (auto-fires when present).
- `validate` — reference-only checks (null tests, resampler validation, accent A/B); not shipped.

Empty cells mean the knob doesn't exist for that voice. A pre-filled template ships
as `references/manifest.csv` — edit the knob values to match what you actually set.

---

## 4. MANDATORY — sampled voices

### 4.1 Hi-Hat (one captured source feeds both CH and OH)

| set_id | role | hits | knobs | purpose |
|---|---|---|---|---|
| `hat_open_center` | `ship_asset` | 6–8 | OPEN level `3`, DECAY `max`, **full tail** | the single playback source for *both* hats; the engine dries it out and re-imposes CH/OH decays (§6.3) |
| `hat_closed_center` | `validate` | 6–8 | CLOSED level `3` | reference only — confirms the re-enveloped closed hat matches a real closed hit (§6.3). Not shipped unless you choose to ship a dedicated CH instead of reconstructing it. |

Capture the **open** hat at its longest natural decay (it has the longest tail);
that's why it's the source. Make the 6–8 hits genuine round-robins.

### 4.2 Crash

| set_id | role | hits | knobs | purpose |
|---|---|---|---|---|
| `crash_center` | `ship_asset` | 6–8 | TUNE `12`, DECAY `12`, LEVEL `3`, **full natural length** | playback asset; tune is plain varispeed of this (§6.3) |
| `crash_tmin` | `validate` | 2–3 | TUNE `min`, DECAY `12`, LEVEL `3` | validate the resampler tune/pitch path (TR-8 decouples decay; §11.3) |
| `crash_tmax` | `validate` | 2–3 | TUNE `max`, DECAY `12`, LEVEL `3` | same, top of range |
| `crash_decay_min` | `validate` | 2–3 | TUNE `12`, DECAY `min`, LEVEL `3` | fit the **added independent DECAY** control vs the TR-8 (§6.3) |
| `crash_decay_max` | `validate` | 2–3 | TUNE `12`, DECAY `max`, LEVEL `3` | decay ceiling — decoupled from tune |

### 4.3 Ride

| set_id | role | hits | knobs | purpose |
|---|---|---|---|---|
| `ride_center` | `ship_asset` | 6–8 | TUNE `12`, DECAY `12`, LEVEL `3`, full length | playback asset |
| `ride_tmin` | `validate` | 2–3 | TUNE `min`, DECAY `12`, LEVEL `3` | resampler tune/pitch validation |
| `ride_tmax` | `validate` | 2–3 | TUNE `max`, DECAY `12`, LEVEL `3` | resampler validation |
| `ride_decay_min` | `validate` | 2–3 | TUNE `12`, DECAY `min`, LEVEL `3` | fit the **added independent DECAY** control vs the TR-8 |
| `ride_decay_max` | `validate` | 2–3 | TUNE `12`, DECAY `max`, LEVEL `3` | decay ceiling — decoupled from tune |

### 4.4 Accent pairs (sampled)

One normal + one accented hit per sampled voice, same knobs, to characterise the
VCA's level-dependent drive — accent is then reproduced as gain + a touch of
saturation, not a separate sample bank (§6.4).

| set_id | role | hits | knobs | notes |
|---|---|---|---|---|
| `hat_open_accent` | `validate` | 2 | OPEN `3`, accent `on` | pair against `hat_open_center` |
| `crash_accent` | `validate` | 2 | TUNE `12`, LEVEL `3`, accent `on` | pair against `crash_center` |
| `ride_accent` | `validate` | 2 | TUNE `12`, LEVEL `3`, accent `on` | pair against `ride_center` |

**Minimum mandatory set:** the four `*_center` round-robin sets (open hat, crash,
ride) + the closed-hat reference. The `tmin/tmax` and accent sets are strongly
recommended for validation but the engine will run without them.

---

## 5. RECOMMENDED — analog voices (regime-C fitting)

For each `fit` set, capture **4–6 hits**: the fitter uses the median, and the
spread feeds the per-hit variance layer (§10). Knob columns not listed for a voice
don't exist on it.

### 5.1 Kick — knobs: TUNE, ATTACK, DECAY (LEVEL `12` throughout)

| set_id | hits | TUNE | ATTACK | DECAY | accent | what it fits |
|---|---|---|---|---|---|---|
| `kick_base` | 6 | 12 | 12 | 12 | off | baseline timbre + the punch contour |
| `kick_tune_min` | 6 | min | 12 | 12 | off | sweep-decay map **+** confirm base pitch is invariant |
| `kick_tune_9` | 4 | 9 | 12 | 12 | off | |
| `kick_tune_3` | 4 | 3 | 12 | 12 | off | |
| `kick_tune_max` | 6 | max | 12 | 12 | off | long end of sweep |
| `kick_decay_min` | 4 | 12 | 12 | min | off | body decay floor (~50 ms) |
| `kick_decay_max` | 4 | 12 | 12 | max | off | body decay ceiling (~1.5 s) |
| `kick_attack_min` | 4 | 12 | min | 12 | off | click level range |
| `kick_attack_max` | 4 | 12 | max | 12 | off | |
| `kick_accent` | 4 | 12 | 12 | 12 | on | brighter/punchier, not just louder |

The TUNE sweep is doing double duty: fitting how panel TUNE maps to *sweep decay*,
and proving (in the captures) that the *settled* fundamental doesn't move — the
single most important kick semantic.

**TR-8 note:** set **COMP to neutral** for every kick capture (it is not modelled). The
TR-8 BD also has COMP (CC 22) — leave it at no-effect. If the probe shows the TR-8's kick
TUNE moves base pitch rather than sweep length, capture it anyway but keep the 909 semantic
in the model and fit only the numbers (spec §4.1) — the base-pitch-invariant check stays.

### 5.2 Snare — knobs: TUNE, TONE\*, SNAPPY, DECAY (LEVEL `12`)

| set_id | hits | TUNE | TONE | SNAPPY | DECAY | accent | fits |
|---|---|---|---|---|---|---|---|
| `snare_base` | 6 | 12 | 12 | 12 | 12 | off | two-osc baseline + snappy balance |
| `snare_tune_min` | 6 | min | 12 | 12 | 12 | off | both oscillators tracking TUNE together |
| `snare_tune_max` | 6 | max | 12 | 12 | 12 | off | |
| `snare_tone_min` | 4 | 12 | min | 12 | 12 | off | drum↔snappy balance — **TONE not on TR-8\*** |
| `snare_tone_max` | 4 | 12 | max | 12 | 12 | off | **not capturable on TR-8\*** |
| `snare_snappy_min` | 4 | 12 | 12 | min | 12 | off | noise level/decay |
| `snare_snappy_max` | 4 | 12 | 12 | max | 12 | off | |
| `snare_decay_min` | 4 | 12 | 12 | 12 | min | off | **added** snare DECAY (TR-8) floor |
| `snare_decay_max` | 4 | 12 | 12 | 12 | max | off | **added** snare DECAY ceiling |
| `snare_accent` | 4 | 12 | 12 | 12 | 12 | on | accent-gated HP snappy (brighter) |

\* The TR-8 SD is TUNE/SNAPPY/COMP/DECAY/LEVEL — **it has no TONE control** and adds COMP
(not modelled) and DECAY (added, captured above). So the `snare_tone_*` sets **cannot be
set on the TR-8**: leave TONE at its regime-B value and skip those captures, *unless* the
per-parameter probe finds a TR-8 control (likely SNAPPY) that measurably moves the
drum↔snappy balance — then capture that control's sweep in its place (spec §4.2,
calibration §6.2). Neutralise COMP throughout.

### 5.3 Toms — Low / Mid / High — knobs: TUNE, DECAY (LEVEL `12`)

Capture the same matrix for **each** tom (`tom_low`, `tom_mid`, `tom_high`):

| set_id (per tom) | hits | TUNE | DECAY | accent | fits |
|---|---|---|---|---|---|
| `<tom>_base` | 6 | 12 | 12 | off | fundamental + within-tom partial ratios + the VCO-1 morph |
| `<tom>_tune_min` | 4 | min | 12 | off | base-pitch tracking |
| `<tom>_tune_max` | 4 | max | 12 | off | |
| `<tom>_decay_min` | 4 | 12 | min | off | decay range |
| `<tom>_decay_max` | 4 | 12 | max | off | |
| `<tom>_accent` | 4 | 12 | 12 | on | accent |

### 5.4 Rim Shot — knobs: TUNE, DECAY, LEVEL (added per TR-8)

The original 909 rim is LEVEL-only; the TR-8 adds TUNE (CC 55) and DECAY (CC 56), so the
emulation has them and they're fit here.

| set_id | hits | TUNE | DECAY | LEVEL | accent | fits |
|---|---|---|---|---|---|---|
| `rim_base` | 8 | 12 | 12 | 12 | off | the three resonator freqs/Qs **+ the 5% tolerance spread** (§10) — capture extra hits here, this is the most unit-variable voice |
| `rim_tune_min` | 4 | min | 12 | 12 | off | TUNE scales resonator centres together (low end) |
| `rim_tune_max` | 4 | max | 12 | 12 | off | TUNE high end |
| `rim_decay_min` | 4 | 12 | min | 12 | off | VCA decay floor |
| `rim_decay_max` | 4 | 12 | max | 12 | off | VCA decay ceiling |
| `rim_accent` | 4 | 12 | 12 | 12 | on | accent drive |

### 5.5 Hand Clap — knobs: TUNE, DECAY, LEVEL (added per TR-8)

The original 909 clap is LEVEL-only; the TR-8 adds TUNE (CC 58) and DECAY (CC 59).

| set_id | hits | TUNE | DECAY | LEVEL | accent | fits |
|---|---|---|---|---|---|---|
| `clap_base` | 8 | 12 | 12 | 12 | off | the four-stage burst envelope (count + 8–10 ms spacing) and the background path |
| `clap_tune_min` | 4 | min | 12 | 12 | off | bandpass-noise centre (low) |
| `clap_tune_max` | 4 | max | 12 | 12 | off | bandpass centre (high) |
| `clap_decay_min` | 4 | 12 | min | 12 | off | burst/background decay floor |
| `clap_decay_max` | 4 | 12 | max | 12 | off | decay ceiling (burst count/spacing unchanged) |
| `clap_accent` | 4 | 12 | 12 | 12 | on | accent |

---

## 6. File-count summary

| Tier | Voice | Sets | Approx. files |
|---|---|---|---|
| Mandatory | Hi-Hat (open+closed) | 2 | 12–16 |
| Mandatory | Crash (center + 2 tune + 2 decay) | 5 | ~16–22 |
| Mandatory | Ride (center + 2 tune + 2 decay) | 5 | ~16–22 |
| Mandatory | Sampled accent pairs | 3 | 6 |
| **Mandatory subtotal** | | **15** | **~50–66** |
| Recommended | Kick | 10 | ~44 |
| Recommended | Snare (incl. DECAY; TONE sets skipped on TR-8) | 8–10 | ~36–44 |
| Recommended | Toms (×3) | 18 | ~78 |
| Recommended | Rim (incl. TUNE + DECAY) | 6 | ~28 |
| Recommended | Clap (incl. TUNE + DECAY) | 6 | ~28 |
| **Recommended subtotal** | | **48–50** | **~214–222** |

At 24/96, even the full ~280 one-hit files are a trivial footprint, and `tr8-capture`
records them unattended. The mandatory sampled captures are the ones you cannot skip; the
analog captures you can add incrementally — the fitter picks up whatever sets are present.

---

## 7. How the harness uses each role (recap)

- `ship_asset` → resampled (cymbals: enveloped one-shot; hat: dried texture +
  engine decay) at playback (§6.3–6.4).
- `fit` → regime-C parameter fitting; auto-fires when files appear, aligning the
  model to the knob values you logged in the manifest.
- `validate` → null tests, resampler tune↔decay checks, accent A/B (§11.3–11.5);
  never shipped.

> Reminder on the sampled voices: capture them *raw*. The engine adds no further
> filtering — whatever rolloff the TR-8 outputs is the asset. **Caveat:** a TR-8 is an ACB
> model, so there is **no authentic 909 6-bit ROM grit** to capture here (spec §6.1); the
> integrity check measures and reports that gap rather than asserting a 6-bit floor
> (calibration §6.6). Still, don't denoise or re-filter on the way in — that bakes a defect
> into the asset that no amount of DSP can recover.
