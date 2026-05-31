"""
`tr8-capture` MCP server — the §4 tool surface.

Typed JSON in/out, same philosophy as `dsp-harness` (calibration §9): the agent branches on
structured results, never scrapes stdout. Runs HOST-SIDE on the machine wired to the TR-8
(§9), not in a sandbox.

Backends are chosen at init_session:
  * real:  mido/python-rtmidi for MIDI, sounddevice/PortAudio for audio
  * sim:   hardware-free synthesis (init_session(simulate=true), or auto-fallback when the
           MIDI/audio libraries are absent) — every artifact is flagged SIMULATED.
"""

from __future__ import annotations

from typing import Any

from mcp.server.fastmcp import FastMCP

from . import backends, maps
from .session import Session

mcp = FastMCP("tr8-capture")

_SESSION: Session | None = None


def _require() -> Session:
    if _SESSION is None:
        raise RuntimeError("no active session — call init_session first.")
    return _SESSION


def _real_backends_available() -> tuple[bool, bool]:
    try:
        import mido  # noqa: F401
        import rtmidi  # noqa: F401
        midi_ok = True
    except Exception:
        midi_ok = False
    try:
        import sounddevice  # noqa: F401
        audio_ok = True
    except Exception:
        audio_ok = False
    return midi_ok, audio_ok


# --------------------------------------------------------------------------- discovery
@mcp.tool()
def list_devices() -> dict:
    """Enumerate MIDI outputs and audio inputs. Probe channel count to decide USB-vs-analog (§1)."""
    midi_ok, audio_ok = _real_backends_available()
    midi_outs, audio_ins, notes = [], [], []
    if midi_ok:
        try:
            midi_outs = backends.RtMidiBackend().list_outs()
        except Exception as e:
            notes.append(f"MIDI enumeration failed: {e}")
    else:
        notes.append("mido/python-rtmidi not installed — real MIDI unavailable; simulation only.")
    if audio_ok:
        try:
            audio_ins = backends.SoundDeviceBackend().list_ins()
        except Exception as e:
            notes.append(f"audio enumeration failed: {e}")
    else:
        notes.append("sounddevice/PortAudio not installed — real audio unavailable; simulation only.")
    midi_outs.append({"id": "SIM", "name": "Simulated TR-8 (no hardware)"})
    audio_ins.append({"id": "SIM", "name": "Simulated TR-8 USB audio (no hardware)",
                      "channels": 2, "default_rate": 96000})
    notes.append("For the USB-audio path, confirm whether the stream is pre- or post-master-FX "
                 "and its channel count before capturing (§1, §8).")
    return {"midi_outs": midi_outs, "audio_ins": audio_ins, "notes": notes}


# --------------------------------------------------------------------------- session
@mcp.tool()
def init_session(references_dir: str, midi_out: str = "SIM", audio_in: str = "SIM",
                 sample_rate: int = 96000, bit_depth: int = 24, midi_channel: int = 10,
                 channels: int = 1, simulate: bool = False) -> dict:
    """
    Open MIDI + audio and start a capture session. references_dir is where WAVs and
    manifest.csv land (references/<voice>/...). Capture at 24/96 by default (capture-guide §1).
    Pass simulate=true (or leave midi_out/audio_in='SIM') for a hardware-free dry run.
    """
    global _SESSION
    if _SESSION is not None:
        _SESSION.close()
        _SESSION = None

    midi_ok, audio_ok = _real_backends_available()
    use_sim = simulate or midi_out == "SIM" or audio_in == "SIM" or not (midi_ok and audio_ok)
    sim_state = None
    if use_sim:
        sim_midi, sim_audio, sim_state = backends.make_simulation(sample_rate, channels)
        midi, audio = sim_midi, sim_audio
        midi.open(midi_out, midi_channel)
        audio.open(audio_in, sample_rate, channels)
        backend_note = "SIMULATION backend active — synthesised audio, NOT a real TR-8."
    else:
        midi = backends.RtMidiBackend()
        audio = backends.SoundDeviceBackend()
        midi.open(midi_out, midi_channel)
        audio.open(audio_in, sample_rate, channels)
        backend_note = f"real backends: MIDI={midi_out}, audio={audio_in}"

    _SESSION = Session(midi=midi, audio=audio, references_dir=references_dir,
                       sample_rate=sample_rate, bit_depth=bit_depth,
                       midi_channel=midi_channel, channels=channels, sim_state=sim_state)
    return {"session_id": _SESSION.id, "simulated": _SESSION.simulated, "note": backend_note,
            "sample_rate": sample_rate, "bit_depth": bit_depth, "midi_channel": midi_channel}


@mcp.tool()
def neutralize() -> dict:
    """§2 clean-state CC dump (idempotent). Run before every capture batch."""
    return _require().neutralize()


@mcp.tool()
def set_voice_params(voice: str, params: dict[str, Any] | None = None, accent: str = "off") -> dict:
    """Send a voice's TUNE/ATTACK/DECAY/TONE/SNAPPY/LEVEL CCs. Unmapped knobs are reported, not faked."""
    return _require().set_voice_params(voice, params, accent=accent)


@mcp.tool()
def trigger(voice: str, accent: str = "off", count: int = 1, interval_ms: float | None = None) -> dict:
    """Fire one or more Note-Ons for a voice on channel 10."""
    return _require().trigger(voice, accent=accent, count=count, interval_ms=interval_ms)


@mcp.tool()
def capture_set(manifest_row: dict[str, Any]) -> dict:
    """
    The workhorse (§5 state machine): neutralize -> set params -> auto-size window ->
    capture `hits` genuine round-robins -> measure -> write WAVs + upsert the manifest row.
    Input is one manifest row {set_id, voice, role, hits, tune, attack, decay, tone, snappy,
    level, accent, notes}.
    """
    return _require().capture_set(manifest_row)


@mcp.tool()
def run_manifest(manifest_path: str, filter: str | None = None) -> dict:
    """Iterate manifest rows (optionally filtered by substring of set_id/voice) -> capture_set each."""
    return _require().run_manifest(manifest_path, filter_substr=filter)


# --------------------------------------------------------------------------- probes (§7)
@mcp.tool()
def measure_latency() -> dict:
    """MIDI->audio latency (ms) for window sizing / null alignment."""
    return _require().measure_latency()


@mcp.tool()
def calibrate_input_level(voice: str = "kick") -> dict:
    """Analog path: fire the hottest voice (accented kick) and advise interface gain (~-6..-12 dBFS)."""
    return _require().calibrate_input_level(voice)


@mcp.tool()
def probe_accent(voice: str = "kick") -> dict:
    """Sweep velocity vs ACCENT CC71; report whether accent is brighter/grittier or only louder (§7.3)."""
    return _require().probe_accent(voice)


@mcp.tool()
def probe_param(voice: str, cc: int) -> dict:
    """Sweep ONE cc; report which measured feature moves (pitch/decay/centroid/band-balance/level).
    Build the manifest-column -> CC map by MEASURED FUNCTION, not by label (§7.4)."""
    return _require().probe_param(voice, cc)


@mcp.tool()
def probe_roundrobin(voice: str, hits: int = 8) -> dict:
    """Confirm whether round-robin hits actually differ (§0(4))."""
    return _require().probe_roundrobin(voice, hits=hits)


@mcp.tool()
def verify_capture_integrity(wav: str) -> dict:
    """REPORT (not assert) HF rolloff + quantisation floor; quantify the gap from authentic 6-bit (§0(1))."""
    return _require().verify_capture_integrity(wav)


@mcp.tool()
def close_session() -> dict:
    """Close MIDI + audio and end the session."""
    global _SESSION
    if _SESSION is None:
        return {"closed": False, "note": "no active session"}
    sid = _SESSION.id
    _SESSION.close()
    _SESSION = None
    return {"closed": True, "session_id": sid}


def main() -> None:
    mcp.run()  # stdio transport


if __name__ == "__main__":
    main()
