# TR-909 Emulation — Audio Engine Specification

**Scope:** This document specifies the *audio engine* only — synthesis architecture, per-voice models, parameter ranges, and the DSP techniques required to get materially closer to a real Roland TR-909 than existing software (ER-99 et al.). It deliberately excludes platform, language, framework, sequencer, and UI. Numerical values are grounded in published circuit analyses (Network-909), the ROM extraction work of Colin Fraser, and corroborating sources; where a value is an estimate it is flagged as a **calibration target** to be tuned against measured recordings.

> ## Calibration target: Roland TR-8 (governing decision)
>
> No real TR-909 (or analog clone) is available. The **calibration oracle is a Roland
> TR-8** — Roland's *ACB (Analog Circuit Behavior)* digital model of the 909. It is a
> *proxy* for a 909, not a real unit; the explicit goal is "as close to a 909 as a TR-8
> allows." Three rules follow and apply throughout this document:
>
> 1. **The DSP model is 909-circuit-based** (Network-909 / Colin Fraser), unchanged. The
>    TR-8 is the *measurement reference*, not the architecture.
> 2. **The control surface follows the TR-8.** Every voice exposes the **TUNE** and
>    **DECAY** controls the TR-8 provides, *even where the original 909 had none* (rim,
>    clap, snare-decay, independent cymbal decay, independent CH/OH hat tune). The one
>    deliberate exclusion: the TR-8's per-voice **COMP** is **not implemented**.
> 3. **Where TR-8 control *semantics* diverge from the 909 circuit** (e.g. the kick's
>    TUNE meaning, the cymbals' tune↔decay coupling), **the 909 circuit governs the
>    model** and the TR-8 supplies *numbers* (fundamentals, decay ranges, spectra) within
>    that model — never the reverse. Every known TR-8↔909 divergence is flagged, never
>    silently treated as 909 ground truth.
>
> Practical consequence for fidelity: the TR-8 is itself a digital model with no real
> 6-bit ROM, so the sampled voices (§6) capture a TR-8 rendering — see §6.1 and §11.4 for
> what that changes. Controls added for TR-8 parity are marked "**(added; TR-8 parity)**"
> at each voice below.

---

## 1. Design goals and fidelity philosophy

The 909 is a **hybrid** instrument: seven analog voices (bass drum, snare, three toms, rim shot, and a noise-based hand clap) and three **6-bit PCM** voices (hi-hat shared closed/open, crash, ride). A convincing emulation must treat these two families with different techniques and must reproduce three things that off-the-shelf clones routinely miss:

1. **Correct waveform genesis.** The tonal voices are *triangle-core VCOs passed through a diode clipper to approximate a sine* — not a raw sine, and not a harmonic-adding waveshaper. The residual triangle character and the clipper's soft nonlinearity are part of the tone.
2. **Per-trigger phase reset.** Every analog VCO is *reset/synced on each trigger*. Continuous free-running oscillators (ER-99's approach) destroy the attack consistency and the phase-locked dual-oscillator beating in the snare and toms.
3. **Authentic control semantics.** On the real panel, the **kick's TUNE** knob sets the *pitch-envelope decay time* (sweep length), not the base oscillator frequency — the kick's base VCO pitch is fixed and not user-adjustable on the original. The **snare's TUNE**, by contrast, sets the *base frequency of its two oscillators* (they track together), exactly like the toms; the snare also has a short, fixed pitch transient that TUNE does **not** control. Getting the kick semantic wrong changes the entire feel of the instrument, and conflating the snare with the kick produces a snare whose TUNE alters sweep-decay instead of pitch.

**Fidelity tiers.** The spec defines a recommended baseline and an optional max-fidelity path:

- **Tier A — physically-informed behavioral DSP (baseline, recommended for all voices).** Each circuit *block* (VCO, clipper, envelope, VCA, filter) is modeled as a DSP element whose parameters are derived from the schematic and calibrated to measurements. Fast, stable, and — done carefully — indistinguishable from hardware in blind listening for most voices.
- **Tier B — circuit-level modeling (optional, for the blocks that matter most).** Wave Digital Filter (WDF) or state-space/nodal models of the strongly nonlinear or resonant subcircuits: the rim-shot **bridged-T resonators**, the **diode clippers**, and the **VCA distortion**. Recommended only where Tier A measurably diverges from hardware.

**Non-negotiable engine-wide requirements:** oversampling around all nonlinearities, per-trigger phase reset, DC blocking on every voice output, and a per-hit analog-variance layer (see §3.7 and §10).

---

## 2. Engine-wide architecture

### 2.1 Signal flow (per trigger)

```
trigger + accent/velocity
      │
      ▼
 [voice model] ── raw voice signal ──► [voice VCA/envelope] ──► [voice output HPF/LPF]
      │                                                                │
      └────────── per-hit variance (jitter, drift) ───────────────────┘
                                                                       ▼
                          ┌──────────────── per-voice direct outputs ──┘
                          ▼
                  [summing mixer w/ analog coloration] ──► [output amp + soft saturation] ──► main out
```

Every voice exposes both a **direct (pre-mix) output** and a contribution to the **main mix**, matching the 909's individual-output hardware and enabling external processing.

### 2.2 Sample rate and oversampling

- **Internal processing rate:** run the analog-voice models at an oversampled rate. **Recommended 8× the host rate** (e.g. 352.8/384 kHz) for voices containing hard resets and diode clippers (kick, snare, toms, rim); **4×** is acceptable for the clap (band-limited noise) and the PCM voices' resampler.
- **Anti-imaging/anti-aliasing:** polyphase FIR decimation back to host rate. The hard VCO reset and the clipper generate energy well above Nyquist; without oversampling this folds back as the metallic aliasing that betrays cheap emulations.
- **Sampled voices (hats/cymbals)** are captured from the **TR-8** at 24/96 (§6); whatever bandwidth and quantisation the TR-8 outputs is already baked into the recordings (an ACB rendering — **not** authentic 909 6-bit grit; §6.1), so only the **varispeed resampler** needs oversampling — no output LPF is applied in-engine.

### 2.3 Trigger, accent, and dynamics

- **Trigger:** an impulse that (a) resets/syncs oscillators, (b) launches all envelopes, (c) seeds the per-hit variance RNG.
- **Per-voice accent:** the hardware gates an **ACCENT** voltage into each voice's amplitude VCA (and, for the snare, into the snappy high-frequency content). Model accent as a multiplier on the amplitude-envelope peak **and** as a modulation of envelope/harmonic content — accent on the 909 is *not* a pure volume change; louder hits are also brighter and punchier because the VCAs are driven harder and distort more.
- **Total Accent:** a global per-step accent bus that scales all currently-triggered voices together. Implement as a master accent multiplier applied at trigger time.
- **Velocity:** map incoming velocity to the same accent path (continuous), even though the original only had a binary accent — this is a sanctioned extension (flag as "extended", see §9).

---

## 3. Shared DSP building blocks

These primitives are reused across the analog voices. Specify them once, instance them per voice.

### 3.1 Triangle-core VCO with hard reset

The 909 VCOs are integrator-comparator triangle oscillators (hysteresis comparator + integrator + switched discharge). In the snare and toms specifically this is built from CMOS inverters (CD4069) used as integrator/comparator stages with an unusual VDD/VSS bias that is itself part of the tuning behavior; the generic integrator-comparator abstraction is fine for Tier A, but Tier B models of those voices should follow the actual inverter-based topology. Model as a band-limited triangle generator with:

- **Base frequency** `f0` (per voice; see per-voice sections). Fixed and not user-exposed for the kick in authentic mode; **set by the panel TUNE control for the snare and toms** (see §1.3, §4.2, §4.3).
- **Pitch CV input** driven by the pitch envelope (§3.3).
- **Hard reset:** on trigger, force the integrator state (phase) to its start point. Implement reset with a **BLEP/BLAMP** correction or rely on oversampling+decimation to suppress the reset discontinuity's aliasing. The reset is what phase-locks paired oscillators (snare VCO-1/VCO-2, the three tom VCOs).
- **Triangle, not sine, at the core** — the sine shaping happens downstream in the clipper.

### 3.2 Diode-clipper waveshaper (triangle → quasi-sine)

A static nonlinearity that rounds the triangle toward a sine. Model as a smooth saturating transfer (e.g. a diode-pair `tanh`-like curve or an explicit Shockley-diode shaper in Tier B). Two distinct uses:

- **Static clip** (kick, snare, default tom voices): fixed shaping amount tuned so a triangle becomes a near-sine with a small residual 3rd/5th harmonic — that residual is audible 909 character, so do **not** over-smooth to a pure sine.
- **Dynamic clip** (tom VCO-1): the clipper hardness is *modulated by a trigger envelope*, morphing from harder clipping (squarer, brighter) at the attack to softer clipping (sine-like) as the note decays. This is a defining tom behavior and must be time-varying.

Run the clipper oversampled; it is the principal aliasing source.

### 3.3 Pitch (frequency) envelope generator

A fast-decaying envelope added to the VCO pitch CV, producing the downward sweep ("thump"). Characteristics:

- Shape: fast (near-instant) attack to a peak pitch offset, then decay back to `f0`.
- **The panel TUNE control = this envelope's decay time** for the **kick only** (authentic semantic). Range should span roughly a very short click-like sweep to a long, almost tom-like sweep. (The snare's TUNE sets base oscillator frequency, not this envelope's decay — see §1.3 and §4.2. The snare and toms still have their own short pitch transients via this generator, but with fixed, non-TUNE-controlled timing.)
- Depth (sweep amount) is fixed in authentic mode (a separate "Tune Depth" is an extended control, see §9).

### 3.4 Amplitude envelope generators

Two important non-trivial shapes:

- **The "punch" envelope (kick ENV-1).** Per Network-909 this envelope's contour "looks like a compressed drum sound" and is the source of the kick's punch — it is **not** a plain exponential AD. Model it as a fast attack to peak followed by a two-stage decay (an initial faster segment into a slower tail), or capture the contour directly from a measured kick and parameterize it. Do not substitute a single exponential.
- **Standard exponential AD** for VCA gain on toms/snare drum tone, with per-voice decay constants.

Envelopes must be **analog-shaped** (RC-style exponential charge/discharge), not linear ramps, and should pass through an anti-log/exponential taper where the hardware does (notably the PCM-voice VCAs, §6).

### 3.5 Noise generator

A single **common noise source** feeds kick, snare snappy, toms, and clap in the hardware. The hardware source is a **clocked binary (pseudorandom) noise generator**, not an analog Gaussian source — its binary amplitude distribution and fixed clock rate impose a specific spectral shaping that survives into the filtered result. Model one shared wideband noise generator per engine instance, then per-voice filtering. A uniform/Gaussian white source is an acceptable Tier A approximation, but for max fidelity match the generator's clock rate and bit-stream character rather than assuming ideal white noise. Important: because it is *shared*, simultaneous hits draw from a correlated source — reproduce this by sampling one stream rather than independent per-voice RNGs if exact-match fidelity is desired (second-order, but cheap to do right).

### 3.6 Bridged-T resonator

Used by the rim shot (and conceptually elsewhere). A bridged-T network is a resonant bandpass with a specific decay set by its Q. Implement as a high-Q biquad bandpass in Tier A, or a WDF of the actual RC network in Tier B. Decay time relates to Q by the network relationship `Q = sqrt(R1/R2) / (sqrt(C1/C2) + sqrt(C2/C1))` (Network-909). Because component tolerances dominate this voice, expose tolerance-driven variation (§10).

### 3.7 VCA with distortion

The 909 VCAs are not clean multipliers — published mod notes confirm they "distort the signal to some degree." Model each VCA as gain × a mild saturating nonlinearity whose drive scales with signal/accent level, so harder (accented) hits are audibly grittier. This is part of why 909 accents feel punchy rather than merely louder.

---

## 4. Analog tonal voices

### 4.1 Bass Drum

**Circuit basis (Network-909):** a single triangle VCO → diode clipper (→ quasi-sine), pitch-modulated by ENV-3, amplitude-shaped by the ENV-1 "compressed" punch envelope through an accent-controlled VCA; plus a separate **attack section** = a *pulse generator* (trigger shaped by a low-pass and a band-pass filter) **mixed with** low-pass-filtered noise, through its own VCA (ENV-2). Tonal + attack are summed at the output amp. The VCO is **reset every trigger** (C14 discharge).

**Synthesis model:**

- Tonal path: VCO (base pitch fixed, **calibration target ≈ 50–60 Hz** settling fundamental) → pitch envelope sweep → diode clipper → punch-envelope VCA.
- Attack path: trigger → shaped pulse (model the LPF+BPF as a short band-limited click transient, deterministic) **+** LPF-filtered noise burst → short-envelope VCA. **Do not** collapse this to a single white-noise burst (ER-99's error) — the deterministic pulse is what gives the beater a consistent tonal click.
- Sum tonal + attack → output level.

**Parameters (authentic):**

| Param | Meaning | Range (target) | Default |
|---|---|---|---|
| TUNE | **pitch-envelope decay time** (sweep length) | short click → long sweep (~5–80 ms) | mid |
| ATTACK | level of the attack/click section | 0 → full | ~40% |
| DECAY | body amplitude decay time | ~50 ms → ~1.5 s | ~300–500 ms |
| LEVEL | voice output gain | 0 → unity | — |
| ACCENT | accent depth into VCA | — | global |

**Notes / improvements over ER-99:** real triangle→sine clipper (not additive waveshaper); per-trigger phase reset; the two-stage "compressed" punch envelope instead of plain AD; deterministic pulse + noise attack instead of noise-only; TUNE correctly mapped to sweep time, base pitch fixed.

**TR-8 calibration note:** the TR-8 BD adds a **COMP** control — **not implemented here** (neutralised during capture). Calibrate the base pitch (50–60 Hz), the TUNE→sweep range, and the DECAY range to the TR-8 *within the 909 semantic* (TUNE = pitch-env decay, base pitch fixed). The TR-8's own TUNE behaviour must be probed: if it moves base pitch rather than sweep length, keep the 909 semantic in the model (rule 3 above) and fit only the numbers — the base-pitch-invariant-under-TUNE invariant still holds as a regime-A/B gate.

### 4.2 Snare Drum

**Circuit basis:** **Drum** = two triangle VCOs (VCO-1 low, VCO-2 higher), phase-locked by a shared reset so their initial waveforms align, each → diode clipper → VCA (ENV2/ENV3), with a short (~20 ms) pitch bend from ENV-1. The panel **TUNE sets the base frequency of both oscillators** (they track together off one tune voltage); the ~20 ms pitch bend is a separate, fixed transient whose timing TUNE does **not** set. **Snappy** = shared noise → low-pass filtered, then split into (a) a path through a VCA (ENV4) and (b) a high-pass-filtered path through its own VCA (ENV5). The **ACCENT-gated ENV5** sets the amount of high-frequency snappy content. Drum + snappy summed at output.

**Synthesis model:**

- Two reset-synced triangle VCOs (**calibration targets ≈ 175 Hz and ≈ 330 Hz**, both scaled together by TUNE), each clipped to quasi-sine, short fixed-timing pitch bend (~20 ms) applied to both via the CV generator.
- Snappy: one noise stream → LPF → split; branch A straight VCA; branch B HPF → VCA gated by accent. Sum the two snappy branches so the HP content "articulates" against the LP content.
- **TONE** balances the drum (oscillator) body against the snappy/spectral tilt; **SNAPPY** sets the noise/snappy level (and its decay character); accent brightens the snappy via ENV5.

**Parameters:** TUNE (base frequency of both oscillators), TONE (drum vs. body/snappy spectral balance), SNAPPY (noise amount/decay), **DECAY (added; TR-8 parity — scales the drum-body amplitude-envelope decay; the original 909 snare has no decay knob)**, LEVEL, ACCENT.

**TR-8 calibration note:** the TR-8 SD exposes TUNE/SNAPPY/COMP/DECAY/LEVEL — it **has no TONE control**, and adds **COMP** and **DECAY**. So: **COMP is not implemented**; **DECAY is added** (and is TR-8-calibratable); **TONE is retained** as a 909-circuit feature but is **not addressable on the TR-8**, so it cannot be fit in regime C — it falls back to regime B (spec numbers) / a single fixed point unless a probe finds a TR-8 control that moves the drum↔snappy balance (see calibration §6.2). TONE and the new DECAY are distinct axes: TONE tilts drum-body vs. snappy spectral balance, DECAY scales the body envelope length.

**Improvements over ER-99:** dual phase-locked VCOs with clippers (ER-99 used a single osc + notch); two-path snappy (LP + accent-gated HP) rather than a generic noise burst; correct short pitch bend.

### 4.3 Toms (Low / Mid / High)

**Circuit basis:** each tom built from **three triangle VCOs** + "tom noise" (a modified version of the common noise). All VCOs reset/synced on trigger; pitch-modulated by ENV-4 via the CV generator (manual TUNE = VR13). Each VCO → diode clipper → VCA with its own envelope. **VCO-1's clipper is dynamically controlled** (square→sine morph over the note). **ENV-2 (VCO-2) has adjustable decay** (DECAY control) so that after a few ms you hear predominantly one oscillator at longer decays. **Tom noise is mixed into the VCO-3 path** before its VCA for a more natural attack. Low/Mid/High differ only in VCO tunings.

**Synthesis model per tom:**

- Three reset-synced triangle VCOs per tom. The three toms differ only in tuning: the **per-tom fundamentals** are calibration targets of Low ≈ 80 Hz region, Mid ≈ 120 Hz, High ≈ 165 Hz — verify per voice against recordings. (These are the fundamentals of the Low/Mid/High toms, not the three oscillators *within* one tom; within a single tom the three VCOs sit at fixed frequency ratios — roughly 1 : 1.5 : 2.77 — around that tom's fundamental.)
- Pitch envelope (ENV-4) sweep, depth + manual TUNE offset.
- VCO-1 dynamic clipper morph (bright→mellow).
- VCO-3 path summed with filtered tom-noise pre-VCA for attack realism.
- VCO-2 VCA decay = the panel **DECAY** control.

**Parameters (authentic):** TUNE (base pitch offset — toms *do* have a real tune, as does the snare; only the kick's TUNE is a pitch-envelope-decay control with fixed base pitch), DECAY, LEVEL, ACCENT.

**Improvements over ER-99:** three oscillators with dynamic clipping and tom-noise attack, vs. ER-99's single/dual oscillator with a fixed offset and no noise attack.

### 4.4 Rim Shot

**Circuit basis:** the simplest voice — **three bridged-T bandpass resonators** pinged by the trigger, mixed, **diode-clipped**, through a VCA with a simple decay envelope, then a **high-pass filter** to remove unwanted lows. Resonant frequencies (Network-909): **f1 ≈ 220 Hz, f2 ≈ 500 Hz, f3 ≈ 1000 Hz**, high-Q. Frequencies depend on 5% components, so units vary noticeably.

**Synthesis model:** three high-Q bandpass resonators (Tier A biquads / Tier B WDF) excited by an impulse, summed → diode clip → short-decay VCA → HPF. Very short decay (tens of ms).

**Parameters:** LEVEL, **TUNE (added; TR-8 parity — scales the three bridged-T resonator centre frequencies together)**, **DECAY (added; TR-8 parity — scales the VCA decay-envelope time)**, ACCENT. (The original 909 rim is LEVEL-only; the per-resonator freqs/Qs remain internal, individually exposable as extended controls if desired.)

**Improvements over ER-99:** Tier B WDF option and explicit component-tolerance variation per hit/instance for the unit-to-unit character; correct diode clip + HPF stage.

### 4.5 Hand Clap

**Circuit basis (≈ TR-808 clap):** band-pass-filtered noise split into two parts. **Part 1** through a VCA driven by a **four-stage attack-decay envelope** — three rapid retriggered AD bursts (simulating multiple hands) followed by the fourth, longer decay producing the "reverb-like" tail. **Part 2** is a second noise path through a simple-envelope VCA producing the atmospheric background. Summed at output.

**Synthesis model:**

- One bandpass-filtered noise source (calibrate center/Q to the 909 clap spectrum).
- Multi-burst envelope: 3 short bursts at fixed spacing (**calibration target ≈ 8–10 ms** between bursts) + a longer final decay. The burst spacing and count are the perceptual signature — model them explicitly, not as a single delay/comb hack.
- Background path: same noise, slower single-decay envelope, summed in.

**Parameters:** LEVEL, **TUNE (added; TR-8 parity — shifts the bandpass-noise centre frequency)**, **DECAY (added; TR-8 parity — scales the burst/background envelope decay times together)**, ACCENT. (The original 909 clap is LEVEL-only; burst count/spacing remain extended controls, §9.)

**Improvements over ER-99:** the genuine four-stage retrigger envelope rather than an approximate delay/spread, and the separate background "reverb" path.

---

## 5. The noise voices' shared source

All four noise-using voices (kick attack, snare snappy, toms, clap) tap one common analog noise generator. Implement a single shared noise stream and derive each voice's noise by filtering taps of it. Maintain one RNG stream so coincident hits share correlated noise (matches hardware; subtle but real).

---

## 6. Sampled voices — Hi-Hat, Crash, Ride

**Design decision:** the hi-hat, crash, and ride are PCM playback in the hardware, so they are **samples in this engine too** — captured from the calibration target (a **TR-8**; §6.1, an ACB model, not a real 909). This is the simplest *and* the most faithful path for these three voices specifically, because their hardware parameter space is tiny (level, tune-as-varispeed, and hat decay) and contains no continuous timbral control to multisample across. Sampling them is therefore not a compromise the way it would be for the parametric analog voices (§4); it is what the hardware itself does.

This section specifies (a) what to capture and how, and (b) the DSP that wraps the captured samples to reproduce tune, decay, and the choke behavior.

### 6.1 Why sampling is correct here (and the licensing posture)

The original stores 6-bit *companded* data in ROM and restores the dynamic envelope with an analog VCA; the DAC output then passes a reconstruction low-pass stage (≈ 15 kHz corner). (Some analyses describe this as two cascaded filters and others as a single stage; verify the pole count against the schematic — it does not affect the capture strategy below, since the filtering is recorded as-is either way.) **When you record the unit's analog output, all of that character — the 6-bit quantization grit, the DAC nonlinearity, and the output filtering — is already baked into the recording.**

> **TR-8 caveat (calibration target).** The above holds for a *real 909*. Our capture source is a **TR-8**, whose hats/cymbals are ACB renderings with **no real 6-bit ROM, companding, or DAC stage** — so the authentic grit is *not* present to capture. Sampling is still the correct path (the engine cannot synthesise these voices, so they must be captured), and the capture is still "the genuine article" *for a TR-8*. But the integrity checks that assert a 6-bit floor and ~15 kHz rolloff (§11.4) will not pass against TR-8 audio and are downgraded to **report-only** there (calibration §6.6). This is the single biggest TR-8↔909 gap; accept it deliberately. That is the key reason to sample rather than ship or model the ROM: a high-resolution capture of the real output is sonically the genuine article, and a self-recorded unit is generally regarded as your own sound recording — commonly considered a lower-risk posture than redistributing Roland's ROM bits, though this is a legal characterization rather than settled fact and should be confirmed with counsel (the recording-vs-derivative question and trademark use both warrant review). Keep "Roland" / "TR-909" out of the product name; use the usual "not affiliated; trademarks belong to their owners" disclaimer.

### 6.2 Capture methodology

**Source — use the individual outputs.** Capture each voice from the 909's **separate per-voice output jacks**, not the main mix, so there is zero bleed and no master-bus coloration. One isolated voice per recording pass.

**Converter / chain.** Line-level into a clean, transparent A/D — the goal is to capture the 909's character, not a preamp's. **Record at 24-bit / 96 kHz.** Hardware bandwidth is only ~15 kHz, so 96 kHz is generous headroom that keeps downstream pitch-up resampling clean; 24-bit captures the 6-bit quantization floor faithfully. **Do not re-quantize to 6 bits and do not denoise** — the quantization noise floor is part of the sound; gating or NR scrubs the "crisp."

**Levels / environment.** Quiet environment, conservative gain staging (use converter headroom, never clip the transients), high-pass only well below the audband. Record long silent tails so the full decay and noise floor are intact.

**Round-robins (essential for the "alive" quality).** Real hats audibly differ hit-to-hit (playback-clock jitter + analog VCA variation). Capture **6–8 separate hits per voice** as round-robins; the engine cycles through them so repeated steps don't sound machine-gunned. (Synthetic per-hit jitter in §6.4 supplements this; it does not replace it.)

**What to capture, per voice:**

- **Open hi-hat:** 6–8 round-robin hits, recorded at the **longest decay setting** so the full tail is captured. This open-hat capture is the **single playback source for both hi-hats** — Closed and Open are both produced from it by re-enveloping (§6.3, §6.4).
- **Closed hi-hat (reference only):** 6–8 hits captured purely to **validate** that the re-enveloped closed hat (derived from the dried open-hat source) matches a real closed hit. These are *not* shipped as playback assets; if you prefer not to reconstruct CH and would rather ship a dedicated closed sample, treat that as a deliberate deviation from the §6.3 dried-source approach and note it.
- **Crash:** 6–8 round-robin hits, full natural length.
- **Ride:** 6–8 round-robin hits, full natural length.
- **Tune:** capture everything at the **default/center tune**; all other tunings are produced by digital resampling (§6.3). Optionally also capture each voice at min and max tune **as reference only**, to validate that the resampler matches the hardware's tune behavior — these reference captures are not shipped as playback assets.
- **Accent:** capture one normal and one accented hit per voice to characterize the VCA's level-dependent drive; accent is then reproduced as gain + a touch of saturation (§6.4) rather than as a separate sample bank.

### 6.3 Envelope handling — the one place hats and cymbals differ

This distinction determines how the captured sample is used and must be implemented correctly:

- **Crash / Ride — keep the captured envelope; tune = plain varispeed.** In hardware the cymbal envelope is generated from the ROM *address* (a second DAC on the address lines), so the envelope length always equals the sample length and **shrinks/stretches with tune automatically**. That means a straight **varispeed resample of the captured one-shot reproduces tune *and* its envelope-coupling correctly, for free** — faster playback both raises pitch and shortens the decay, exactly as the box does. So cymbals are stored *with* their natural envelope and simply resampled.

  **DECAY (added; TR-8 parity).** The original 909 has *no* cymbal decay control — decay is address-DAC-coupled to tune. The TR-8 exposes an **independent DECAY** per cymbal, so the engine adds one too, reconciled with the 909 model as a layered design: the varispeed coupling remains the foundation (rule 1/3, §1), and the DECAY control imposes an **additional decay envelope decoupled from tune** on top of the resampled one-shot. At the DECAY control's **neutral position the authentic 909 tune-coupled length is reproduced unchanged**; moving it shortens/lengthens independently of pitch, matching the TR-8. Calibrate the neutral-coupling against the resampler (regime B, 909-correct) and the control's range against the TR-8 (regime C).

- **Hi-hat — dry out the sample, re-apply our own decay.** The hat envelope is a separate decay-only RC circuit (not address-coupled), and closed/open are the **same source with different decay times**. So: take the long open-hat capture, **extract its amplitude envelope** (Hilbert/energy follower) and **divide it out** to recover the near-constant-amplitude "dry" hat texture — conceptually the companded ROM content the VCA originally shaped. Store that dry texture once, then **re-impose an engine-controlled decay envelope** (anti-log/exponential taper matching the hardware VCA curve) to produce both Closed (short decay) and Open (long decay) from the same source, with decay times user-adjustable. This makes the CH/OH decay knobs behave like the real VR21/VR23 trimmers and keeps CH and OH phase-consistent the way the shared-ROM hardware is.

  **Independent CH/OH TUNE (added; TR-8 parity).** The original 909 hat has no tune; the engine previously planned a single shared varispeed. The TR-8 exposes **independent CH TUNE and OH TUNE**, so the engine matches it: the one dry texture is resampled at **independent rates for CH and OH** at playback (cheap — they share the source but not the playback rate). The shared-source DSP is unchanged; only the playback varispeed is per-hat.

### 6.4 Playback DSP (wrapping the samples)

- **Tune:** high-quality (windowed-sinc / polyphase) **varispeed resampling**. Cymbals: resample the enveloped one-shot. Hat: resample the dry texture, then apply the decay envelope at the new rate.
- **Hi-hat decay + choke:** apply the CH/OH decay envelopes; a closed-hat trigger **chokes** any sounding open hat (and a new hat trigger chokes the previous) — a single mutual-exclusion group, matching the shared-ROM "can't be open and closed at once" hardware.
- **No re-applied output LPF.** The ~15 kHz reconstruction-filter rolloff is **already in the captured audio** — do not filter again, or you will double-darken. (This is the opposite of a synthesize-from-ROM approach, which *would* add the LPF.)
- **Level + accent:** output gain plus a mild level-dependent saturation emulating the VCA driven harder on accents (so accented cymbals are slightly grittier, not just louder).
- **Per-hit variance:** cycle round-robins; additionally add subtle per-hit micro-jitter to pitch / start-phase / amplitude (models the hardware's unstable playback clock). Keep it subtle — round-robins do most of the work.
- **Memory note:** four 24/96 mono captures × ~6–8 round-robins × a few seconds is trivial by modern standards; no need to compress. If footprint matters, store the dry hat texture once and derive CH/OH from it.

**Parameters:** Hi-Hat — CH LEVEL, OH LEVEL, CH DECAY, OH DECAY, **CH TUNE, OH TUNE (added; TR-8 parity — independent per-hat varispeed)**. Crash — LEVEL, TUNE, **DECAY (added; TR-8 parity — independent of tune)**. Ride — LEVEL, TUNE, **DECAY (added; TR-8 parity)**.

**Improvements over ER-99:** ER-99 used generic third-party cymbal samples with an ordinary envelope. This uses **self-captured samples of the TR-8 at 24/96** (preserving exactly what the TR-8 outputs — though, being an ACB model, *not* authentic 909 6-bit grit + analog filtering; §6.1), reproduces the **cymbal tune↔envelope coupling** via varispeed (with an added independent DECAY control, §6.3), derives **CH and OH from one dried source** (with independent CH/OH tune) and hardware-matched decay curves and a real **choke group**, avoids double-filtering, and stays **alive** through round-robins plus clock-jitter modeling.

---

## 7. Mixer and output stage

- **Per-voice direct outputs** plus the summed mix (mirrors the 909's individual outs).
- **Summing coloration:** the output mixer/amp adds slight nonlinearity and frequency shaping; model a gentle bus saturation and the output amp's bandwidth.
- **DC blocking** on each voice and on the master.
- **Optional output drive** (extended): a switchable soft-clip/saturation modeling the hot output the 909 is loved for.

---

## 8. Aliasing, stability, and numerical hygiene

- Oversample (4–8×) every nonlinear/reset-bearing block; decimate with a steep polyphase FIR.
- Use BLEP/BLAMP corrections on VCO resets if not relying purely on oversampling.
- Clamp envelope time-constants to avoid denormals; flush-to-zero on tails.
- Seed per-hit RNG deterministically from a global seed so sessions are reproducible when variance is dialed to zero.

---

## 9. Control sets: 909-authentic, TR-8-parity, and extended

The calibration target (TR-8, §1) drives the **standard control surface**: the emulation
exposes everything the TR-8 exposes per voice — *except* COMP — even where the 909 had
no such control. Three tiers:

- **909-authentic controls** — the hardware panel set with correct 909 semantics:
  kick TUNE = pitch-env decay (base pitch fixed); snare/tom TUNE = base oscillator
  frequency; snare TONE/SNAPPY; cymbal TUNE as varispeed (tune-couples decay at the
  decay control's neutral position).
- **TR-8-parity controls (standard, added)** — present because the TR-8 exposes them and
  it is our calibration reference, *not* on the original 909: **rim TUNE + DECAY**,
  **clap TUNE + DECAY**, **snare DECAY**, **independent crash/ride DECAY** (decoupled
  from tune), **independent CH/OH hat TUNE**. These are on by default and are
  regime-C-calibratable against the TR-8.
- **Extended controls** (clearly flagged, off by default) — beyond even the TR-8: true
  base-pitch tune for the **kick**, separate pitch-sweep depth (kick/snare), independent
  tom VCO detune, individual rim-resonator tuning, clap burst count/spacing, continuous
  velocity, and output drive. These mirror hardware modders (Colin Fraser) and clone
  modules (Tiptop BD909, Analogue Solutions BD99).

**Deliberately excluded:** the TR-8's per-voice **COMP** (BD/SD). It is a TR-8 addition
with no 909 counterpart; it is neutralised during capture and **not modelled**. The
TR-8's snare **TONE has no control** — the engine keeps a 909-circuit TONE, but it is not
TR-8-calibratable (§4.2, calibration §6.2).

---

## 10. Analog-variance layer ("the unit feels alive")

Real 909s differ unit-to-unit and hit-to-hit. Model, with a global depth control (0 = sterile/repeatable):

- **Per-hit jitter:** small randomization of VCO start frequency, envelope times, noise seed, attack-pulse timing, and PCM playback-clock phase (the hats audibly vary per hit on hardware).
- **Component tolerance (per-instance, fixed at "build"):** 5% spread on rim-shot resonator freqs/Qs, small offsets on VCO base pitches and envelope constants — gives each emulated "unit" its own character.
- **Drift:** slow random-walk on a few parameters (temperature/PSU analog) if a long-session "warming" feel is wanted (very subtle).
- **VCA distortion vs. level:** harder hits distort more (§3.7).

---

## 11. Validation methodology

Calibrate and prove fidelity against reference recordings **of the TR-8** (the calibration
target, §1 — a 909 proxy, not a real unit). Captures are acquired via the `tr8-capture`
MCP server. Treat every TR-8↔909 divergence as documented, not as 909 ground truth:

1. **Per-voice spectrograms** at multiple TUNE/DECAY/accent settings; match spectral centroid, decay slope, and harmonic structure.
2. **Decay-envelope extraction** (Hilbert/energy envelope) for kick, snare, toms, hats — match time constants and the kick's non-exponential "punch" contour.
3. **Null/difference tests** where alignment allows (hardest for the analog voices due to phase/variance). For the **sampled** voices, validate the **resampler against the min/max-tune reference captures** (§6.2) — a digital varispeed of the center-tune sample should closely match the hardware-tuned capture in pitch, duration, and (for cymbals) decay length.
4. **Sampled-voice integrity check:** *for a real 909* this asserts the captures retain the ~15 kHz rolloff and 6-bit quantization floor (not gated/denoised away). **Against the TR-8 these are report-only** — a TR-8 capture has no authentic 6-bit ROM floor, so the check *quantifies the gap* rather than asserting a pass (§6.1, calibration §6.6). Still assert (TR-8-valid): the hat dry-out + re-enveloped CH/OH match the TR-8's CH/OH decays, and the choke group cuts cleanly.
5. **Accent A/B:** confirm accented hits are brighter/punchier, not merely louder.

Track each voice against its targets in a regression suite so future changes don't drift away from the hardware.

---

## 12. Summary — where this beats ER-99

| Aspect | ER-99 | This spec |
|---|---|---|
| Tonal waveform | triangle + harmonic-adding waveshaper | triangle → diode clipper → quasi-sine (residual harmonics modeled) |
| Oscillator phase | free-running, no reset | per-trigger hard reset, phase-locked pairs/triples |
| Kick attack | single noise burst | deterministic shaped pulse + filtered noise |
| Kick amplitude | plain AD + bus compressor | modeled non-exponential "punch" envelope |
| TUNE semantics | base pitch | kick: pitch-envelope decay (base pitch fixed); snare/toms: base oscillator frequency |
| Snare | 1 osc + notch + noise | 2 phase-locked VCOs + clippers + dual-path (LP/accent-gated HP) snappy |
| Toms | 1–2 osc, fixed | 3 VCOs, dynamic clip morph, tom-noise attack |
| Rim shot | 3 bandpass biquads | + diode clip, HPF, WDF option, tolerance variation |
| Clap | approximate spread | true 4-stage retrigger envelope + background path |
| Hats/cymbals | generic 3rd-party samples + normal env | self-captured real-unit samples @24/96 (6-bit grit + filtering baked in), varispeed tune w/ cymbal tune↔envelope coupling, CH/OH dried-and-re-enveloped from one source, choke group, round-robins |
| Aliasing | none | 4–8× oversampling + decimation, BLEP resets |
| Realism | static | per-hit jitter + per-instance tolerance + VCA distortion |
| Accent | volume only | brightness + punch + VCA drive |

---

### Source basis

Circuit analyses: Network-909 (per-voice schematic descriptions for bass drum, snare, toms, rim shot, hand clap, hi-hat/cymbals). PCM-voice behavior (hat decay-only envelopes, address-DAC cymbal envelopes whose length tracks the tuned sample, 6-bit companding, output reconstruction LPF): Colin Fraser's TR-909 ROM extraction — used here to understand *how* the sampled voices behave, while the actual audio is captured from a real unit per §6 rather than taken from ROM. Note that the commonly cited "32 kHz" figure is Fraser's *arbitrary* chosen extraction rate ("close to" the real hat rate), not a measured hardware constant — and the cymbal playback clock varies with tune in any case; since §6 captures from a real unit, the exact rate is not a playback parameter here. Control semantics and parameter behavior corroborated by Colin Fraser's 909 mod documentation, PWM's modded-909 notes (the **kick's** TUNE = pitch-envelope decay; the snare's and toms' TUNE = base oscillator frequency), and commercial recreations (Tiptop BD909, Analogue Solutions BD99) for the authentic vs. extended control split. All numeric pitch/timing values marked "calibration target" are starting estimates to be finalized against measured recordings — here, **TR-8 captures** (the calibration target, §1), with the standing caveat that the TR-8 is an ACB model of the 909, not a real unit.
