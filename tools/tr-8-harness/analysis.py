"""
Capture-side audio analysis: the *same* algorithms the calibration suite uses
(calibration §2.2, Appendix A), kept here so the round-robin / integrity numbers this
server reports match the numbers `dsp-harness` will later compute. In the real repo these
would be imported from `analysis/`; they are duplicated here only so the server runs
standalone. DSP and analysis stay in different languages on purpose (Rust vs Python) —
that separation is upstream; nothing here touches the synth.

Everything is read-only measurement: no denoise, no NR, no normalisation (capture-guide §1).
"""

from __future__ import annotations

import numpy as np
from scipy import signal
from scipy.signal import hilbert


def to_mono(x: np.ndarray) -> np.ndarray:
    x = np.asarray(x, dtype=np.float64)
    if x.ndim == 2:
        # voices are mono sources isolated by scheduling; channels are near-identical.
        return x.mean(axis=1)
    return x


def peak_dbfs(x: np.ndarray) -> float:
    x = to_mono(x)
    p = float(np.max(np.abs(x))) if x.size else 0.0
    return 20.0 * np.log10(p) if p > 0 else -np.inf


def rms_dbfs(x: np.ndarray) -> float:
    x = to_mono(x)
    r = float(np.sqrt(np.mean(x * x))) if x.size else 0.0
    return 20.0 * np.log10(r) if r > 0 else -np.inf


def is_clipping(x: np.ndarray, thresh: float = 0.999) -> bool:
    x = to_mono(x)
    return bool(x.size and np.max(np.abs(x)) >= thresh)


def _amplitude_envelope(x: np.ndarray, sr: int, smooth_ms: float = 2.0) -> np.ndarray:
    """Hilbert analytic-signal magnitude, lightly smoothed (Appendix A: decay τ)."""
    if x.size < 16:
        return np.abs(x)
    env = np.abs(hilbert(x))
    n = max(1, int(sr * smooth_ms / 1000.0))
    if n > 1:
        env = np.convolve(env, np.ones(n) / n, mode="same")
    return env


def noise_floor_dbfs(x: np.ndarray, sr: int, tail_frac: float = 0.15) -> float:
    """RMS of the last `tail_frac` of the buffer, where the hit has decayed away."""
    x = to_mono(x)
    if x.size == 0:
        return -np.inf
    n = max(1, int(x.size * tail_frac))
    tail = x[-n:]
    r = float(np.sqrt(np.mean(tail * tail)))
    return 20.0 * np.log10(r) if r > 0 else -np.inf


def detect_onset(x: np.ndarray, sr: int, floor_db: float | None = None,
                 margin_db: float = 12.0) -> int | None:
    """
    Energy-threshold onset (state-machine §5.5): first sample whose short-time energy
    rises `margin_db` above the measured noise floor. Returns sample index or None.
    """
    x = to_mono(x)
    if x.size == 0:
        return None
    if floor_db is None:
        floor_db = noise_floor_dbfs(x, sr)
    win = max(1, int(sr * 0.001))  # 1 ms energy window
    env = _amplitude_envelope(x, sr, smooth_ms=1.0)
    thresh = 10.0 ** ((floor_db + margin_db) / 20.0)
    above = np.where(env > thresh)[0]
    if above.size == 0:
        return None
    onset = int(above[0])
    # back off to where it started rising, but never before zero
    return max(0, onset - win)


def decay_tau(x: np.ndarray, sr: int) -> dict:
    """
    Single-exponential decay time-constant from the log-amplitude envelope (Appendix A),
    plus the single-vs-double residual ratio so "not a plain exponential" (the kick punch
    contour) is a number, not a vibe.

    Returns: {tau_s, est_decay_s, single_resid, double_resid, resid_ratio}
      est_decay_s ~ time from peak to -60 dB (a practical "length").
    """
    x = to_mono(x)
    env = _amplitude_envelope(x, sr)
    if env.size < 8 or np.max(env) <= 0:
        return {"tau_s": None, "est_decay_s": None,
                "single_resid": None, "double_resid": None, "resid_ratio": None}
    peak_i = int(np.argmax(env))
    seg = env[peak_i:]
    peak = float(seg[0])
    # analyse down to the noise floor only
    floor = 10.0 ** (noise_floor_dbfs(x, sr) / 20.0)
    usable_full = seg[seg > max(floor, peak * 1e-4)]
    if usable_full.size < 8:
        return {"tau_s": None, "est_decay_s": None,
                "single_resid": None, "double_resid": None, "resid_ratio": None}
    # Decimate the (monotone-ish) decay envelope to a fixed point count: a decay fit needs
    # shape, not sample resolution, and this keeps the knee search O(1) in samples.
    npts = min(256, usable_full.size)
    idx = np.linspace(0, usable_full.size - 1, npts)
    usable = np.interp(idx, np.arange(usable_full.size), usable_full)
    t = idx / sr
    y = np.log(usable)
    # single-exponential: y = a + b t  ->  tau = -1/b
    A1 = np.vstack([np.ones_like(t), t]).T
    coef1, *_ = np.linalg.lstsq(A1, y, rcond=None)
    pred1 = A1 @ coef1
    single_resid = float(np.sqrt(np.mean((y - pred1) ** 2)))
    tau = float(-1.0 / coef1[1]) if coef1[1] < 0 else None

    # two-segment fit: split at the knee that minimises summed residual (coarse search)
    best_double = single_resid
    half = usable.size
    for k in range(max(4, usable.size // 8), usable.size - 4):
        c_a, *_ = np.linalg.lstsq(np.vstack([np.ones(k), t[:k]]).T, y[:k], rcond=None)
        c_b, *_ = np.linalg.lstsq(np.vstack([np.ones(usable.size - k), t[k:]]).T, y[k:], rcond=None)
        r = np.concatenate([y[:k] - (np.vstack([np.ones(k), t[:k]]).T @ c_a),
                            y[k:] - (np.vstack([np.ones(usable.size - k), t[k:]]).T @ c_b)])
        rr = float(np.sqrt(np.mean(r ** 2)))
        if rr < best_double:
            best_double = rr
            half = k
    resid_ratio = (single_resid / best_double) if best_double > 0 else None

    # est_decay_s: peak to -60 dB on the envelope
    target = peak * 10.0 ** (-60.0 / 20.0)
    below = np.where(seg <= target)[0]
    est_decay = float(below[0] / sr) if below.size else float(seg.size / sr)

    return {"tau_s": tau, "est_decay_s": est_decay,
            "single_resid": single_resid, "double_resid": best_double,
            "resid_ratio": resid_ratio}


def fundamental_hz(x: np.ndarray, sr: int, fmin: float = 30.0, fmax: float = 2000.0) -> float | None:
    """Autocorrelation fundamental on the sustained part (Appendix A)."""
    x = to_mono(x)
    if x.size < sr // 50:
        return None
    peak_i = int(np.argmax(np.abs(x)))
    # analyse the *settled* region just after the attack/sweep (calibration: the settled
    # fundamental, not the sweep) — start ~30 ms past the peak.
    start = peak_i + int(sr * 0.03)
    seg = x[start: start + int(sr * 0.18)]
    if seg.size < sr // 50:
        seg = x[peak_i: peak_i + int(sr * 0.2)]
    seg = seg - np.mean(seg)
    if np.allclose(seg, 0):
        return None
    seg = seg * np.hanning(seg.size)
    corr = signal.correlate(seg, seg, mode="full")
    corr = corr[corr.size // 2:]
    lo = int(sr / fmax)
    hi = min(int(sr / fmin), corr.size - 1)
    if hi <= lo:
        return None
    lag = lo + int(np.argmax(corr[lo:hi]))
    if not lag:
        return None
    # confidence: normalised height of the autocorr peak vs lag 0. Noise-like voices
    # (cymbals, rim, clap, snare snares) have no real pitch -> low peak -> return None,
    # so probe_param doesn't report a spurious 'fundamental moved'.
    conf = corr[lag] / corr[0] if corr[0] > 0 else 0.0
    if conf < 0.3:
        return None
    return float(sr / lag)


def spectral_centroid_hz(x: np.ndarray, sr: int) -> float | None:
    x = to_mono(x)
    if x.size < 16:
        return None
    seg = x[: min(x.size, sr // 2)] * np.hanning(min(x.size, sr // 2))
    mag = np.abs(np.fft.rfft(seg))
    freqs = np.fft.rfftfreq(seg.size, 1.0 / sr)
    s = float(np.sum(mag))
    return float(np.sum(freqs * mag) / s) if s > 0 else None


def hf_corner_hz(x: np.ndarray, sr: int, drop_db: float = 3.0) -> float | None:
    """
    Highest frequency at which the smoothed magnitude spectrum is still within `drop_db`
    of the passband level — i.e. the rolloff corner. On a real 909 this lands ~15 kHz for
    the sampled voices; against a TR-8 ACB capture it is *reported*, not asserted (§0(1)).
    """
    x = to_mono(x)
    if x.size < 256:
        return None
    f, pxx = signal.welch(x, fs=sr, nperseg=min(8192, x.size))
    pxx_db = 10.0 * np.log10(pxx + 1e-20)
    band = (f > 200) & (f < sr * 0.45)
    if not np.any(band):
        return None
    passband_db = float(np.percentile(pxx_db[band], 90))
    below = np.where((pxx_db < passband_db - drop_db) & (f > 1000))[0]
    return float(f[below[0]]) if below.size else float(f[-1])


def quantization_floor(x: np.ndarray, sr: int) -> dict:
    """
    Estimate the effective quantisation step / noise floor (§6.6, spec §11.4). For a real
    909 capture this should reveal a ~6-bit floor; for a TR-8 capture it reveals how *far*
    the asset is from authentic 6-bit — surfaced as a number, never asserted.

    Returns {quant_floor_db, est_bits, looks_scrubbed}.
    """
    x = to_mono(x)
    if x.size == 0:
        return {"quant_floor_db": None, "est_bits": None, "looks_scrubbed": False}
    floor_db = noise_floor_dbfs(x, sr)
    # effective bits from smallest non-zero amplitude step in the tail (lattice spacing)
    n = max(1, int(x.size * 0.15))
    tail = x[-n:]
    diffs = np.abs(np.diff(np.unique(np.round(tail, 9))))
    diffs = diffs[diffs > 0]
    est_bits = None
    if diffs.size:
        step = float(np.min(diffs))
        if step > 0:
            est_bits = float(np.log2(2.0 / step)) if step < 2.0 else 1.0
    # "scrubbed" heuristics: implausibly low floor (NR applied) or long exact-zero runs in
    # the tail (gating). The TR-8's own raw floor is well above 24-bit silence.
    long_zero_run = _max_zero_run(tail) > int(sr * 0.05)  # >50 ms of exact zeros
    too_clean = floor_db < -110.0
    looks_scrubbed = bool(long_zero_run or too_clean)
    return {"quant_floor_db": floor_db, "est_bits": est_bits, "looks_scrubbed": looks_scrubbed}


def _max_zero_run(x: np.ndarray) -> int:
    z = (x == 0.0).astype(np.int8)
    best = cur = 0
    for v in z:
        cur = cur + 1 if v else 0
        best = max(best, cur)
    return best


def _align_xcorr(a: np.ndarray, b: np.ndarray) -> tuple[np.ndarray, np.ndarray, int]:
    """Sub-buffer align b to a by full cross-correlation; return trimmed, equal-length pair."""
    a = to_mono(a); b = to_mono(b)
    n = min(a.size, b.size)
    a = a[:n]; b = b[:n]
    if n < 16:
        return a, b, 0
    c = signal.correlate(a, b, mode="full")
    lag = int(np.argmax(c)) - (n - 1)
    if lag > 0:
        a2 = a[lag:]; b2 = b[: a2.size]
    elif lag < 0:
        b2 = b[-lag:]; a2 = a[: b2.size]
    else:
        a2, b2 = a, b
    m = min(a2.size, b2.size)
    return a2[:m], b2[:m], lag


def normalized_xcorr(a: np.ndarray, b: np.ndarray) -> float:
    a2, b2, _ = _align_xcorr(a, b)
    if a2.size < 16:
        return 0.0
    a2 = a2 - np.mean(a2); b2 = b2 - np.mean(b2)
    da = np.linalg.norm(a2); db = np.linalg.norm(b2)
    if da == 0 or db == 0:
        return 0.0
    return float(np.dot(a2, b2) / (da * db))


def roundrobin_corr_matrix(hits: list[np.ndarray]) -> list[list[float]]:
    """Pairwise normalised cross-correlation (§6.6: similar-but-not-identical => <1, >floor)."""
    k = len(hits)
    m = [[1.0] * k for _ in range(k)]
    for i in range(k):
        for j in range(i + 1, k):
            c = normalized_xcorr(hits[i], hits[j])
            m[i][j] = m[j][i] = round(c, 6)
    return m


def roundrobin_verdict(matrix: list[list[float]], near: float = 0.9995) -> str:
    """`varies` if any off-diagonal pair is below `near`; else `near-identical` (§0(4))."""
    k = len(matrix)
    if k < 2:
        return "single-hit"
    offdiag = [matrix[i][j] for i in range(k) for j in range(i + 1, k)]
    return "varies" if min(offdiag) < near else "near-identical"


def null_residual_db(a: np.ndarray, b: np.ndarray) -> float:
    """Align, scale-match, subtract, RMS in dB (Appendix A)."""
    a2, b2, _ = _align_xcorr(a, b)
    if a2.size < 16:
        return np.inf
    denom = float(np.dot(b2, b2))
    g = float(np.dot(a2, b2) / denom) if denom > 0 else 0.0
    resid = a2 - g * b2
    r = float(np.sqrt(np.mean(resid ** 2)))
    return 20.0 * np.log10(r) if r > 0 else -np.inf


def band_balance_db(x: np.ndarray, sr: int, split_hz: float = 1000.0) -> float | None:
    """
    Energy ratio (dB) of the body band (below split) to the high/noise band (above split).
    Proxy for the snare drum<->snappy balance that 909 TONE moves (§0(3) probe).
    """
    x = to_mono(x)
    if x.size < 256:
        return None
    f, pxx = signal.welch(x, fs=sr, nperseg=min(8192, x.size))
    low = float(np.sum(pxx[f < split_hz]))
    high = float(np.sum(pxx[f >= split_hz]))
    if low <= 0 or high <= 0:
        return None
    return 10.0 * np.log10(low / high)


def hf_energy_ratio_db(x: np.ndarray, sr: int, split_hz: float = 4000.0) -> float | None:
    """HF energy fraction (dB) — the 'brighter & grittier' axis for accent probing (§7.3)."""
    x = to_mono(x)
    if x.size < 256:
        return None
    f, pxx = signal.welch(x, fs=sr, nperseg=min(8192, x.size))
    total = float(np.sum(pxx))
    hf = float(np.sum(pxx[f >= split_hz]))
    if total <= 0 or hf <= 0:
        return None
    return 10.0 * np.log10(hf / total)


def slice_hit(x: np.ndarray, sr: int, pre_roll_ms: float = 5.0,
              floor_db: float | None = None) -> tuple[np.ndarray, int]:
    """
    Slice a single hit: small pre-roll + the FULL tail (capture-guide §1; state-machine §5.5).
    Returns (sliced, onset_index_in_original). Keeps everything after onset (no tail cut).
    """
    mono = to_mono(x)
    onset = detect_onset(mono, sr, floor_db=floor_db)
    if onset is None:
        return x, 0
    pre = int(sr * pre_roll_ms / 1000.0)
    start = max(0, onset - pre)
    return (x[start:], onset)
