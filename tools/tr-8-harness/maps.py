"""
Static mapping tables for the TR-8, transcribed from the design doc §3
(`tr8-capture-mcp-design.md`) and cross-checked against `capture-guide.md` §2 and
`TR8_MIDI_Imple_Chart_e02_W.pdf`.

Everything that could drift between the docs and the wire lives here as plain data, so
the capture loop never hard-codes a CC inline. Two TR-8 facts the docs flag as *verify,
don't assume* are tagged in code (`VERIFY_*`) rather than silently trusted.
"""

from __future__ import annotations

# --- knob-position token -> CC value (capture-guide §2 clock positions) ----------------
# capture-guide §intro: logging the exact CC you sent matters more than hitting a clock
# position, so over MIDI we send these and echo the literal CC into the manifest notes.
TOKEN_TO_CC: dict[str, int] = {
    "min": 0,
    "9": 32,
    "12": 64,
    "3": 95,
    "max": 127,
}

# --- Note numbers, MIDI channel 10 (chart default) -------------------------------------
NOTE_NUMBERS: dict[str, int] = {
    "kick": 36,
    "snare": 38,
    "tom_low": 43,
    "tom_mid": 47,
    "tom_high": 50,
    "rim": 37,
    "clap": 39,
    "hat_closed": 42,   # CH
    "hat_open": 46,     # OH
    "crash": 49,
    "ride": 51,
}

# --- Per-voice manifest-column -> CC ----------------------------------------------------
# A value of None means "no dedicated CC on the TR-8" -> resolve by measured function with
# probe_param before treating the set as unmappable (see snare TONE, §0(3)).
#
# `comp` is the per-voice compressor CC that must be NEUTRALISED and is never modelled
# (spec §9). It is listed so neutralize() can pin it; it is never an input column.
VOICE_CC: dict[str, dict[str, int | None]] = {
    "kick":       {"TUNE": 20, "ATTACK": 21, "DECAY": 23, "TONE": None, "SNAPPY": None, "LEVEL": 24, "comp": 22},
    "snare":      {"TUNE": 25, "ATTACK": None, "DECAY": 28, "TONE": None, "SNAPPY": 26, "LEVEL": 29, "comp": 27},
    "tom_low":    {"TUNE": 46, "ATTACK": None, "DECAY": 47, "TONE": None, "SNAPPY": None, "LEVEL": 48},
    "tom_mid":    {"TUNE": 49, "ATTACK": None, "DECAY": 50, "TONE": None, "SNAPPY": None, "LEVEL": 51},
    "tom_high":   {"TUNE": 52, "ATTACK": None, "DECAY": 53, "TONE": None, "SNAPPY": None, "LEVEL": 54},
    "rim":        {"TUNE": 55, "ATTACK": None, "DECAY": 56, "TONE": None, "SNAPPY": None, "LEVEL": 57},
    "clap":       {"TUNE": 58, "ATTACK": None, "DECAY": 59, "TONE": None, "SNAPPY": None, "LEVEL": 60},
    "hat_closed": {"TUNE": 61, "ATTACK": None, "DECAY": 62, "TONE": None, "SNAPPY": None, "LEVEL": 63},  # CH
    "hat_open":   {"TUNE": 80, "ATTACK": None, "DECAY": 81, "TONE": None, "SNAPPY": None, "LEVEL": 82},  # OH
    "crash":      {"TUNE": 83, "ATTACK": None, "DECAY": 84, "TONE": None, "SNAPPY": None, "LEVEL": 85},
    "ride":       {"TUNE": 86, "ATTACK": None, "DECAY": 87, "TONE": None, "SNAPPY": None, "LEVEL": 88},
}

# Voices whose ship asset is PCM playback in hardware (sampled). The rest are analog.
SAMPLED_VOICES: frozenset[str] = frozenset({"hat_open", "hat_closed", "crash", "ride"})

# Default LEVEL token by tier when a row omits it (§5 step 2):
# sampled voices use `3` (~CC95); analog voices use `12` (~CC64).
DEFAULT_LEVEL_TOKEN_SAMPLED = "3"
DEFAULT_LEVEL_TOKEN_ANALOG = "12"

# --- (voice, column) pairs that are TR-8 *additions* the 909 lacked --------------------
# Italic entries in §3: now CAPTURED AND FIT (not pinned). Each one gets a warning at
# capture time so a TR-8 addition is never silently treated as a 909 feature.
ADDED_CONTROLS: dict[tuple[str, str], str] = {
    ("snare", "DECAY"): "TR-8 adds snare DECAY (CC28); 909 had none. Captured & fit, not pinned.",
    ("rim", "TUNE"):    "TR-8 adds rim TUNE (CC55); 909 rim was LEVEL-only. Captured & fit.",
    ("rim", "DECAY"):   "TR-8 adds rim DECAY (CC56); 909 rim was LEVEL-only. Captured & fit.",
    ("clap", "TUNE"):   "TR-8 adds clap TUNE (CC58); 909 clap was LEVEL-only. Captured & fit.",
    ("clap", "DECAY"):  "TR-8 adds clap DECAY (CC59); 909 clap was LEVEL-only. Captured & fit.",
    ("crash", "DECAY"): "TR-8 adds an INDEPENDENT crash DECAY (CC84), decoupled from TUNE; "
                        "on a 909 cymbal length is address-DAC-coupled to tune with no decay "
                        "control (spec §6.3). Captured & fit on both axes.",
    ("ride", "DECAY"):  "TR-8 adds an INDEPENDENT ride DECAY (CC87). Captured & fit.",
    ("hat_open", "TUNE"):   "TR-8 exposes independent OH TUNE (CC80); 909 hat is one shared source.",
    ("hat_open", "DECAY"):  "TR-8 exposes independent OH DECAY (CC81).",
    ("hat_closed", "TUNE"): "TR-8 exposes independent CH TUNE (CC61); 909 hat is one shared source.",
    ("hat_closed", "DECAY"):"TR-8 exposes independent CH DECAY (CC62).",
}

# --- §2 machine neutralization: the fixed CC dump for a known-clean state ----------------
# CC=0 is assumed to be the no-effect end. VERIFY_NO_EFFECT marks the two values the doc
# (§8 open questions) says to confirm against the panel rather than trust.
VERIFY_NO_EFFECT: frozenset[int] = frozenset({22, 27, 70, 69, 68})  # COMP x2, SCATTER switch/depth/type

NEUTRALIZE_CCS: list[tuple[str, int, int]] = [
    # (label, cc, value)
    ("delay_level", 16, 0),
    ("delay_time", 17, 0),
    ("delay_feedback", 18, 0),
    ("reverb_level", 91, 0),
    ("reverb_gate", 90, 0),
    ("reverb_time", 89, 0),
    ("scatter_switch", 70, 0),   # MUST be off: scatter re-triggers/re-orders steps -> destroys RR isolation
    ("scatter_depth", 69, 0),
    ("scatter_type", 68, 0),
    ("shuffle", 9, 0),
    ("external_in_level", 12, 0),
    ("sidechain", 13, 0),
    ("bd_comp", 22, 0),          # not modelled; pin to no-effect (verify)
    ("sd_comp", 27, 0),          # not modelled; pin to no-effect (verify)
]

# ACCENT global depth CC (per-set, not in the neutralize dump). 3 o'clock ~= 95.
ACCENT_CC = 71
ACCENT_ON_DEPTH = TOKEN_TO_CC["3"]  # 95, capture-guide §2

MIDI_CHANNEL_DEFAULT = 10  # human-facing (1-based). mido uses 0-based internally.

# Columns the manifest can carry as knob inputs (order as in reference_manifest.csv).
MANIFEST_KNOB_COLUMNS = ("tune", "attack", "decay", "tone", "snappy", "level")
MANIFEST_COLUMNS = (
    "set_id", "voice", "role", "hits",
    "tune", "attack", "decay", "tone", "snappy", "level", "accent", "notes",
)
# manifest column (lower) -> VOICE_CC key (upper)
COLUMN_TO_PARAM = {
    "tune": "TUNE", "attack": "ATTACK", "decay": "DECAY",
    "tone": "TONE", "snappy": "SNAPPY", "level": "LEVEL",
}


def resolve_cc_value(token: str | float | int | None) -> int | None:
    """
    Map a manifest knob token to a 0..127 CC value.

    Accepts:
      * clock tokens: "min" "9" "12" "3" "max"  (capture-guide §2)
      * normalized floats 0.0..1.0               (dev-ui-spec)  -> round(v*127)
      * raw integers/ints-as-str 0..127          -> passed through (already a CC)
    Returns None for empty/missing cells (knob doesn't exist for that voice).
    """
    if token is None:
        return None
    if isinstance(token, str):
        t = token.strip()
        if t == "":
            return None
        if t in TOKEN_TO_CC:
            return TOKEN_TO_CC[t]
        # numeric string
        try:
            if "." in t:
                f = float(t)
                if 0.0 <= f <= 1.0:
                    return round(f * 127)
                raise ValueError(f"float knob {f!r} out of 0.0..1.0")
            i = int(t)
        except ValueError as e:
            raise ValueError(f"unrecognised knob token {token!r}: {e}") from None
        if 0 <= i <= 127:
            return i
        raise ValueError(f"integer knob {i} out of 0..127")
    if isinstance(token, float):
        if 0.0 <= token <= 1.0:
            return round(token * 127)
        if token.is_integer() and 0 <= token <= 127:
            return int(token)
        raise ValueError(f"float knob {token} out of 0.0..1.0")
    if isinstance(token, int):
        if 0 <= token <= 127:
            return token
        raise ValueError(f"integer knob {token} out of 0..127")
    raise ValueError(f"unsupported knob token type: {type(token)!r}")


def note_for_voice(voice: str) -> int:
    try:
        return NOTE_NUMBERS[voice]
    except KeyError:
        raise ValueError(f"no note number for voice {voice!r}; known: {sorted(NOTE_NUMBERS)}") from None


def is_sampled(voice: str) -> bool:
    return voice in SAMPLED_VOICES
