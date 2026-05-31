# TR-909 Emulation — Architecture

> "TR-909 Emulation" is the internal project name. The **shipped product name must
> not use "Roland" or "TR-909"** — see the licensing/trademark posture in
> [audio_engine_spec.md](audio_engine_spec.md) §6.1. Rename the product before release.

This is a browser-only application. There is no backend: the drum engine, MIDI handling, and UI all run client-side. The system is split into two languages crossing a single boundary:

- **Rust**, compiled to **WebAssembly**, implements all real-time audio code (the per-voice DSP and mixer) and runs inside an **AudioWorklet**.
- **TypeScript** implements the UI, control surface, MIDI I/O, and asset loading (the captured cymbal/hat samples), running on the main thread.

The two halves communicate through a small, typed message protocol over the worklet's `MessagePort`.

One decision shapes everything below and is **not** inherited from a typical web-synth layout: the DSP is a **pure Rust library (`dsp_core`) with no web/`wasm-bindgen` dependency**, compiled from identical source to *two* targets — the `wasm32` AudioWorklet build, and a *native* build that drives an offline render binary and the test suite. This is mandated by the calibration strategy ([dsp-calibration-and-testing-strategy.md](dsp-calibration-and-testing-strategy.md) §1) because almost none of the fidelity work can be done if testing requires a browser. The worklet and the offline renderer are two thin front-ends over the same deterministic core.

## High-level layout

```
┌────────────────────────────── Main thread (TypeScript) ──────────────────────────────┐
│                                                                                      │
│   ┌──────────────┐    ┌──────────────┐    ┌────────────────┐    ┌────────────────┐   │
│   │  Panel UI    │    │  Trigger     │    │  MIDI I/O      │    │  Kit state     │   │
│   │  per-voice   │    │  pads        │    │  (Web MIDI,    │    │  (control vals,│   │
│   │  knobs       │    │  (audition)  │    │   drum map)    │    │   persistence) │   │
│   └──────┬───────┘    └──────┬───────┘    └───────┬────────┘    └────────┬───────┘   │
│          │                   │                    │                      │           │
│          └───────────────────┴────────┬───────────┴──────────────────────┘           │
│                                       │                                              │
│                              ┌────────▼─────────┐                                    │
│                              │  Worklet bridge  │  ← typed binary messages           │
│                              │  (MessagePort)   │                                    │
│                              └────────┬─────────┘                                    │
└───────────────────────────────────────┼──────────────────────────────────────────────┘
                                        │
┌───────────────────────── Audio thread (AudioWorklet) ────────────────────────────────┐
│                                                                                      │
│                          ┌───────────────▼────────────────┐                          │
│                          │  dsp_wasm (thin Engine shell)   │                          │
│                          │  ┌───────────────────────────┐  │                          │
│                          │  │ dsp_core (pure Rust)       │  │                          │
│                          │  │ ┌───────────────────────┐ │  │                          │
│                          │  │ │ Voices                │ │  │                          │
│                          │  │ │  analog: kick, snare, │ │  │                          │
│                          │  │ │   tomL/M/H, rim, clap │ │  │                          │
│                          │  │ │  PCM: hat(CH/OH),     │ │  │                          │
│                          │  │ │   crash, ride         │ │  │                          │
│                          │  │ ├───────────────────────┤ │  │                          │
│                          │  │ │ Mixer + output sat,   │ │  │                          │
│                          │  │ │ oversampling, variance│ │  │                          │
│                          │  │ └───────────┬───────────┘ │  │                          │
│                          │  └─────────────┼─────────────┘  │                          │
│                          └────────────────┼────────────────┘                          │
│                                           │ audio buffer (f32)                         │
│                                ┌──────────▼───────────┐                               │
│                                │ AudioContext output  │ → speakers                    │
│                                └──────────────────────┘                               │
└──────────────────────────────────────────────────────────────────────────────────────┘

         the SAME dsp_core, driven offline for tests (no browser, native build):

         bin/render ──RenderRequest{events,…}──► dsp_core::render() ──► WAV ──► analysis/ (Python) ──► metrics
```

The two front-ends in that picture — the live worklet and the offline `render` binary — feed `dsp_core` through the *same* trigger interface and must produce identical output for identical input (the WASM↔native parity requirement, §7 of the calibration doc). That equivalence is the whole reason the fidelity work can be automated.

## Why this split

- **AudioWorklet for DSP** is the only mechanism in the browser that runs audio code on a dedicated real-time-priority thread with a fixed 128-sample render quantum. Anything that must not glitch (the voices and their envelopes) lives here.
- **WebAssembly for the DSP language** gives deterministic, allocation-free code at near-native speed with no GC pauses in the audio callback. The 909 work is heavy — 4–8× oversampling around every nonlinearity and hard VCO reset (spec §2.2) — and would not meet the latency budget in JS at full polyphony.
- **Rust specifically**, and as a *host-agnostic library*: memory safety without a runtime, and — critically — the ability to compile one source to both `wasm32` (ship) and native (test). The native build lets ~99% of DSP tests run as fast `cargo test` and lets an offline `render` binary dump WAVs that a Python analysis layer measures. This is what makes the spec's numeric targets (kick 50–60 Hz, toms at 1:1.5:2.77, clap 8–10 ms bursts, …) machine-checkable without a browser in the loop.
- **TypeScript on the main thread** for everything that touches the DOM, Web MIDI, or persistent state. MIDI I/O on the main thread is not a choice — `navigator.requestMIDIAccess()` is only available there.
- **The DSP core has no I/O, no globals, no time, and is deterministic.** Identical `(seed, params, events, sample_rate, block_size)` produces a byte-identical buffer. This is a hard requirement (calibration §1): every golden, regression test, and optimisation iteration depends on it, and per-hit "analog variance" (spec §10) is driven by a seeded PRNG, never wall-clock or thread state.

## Project layout

```
tr909-emu/
├── Cargo.toml                  # workspace (dsp_core + dsp_wasm + render)
├── crates/
│   ├── dsp_core/               # PURE Rust DSP library — NO web/wasm-bindgen deps
│   │   ├── Cargo.toml
│   │   └── src/
│   │       ├── lib.rs          # RenderRequest, render(), render_voice(), Engine (pure)
│   │       ├── blocks/         # shared §3 primitives, instanced per voice:
│   │       │                   #   triangle-core VCO + hard reset, diode clipper,
│   │       │                   #   pitch envelope, amp envelopes (incl. kick "punch"),
│   │       │                   #   shared noise source, bridged-T resonator, VCA-with-distortion
│   │       ├── voices/         # §4 analog: kick, snare, tom (L/M/H = one model, 3 tunings),
│   │       │                   #   rim, clap.  §6 PCM playback: hat (CH+OH from one source),
│   │       │                   #   crash, ride
│   │       ├── mix/            # §7 summing mixer + bus/output saturation, DC blockers
│   │       ├── variance/       # §10 per-hit jitter + per-instance tolerance (seeded PRNG)
│   │       ├── oversample/     # §2.2 polyphase FIR up/down, BLEP/BLAMP reset correction
│   │       └── mathx/          # vendored fixed-poly sin/exp/tanh for WASM↔native bit-parity (§7.1)
│   ├── dsp_wasm/               # THIN wasm-bindgen wrapper around dsp_core (ship target)
│   │   ├── Cargo.toml
│   │   └── src/lib.rs          # Engine: process / handle_message / drain_events + binary protocol
│   └── render/                 # offline render binary (native target, depends on dsp_core)
│       └── src/main.rs         # JSON/CLI RenderRequest → WAV (+ sidecar JSON). Deterministic.
├── web/                        # TypeScript app (Vite)
│   ├── package.json
│   ├── vite.config.ts
│   ├── tsconfig.json
│   ├── index.html
│   ├── main.ts                 # entry, AudioContext setup, worklet load, sample loading
│   ├── audio/
│   │   ├── worklet.ts          # AudioWorkletProcessor (imports dsp_wasm)
│   │   └── bridge.ts           # main-thread side of the message protocol
│   ├── midi/                   # Web MIDI in/out, GM-drum-map ↔ voice triggers, clock translation
│   ├── ui/                     # per-voice panel, trigger pads (sequencer/transport UI out of scope)
│   ├── state/                  # kit state (control values), persistence
│   └── wasm/                   # wasm-pack output (gitignored)
├── analysis/                   # Python: WAV → metrics JSON (numpy / scipy / soundfile / librosa)
├── harness/                    # `dsp-harness` MCP server wrapping render + analysis (calibration §9)
├── references/                 # human-supplied real-unit captures (see capture-guide.md)
│   └── manifest.csv            # one row per capture set; drives regime-C fitting (reference_manifest.csv)
├── goldens/                    # frozen renders + metric vectors, blessed deliberately (calibration §2.3, §8)
├── reports/                    # per-run metric JSON + plots (gitignored)
└── docs/
    ├── audio_engine_spec.md
    ├── dsp-calibration-and-testing-strategy.md
    ├── capture-guide.md
    └── architecture.md
```

Unlike the prior single-crate setup, the Rust side is now a **Cargo workspace** with three members: `dsp_core` (pure, dual-target), `dsp_wasm` (the `wasm-bindgen` shell), and `render` (the offline binary). The split exists to keep `dsp_core`'s dependency surface free of anything browser-specific so it stays compilable to native; `dsp_wasm` and `render` are the only crates that pull in target-specific deps. Build output (`.wasm` + JS glue) is emitted into `web/wasm/` and imported from `worklet.ts`. The Vite `root` is `web/`; `index.html`, `main.ts`, and the feature folders sit directly under it (no inner `src/`).

## DSP layer (Rust → WASM)

`dsp_core` exposes a pure, deterministic function shape with no I/O, globals, or clock reads (calibration §1):

```rust
// dsp_core — host-agnostic. Compiled to BOTH wasm32 and native from this source.
pub struct RenderRequest {
    pub sample_rate: f64,        // host rate: 44100, 48000, 88200, 96000…
    pub seed: u64,               // seeds ALL per-hit variance (spec §8, §10)
    pub variance_depth: f32,     // 0.0 = sterile / fully repeatable (spec §10)
    pub block_size: usize,       // process() quantum; 128 for the AudioWorklet
    pub events: Vec<TrigEvent>,  // (sample_index, voice, params, accent/velocity)
    pub length_samples: usize,
}

pub fn render(req: &RenderRequest) -> Vec<f32>;             // main mix
pub fn render_voice(req: &RenderRequest, v: Voice) -> Vec<f32>; // one direct out (spec §2.1)
```

`dsp_wasm` wraps that core in the streaming `Engine` the worklet drives per render quantum:

```rust
#[wasm_bindgen]
pub struct Engine { /* owns a dsp_core engine: voices, mixer */ }

#[wasm_bindgen]
impl Engine {
    pub fn new(sample_rate: f32) -> Engine;
    pub fn process(&mut self, out_left: &mut [f32], out_right: &mut [f32]);
    pub fn handle_message(&mut self, bytes: &[u8]); // control → DSP
    pub fn drain_events(&mut self) -> Vec<u8>;      // DSP → main (diagnostics, voice-fired)
    pub fn load_sample(&mut self, voice: u32, pcm: &[f32], sample_rate: f32); // captured hat/crash/ride
}
```

The streaming `Engine` and the offline `render()` are the same DSP scheduled two ways: the worklet pushes `TrigEvent`s as messages arrive; `render()` takes the whole `events` list up front. Both must agree to the parity tolerance in §7 of the calibration doc.

Rules the core must follow (these encode the spec's most-emphasised correctness claims and the harness's preconditions):

- **Deterministic given inputs.** No reads from `Date`, no unseeded RNG. The variance layer draws only from the seeded PRNG. Treat any nondeterminism as a P0 bug — every test depends on it.
- **No allocation in `process()` / steady-state render.** All buffers are pre-sized at construction. Events emitted from `process()` are pushed into a fixed-capacity ring buffer that `drain_events` consumes between callbacks. A native test runs under an allocator that flags heap traffic inside the render scope (calibration §4.10).
- **No panics in `process()`.** Indexing uses checked construction at setup and `unsafe` `get_unchecked` in hot loops where bounds are proven. No `NaN`/`Inf` ever reaches the output.
- **`f32` audio buffers** to match `AudioWorkletProcessor`; `sample_rate` is carried as `f64`. Analog voices run **oversampled (8×; 4× for clap and the PCM resampler)** and decimate back to host rate with a polyphase FIR (spec §2.2).
- **Vendored transcendentals.** `sin`/`exp`/`tanh` use fixed polynomial approximations in `mathx` so the `wasm32` and native builds compute the *same bits* (calibration §7.1); fast-math / FP reordering is disabled in both builds.

Continuous panel controls (tune, decay, tone, snappy, levels) route through a per-parameter smoother (one-pole or linear ramp) to avoid zipper noise on knob moves; the per-trigger semantics (TUNE meaning, accent behaviour) are defined per voice in [audio_engine_spec.md](audio_engine_spec.md) §3–§6.

### Voices (summary — the spec is authoritative)

The 909 is a **hybrid**: **seven analog voices** (bass drum, snare, three toms, rim shot, hand clap) and **three 6-bit PCM voices** (a shared hi-hat producing closed + open, crash, ride). The architecture treats the two families differently, exactly as the hardware does:

- **Analog voices** are physically-informed behavioral DSP built from the shared §3 blocks (triangle-core VCO → diode clipper → enveloped, distorting VCA), reset on every trigger, oversampled, and calibrated to spec numbers (regime B) and — where captures exist — to the **TR-8** (regime C; a 909 proxy, not a real unit).
- **PCM voices** are *not synthesised*. They play back self-captured recordings of the **TR-8** (the calibration target; capture guide; spec §6). Crash/ride keep their captured envelope and tune by plain varispeed, **plus an added independent DECAY control** (TR-8 parity, decoupled from tune); the hi-hat sample is dried out and re-enveloped to produce CH and OH from one source (now with **independent CH/OH tune**), with a mutual-exclusion choke group. No output low-pass is re-applied — whatever HF rolloff and quantisation the capture has is already in it. (On a TR-8 that is its ACB rolloff, **not** authentic 909 6-bit grit; spec §6.1.)

This document does **not** restate per-voice models, parameter ranges, or DSP technique — those live in [audio_engine_spec.md](audio_engine_spec.md), which is the single source of truth for the engine. The architecture's job is the platform, language, framework, UI, MIDI, and test harness *around* that engine (the layers the spec and calibration docs explicitly exclude from their scope).

## Audio runtime (AudioWorklet)

The worklet processor is thin. Its job is to:

1. Receive the compiled `dsp_wasm` module (via `processorOptions`) and instantiate one `Engine`.
2. Receive the captured hat/crash/ride PCM (loaded on the main thread, handed over once) into the engine via `load_sample`.
3. Allocate the WASM-side output buffers once at construction.
4. On each `process()` call: forward queued messages into the engine, run `engine.process()`, copy WASM memory into the `Float32Array` outputs Web Audio gives us, and post any drained events back to the main thread.
5. Never block, never allocate, never `await`.

The worklet feeds a single `AudioWorkletNode` connected directly to `audioContext.destination`. No intermediate Web Audio nodes — the mixer, per-voice direct outs, and output saturation are internal to WASM (spec §2.1, §7). This keeps routing inside one language and avoids redundant buffer copies.

## Main-thread layer (TypeScript)

The main thread owns:

- **AudioContext lifecycle.** Created on first user gesture (Web Audio autoplay policy). The worklet module and WASM binary are fetched and compiled here, then handed off. The captured cymbal/hat samples are fetched and decoded here and passed into the engine.
- **UI.** Per-voice control panels (the authentic knob set per voice from spec §4/§6, plus the clearly-flagged extended controls from §9) and a trigger surface for auditioning voices. Control changes are throttled appropriately (knob drag at animation-frame rate; triggers forwarded immediately).
- **MIDI.** `navigator.requestMIDIAccess()`, port selection, and the mapping between MIDI and engine messages. Incoming notes map to voice triggers via a drum map (GM-drum-style, configurable). MIDI clock, transport, and any sequenced MIDI out depend on the sequencer/transport layer, which is out of scope here (see the scope note below).
- **Kit state.** The current value of every control plus MIDI routing. The main thread is the source of truth for what the user sees; the worklet holds the DSP-side mirror only as a target for its smoothers. On boot or after a tab is restored, the main thread replays the full kit into the worklet.

UI framework choice (React, Svelte, Solid, or plain DOM) is deliberately not pinned here — it doesn't cross the worklet boundary and can be revisited per iteration.

## Control & event protocol

Messages between main thread and worklet are encoded as compact binary (a tagged-union over a small `ArrayBuffer`) rather than JSON: zero parsing cost on the audio side, no per-message GC pressure, and a stable schema defined once in Rust (`#[repr(C)]` enums) and mirrored in a generated TS file. Two channels, both over the same `MessagePort`.

**Main → Worklet (control):**
- `Trigger { voice, accent }` — fire a drum voice now (or at a scheduled offset). `accent` is the binary 909 accent; in extended mode a continuous velocity maps onto the same accent path (spec §2.3). There is no pitch — drum "tune" is a per-voice parameter, not a per-trigger one.
- `ParamSet { voice, param_id, value }` — any continuous control. The valid `param_id`s per voice follow the **TR-8 control surface** (the calibration target, spec §1), which adds TUNE/DECAY to voices the original 909 lacked them on: kick TUNE/ATTACK/DECAY/LEVEL; snare TUNE/TONE/SNAPPY/**DECAY**/LEVEL; tom TUNE/DECAY/LEVEL; rim **TUNE/DECAY**/LEVEL; clap **TUNE/DECAY**/LEVEL; hat CH/OH LEVEL + CH/OH DECAY + **CH/OH TUNE** (independent); crash & ride TUNE/**DECAY**/LEVEL — plus extended controls flagged off by default (spec §9). The TR-8's per-voice **COMP is deliberately not implemented**; snare **TONE** exists in the model but has no TR-8 control (not regime-C-fittable).
- `GlobalSet { id, value }` — ACCENT level, total-accent amount, output drive, master level, **`variance_depth`**, **`seed`** (the last two make live output match a deterministic offline render when needed).

This is the in-scope control surface: trigger voices and set parameters. Transport, clock, and pattern messages belong to the sequencer/transport layer and are deliberately not defined here (see the scope note below).

**Worklet → Main (events):**
- `VoiceFired { voice, accent }` — emitted when a voice fires, for optional UI feedback.
- `XRun` — diagnostic, emitted if a process callback overran.

Note the **absence** of the prior melodic messages — there is no pitch bend, modulation, glide, or per-note pitch here; those concepts don't exist on a 909.

For high-frequency display-only state (e.g. per-voice activity / VU), a `SharedArrayBuffer` ring is a viable optimisation later (it's why cross-origin isolation is configured up front, below). It is not needed initially — `postMessage` at event rate is well under any pressure point.

## Sequencer & clock

Out of scope for this document. No sequencer, transport, or clock behaviour is specified or assumed at this stage — not its location (worklet vs. main thread), timing model, pattern representation, accent handling, MIDI sync, or protocol. The engine is driven purely by discrete triggers: the `Trigger` message at runtime, and the `events` list offline. Whatever schedules those triggers will be defined separately; the protocol, UI, and MIDI sections above intentionally cover only the parts that decision does not touch.

## Build & tooling

- **Rust → WASM (ship):** `wasm-pack build crates/dsp_wasm --target web --release --out-dir ../../web/wasm`, invoked from a `web/` npm script. `dsp_wasm` depends on `dsp_core`; output lands in `web/wasm/` (gitignored).
- **Rust → native (test + calibrate):** `cargo test` against `dsp_core` for the bulk of the suite, and `cargo run --release -p render -- …` for the offline render binary that dumps WAVs. Fast-math/unsafe FP reordering is disabled in both targets; transcendentals are vendored so WASM and native agree bit-for-bit (calibration §7.1).
- **Web app:** Vite for dev server, build, and TS compilation. The AudioWorklet file is a separate entry so it can be loaded via `audioWorklet.addModule()`.
- **Analysis:** a Python package (`analysis/`, using numpy / scipy / soundfile / librosa) consuming WAVs and emitting metrics JSON. DSP and analysis are kept in *different languages on purpose* so a bug isn't mirrored in both the synth and its own test (calibration §2.2).
- **MCP harness (recommended):** a custom `dsp-harness` MCP server (`harness/`) wrapping the render binary and analysis lib behind typed tools (`render`, `features`, `compare`, `tune`, `bless`, `run_suite`). This is the highest-value piece of tooling — it lets Claude Code branch on structured JSON instead of scraping stdout. A companion **`tr8-capture` MCP server** drives the TR-8 over MIDI and records one-hit WAVs + manifest rows into `references/` (automating regime-C *acquisition*; see its design doc). Optional Playwright/browser MCP covers in-browser AudioWorklet parity (§7.2); Git keeps golden updates auditable.
- **Cross-origin isolation:** the dev server and production hosting serve `Cross-Origin-Opener-Policy: same-origin` and `Cross-Origin-Embedder-Policy: require-corp` so `SharedArrayBuffer` is available if/when the display-state ring is added. Configured in `vite.config.ts`.
- **CI matrix:** run the suite across sample rates {44.1, 48, 88.2, 96 kHz} and block sizes {64, 128, 256, 512}, native + WASM. Cheap invariant tests run in `cargo test`; heavier spectral fits sit behind a `--full` flag (nightly / on calibration PRs).

## Testing & calibration

The fidelity strategy is owned by [dsp-calibration-and-testing-strategy.md](dsp-calibration-and-testing-strategy.md); the architecture only needs to guarantee the conditions that make it possible — the pure, deterministic, dual-target `dsp_core`, the offline `render` binary, and the analysis/harness scaffolding above. Calibration runs against **three oracles**:

- **Regime A — invariants** (no hardware, no spec numbers): determinism, per-trigger phase reset, DC-free outputs, aliasing floor under oversampling, buffer-size and sample-rate independence, clean denormal-free tails, choke behaviour, parameter monotonicity/semantics, realtime budget, and no allocation in `process()`. These are **hard CI gates**, never "blessed away".
- **Regime B — spec targets** (autonomous numeric optimisation): the explicit numbers in the engine spec (e.g. kick 50–60 Hz with base pitch invariant under TUNE, snare 175/330 Hz, toms at 1:1.5:2.77, rim 220/500/1000 Hz, clap 8–10 ms bursts). Each maps to a feature the analysis lib measures and a parameter that moves it, closed in a render→analyse→adjust loop.
- **Regime C — hardware match** (autonomous *after* captures land in `references/`, now acquired by the `tr8-capture` MCP server): feature distance to a recording of the **TR-8** — Roland's ACB model of the 909, our calibration target and 909 *proxy* (timbre, decay slope, the kick's non-exponential punch contour, resampler null tests for the PCM voices). The DSP model stays 909-circuit-based; the TR-8 supplies numbers, and every TR-8↔909 divergence is flagged, never treated as 909 ground truth.

Goldens are frozen renders plus their metric vectors, regenerated only by an explicit, reviewed `--bless` accompanied by a before/after diff report. The single human gate is one glance at that report per intended sonic change; everything else runs unattended. The only other irreducibly-human inputs are the reference captures themselves, final blind-listening sign-off, and the licensing/trademark review.

## References & captures

The DSP is **not** ported from an upstream library and there are **no repos to clone** (this differs from the project this framework was adapted from). The analog voices are modeled from published circuit analyses (Network-909) and ROM-extraction work (Colin Fraser), as documented and cited in [audio_engine_spec.md](audio_engine_spec.md); the PCM voices are built from recordings made from the **calibration target — a Roland TR-8** (Roland's ACB model of the 909, a 909 *proxy*, not a real unit), captured via the `tr8-capture` MCP server. The TR-8 also defines the control surface (every voice gets TUNE/DECAY; COMP is excluded) per spec §1/§9, while the DSP model stays 909-circuit-based.

Captures live under `references/<voice>/` with a row-per-set `manifest.csv` ([reference_manifest.csv](reference_manifest.csv) is the template). The capture protocol — individual outputs, 24/96, no denoise, full tails, round-robins — is in [capture-guide.md](capture-guide.md). Each set carries a `role` the harness keys off:

- `ship_asset` — the captured playback source for a PCM voice (resampled / dried-and-re-enveloped at runtime).
- `fit` — drives regime-C parameter fitting for an analog voice; auto-fires when the files appear.
- `validate` — reference-only checks (resampler tune↔decay, accent A/B, re-enveloped CH); never shipped.

Two tiers: the **sampled voices (hi-hat, crash, ride) are mandatory** — they are PCM playback in hardware and cannot be synthesised, so without captures there is no hi-hat/crash/ride at all. (Captured from a TR-8 these carry its ACB rendering, **not** authentic 6-bit ROM grit — the integrity checks become report-only there; see spec §6.1 and calibration §6.6.) The **analog-voice captures are recommended** — the engine hits the spec's numeric targets without them (regime B), but they are the only way to match a *particular* unit (regime C). The fitter picks up whatever sets are present, so analog captures can be added incrementally.

> **Licensing posture (from spec §6.1, restated, not legal advice):** a self-recorded capture of the unit's analog output is generally regarded as your own sound recording, commonly considered a lower-risk posture than redistributing Roland's ROM bits — but this is a characterisation, not settled fact, and both the recording-vs-derivative question and trademark use should be reviewed with counsel. Keep "Roland"/"TR-909" out of the product name and carry the usual "not affiliated; trademarks belong to their owners" disclaimer.

## Build order

Derived from the calibration strategy's ordering guidance (build the measurement harness before tuning a single oscillator, and prove regime A/B before chasing regime C):

1. **Harness + skeleton first.** Stand up `dsp_core` (pure, deterministic) with the `RenderRequest`/`render` shape, the `render` binary, the Python analysis lib, the golden store, and the `dsp-harness` MCP server. Get the regime-A invariants passing on a trivial voice.
2. **Shared blocks (§3).** Implement and solo-test the primitives (VCO+reset, diode clipper, envelopes incl. punch, shared noise, bridged-T, distorting VCA) before composing voices.
3. **Analog voices to spec targets (regime B).** Kick (base-pitch-invariant-under-TUNE is the headline test), snare, the three toms from one parameterised model, rim, clap.
4. **PCM playback wrapper (§6).** Varispeed resampler, hat dry-out + re-envelope, choke group, capture-integrity QA — testable with synthetic signals before any real capture exists, then validated against captures.
5. **Ship shell + parity.** `dsp_wasm` `Engine`, the AudioWorklet, the binary protocol, and the native↔WASM (then in-browser) parity tests.
6. **UI + MIDI.** The per-voice panel, a trigger surface, and drum-map MIDI — driving the engine through the same trigger interface the tests use. (The sequencer/transport layer is a later, separately-specified stage.)
7. **Regime-C fitting** as captures land, and the regression suite to hold the line.

No part of this contradicts the long-term shape: the worklet boundary and the binary protocol are unchanged from the framework; the DSP core is pure and dual-target; and the engine itself is specified entirely by the sibling docs.
