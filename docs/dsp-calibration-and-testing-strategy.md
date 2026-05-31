# TR-909 Audio Engine — DSP Calibration & Testing Strategy

**Scope.** This document covers *only* the DSP core: synthesis blocks, per-voice models, sampled-voice playback DSP, and the engine-wide numerical layer. It does not cover the sequencer, UI, MIDI, or the AudioWorklet plumbing except where those touch correctness of the DSP output (WASM↔native parity, realtime safety). It is written to be executed by **Claude Code** with minimal human intervention, so every strategy below is framed around what an agent can *measure and decide on its own* versus the few things that genuinely require a human or hardware.

It is keyed to the section numbers of the *TR-909 Emulation — Audio Engine Specification* (cited as §N).

---

## 0. The one idea this whole document hangs on

An autonomous agent can only calibrate against an **oracle** — something that tells it whether the current output is right. The spec implies a single oracle ("recordings of a real unit"), which an agent cannot obtain on its own. In practice there are **three** oracles, and only the third needs hardware:

| Regime | Oracle | Who supplies it | Autonomy |
|---|---|---|---|
| **A. Invariants** | Laws the output must obey regardless of tuning (determinism, no aliasing, DC-free, phase-reset, monotonic decay, choke behaviour…) | Nobody — they're inherent | **Fully autonomous** |
| **B. Spec targets** | The explicit numbers in the spec (kick 50–60 Hz, snare 175/330 Hz, toms 80/120/165 Hz Low/Mid/High fundamentals with the three VCOs *within* each tom at ratio 1:1.5:2.77, rim 220/500/1000 Hz, clap 8–10 ms burst spacing, etc.) | The spec itself | **Fully autonomous** (parameter optimisation against a numeric target) |
| **C. Hardware match** | Feature distance to a recording of **the TR-8** — Roland's ACB model of the 909, our calibration target and 909 *proxy* (timbre, decay slope, the kick's non-exponential punch contour, null tests) | A human, once, by wiring the TR-8 and running `tr8-capture` (WAVs land in `references/`) | **Autonomous *after* the asset exists** |

The strategy is therefore: **build everything so that A and B run unattended in CI, and so that C becomes a fully automated fitting loop the moment a reference file appears.** Regime B alone gets you a demonstrably in-spec 909; regime C is what closes the gap to *one particular* unit. Be explicit with yourself (and with Claude Code) about which regime a given test lives in, because the failure mode of agentic DSP work is silently treating a spec estimate as ground truth.

> ### The regime-C oracle here is a TR-8 (read before trusting any regime-C result)
>
> We have **no real 909**. Regime C calibrates against a **Roland TR-8** — Roland's ACB
> *digital model* of the 909. The failure mode the paragraph above warns about has a
> second, sharper form here: **never silently treat a TR-8 artifact as 909 ground truth.**
> Governing rules (spec §1):
> - **The DSP model stays 909-circuit-based.** The TR-8 supplies *numbers*, not topology.
> - **The control surface follows the TR-8** (every voice gets TUNE/DECAY), so several
>   parameter-monotonicity and per-voice tests below gain new controls to sweep: rim
>   TUNE/DECAY, clap TUNE/DECAY, snare DECAY, independent crash/ride DECAY, independent
>   CH/OH hat TUNE. The TR-8 **COMP** is **not modelled** (neutralised at capture; no test).
> - **Where TR-8 semantics diverge from the 909** (kick TUNE meaning; cymbal tune↔decay
>   coupling; snare TONE has no TR-8 control; sampled voices have no real 6-bit grit), the
>   909 circuit governs the model, the TR-8 supplies numbers within it, and the affected
>   checks are **downgraded or reframed** (called out per voice in §6). Captures are
>   acquired by the `tr8-capture` MCP server (its design doc enumerates every divergence).

---

## 1. Prerequisite: the DSP core must be host-agnostic and offline-renderable

None of the autonomy below is possible if testing requires a browser. The single most important architectural decision is:

> **The DSP core is a pure Rust library (`crate dsp_core`) with zero web/`wasm-bindgen` dependencies. It is compiled to two targets from identical source: the `wasm32` AudioWorklet build, and a *native* build used by an offline render binary and the test suite.**

Concretely, every voice and the engine expose a pure function shape:

```rust
// dsp_core — no I/O, no globals, no time. Deterministic.
pub struct RenderRequest {
    pub sample_rate: f64,     // host rate; 44100, 48000, 88200, 96000…
    pub seed: u64,            // seeds ALL per-hit variance (§8, §10)
    pub variance_depth: f32,  // 0.0 = sterile/repeatable (§10)
    pub block_size: usize,    // process() quantum, default 128 for AudioWorklet
    pub events: Vec<TrigEvent>, // (sample_index, voice, params, accent/velocity)
    pub length_samples: usize,
}
pub fn render(req: &RenderRequest) -> Vec<f32>;          // main mix
pub fn render_voice(req: &RenderRequest, v: Voice) -> Vec<f32>; // one direct out (§2.1)
```

This gives Claude Code a `render` binary it can call from bash (`cargo run --release --bin render -- ...`) that dumps a WAV, and lets ~99% of tests run as fast native `cargo test`. The AudioWorklet becomes a thin shell whose only extra responsibility is parity (§7).

**Hard requirement for the loop to work: determinism.** Identical `(seed, params, events, sample_rate, block_size)` must produce a byte-identical buffer. The variance layer (§10) draws from a seeded PRNG, never from wall-clock or thread state (§8 already mandates this). Determinism is the foundation of every golden/regression test and every optimisation iteration; treat any nondeterminism as a P0 bug.

---

## 2. The test/calibration harness (build this first, before any voice)

This is the infrastructure Claude Code should stand up before tuning a single oscillator. Four pieces:

### 2.1 Offline render binary (Rust)
`bin/render`: takes a small JSON/CLI spec → writes a `.wav` (and optionally a raw `f32` buffer + a sidecar JSON of the request). Fast, deterministic, no browser.

### 2.2 Analysis library (Python: numpy / scipy / soundfile / librosa)
A `analysis/` package with one job: **WAV in → metrics JSON out.** Keep DSP and analysis in different languages on purpose — the agent writes scipy fluently, and an independent analysis implementation guards against "the bug is in both the synth and its test." Core extractors (detailed in the Appendix):

- `fundamental(wav, t0, t1)` — YIN/autocorrelation pitch in Hz over a window.
- `partials(wav, n)` — strongest n spectral peaks (freq, magnitude).
- `decay_tau(wav)` — exponential time-constant from the Hilbert/RMS amplitude envelope; also returns single-vs-double-exponential fit error.
- `spectral_centroid(wav, t)` — centroid over time (for morph/brightness tests).
- `alias_floor(wav, expected_harmonics)` — energy *not* at expected harmonic bins, in dB.
- `dc_offset(wav)`, `peak`, `rms`, `crest`.
- `envelope_peaks(wav)` — peak-picked amplitude bursts + inter-peak intervals (clap).
- `null_residual(a, b)` — best-aligned A−B RMS in dB (reference matching).

### 2.3 Golden store
`goldens/<voice>/<case>.{wav,json}`: a frozen render under a fixed seed/params plus its metric vector. Regenerated only on a deliberate, reviewed change (§8 of this doc).

### 2.4 A thin MCP wrapper (recommended, see §9)
Wrap 2.1–2.2 as an MCP server returning typed JSON. Agents are far more reliable consuming structured tool results than scraping stdout. Without it the loop still works via bash; with it, iteration is cleaner and less error-prone.

> **Directory contract** (so the agent always knows where things live):
> `references/<voice>/*.wav` (human-supplied, optional), `goldens/`, `analysis/`, `bin/render`, `reports/` (per-run metric JSON + plots).

---

## 3. The autonomous calibration loop (regime B)

For every target that is a number, Claude Code can close the loop without a human:

```
loop:
  1. render(voice, current_params, seed=fixed, variance=0)   # Rust
  2. metrics = analyse(wav)                                    # Python
  3. err = metrics[target_feature] - target_value
  4. if |err| < tolerance: done
  5. adjust the responsible parameter (bisection / scipy.optimize / Nelder–Mead)
  6. repeat (cap iterations; log the trajectory to reports/)
```

This works because each spec number maps to a feature the analysis lib can measure and a parameter that moves it monotonically:

- **One parameter, one monotone feature → bisection.** e.g. tom Low fundamental → adjust base-frequency constant until `fundamental()` is within ±5 cents.
- **Few coupled parameters → `scipy.optimize.minimize` (Nelder–Mead)** on a weighted feature-distance objective. e.g. fitting the kick punch contour's two decay stages.

Two rules keep this honest:

1. **Disable variance (`variance_depth = 0`) during calibration** so the measurement isn't fighting per-hit jitter; re-enable it only for the variance tests (§4) and statistical fits.
2. **Test the block in isolation before the full voice.** Calibrating the rim's three resonators is trivial if you can ping *one* bridged-T at a time; it's a nightmare if you only have the summed, clipped, HP-filtered voice output. Expose a test-only "solo" path for each internal block.

---

## 4. Engine-wide reference-free invariants (regime A — the backbone)

These need no hardware and no spec numbers. They are the highest-leverage tests in the whole suite because they catch the exact failure modes the spec keeps warning about, and they run in milliseconds. Run them across a *fuzzed* parameter space (random valid params × random seeds) as well as on the named goldens.

1. **Determinism.** `render(req) == render(req)` byte-for-byte. Also stable across runs/machines for the native build.
2. **Phase reset / sync (§1.2, §3.1).** Trigger the same voice at two different sample offsets, variance off; cross-correlate the first ~5 ms of each hit. Expect normalised correlation ≈ 1.0 at zero lag. A free-running oscillator (the ER-99 failure) drops this well below 1. Apply to kick, snare (and the VCO-1/VCO-2 *pair* alignment), all three tom VCOs, rim excitation.
3. **DC-free (§2.1, §7).** `|dc_offset|` of every voice direct-out and the master < −60 dBFS. DC-blocker present and working.
4. **Bounded output / no clipping surprises.** `peak ≤ 1.0` (or the documented internal ceiling) across the fuzzed space; no value is NaN/Inf anywhere, ever.
5. **Clean tails / no denormals (§8).** After full decay the buffer reaches *exact* `0.0` within N samples (flush-to-zero). Assert no subnormal floats appear in tails — this is also a browser-performance landmine (WASM SIMD doesn't give you x86 FTZ/DAZ for free), so it doubles as a realtime-safety test.
6. **Aliasing floor (§2.2, §3.2, §8).** The defining "is the oversampling real" test. Drive a nonlinearity (the clipper block, or a voice with its VCO pushed high) with a pure tone or a high-`f0` setting; the only legitimate output energy is at integer multiples of the input. Sum all energy *not* at those harmonic bins → `alias_floor`. Assert below a threshold (start at −60 dB; tighten per voice). Sweep the input frequency upward and confirm the floor stays down — this is what separates this engine from "cheap metallic" clones.
7. **Buffer-size independence.** Identical output for `block_size ∈ {64, 128, 256, 512}` (128 is mandatory — the AudioWorklet quantum). Any difference means hidden per-block state.
8. **Sample-rate correctness.** Render at 44.1/48/88.2/96 kHz; measured `f0` and `decay_tau` must match the targets at *every* rate (catches coefficients accidentally expressed in samples instead of seconds/Hz).
9. **Parameter monotonicity & semantics.** Sweep each knob and assert the measured feature moves the right way. These encode the spec's most-emphasised correctness claims:
   - **Kick TUNE → sweep length up, base pitch flat (§1.3, §4.1).** As TUNE rises, the pitch-sweep duration increases *and the settled fundamental does not move*. This is the single most important semantic test in the engine; conflating it with pitch (the universal clone error) fails here loudly.
   - **Snare/Tom TUNE → base pitch up (§4.2, §4.3).** Settled fundamental tracks TUNE.
   - **DECAY → measured decay_tau up.**
   - **Added TR-8-parity controls (sweep + assert the right feature moves):** rim TUNE → resonator peaks scale up, rim DECAY → decay_tau up; clap TUNE → bandpass centroid up, clap DECAY → decay_tau up; snare DECAY → body decay_tau up (TONE/SNAPPY balance roughly unchanged); crash/ride DECAY → decay_tau up **independently of TUNE** (assert the decoupling — moving DECAY at fixed TUNE changes decay_tau but not pitch, and vice-versa); CH/OH TUNE → each hat's pitch up independently.
   - **ACCENT/velocity → louder AND brighter AND grittier (§2.3, §3.7, §11.5).** Assert spectral centroid and odd-harmonic content rise with accent, not just RMS. "Brighter not merely louder" becomes a numeric assertion.
10. **Realtime safety (browser-critical).** Run the native render under a custom global allocator that flags any heap allocation occurring inside a `process()`/render scope; assert zero allocations in steady state. Also assert per-block CPU stays within budget (see §7.3).
11. **Variance statistics (§10).** With `variance_depth > 0`, render many hits with *different* per-hit phases of the same seed; assert the spread of (start pitch, attack timing, amplitude) matches the configured depth (e.g. component tolerance ≈ 5% on rim resonators). With depth = 0, assert *zero* spread (back to determinism).

---

## 5. Shared building-block tests (§3) — test the primitives in isolation

Because §3 blocks are instanced across voices, a bug here is a bug everywhere; isolating them makes calibration tractable and the per-voice tests cheaper. Each block gets a solo test harness.

- **Triangle-core VCO + hard reset (§3.1).** Frequency accuracy vs target (±5 cents). Waveform is a *triangle* pre-clipper, not a sine (check harmonic slope ~1/n² with the right phase, not 1/n). Reset produces a clean discontinuity correction: measure aliasing around the reset instant with BLEP/BLAMP on vs off; assert the corrected version's alias floor is far lower (regime A test 6 localised to the reset).
- **Diode clipper (§3.2).** Static curve: feed a triangle, confirm output approaches a sine but **retains a small residual 3rd/5th** (assert 3rd harmonic within a target band — *not zero*, the spec is explicit that over-smoothing kills the character). Dynamic clip (tom VCO-1): drive the hardness-control envelope and assert output spectral centroid sweeps from bright→mellow over time. This block is the principal aliasing source, so run it oversampled and assert the floor (test 6).
- **Pitch envelope (§3.3).** Near-instant attack to peak offset, decay back to `f0`. For the kick, this generator's *decay time is the TUNE knob*; assert the mapping and range (~5–80 ms sweep). For snare/toms assert the short transient timing is *fixed* and independent of TUNE.
- **Amplitude envelopes (§3.4).** The kick "punch" envelope must **fail** a single-exponential fit and pass a two-stage fit — quantify by `decay_tau`'s single-vs-double residual ratio; assert double-exp residual ≪ single-exp residual. The standard AD envelopes are RC-shaped (exponential), not linear ramps — assert the curve's log-domain linearity. PCM-voice VCAs pass through an anti-log/exponential taper (§3.4, §6.3) — assert the applied curve shape.
- **Noise generator (§3.5).** Shared single source: assert that two voices triggered on the same sample draw *correlated* noise (sample one stream, not per-voice RNGs). Tier A white-noise approx: flat-ish spectrum, expected variance. Tier B (max fidelity): clocked binary/PRBS character — assert the clock-rate spectral shaping rather than ideal white.
- **Bridged-T resonator (§3.6).** Impulse-excite one resonator: measure peak frequency and the decay-derived Q; check against `Q = sqrt(R1/R2) / (sqrt(C1/C2)+sqrt(C2/C1))`. Tolerance-driven variation (§10) lives here — assert the per-instance spread.
- **VCA with distortion (§3.7).** Sweep drive/accent and assert THD rises with level (harder hits distort more). At unity/low level it should be near-clean; the curve is the thing, so capture THD-vs-level and treat it as a calibration target.

---

## 6. Per-instrument strategy

Each voice below lists: the **targets** (regime B numbers), the **invariants** specific to that voice (regime A), the **hardware-match** plan (regime C, when a reference exists), and the **named failure modes** the spec calls out — turned into explicit failing tests.

### 6.1 Bass Drum (§4.1)

**Targets (auto-tunable):**
- Settled fundamental ≈ **50–60 Hz** (calibration target). Optimise the fixed VCO base pitch to land mid-range.
- TUNE → pitch-env decay ≈ **5–80 ms** sweep span.
- DECAY → body decay ≈ **50 ms – 1.5 s**, default ~300–500 ms.

**Voice-specific invariants:**
- **Base pitch invariant under TUNE** (the headline semantic test — see §4 test 9). Sweep TUNE across its full range; `fundamental()` of the settled body must stay within ±5 cents.
- **TUNE lengthens the sweep:** track instantaneous pitch over the first 100 ms; the time for pitch to settle to `f0` rises monotonically with TUNE.
- **Two-stage punch envelope, not single exponential (§3.4):** double-exp fit residual ≪ single-exp residual on the amplitude envelope.
- **Deterministic attack click present and repeatable (§4.1):** with noise disabled, the attack pulse (LPF+BPF click) must still exist and be byte-identical hit-to-hit. The ER-99 failure (noise-only attack) fails this — there'd be nothing left when noise is off.
- **Attack = pulse + noise, summed with tonal path:** assert energy in the first few ms with ATTACK up vs ATTACK at 0; assert the click survives noise removal.
- **Clipper residual harmonics present:** small but nonzero 3rd/5th on the body.

**Hardware match (regime C):** extract the reference kick's energy envelope (Hilbert) and fit the engine's two-stage punch to it (Nelder–Mead on the two time constants + knee). Match spectral centroid of the body and the sweep contour. Null tests are hard for analog voices (phase/variance) — prioritise envelope-shape and spectrum distance over sample-accurate null here, and say so.

### 6.2 Snare Drum (§4.2)

**Targets:**
- Two oscillators ≈ **175 Hz** and ≈ **330 Hz**, both scaled together by TUNE.
- Fixed pitch bend ≈ **20 ms**, *not* controlled by TUNE.

**Voice-specific invariants:**
- **Both oscillators track TUNE together (§4.2):** detect the two strongest low partials; assert both move with TUNE and their *ratio* stays ~constant (one tune voltage drives both).
- **Pitch-bend timing fixed under TUNE:** measure the initial pitch transient duration; assert ≈ 20 ms and invariant to the TUNE setting.
- **Phase-lock of the VCO pair (§1.2):** the two oscillators' attack waveforms align hit-to-hit (cross-correlation ≈ 1 with variance off).
- **Two-path snappy, accent-gated HP (§4.2):** split the output into low/high bands; assert the high (HP-snappy/ENV5) band's energy rises with ACCENT while the low band moves much less. TONE sweeps the drum↔snappy spectral balance; SNAPPY sets noise level and its decay character.

**Failure mode → test:** ER-99 used a single osc + notch + generic noise burst. Assert *two* distinct phase-locked partials exist (not one), and assert the snappy has two separable decay paths (LP + accent-gated HP), not a single burst.

**Hardware match:** match the two-partial spectrum, the snappy band balance vs accent, and the body decay. Again favour spectral/envelope distance over null.

**TR-8 specifics:** the TR-8 SD is TUNE/SNAPPY/COMP/DECAY/LEVEL. **DECAY is an added control** — fit its range to the TR-8 (sweep `snare_decay_min/max`) and assert it moves body decay_tau without disturbing the partial structure. **TONE has no TR-8 control**: it stays a 909-circuit feature but is **not regime-C-fittable** — hold it at its regime-B value, and only attempt a TONE fit if `probe_param` finds a TR-8 control (likely SNAPPY) that measurably moves the drum↔snappy band balance the way 909 TONE does; otherwise the `snare_tone_*` sets are not reproducible on this hardware (drop to regime B). **COMP is not modelled** (neutralised at capture).

### 6.3 Toms — Low / Mid / High (§4.3)

**Targets:**
- Per-tom fundamentals ≈ **80 / 120 / 165 Hz**.
- The three VCOs *within* a tom at fixed ratio ≈ **1 : 1.5 : 2.77** around that tom's fundamental.

**Voice-specific invariants:**
- **Within-tom partial ratios:** during the attack (before VCO-2's decay lets one oscillator dominate), detect three partials and assert the ratio. Calibrate per tom by optimising the base pitch; the three VCOs share fixed ratios so only the fundamental moves.
- **VCO-1 dynamic clipper morph — the defining tom test (§3.2, §4.3):** measure spectral centroid as a function of time over the note; assert it **decreases monotonically** (bright/square attack → mellow/sine tail). A static clipper fails this.
- **VCO-2 DECAY behaviour:** at long DECAY, assert that after a few ms the output is dominated by a single oscillator (the others have decayed); DECAY knob moves the measured `decay_tau`.
- **Tom-noise in the attack only (§4.3):** assert broadband noise energy in the first few ms of the VCO-3 path, decaying away — present at onset, gone by the tail.
- **TUNE → base pitch up** (toms have a real tune, unlike the kick).

**Hardware match:** match per-tom fundamental, the morph trajectory (centroid-vs-time curve), and decay. Run L/M/H as one parameterised model differing only in tuning, and verify all three from the same code path.

### 6.4 Rim Shot (§4.4)

**Targets:**
- Three bridged-T resonances ≈ **220 / 500 / 1000 Hz**, high-Q.
- Very short decay (tens of ms).

**Voice-specific invariants:**
- **Three resonances near targets:** best measured by soloing each bridged-T (§5) — impulse → peak freq + Q. Then assert the summed voice shows three peaks near targets.
- **Diode clip after the mix:** harmonic content beyond the pure resonator sum.
- **HPF removes lows (§4.4):** assert energy below the HP corner is attenuated relative to the un-HP'd mix.
- **Component-tolerance variation (§10):** across N "build" seeds, the resonator frequencies/Qs spread ~5%; assert the distribution. This is the voice where unit-to-unit variation is most audible, so the variance test matters more here than elsewhere.

**Hardware match:** match the three resonance frequencies, their relative levels, and the overall decay; expect natural spread because of tolerance. Tier B WDF option (§1, §3.6) should be A/B'd against the Tier A biquads only if Tier A measurably diverges — gate that work behind a measured gap, don't build it speculatively.

**TR-8 added controls:** the original rim is LEVEL-only; the engine adds **TUNE** (scales the three resonator centres together) and **DECAY** (VCA decay), because the TR-8 exposes them. Fit both to the TR-8: sweep `rim_tune_min/max` and assert the resonant peaks scale together; sweep `rim_decay_min/max` and assert decay_tau tracks. At neutral TUNE the resonances should still sit near 220/500/1000 Hz (regime B anchor).

### 6.5 Hand Clap (§4.5)

**Targets:**
- **Four-stage envelope:** three rapid retriggered bursts + one longer decay tail.
- Burst spacing ≈ **8–10 ms** between the three bursts.
- Bandpass-filtered noise centre/Q matching the 909 clap spectrum.

**Voice-specific invariants — the perceptual signature (§4.5):**
- **Exactly the right burst structure:** peak-pick the amplitude envelope; assert ≥3 distinct early peaks plus a longer final decay, and that inter-burst intervals fall in 8–10 ms. This must be a *real multi-burst envelope*, not a delay/comb approximation — so also assert the spectrum lacks the regular comb notches a delay-line hack would produce.
- **Background path present (§4.5):** a separate slower-decay noise path summed in; assert tail energy persists after the bursts end.
- **Bandpass centre/Q** calibrated to the clap spectrum (regime B once you have a target spectrum; otherwise to the spec's qualitative description until a reference exists).

**Failure mode → test:** ER-99 approximated the spread with a delay. Assert the four-stage envelope structure explicitly; a comb/delay implementation will fail both the peak-count and the comb-notch checks.

**TR-8 added controls:** the original clap is LEVEL-only; the engine adds **TUNE** (bandpass-noise centre) and **DECAY** (scales the burst + background envelope times together), because the TR-8 exposes them. Fit to the TR-8 (`clap_tune_min/max`, `clap_decay_min/max`); assert TUNE moves the bandpass centroid and DECAY moves decay_tau **without** changing the burst *count* or pushing inter-burst spacing out of the 8–10 ms band (the count/spacing remain extended controls; DECAY scales envelope length, not burst timing).

### 6.6 Sampled voices — Hi-Hat, Crash, Ride (§6)

These are PCM playback, so the DSP under test is the **playback wrapper**, not synthesis. The captured audio is human-supplied (regime C is intrinsic here — you cannot synthesise the asset), but the *wrapper* is fully testable, much of it with synthetic signals.

**Capture-integrity QA (§11.4) — runs on the input assets, autonomously:**
- *For a real 909:* assert each capture retains the **~15 kHz rolloff** and the **6-bit quantisation floor** (not denoised/gated/NR'd — the noise floor is the sound). **For our TR-8 captures this is REPORT-ONLY** (`verify_capture_integrity`): a TR-8 has no authentic 6-bit ROM, so there is nothing to assert — the tool *measures* the HF corner and quantisation-noise floor and logs how far the asset sits from authentic 6-bit (the §0 / spec §6.1 gap, surfaced as a number). Still fail hard if the capture looks *scrubbed* relative to the TR-8's own raw output (i.e. someone applied NR on the way in), since the zero-input-processing rule still holds.
- Assert **round-robin variety**: the 6–8 captures per voice are similar but not identical (pairwise cross-correlation below 1, above a similarity floor). *(The TR-8 does vary hit-to-hit, so this is expected to pass; `probe_roundrobin` confirms per firmware.)*

**Playback-DSP tests:**
- **Varispeed resampler quality (§6.4):** resample a synthetic sine and a swept sine; assert high SNR and low aliasing (windowed-sinc/polyphase should give a clean result). This needs no hardware.
- **Cymbal tune ↔ decay coupling + the added DECAY control (§6.3):** two parts now.
  *(a) Neutral-decay coupling (regime B, 909-correct):* with the added DECAY control at
  its neutral position, a plain varispeed of the enveloped one-shot must make higher tune
  both raise pitch *and proportionally shorten the decay* — render at several tunes,
  assert `decay_tau` scales inversely with the pitch ratio. *(b) The added independent
  DECAY control (regime C, TR-8 parity):* assert moving DECAY at fixed TUNE changes
  `decay_tau` **without** changing pitch, and moving TUNE at fixed DECAY changes pitch
  with the coupled component only — i.e. the control **decouples** decay the way the TR-8
  does. Fit its range to `crash_decay_min/max` / `ride_decay_min/max`. *(Note: the old
  "assert there is no decay control exposed" check is removed — there now is one, by
  design.)* The TR-8 itself likely decouples tune from decay, so its `tmin/tmax` captures
  validate the **tune/pitch** path, not 909-style coupling — confirm via the tool's probe.
- **Hi-hat dry-out + re-envelope (§6.3):** after dividing out the extracted envelope, assert the "dry" texture has a near-flat amplitude envelope (envelope flatness metric). Then assert CH (short decay) and OH (long decay) are produced from that *one* source — they must be phase-consistent (derive from the same texture; cross-correlate the pre-envelope content) and their decay times must match the configured CH/OH constants with the anti-log/exponential VCA taper. With the **added independent CH/OH TUNE** (TR-8 parity), assert each hat resamples the *same* dry texture at its own rate — CH and OH pitch move independently, yet still cross-correlate as the same source pre-resampling.
- **Choke group (§6.4):** trigger OH, then CH (or a second hat) mid-decay; assert the sounding hat's output falls to ~0 within a few ms — a single mutual-exclusion group.
- **No double LPF (§6.4) — a standing regression test:** the ~15 kHz rolloff is already in the capture. Assert the engine adds *no* further LPF: the output's HF rolloff at centre tune must match the source sample's (within resampler effects). This guards against the classic "double-darken" regression where someone later adds a filter.
- **Accent = gain + mild saturation, not a separate sample (§6.4):** assert accented playback is louder *and* slightly grittier (THD up) versus normal, using the same source asset.

**Reference validation (regime C, §11.3):** when min/max-tune reference captures are provided, null/compare the resampler's output against the hardware-tuned capture for pitch, duration, and (cymbals) decay length. The dried-and-re-enveloped CH should match a real closed-hat reference; the choke should cut cleanly. These are the few tests here that need the human's reference assets — everything above runs without them.

---

## 7. WASM / browser-specific testing (the part that's easy to forget)

The DSP is correct on native; the question is whether the *shipped* WASM build is identical and realtime-safe.

### 7.1 Native ↔ WASM numerical parity
Run the same `RenderRequest` through the native build and the `wasm32` build (headless, via `wasmtime`/`wasmer` — no browser needed for pure numeric parity). Compare buffers.

- **Aim for bit-identical.** The risk is transcendentals: `sin`/`exp`/`tanh` from native libm may differ from the WASM toolchain's. Mitigate by **vendoring fixed polynomial approximations** of those functions in `dsp_core` so both targets compute the same bits. If you accept a difference, assert it's below a tiny epsilon (e.g. < −120 dBFS) and document which paths are non-bit-exact and why.
- Disable fast-math/unsafe FP reordering in both builds so addition order is stable.

### 7.2 In-browser render parity (Playwright MCP)
Drive the actual AudioWorklet through an `OfflineAudioContext`, render the same events to a buffer, export, and compare to native. This catches integration bugs the headless WASM run can't (worklet message marshalling, parameter quantisation, 128-sample quantum assumptions). Use the buffer-size-independence invariant (§4 test 7) specifically with the 128 quantum here.

### 7.3 Realtime budget
Measure wall-clock per 128-sample block for full polyphony (all voices triggered) on a representative target. Assert it stays comfortably under the block period (128/48000 ≈ 2.67 ms) with margin for the rest of the page. Track CPU-per-voice as a regression metric so an "innocent" DSP refactor that doubles cost is caught. Combine with the no-allocation-in-`process()` test (§4 test 10) and the denormal-flush test (§4 test 5) — both are correctness on native but *performance cliffs* in the browser.

---

## 8. Regression suite, goldens, and CI

The spec (§11) wants a regression suite that stops future changes from drifting away from the hardware. Structure it so the agent maintains it with one narrow human gate.

- **Two comparison modes.** *Exact* (hash) for things that must never change bit-for-bit (determinism, invariants, anything under a frozen seed). *Tolerant* (feature-distance threshold) for renders where an intended change should move the sound a little but not break it.
- **Golden lifecycle.** Goldens are regenerated only by an explicit `--bless` action, which must be accompanied by a diff report (`reports/`): which metrics moved, by how much, and rendered before/after WAVs. **The one human gate**: a person glances at the report and confirms "yes, this is the change I wanted and it still sounds like a 909." Everything up to that point — running the suite, computing diffs, producing the report — is autonomous.
- **Invariants are never blessed away.** Regime-A tests (determinism, aliasing floor, DC, phase reset, choke, no-NaN, realtime budget) are hard gates; a change that breaks them fails CI regardless of how nice the new sound is. They are not subject to golden re-blessing.
- **CI matrix.** Run the suite across the sample-rate set {44.1, 48, 88.2, 96 kHz} and block sizes {64, 128, 256, 512}, native + WASM. Keep it fast by putting the cheap invariant tests in `cargo test` and the heavier spectral fits behind a `--full` flag that runs nightly / on calibration PRs.

---

## 9. MCP tooling — what's actually worth building

"Using MCP tools and such" mostly resolves to: give the agent a tight, scriptable loop with *structured* results. Concretely, in rough order of value:

1. **A custom `dsp-harness` MCP server (highest value).** Wraps the render binary and analysis lib, exposing typed tools:
   - `render(voice, params, seed, seconds, sample_rate, block_size) -> {wav_path}`
   - `features(wav_path, window?) -> {f0, partials[], decay_tau, centroid[], alias_floor_db, dc_db, peaks[]}`
   - `compare(a, b) -> {null_rms_db, feature_distance}`
   - `tune(voice, param, target_feature, target_value, tol) -> {best_param, trajectory}`
   - `bless(case)` / `run_suite(filter?) -> {pass, failures[], report_path}`
   The win is that Claude Code receives JSON it can branch on, instead of parsing stdout (brittle) — this is the difference between the loop in §3 running reliably vs. flailing. **Its capture-side counterpart is the `tr8-capture` MCP server** (separate design doc), which drives the TR-8 over MIDI and records one-hit WAVs into `references/` with manifest rows — automating regime-C *acquisition* the same way `dsp-harness` automates the render→analyse→adjust loop.
2. **Filesystem MCP** for the `references/`, `goldens/`, `reports/` contract in sandboxed setups (Claude Code has native file access; this matters mainly if you're running it more locked-down).
3. **Playwright/browser MCP** for §7.2 (in-browser AudioWorklet render + capture). Needed only for the browser-parity slice; headless `wasmtime` covers pure numeric parity faster.
4. **Git** (MCP or plain bash) so golden updates land as reviewable commits with the diff report attached — keeps the one human gate (§8) auditable.

Be realistic: there's no MCP server that gives you a real 909. MCP here is about *closing and structuring the measurement loop*, which is exactly what makes regimes A and B autonomous.

---

## 10. What still needs a human (and how to minimise it)

Three things, and only three:

1. **Reference captures of the calibration target (a TR-8).** The regime-C oracle. For
   the **sampled voices this is mandatory** (you cannot synthesise the asset — §6 requires
   capturing playback). For the **analog voices it's the only way past "in-spec" to
   "matches the TR-8."** The burden is minimised twice over: the `tr8-capture` MCP server
   drives the TR-8 over MIDI and records its output automatically (so even "record once"
   becomes "wire the TR-8 and run the batch once"), and the fit *fires automatically* when
   a WAV lands in `references/<voice>/`. Standing caveat: these are TR-8 (ACB) captures,
   not a real 909 — the `tr8-capture` design enumerates every divergence, and the agent
   must never relabel a TR-8 artifact as 909 ground truth.
2. **Golden blessing.** One glance at a before/after report per intended sonic change (§8). You can lower this further by auto-blessing changes that move *no* metric beyond a tight tolerance, reserving human eyes for changes that actually move the sound.
3. **Taste / blind-listening sign-off and legal posture.** Final "does it groove"
   judgement, and the licensing/trademark review the spec flags in §6.1 — both out of DSP
   scope. Don't let the agent self-certify either. Part of the taste sign-off here is
   accepting the target consciously: the result is tuned to a **TR-8's 909 kit**, so it
   will sound like a very good TR-8 909, not necessarily like any specific vintage 909.

Everything else — the invariants, the spec-number calibration, the resampler and envelope tests, parity, realtime budget, the regression suite — runs unattended.

---

## Appendix A — feature extractors (implementation notes)

- **Fundamental:** YIN or autocorrelation on a windowed sustained segment; for the kick, track *instantaneous* pitch over the first ~150 ms to measure the sweep, not just the settled value. Report in cents relative to target for tolerance checks.
- **Partials:** windowed FFT (e.g. 8192 with a Blackman–Harris window at the analysis rate), parabolic interpolation on peak bins for sub-bin frequency accuracy; needed for the snare's two partials and the toms' three-partial ratio.
- **Decay τ:** Hilbert analytic-signal magnitude (or smoothed RMS) → log → linear fit for single-exponential τ; for the kick also fit a two-segment model and report the residual ratio (single vs double) so "not a plain exponential" is a number.
- **Spectral centroid over time:** STFT centroid per frame; for the tom morph and accent-brightness tests, report the centroid *trajectory* and its slope sign.
- **Alias floor:** given input frequency f and the known nonlinearity, expected energy sits at {k·f}. Bin the spectrum, sum magnitude *outside* a few-bin neighbourhood of each k·f (and outside DC), express in dB relative to total. Sweep f upward and report the worst case.
- **Envelope peaks (clap):** smooth the rectified signal, peak-pick with a minimum-prominence and minimum-distance, return peak times and inter-peak intervals.
- **Null residual:** sub-sample-align A and B by cross-correlation, scale-match, subtract, report RMS in dB. Expect this to be *poor* for analog voices (phase/variance) and *good* for the sampled-voice resampler vs hardware-tune reference — interpret accordingly.

## Appendix B — starting tolerance table (tighten as you go)

| Quantity | Starting tolerance | Notes |
|---|---|---|
| Oscillator / fundamental pitch | ±5 cents | vs spec target or reference |
| Tom within-voice partial ratios | ±3 % | 1 : 1.5 : 2.77 |
| Decay time constant | ±10 % | vs spec range or reference |
| Clap burst spacing | within 8–10 ms band | count must be exact |
| Phase-reset correlation | ≥ 0.99 | variance off |
| DC offset | ≤ −60 dBFS | per voice + master |
| Alias floor | ≤ −60 dB | tighten per voice; the metallic-clone tell |
| WASM↔native parity | bit-exact, else ≤ −120 dBFS | document any non-exact path |
| Realtime budget (full poly) | ≤ ~50 % of block period | leaves headroom for the page |
| Round-robin similarity | < 1.0 and > floor | not identical, not unrelated |

These are deliberately loose to start; calibration and reference data tighten them. Record the *measured* value alongside every assertion in `reports/` so drift is visible even when a test still passes.
