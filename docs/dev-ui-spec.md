# Dev UI Spec (temporary)

A throwaway control surface for auditioning the engine during development. **Not** the
shipping UI — no styling polish, persistence, patterns, or theming required. Built on
the same trigger/param interface the tests use, so anything proven here is proven in the
engine (architecture.md, "Control & event protocol").

## Scope / non-goals

- **In:** one trigger per voice (button + key), essential per-voice sliders, accent
  toggle per voice, a global master level, and a couple of determinism controls.
- **Out:** sequencer / transport / clock (out of scope per architecture.md), MIDI,
  persistence, kit save/load, visual VU. UI framework is unpinned — plain DOM is fine.

## Voices & key map

One key per voice, laid out left-to-right along the QWERTY row in kit order. Each voice
also has an on-screen **Trigger** button doing the same thing.

| Key | Voice | Engine voice id | Notes |
|---|---|---|---|
| `Q` | Kick | `kick` | |
| `W` | Snare | `snare` | |
| `E` | Closed Hat | `hat` (CH) | shares one PCM source + choke group with Open Hat |
| `R` | Open Hat | `hat` (OH) | triggering CH chokes OH and vice versa (engine-side) |
| `T` | Tom Low | `tom_low` | |
| `Y` | Tom Mid | `tom_mid` | |
| `U` | Tom High | `tom_high` | |
| `I` | Rim | `rim` | |
| `O` | Clap | `clap` | |
| `P` | Crash | `crash` | |
| `[` | Ride | `ride` | |

## Per-voice controls

The **TR-8 control surface** per voice (spec §4 / §6 / §9): every voice exposes TUNE/DECAY,
plus the per-voice extras. The TR-8 **COMP is not implemented**; snare **TONE** is present
(909 feature) but not TR-8-calibratable. Sliders are **normalized
0.0–1.0** representing knob position (min → max); the engine maps position to its internal
range. Default **0.5** (12 o'clock) unless noted. Each voice also gets an **Accent** toggle
(off by default) that sets the binary `accent` flag on that voice's trigger.

| Voice | Sliders (`param_id`) | Accent | Trigger |
|---|---|---|---|
| Kick | `TUNE`, `ATTACK`, `DECAY`, `LEVEL` | toggle | `Q` / button |
| Snare | `TUNE`, `TONE`, `SNAPPY`, `DECAY`, `LEVEL` | toggle | `W` / button |
| Hi-Hat | `CH_DECAY`, `OH_DECAY`, `CH_LEVEL`, `OH_LEVEL`, `CH_TUNE`, `OH_TUNE` | toggle | `E` (CH), `R` (OH) |
| Tom Low | `TUNE`, `DECAY`, `LEVEL` | toggle | `T` / button |
| Tom Mid | `TUNE`, `DECAY`, `LEVEL` | toggle | `Y` / button |
| Tom High | `TUNE`, `DECAY`, `LEVEL` | toggle | `U` / button |
| Rim | `TUNE`, `DECAY`, `LEVEL` | toggle | `I` / button |
| Clap | `TUNE`, `DECAY`, `LEVEL` | toggle | `O` / button |
| Crash | `TUNE`, `DECAY`, `LEVEL` | toggle | `P` / button |
| Ride | `TUNE`, `DECAY`, `LEVEL` | toggle | `[` / button |

The hat is one source feeding both CH and OH, but the TR-8 exposes **independent CH and OH
TUNE** (and decay/level), so the dev UI gives `CH_TUNE` and `OH_TUNE` as separate sliders
sitting with the hat block — the engine resamples the one dry texture at each hat's rate
(spec §6.3/§6.4). **Rim, clap, and the cymbals now carry TUNE/DECAY** because the TR-8
does (spec §9) — these are no longer LEVEL-only. The TR-8's per-voice **COMP** is
intentionally absent (not modelled), and snare **TONE** has no TR-8 control but is kept as
a 909-circuit feature for completeness.

## Global controls

| Control | Engine message | Range / default | Why |
|---|---|---|---|
| Master Level | `GlobalSet master_level` | 0.0–1.0, default 0.8 | the requested global level |
| Accent Level | `GlobalSet accent_level` | 0.0–1.0, default 0.75 (~3 o'clock) | depth applied when a voice's accent toggle is on; lets you A/B "brighter, not just louder" (spec §11.5) |
| Variance Depth | `GlobalSet variance_depth` | 0.0–1.0, default 0.0 | 0 = sterile/deterministic; matches offline renders bit-for-bit for debugging (spec §10) |
| Seed | `GlobalSet seed` | integer field, default 0 | reproducible per-hit variance so a live audition matches an offline render |

Variance/seed are dev conveniences but cheap and high-value given the determinism
requirements — keep them.

## Interaction rules

- **Trigger on `keydown`**, and **suppress auto-repeat** (ignore repeated keydown while a
  key is held) so a held key doesn't machine-gun the voice. Trigger fires immediately.
- **Don't fire voice keys while a text input is focused** (the Seed field), so typing a
  seed doesn't trigger drums.
- A voice's trigger sends `Trigger { voice, accent }` with `accent` taken from that voice's
  toggle.
- Sliders send `ParamSet { voice, param_id, value }` on input, **throttled to
  animation-frame rate** (architecture.md). Globals send `GlobalSet { id, value }`.
- Mouse and keyboard are equivalent — the button and the key both emit the same `Trigger`.

## Suggested layout

```
┌─ Globals ───────────────────────────────────────────────┐
│  Master [====|====]   Accent [======|==]                 │
│  Variance [|========]   Seed [ 0        ]                 │
└──────────────────────────────────────────────────────────┘
┌─ Kick (Q) ─────┐ ┌─ Snare (W) ────┐
│ TUNE   [==|==] │ │ TUNE   [==|==] │
│ ATTACK [==|==] │ │ TONE   [==|==] │
│ DECAY  [==|==] │ │ SNAPPY [==|==] │
│ LEVEL  [==|==] │ │ DECAY  [==|==] │
│ [Accent] (Q)   │ │ LEVEL  [==|==] │
└────────────────┘ │ [Accent] (W)   │
                   └────────────────┘
┌─ Hi-Hat (E=CH / R=OH) ─────────────────────┐
│ CH DEC  [==|==]    OH DEC  [==|==]          │
│ CH LVL  [==|==]    OH LVL  [==|==]          │
│ CH TUNE [==|==]    OH TUNE [==|==]          │
│ [Accent] (E) (R)                            │
└─────────────────────────────────────────────┘
┌ Tom L (T) ┐ ┌ Tom M (Y) ┐ ┌ Tom H (U) ┐ ┌ Rim (I) ┐ ┌ Clap (O) ┐
   …same 3-slider tom block…              ┌ Crash (P) ┐ ┌ Ride ([) ┐
```

Group panels by voice, label each with its key, and put the global strip on top. Exact
arrangement doesn't matter — this is scaffolding.
