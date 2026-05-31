"""
Session: the stateful core behind the MCP tool surface (§4). One host drives one TR-8, so
one Session is active at a time. Every method returns plain dict/JSON-able data — the agent
branches on structure, never scrapes text (calibration §9).

Design references in comments are to `tr8-capture-mcp-design.md` unless noted.
"""

from __future__ import annotations

import time
import uuid
from pathlib import Path

import numpy as np
import soundfile as sf

from . import analysis, backends, maps
from .manifest import upsert_row

_SUBTYPE = {16: "PCM_16", 24: "PCM_24", 32: "PCM_32"}


class Session:
    def __init__(self, *, midi: backends.MidiBackend, audio: backends.AudioBackend,
                 references_dir: str, sample_rate: int, bit_depth: int,
                 midi_channel: int, channels: int, sim_state=None):
        self.id = uuid.uuid4().hex[:12]
        self.midi = midi
        self.audio = audio
        self.references_dir = Path(references_dir)
        self.sample_rate = sample_rate
        self.bit_depth = bit_depth
        self.midi_channel = midi_channel
        self.channels = channels
        self.sim_state = sim_state
        self.simulated = bool(getattr(midi, "simulated", False) or getattr(audio, "simulated", False))
        # accent encoding — refined by probe_accent (§7.3); conservative defaults until then.
        self.accent_encoding = {
            "velocity_off": 100, "velocity_on": 127,
            "accent_cc_off": 0, "accent_cc_on": maps.ACCENT_ON_DEPTH,
            "resolved_by_probe": False,
        }
        self.settle_ms = 150.0
        self.tail_guard_s = 1.5      # capture-guide §1: 1–2 s of silence after the sound
        self.max_window_s = 8.0
        self.min_window_s = 0.4

    # ------------------------------------------------------------------ helpers
    def _subtype(self) -> str:
        return _SUBTYPE.get(self.bit_depth, "PCM_24")

    def _sim_warnings(self) -> list[str]:
        if self.simulated:
            return ["SIMULATED BACKEND: audio is synthesised, NOT a real TR-8 capture. "
                    "Do not ship these files or treat them as an oracle."]
        return []

    def _settle(self):
        time.sleep(self.settle_ms / 1000.0)

    def _write_wav(self, path: Path, data: np.ndarray):
        path.parent.mkdir(parents=True, exist_ok=True)
        sf.write(str(path), data, self.sample_rate, subtype=self._subtype())
        if self.simulated:
            path.with_suffix(path.suffix + ".SIMULATED").write_text(
                "Synthesised by the tr8-capture simulation backend. Not a real TR-8 capture.\n")

    # ------------------------------------------------------------------ §2 neutralize
    def neutralize(self) -> dict:
        sent, notes = [], []
        for label, cc, val in maps.NEUTRALIZE_CCS:
            self.midi.send_cc(cc, val)
            sent.append({"cc": cc, "value": val, "label": label})
            if cc in maps.VERIFY_NO_EFFECT:
                notes.append(f"CC{cc} ({label}) set to {val}; VERIFY this is the no-effect "
                             f"position on the panel (open question §8).")
        notes.append("Scatter forced off (CC70/69/68=0): it re-triggers/re-orders steps and "
                     "would destroy round-robin isolation.")
        notes.extend(self._sim_warnings())
        return {"sent": sent, "notes": notes}

    # ------------------------------------------------------------------ §3 params
    def set_voice_params(self, voice: str, params: dict | None, accent: str = "off") -> dict:
        if voice not in maps.VOICE_CC:
            return {"sent": [], "unmapped": [{"param": "voice", "reason": f"unknown voice {voice!r}"}],
                    "warnings": [f"unknown voice {voice!r}"]}
        params = dict(params or {})
        ccmap = maps.VOICE_CC[voice]
        sent, unmapped, warnings = [], [], []

        # LEVEL default by tier if omitted (§5 step 2)
        if "LEVEL" not in params or params.get("LEVEL") in (None, ""):
            params["LEVEL"] = (maps.DEFAULT_LEVEL_TOKEN_SAMPLED if maps.is_sampled(voice)
                               else maps.DEFAULT_LEVEL_TOKEN_ANALOG)

        # OH: force longest tail source (§3 / capture-guide §2)
        if voice == "hat_open":
            params["DECAY"] = "max"
            warnings.append("OH DECAY forced to max for the longest-tail shared source (§3).")

        for col_param, token in params.items():
            up = col_param.upper()
            cc = ccmap.get(up)
            if cc is None:
                if token in (None, ""):
                    continue  # knob simply doesn't exist for this voice; not an error
                reason = ("snare TONE has no dedicated TR-8 CC — run probe_param across the SD "
                          "CCs; if SNAPPY (or another) moves the drum↔snappy balance, capture "
                          "that in its place, else fall back to regime B (§0(3))."
                          if (voice == "snare" and up == "TONE")
                          else f"{up} has no CC on {voice} (probe by measured function before "
                               f"concluding unmappable, §0(3)).")
                unmapped.append({"param": up, "reason": reason})
                continue
            try:
                val = maps.resolve_cc_value(token)
            except ValueError as e:
                unmapped.append({"param": up, "reason": str(e)})
                continue
            if val is None:
                continue
            self.midi.send_cc(cc, val)
            sent.append({"cc": cc, "value": val, "param": up})
            if (voice, up) in maps.ADDED_CONTROLS:
                warnings.append(maps.ADDED_CONTROLS[(voice, up)])

        # COMP is neutralised and never modelled (it lives in neutralize(); reminder here)
        if "comp" in ccmap:
            warnings.append(f"{voice} COMP (CC{ccmap['comp']}) neutralised, not modelled (spec §9).")

        # ACCENT global depth
        depth = self.accent_encoding["accent_cc_on" if accent == "on" else "accent_cc_off"]
        self.midi.send_cc(maps.ACCENT_CC, depth)
        sent.append({"cc": maps.ACCENT_CC, "value": depth, "param": "ACCENT_DEPTH"})
        if accent == "on" and not self.accent_encoding["resolved_by_probe"]:
            warnings.append("Accent encoding not yet resolved by probe_accent — using defaults "
                            "(velocity + ACCENT CC71). Run probe_accent before trusting accent sets (§7.3).")
        if maps.is_sampled(voice):
            warnings.append("Sampled voice: this is a TR-8 ACB capture — NO authentic 6-bit ROM / "
                            "15 kHz integrity. verify_capture_integrity is REPORT-ONLY here (§0(1)).")
        return {"sent": sent, "unmapped": unmapped, "warnings": warnings}

    # ------------------------------------------------------------------ §3 trigger
    def trigger(self, voice: str, accent: str = "off", count: int = 1,
                interval_ms: float | None = None) -> dict:
        note = maps.note_for_voice(voice)
        vel = self.accent_encoding["velocity_on" if accent == "on" else "velocity_off"]
        fired, t0 = [], time.time()
        for i in range(count):
            self.midi.send_note(note, vel)
            fired.append({"note": note, "velocity": vel, "t_ms": round((time.time() - t0) * 1000, 2)})
            if interval_ms and i < count - 1:
                time.sleep(interval_ms / 1000.0)
        return {"fired": fired}

    def _capture_window(self, voice: str, accent: str, window_s: float) -> np.ndarray:
        note = maps.note_for_voice(voice)
        vel = self.accent_encoding["velocity_on" if accent == "on" else "velocity_off"]
        self.midi.send_note(note, vel)             # one shot
        return self.audio.record(window_s)         # blocks ~window_s -> inter-hit spacing >= window

    def _size_window(self, voice: str, accent: str) -> tuple[float, dict]:
        """§5 step 4: fire one hit, measure decay to floor, window = decay + guard."""
        probe = self._capture_window(voice, accent, min(self.max_window_s, 3.0))
        d = analysis.decay_tau(probe, self.sample_rate)
        est = d.get("est_decay_s") or 0.5
        window = float(np.clip(est + self.tail_guard_s, self.min_window_s, self.max_window_s))
        return window, {"est_decay_s": est}

    # ------------------------------------------------------------------ §5 capture_set
    def capture_set(self, row: dict) -> dict:
        row = {k.lower(): v for k, v in row.items()}
        set_id = row.get("set_id") or "set"
        voice = row.get("voice")
        accent = (row.get("accent") or "off").strip().lower()
        try:
            hits = int(row.get("hits") or 1)
        except ValueError:
            hits = 1
        warnings: list[str] = []
        files: list[str] = []

        if voice not in maps.VOICE_CC:
            return {"set_id": set_id, "files": [], "measured": {},
                    "warnings": [f"unknown voice {voice!r}; cannot capture"], "unmappable": True}

        # 1. neutralize
        neu = self.neutralize()
        # 2. params
        params = {maps.COLUMN_TO_PARAM[c]: row.get(c) for c in maps.MANIFEST_KNOB_COLUMNS
                  if c in maps.COLUMN_TO_PARAM}
        svp = self.set_voice_params(voice, params, accent=accent)
        warnings.extend(svp["warnings"])
        for um in svp["unmapped"]:
            warnings.append(f"unmapped param {um['param']}: {um['reason']}")
        # a set is 'unmappable' only if an *intended* (non-empty) column had no CC
        unmappable = any(row.get(c) not in (None, "") and
                         maps.VOICE_CC[voice].get(maps.COLUMN_TO_PARAM[c]) is None
                         for c in maps.MANIFEST_KNOB_COLUMNS if c in maps.COLUMN_TO_PARAM)

        # 3. settle
        self._settle()
        # 4. window-size probe
        window_s, wnotes = self._size_window(voice, accent)

        # 5. capture NN genuine round-robin hits
        hit_bufs = []
        voice_dir = self.references_dir / voice
        for nn in range(1, hits + 1):
            buf = self._capture_window(voice, accent, window_s)
            floor_db = analysis.noise_floor_dbfs(buf, self.sample_rate)
            sliced, onset = analysis.slice_hit(buf, self.sample_rate, floor_db=floor_db)
            if onset is None or onset == 0 and analysis.peak_dbfs(buf) < -50:
                warnings.append(f"hit {nn:02d}: no clear onset detected (peak "
                                f"{analysis.peak_dbfs(buf):.1f} dBFS) — check trigger/levels.")
            path = voice_dir / f"{set_id}_{nn:02d}.wav"
            self._write_wav(path, sliced)
            files.append(str(path))
            hit_bufs.append(analysis.to_mono(sliced))

        # 6. measure
        peak = max((analysis.peak_dbfs(b) for b in hit_bufs), default=-np.inf)
        clip = any(analysis.is_clipping(b) for b in hit_bufs)
        rr = analysis.roundrobin_corr_matrix(hit_bufs)
        rr_verdict = analysis.roundrobin_verdict(rr)
        decays = [analysis.decay_tau(b, self.sample_rate).get("est_decay_s") for b in hit_bufs]
        est_decay = float(np.nanmedian([d for d in decays if d is not None])) if any(decays) else None
        hf = float(np.nanmedian([analysis.hf_corner_hz(b, self.sample_rate) or np.nan for b in hit_bufs]))
        nfloor = float(np.nanmedian([analysis.noise_floor_dbfs(b, self.sample_rate) for b in hit_bufs]))
        integ = analysis.quantization_floor(hit_bufs[0], self.sample_rate) if hit_bufs else {}

        # 7/8. warnings for divergences
        if clip:
            warnings.append(f"CLIPPING detected (peak {peak:.2f} dBFS) — lower input gain and re-run.")
        if rr_verdict == "near-identical":
            warnings.append("Round-robins are near-identical (corr≈1) — the ACB voice renders "
                            "almost no hit-to-hit variation; the engine's synthetic per-hit "
                            "variance (spec §10) must carry the 'alive' quality (§0(4)).")
        if integ.get("looks_scrubbed"):
            warnings.append("Capture looks scrubbed (NR/gate signature) — the zero-input-processing "
                            "rule was violated upstream; do not ship (capture-guide §1).")
        if voice in ("crash", "ride") and row.get("decay") not in (None, ""):
            warnings.append("Cymbal DECAY is the ADDED independent control (decoupled from TUNE on "
                            "the TR-8); the old tune→decay coupling oracle becomes a neutral-decay "
                            "check only (§0(2)).")
        if unmappable:
            warnings.append("Set has an intended knob with no TR-8 CC — falls back to regime B "
                            "unless probe_param re-routes it by measured function (§0(3)).")

        # exact CCs sent, echoed into the manifest notes (§5.7) — more precise than tokens
        cc_echo = "; ".join(f"{s['param']}=CC{s['cc']}:{s['value']}"
                            for s in svp["sent"] if "param" in s)
        note_bits = [row.get("notes", "").strip(), f"CCs[{cc_echo}]",
                     f"window={window_s:.2f}s", f"peak={peak:.1f}dBFS", f"rr={rr_verdict}"]
        if self.simulated:
            note_bits.append("[SIMULATED — not a real TR-8 capture]")
        new_notes = " | ".join(b for b in note_bits if b)

        out_row = dict(row)
        out_row["notes"] = new_notes
        upsert_row(self.references_dir / "manifest.csv", out_row)

        warnings.extend(self._sim_warnings())
        return {
            "set_id": set_id,
            "files": files,
            "measured": {
                "peak_dbfs": round(peak, 2) if np.isfinite(peak) else None,
                "est_decay_s": round(est_decay, 4) if est_decay else None,
                "rr_corr_matrix": rr,
                "rr_verdict": rr_verdict,
                "hf_corner_hz": round(hf, 1) if np.isfinite(hf) else None,
                "noise_floor_db": round(nfloor, 2) if np.isfinite(nfloor) else None,
                "quant_floor_db": (round(integ["quant_floor_db"], 2)
                                   if integ.get("quant_floor_db") not in (None,) and
                                   np.isfinite(integ.get("quant_floor_db", np.nan)) else None),
                "est_bits": (round(integ["est_bits"], 1) if integ.get("est_bits") else None),
                "window_s": round(window_s, 3),
                "clipping": clip,
            },
            "unmappable": unmappable,
            "warnings": warnings,
        }

    # ------------------------------------------------------------------ run_manifest
    def run_manifest(self, manifest_path: str, filter_substr: str | None = None) -> dict:
        from .manifest import read_manifest
        rows = read_manifest(manifest_path)
        sets, unmappable_sets = [], []
        for r in rows:
            sid = r.get("set_id", "")
            if filter_substr and filter_substr not in sid and filter_substr not in r.get("voice", ""):
                continue
            res = self.capture_set(r)
            status = "unmappable" if res.get("unmappable") else "ok"
            sets.append({"set_id": sid, "status": status, "warnings": res["warnings"],
                         "files": res["files"]})
            if res.get("unmappable"):
                unmappable_sets.append(sid)
        report = self.references_dir / "reports" / f"capture_{self.id}.json"
        report.parent.mkdir(parents=True, exist_ok=True)
        import json
        report.write_text(json.dumps({"session": self.id, "simulated": self.simulated,
                                       "sets": sets}, indent=2))
        return {"report_path": str(report),
                "sets": [{"set_id": s["set_id"], "status": s["status"],
                          "warnings": s["warnings"]} for s in sets],
                "unmappable_sets": unmappable_sets}

    # ------------------------------------------------------------------ §7 probes
    def measure_latency(self) -> dict:
        self.neutralize()
        self.set_voice_params("kick", {"TUNE": "12", "ATTACK": "12", "DECAY": "12"}, accent="on")
        self._settle()
        buf = self._capture_window("kick", "on", 1.0)
        onset = analysis.detect_onset(buf, self.sample_rate)
        ms = (onset / self.sample_rate * 1000.0) if onset is not None else None
        return {"midi_to_audio_ms": round(ms, 2) if ms is not None else None,
                "warnings": self._sim_warnings()}

    def calibrate_input_level(self, voice: str = "kick") -> dict:
        self.neutralize()
        self.set_voice_params(voice, {"TUNE": "12", "DECAY": "12", "LEVEL": "max"}, accent="on")
        self._settle()
        buf = self._capture_window(voice, "on", 1.5)
        peak = analysis.peak_dbfs(buf)
        clip = analysis.is_clipping(buf)
        headroom = -peak if np.isfinite(peak) else None
        if self.simulated:
            advice = "Simulated path — no real interface gain to set."
        elif clip:
            advice = "Clipping — lower interface gain until accented hits peak around -6..-12 dBFS."
        elif np.isfinite(peak) and peak < -18:
            advice = "Hot voice is quiet — raise gain so accented transients sit ~-6..-12 dBFS, then fix it."
        else:
            advice = "Level OK (~-6..-12 dBFS). Fix the gain here so relative voice levels are preserved."
        return {"peak_dbfs": round(peak, 2) if np.isfinite(peak) else None,
                "headroom_db": round(headroom, 2) if headroom is not None else None,
                "clipping": clip, "advice": advice, "warnings": self._sim_warnings()}

    def _neutral_hit(self, voice: str, overrides: dict | None = None, accent="off",
                     window_s: float = 1.5) -> np.ndarray:
        self.neutralize()
        base = {"TUNE": "12", "DECAY": "12", "LEVEL": "12"}
        if maps.is_sampled(voice):
            base["LEVEL"] = "3"
        if overrides:
            base.update(overrides)
        self.set_voice_params(voice, base, accent=accent)
        self._settle()
        return self._capture_window(voice, accent, window_s)

    def probe_accent(self, voice: str = "kick") -> dict:
        # baseline (accent off): velocity_off, ACCENT=0
        off = self._neutral_hit(voice, accent="off")
        # velocity-only: max velocity, ACCENT still 0
        self.midi.send_cc(maps.ACCENT_CC, 0)
        vel_buf = self._velocity_hit(voice, velocity=127)
        # ACCENT-CC-only: velocity_off, ACCENT depth up
        self.midi.send_cc(maps.ACCENT_CC, maps.ACCENT_ON_DEPTH)
        cc_buf = self._velocity_hit(voice, velocity=self.accent_encoding["velocity_off"])
        sr = self.sample_rate

        def deltas(buf):
            return {
                "centroid_delta": _safe_sub(analysis.spectral_centroid_hz(buf, sr),
                                            analysis.spectral_centroid_hz(off, sr)),
                "thd_delta": _safe_sub(analysis.hf_energy_ratio_db(buf, sr),
                                       analysis.hf_energy_ratio_db(off, sr)),  # HF-grit proxy
                "rms_delta": _safe_sub(analysis.rms_dbfs(buf), analysis.rms_dbfs(off)),
            }
        d_vel, d_cc = deltas(vel_buf), deltas(cc_buf)

        def brightens(d):  # bright/gritty beyond just louder
            return (d["centroid_delta"] or 0) > 50 or (d["thd_delta"] or 0) > 1.0
        vel_bright, cc_bright = brightens(d_vel), brightens(d_cc)
        if vel_bright and cc_bright:
            control = "both"
        elif vel_bright:
            control = "velocity"
        elif cc_bright:
            control = "accent_cc"
        else:
            control = "velocity"  # level-only; engine accent character is a regime-B target

        rec = {"velocity_off": self.accent_encoding["velocity_off"],
               "velocity_on": 127 if control in ("velocity", "both") else self.accent_encoding["velocity_off"],
               "accent_cc": maps.ACCENT_ON_DEPTH if control in ("accent_cc", "both") else 0}
        # persist resolved encoding
        self.accent_encoding.update({"velocity_on": rec["velocity_on"],
                                     "accent_cc_on": rec["accent_cc"], "resolved_by_probe": True})
        warns = self._sim_warnings()
        if control == "velocity" and not vel_bright and not cc_bright:
            warns.append("Neither velocity nor ACCENT CC added brightness/grit on this voice — "
                         "accent appears LEVEL-ONLY; the engine's accent character is a pure "
                         "regime-B target on this hardware (§7.3).")
        return {"control": control,
                "centroid_delta": d_vel["centroid_delta"] if control != "accent_cc" else d_cc["centroid_delta"],
                "thd_delta": d_vel["thd_delta"] if control != "accent_cc" else d_cc["thd_delta"],
                "rms_delta": d_vel["rms_delta"] if control != "accent_cc" else d_cc["rms_delta"],
                "velocity_variant": d_vel, "accent_cc_variant": d_cc,
                "recommended": rec, "warnings": warns}

    def _velocity_hit(self, voice: str, velocity: int, window_s: float = 1.5) -> np.ndarray:
        note = maps.note_for_voice(voice)
        self.midi.send_note(note, velocity)
        return self.audio.record(window_s)

    def probe_param(self, voice: str, cc: int) -> dict:
        """Sweep ONE cc; report which measured feature moves (§7.4). Map by function, not label."""
        sr = self.sample_rate
        sweep = [0, 32, 64, 95, 127]
        feats = {"fundamental": [], "decay_tau": [], "centroid": [], "band_balance": [], "level": []}
        for v in sweep:
            self.neutralize()
            base = {"TUNE": "12", "DECAY": "12", "LEVEL": "3" if maps.is_sampled(voice) else "12"}
            self.set_voice_params(voice, base, accent="off")
            self.midi.send_cc(int(cc), int(v))     # override the swept CC last
            self._settle()
            buf = self._capture_window(voice, "off", 1.5)
            feats["fundamental"].append(analysis.fundamental_hz(buf, sr))
            # 'decay length' (peak->-60 dB) is a far more robust scalar than a single-exp
            # tau on a non-exponential voice like the kick; reported under the design's
            # feature name 'decay_tau'.
            feats["decay_tau"].append(analysis.decay_tau(buf, sr).get("est_decay_s"))
            feats["centroid"].append(analysis.spectral_centroid_hz(buf, sr))
            feats["band_balance"].append(analysis.band_balance_db(buf, sr))
            feats["level"].append(analysis.rms_dbfs(buf))

        summary, scores = {}, {}
        for name, vals in feats.items():
            clean = [(s, x) for s, x in zip(sweep, vals) if x is not None and np.isfinite(x)]
            if len(clean) < 3:
                summary[name] = {"values": vals, "norm_range": None, "monotonic": None}
                scores[name] = 0.0
                continue
            ys = [x for _, x in clean]
            rng = max(ys) - min(ys)
            scale = (abs(np.median(ys)) + 1e-9)
            norm = abs(rng) / scale if name != "level" else abs(rng) / 6.0  # level already in dB
            mono = _monotonic(ys)
            summary[name] = {"values": [None if x is None else round(x, 3) for x in vals],
                             "norm_range": round(float(norm), 4), "monotonic": mono}
            scores[name] = float(norm) * (1.25 if mono else 1.0)

        # Level (RMS) moves a little for almost any CC, so it is a poor discriminator
        # of *function*. De-prioritise it: it only wins when it is the sole mover, i.e.
        # every non-level feature is below the movement threshold.
        MOVE_THRESH = 0.05
        others_moved = any(s >= MOVE_THRESH for n, s in scores.items() if n != "level")
        if "level" in scores and others_moved:
            scores["level"] *= 0.25

        moved = max(scores, key=scores.get) if scores else "none"
        if not scores or scores[moved] < MOVE_THRESH:
            moved = "none"
        feature_map = {"fundamental": "fundamental", "decay_tau": "decay_tau",
                       "centroid": "centroid", "band_balance": "band_balance", "level": "level"}
        result = {"feature_moved": feature_map.get(moved, "none"),
                  "monotonic": bool(summary.get(moved, {}).get("monotonic")) if moved != "none" else False,
                  "delta_summary": summary, "warnings": self._sim_warnings()}
        if voice == "snare" and result["feature_moved"] == "band_balance":
            result["warnings"].append(f"CC{cc} moves the drum↔snappy band balance on the snare — "
                                      "this is the TR-8 control to capture in place of the missing "
                                      "TONE (§0(3)). Re-route snare_tone_* to sweep this CC.")
        return result

    def probe_roundrobin(self, voice: str, hits: int = 8) -> dict:
        bufs = []
        win, _ = (self._size_window(voice, "off"))
        for _ in range(hits):
            bufs.append(self._capture_window(voice, "off", win))
        mono = [analysis.to_mono(b) for b in bufs]
        m = analysis.roundrobin_corr_matrix(mono)
        verdict = analysis.roundrobin_verdict(m)
        warns = self._sim_warnings()
        if verdict == "near-identical":
            warns.append("RR near-identical: ACB renders ~no variation; rely on synthetic "
                         "per-hit variance (spec §10).")
        return {"pairwise_corr": m, "verdict": verdict, "warnings": warns}

    def verify_capture_integrity(self, wav: str) -> dict:
        data, sr = sf.read(wav, dtype="float64", always_2d=False)
        hf = analysis.hf_corner_hz(data, sr)
        q = analysis.quantization_floor(data, sr)
        # how far from authentic 6-bit (§0(1)): report, never assert
        est_bits = q.get("est_bits")
        gap_note = ("Cannot estimate effective bits." if est_bits is None else
                    (f"Effective ~{est_bits:.1f} bits; authentic 909 ROM is 6-bit. "
                     f"This asset is {'far above' if est_bits > 8 else 'near'} 6-bit — it carries "
                     "the TR-8's ACB rendering, NOT 909 ROM grit. Report-only (§0(1))."))
        return {"hf_corner_hz": round(hf, 1) if hf else None,
                "quant_floor_db": round(q["quant_floor_db"], 2) if q.get("quant_floor_db") not in (None,) and np.isfinite(q.get("quant_floor_db", np.nan)) else None,
                "est_bits": round(est_bits, 1) if est_bits else None,
                "looks_scrubbed": q.get("looks_scrubbed", False),
                "gap_from_6bit": gap_note,
                "warnings": (["Scrubbed signature (NR/gate) — fails the zero-input-processing rule."]
                             if q.get("looks_scrubbed") else []) + self._sim_warnings()}

    def close(self):
        try:
            self.midi.close()
        finally:
            self.audio.close()


def _safe_sub(a, b):
    if a is None or b is None:
        return None
    return round(float(a - b), 3)


def _monotonic(ys: list[float]) -> bool:
    inc = all(ys[i] <= ys[i + 1] + 1e-9 for i in range(len(ys) - 1))
    dec = all(ys[i] >= ys[i + 1] - 1e-9 for i in range(len(ys) - 1))
    return inc or dec
