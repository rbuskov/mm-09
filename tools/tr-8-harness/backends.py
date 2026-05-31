"""
Hardware backends.

Two real backends (MIDI via mido/python-rtmidi, audio via sounddevice/PortAudio) plus a
hardware-free *simulation* backend. The real backends import their libraries lazily so the
package imports — and the maps/analysis are usable — on a machine with neither installed.

The simulation backend exists so the §5 state machine and §7 probes can be exercised end
to end without a TR-8 (CI, dev, smoke tests). It synthesises audio that *responds* to the
CCs it receives, so probe_param actually sees pitch/decay/centroid move. **Every artifact
it produces is flagged `simulated`** (manifest notes + a `.SIMULATED` sidecar + a loud
warning) so a synthetic hit can never be mistaken for a real TR-8 capture — exactly the
"never relabel a non-oracle as ground truth" rule the design leans on.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

import numpy as np

from . import maps


# ------------------------------------------------------------------ MIDI ---------------
class MidiBackend:
    def list_outs(self) -> list[dict]: raise NotImplementedError
    def open(self, port_id: str, channel_1based: int) -> None: raise NotImplementedError
    def send_cc(self, cc: int, value: int) -> None: raise NotImplementedError
    def send_note(self, note: int, velocity: int, gate_ms: float = 5.0) -> None: raise NotImplementedError
    def close(self) -> None: ...
    simulated = False


class RtMidiBackend(MidiBackend):
    """mido + python-rtmidi. Channel 10 (1-based) -> mido channel index 9."""

    def __init__(self) -> None:
        import mido  # lazy
        self._mido = mido
        self._port = None
        self._chan = maps.MIDI_CHANNEL_DEFAULT - 1

    def list_outs(self) -> list[dict]:
        return [{"id": n, "name": n} for n in self._mido.get_output_names()]

    def open(self, port_id: str, channel_1based: int) -> None:
        self._chan = channel_1based - 1
        self._port = self._mido.open_output(port_id)

    def send_cc(self, cc: int, value: int) -> None:
        self._port.send(self._mido.Message("control_change", channel=self._chan,
                                           control=int(cc), value=int(value)))

    def send_note(self, note: int, velocity: int, gate_ms: float = 5.0) -> None:
        m = self._mido
        self._port.send(m.Message("note_on", channel=self._chan, note=int(note), velocity=int(velocity)))
        time.sleep(gate_ms / 1000.0)
        # drum voices are one-shot; note_off is sent for cleanliness only.
        self._port.send(m.Message("note_off", channel=self._chan, note=int(note), velocity=0))

    def close(self) -> None:
        if self._port is not None:
            self._port.close()
            self._port = None


# ----------------------------------------------------------------- Audio ---------------
class AudioBackend:
    def list_ins(self) -> list[dict]: raise NotImplementedError
    def open(self, device_id, sample_rate: int, channels: int) -> None: raise NotImplementedError
    def record(self, seconds: float) -> np.ndarray: raise NotImplementedError
    def close(self) -> None: ...
    simulated = False
    sample_rate = 96000
    channels = 1


class SoundDeviceBackend(AudioBackend):
    """sounddevice/PortAudio capture. Applies ZERO input processing (capture-guide §1)."""

    def __init__(self) -> None:
        import sounddevice as sd  # lazy
        self._sd = sd
        self._device = None

    def list_ins(self) -> list[dict]:
        outs = []
        for i, d in enumerate(self._sd.query_devices()):
            if d.get("max_input_channels", 0) > 0:
                outs.append({"id": i, "name": d["name"],
                             "channels": int(d["max_input_channels"]),
                             "default_rate": int(d.get("default_samplerate", 0))})
        return outs

    def open(self, device_id, sample_rate: int, channels: int) -> None:
        self._device = device_id
        self.sample_rate = int(sample_rate)
        self.channels = int(channels)

    def record(self, seconds: float) -> np.ndarray:
        frames = int(round(seconds * self.sample_rate))
        # float32 capture; written to disk as PCM_24 by the session. No filtering applied.
        buf = self._sd.rec(frames, samplerate=self.sample_rate, channels=self.channels,
                           dtype="float32", device=self._device)
        self._sd.wait()
        return np.asarray(buf, dtype=np.float64)


# ------------------------------------------------------- Simulation backend ------------
@dataclass
class _SimState:
    """Shared between SimMidi and SimAudio so synthesised audio reflects sent CCs."""
    cc: dict[int, int] = field(default_factory=dict)
    last_note: int = 36
    last_velocity: int = 100
    rng: np.random.Generator = field(default_factory=lambda: np.random.default_rng(0xC0FFEE))
    rr_identical: bool = False  # set True to exercise the 'near-identical' RR branch


class SimMidi(MidiBackend):
    simulated = True

    def __init__(self, state: _SimState):
        self.state = state

    def list_outs(self): return [{"id": "SIM:TR-8", "name": "Simulated TR-8 (no hardware)"}]
    def open(self, port_id, channel_1based): pass
    def send_cc(self, cc, value): self.state.cc[int(cc)] = int(value)
    def send_note(self, note, velocity, gate_ms=5.0):
        self.state.last_note = int(note)
        self.state.last_velocity = int(velocity)


# note number -> voice name (reverse of maps.NOTE_NUMBERS)
_NOTE_TO_VOICE = {n: v for v, n in maps.NOTE_NUMBERS.items()}


class SimAudio(AudioBackend):
    """
    Crude but responsive per-voice synthesis. NOT a DSP model — only enough realism that
    pitch/decay/centroid/level move with the relevant CCs so the probes have something to
    measure. Bandlimited like a generic ~16 kHz device (NOT 6-bit ROM), so the integrity
    probe correctly reports 'far from authentic 6-bit'.
    """
    simulated = True

    def __init__(self, state: _SimState, sample_rate: int = 96000, channels: int = 1):
        self.state = state
        self.sample_rate = sample_rate
        self.channels = channels
        self._latency_ms = 7.5  # simulated MIDI->audio latency for measure_latency

    def list_ins(self):
        return [{"id": "SIM:TR-8", "name": "Simulated TR-8 USB audio (no hardware)",
                 "channels": 2, "default_rate": 96000}]

    def open(self, device_id, sample_rate, channels):
        self.sample_rate = int(sample_rate); self.channels = int(channels)

    # -- helpers ---------------------------------------------------------------
    def _cc(self, cc: int | None, default: int = 64) -> int:
        if cc is None:
            return default
        return self.state.cc.get(cc, default)

    def _voice(self) -> str:
        return _NOTE_TO_VOICE.get(self.state.last_note, "kick")

    def record(self, seconds: float) -> np.ndarray:
        sr = self.sample_rate
        n = int(round(seconds * sr))
        out = np.zeros(n, dtype=np.float64)
        voice = self._voice()
        ccmap = maps.VOICE_CC.get(voice, {})
        st = self.state

        # latency: silence before the hit
        lat = int(sr * self._latency_ms / 1000.0)
        # per-hit variance (the TR-8 DOES vary hit-to-hit, §0(4)) unless rr_identical
        jitter = 0.0 if st.rr_identical else st.rng.normal(0, 1.0)
        seed_amp = 1.0 if st.rr_identical else (1.0 + st.rng.normal(0, 0.02))

        tune = self._cc(ccmap.get("TUNE"), 64) / 127.0
        decay_cc = self._cc(ccmap.get("DECAY"), 64) / 127.0
        attack = self._cc(ccmap.get("ATTACK"), 64) / 127.0
        snappy = self._cc(ccmap.get("SNAPPY"), 64) / 127.0
        level = self._cc(ccmap.get("LEVEL"), 95 if maps.is_sampled(voice) else 64) / 127.0
        accent_depth = self.state.cc.get(maps.ACCENT_CC, 0) / 127.0
        vel = st.last_velocity / 127.0
        gain = (0.2 + 0.8 * level) * (0.85 + 0.3 * vel) * seed_amp

        body_len = max(0.03, 0.05 + 1.45 * decay_cc)  # 50 ms .. 1.5 s
        t = np.arange(n - lat) / sr if n > lat else np.zeros(0)
        if t.size == 0:
            return self._format(out)

        sig = np.zeros_like(t)
        if voice == "kick":
            f0 = 45.0 + 35.0 * tune                       # base ~45-80 Hz (clear TUNE move)
            fsweep = f0 * (1.0 + 3.5 * np.exp(-t / 0.02))  # pitch sweep -> punch
            phase = 2 * np.pi * np.cumsum(fsweep) / sr
            env = np.exp(-t / (body_len * 0.4))
            sig = np.sin(phase) * env
            sig += attack * 0.6 * np.exp(-t / 0.002) * st.rng.standard_normal(t.size)  # click
        elif voice == "snare":
            f1, f2 = 175.0 * (0.7 + 0.6 * tune), 330.0 * (0.7 + 0.6 * tune)
            env = np.exp(-t / (body_len * 0.5))
            sig = (np.sin(2 * np.pi * f1 * t) + 0.7 * np.sin(2 * np.pi * f2 * t)) * env
            noise = st.rng.standard_normal(t.size) * np.exp(-t / (0.05 + 0.15 * snappy))
            sig += (0.3 + 1.2 * snappy) * noise          # SNAPPY moves drum<->noise balance
        elif voice in ("tom_low", "tom_mid", "tom_high"):
            base = {"tom_low": 80.0, "tom_mid": 120.0, "tom_high": 180.0}[voice]
            f0 = base * (0.7 + 0.6 * tune)
            env = np.exp(-t / (body_len * 0.5))
            sig = (np.sin(2 * np.pi * f0 * t) + 0.4 * np.sin(2 * np.pi * f0 * 1.5 * t)) * env
        elif voice in ("rim", "clap"):
            center = 1700.0 * (0.6 + 0.8 * tune)
            env = np.exp(-t / (0.03 + 0.3 * decay_cc))
            noise = st.rng.standard_normal(t.size)
            sig = _bandpass(noise, sr, center, q=3.0) * env
            if voice == "clap":  # 4-stage burst
                for k, off in enumerate((0.0, 0.009, 0.018, 0.027)):
                    s = int(off * sr)
                    if s < sig.size:
                        sig[s:] += 0.6 * _bandpass(st.rng.standard_normal(sig.size - s), sr, center, 3.0) \
                                   * np.exp(-np.arange(sig.size - s) / sr / 0.02)
        else:  # sampled: hat_open/hat_closed/crash/ride
            rate = 0.6 + 0.8 * tune                       # varispeed-ish: TUNE -> centroid
            env = np.exp(-t / (body_len * 0.7))
            noise = st.rng.standard_normal(t.size)
            sig = _bandpass(noise, sr, 6000.0 * rate, q=0.7) * env
            sig = _lowpass(sig, sr, 16000.0)              # generic device corner (~16k), NOT 6-bit

        # accent: a touch of HF + saturation, plus level (probe_accent decides which matters)
        if accent_depth > 0:
            sig = np.tanh(sig * (1.0 + 1.5 * accent_depth))
            sig += accent_depth * 0.15 * _highpass(sig, sr, 4000.0)

        out[lat: lat + sig.size] = gain * sig
        # device-class bandlimit + a modest, realistic-ish noise floor (NOT scrubbed silence)
        out = _lowpass(out, sr, 18000.0)
        out += st.rng.standard_normal(n) * 10 ** (-72.0 / 20.0)  # ~ -72 dBFS floor
        out += jitter * 0  # (placeholder so variance source is explicit)
        np.clip(out, -1.0, 1.0, out=out)
        return self._format(out)

    def _format(self, mono: np.ndarray) -> np.ndarray:
        if self.channels == 1:
            return mono.reshape(-1, 1)
        return np.column_stack([mono] * self.channels)


def _biquad(x, sr, kind, f, q=0.707):
    from scipy.signal import butter, sosfilt
    f = max(20.0, min(f, sr * 0.45))
    if kind == "low":
        sos = butter(2, f, btype="low", fs=sr, output="sos")
    elif kind == "high":
        sos = butter(2, f, btype="high", fs=sr, output="sos")
    else:
        bw = f / q
        lo = max(20.0, f - bw / 2); hi = min(sr * 0.45, f + bw / 2)
        sos = butter(2, [lo, hi], btype="band", fs=sr, output="sos")
    return sosfilt(sos, x)


def _lowpass(x, sr, f): return _biquad(x, sr, "low", f)
def _highpass(x, sr, f): return _biquad(x, sr, "high", f)
def _bandpass(x, sr, f, q): return _biquad(x, sr, "band", f, q)


def make_simulation(sample_rate: int = 96000, channels: int = 1):
    """Return a wired (SimMidi, SimAudio) sharing one state object."""
    state = _SimState()
    return SimMidi(state), SimAudio(state, sample_rate, channels), state
