"""
================================================================================
BNBI SEISMIC MODALITY — Kilauea tremor via real HVO waveforms
Author: Tod Kizer | Framework: Baseline-Normalized Balance Index (BNBI)
================================================================================
Primary:   RSAM (mean absolute amplitude per 1-minute bin) from EarthScope FDSN
           HV.UWE HHZ 100 Hz — UWE is the summit station, same site as the UWD
           tiltmeter. This is the tremor metric HVO itself watches.
Fallback:  USGS fdsnws/event catalog — hourly seismic energy rate near the
           summit (used only when the waveform pull fails).
Each path carries its own Z0 and staleness rule. A failed source degrades to
STALE and never crashes the run.
"""

from datetime import datetime, timezone, timedelta
import numpy as np
import requests

EARTHSCOPE_DS = "https://service.earthscope.org/fdsnws/dataselect/1/query"
USGS_EVENT = "https://earthquake.usgs.gov/fdsnws/event/1/query"
NETWORK, STATION, CHANNEL = "HV", "UWE", "HHZ"
LAT, LON, RADIUS_KM = 19.41, -155.28, 15

WINDOW_BINS = 60        # 1-minute RSAM bins in the scoring window (1 hour)
VDOT_LOOKBACK = 60      # bins back for the phase-velocity comparison
Z0_FLOOR_COUNTS = 1.0   # honest floor: sub-count flicker is digitizer noise
STALE_WAVEFORM_MIN = 120   # EarthScope latency budget
STALE_CATALOG_HOURS = 24   # catalog latency budget
FETCH_HOURS = 6

MODALITY_NAME = "SEISMIC"


def _triad(series, z0):
    """Frozen triad math (same operator as the tilt path)."""
    x = np.asarray(series, dtype=float)
    x = x[~np.isnan(x)]
    n = len(x)
    if n < 2:
        return {"v_sys": 0.0, "m_sys": 0.0, "ratio": 1.0, "v_dot": 0.0,
                "p_plus": 0.0, "p_minus": 0.0, "z0_dyn": 0.0}
    deltas = np.diff(x, prepend=x[0])
    win = deltas[-WINDOW_BINS:] if n > WINDOW_BINS else deltas
    p_plus = float(np.sum(np.maximum(win, 0.0)))
    p_minus = float(np.sum(np.abs(np.minimum(win, 0.0))))
    denom = p_plus + p_minus + z0
    v_sys = (p_plus - p_minus) / denom if denom else 0.0
    m_sys = abs(p_plus - p_minus) / z0 if z0 else 0.0
    prev = deltas[-(WINDOW_BINS + VDOT_LOOKBACK):-VDOT_LOOKBACK] if n > WINDOW_BINS + VDOT_LOOKBACK else deltas[:-VDOT_LOOKBACK] if n > VDOT_LOOKBACK else deltas
    pp = float(np.sum(np.maximum(prev, 0.0)))
    pm = float(np.sum(np.abs(np.minimum(prev, 0.0))))
    dprev = pp + pm + z0
    v_prev = (pp - pm) / dprev if dprev else 0.0
    return {"v_sys": float(v_sys), "m_sys": float(m_sys),
            "ratio": float((p_plus + p_minus) / z0) if z0 else 0.0,
            "v_dot": float(v_sys - v_prev),
            "p_plus": p_plus, "p_minus": p_minus,
            "z0_dyn": float(p_plus + p_minus)}


def _calibrate_z0(series, window_bins, floor):
    """Z0 = median *window-total* activity over background windows.
    Matches the tilt path semantics: ratio compares the live window's total
    activity against a typical window's total, not against a per-sample tick."""
    x = np.asarray(series, dtype=float)
    x = x[~np.isnan(x)]
    if len(x) < window_bins + 5:
        return float(floor)
    deltas = np.diff(x, prepend=x[0])
    totals = [float(np.sum(np.abs(deltas[i:i+window_bins])))
              for i in range(len(deltas) - window_bins + 1)]
    return float(max(np.median(totals), floor))


def fetch_waveform_rsam(hours=FETCH_HOURS):
    """Pull HV.UWE HHZ from EarthScope; return (iso_timestamps, rsam, data_end_utc)."""
    try:
        from obspy import read
    except ImportError:
        raise RuntimeError("obspy not installed")
    end = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    start = end - timedelta(hours=hours)
    params = {"network": NETWORK, "station": STATION, "channel": CHANNEL,
              "starttime": start.isoformat(), "endtime": end.isoformat()}
    resp = requests.get(EARTHSCOPE_DS, params=params, timeout=60)
    if resp.status_code != 200 or len(resp.content) < 1000:
        raise ConnectionError(f"EarthScope dataselect HTTP {resp.status_code}")
    import io as _io
    st = read(_io.BytesIO(resp.content))
    if not len(st):
        raise ValueError("empty stream")
    tr = st[0]
    sps = int(round(tr.stats.sampling_rate))
    data = tr.data.astype(float)
    n_bins = len(data) // (sps * 60)
    if n_bins < WINDOW_BINS + 10:
        raise ValueError(f"only {n_bins} 1-min bins")
    rsam = [float(np.mean(np.abs(data[i*sps*60:(i+1)*sps*60]))) for i in range(n_bins)]
    t0 = tr.stats.starttime.datetime.replace(tzinfo=timezone.utc)
    ts = [(t0 + timedelta(minutes=i)).isoformat() for i in range(n_bins)]
    data_end = tr.stats.endtime.datetime.replace(tzinfo=timezone.utc)
    return ts, rsam, data_end


def fetch_catalog_energy_rate(days=7):
    """Fallback: hourly seismic energy (J) near the summit from the USGS catalog."""
    start = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
    params = {"format": "geojson", "latitude": LAT, "longitude": LON,
              "maxradiuskm": RADIUS_KM, "starttime": start, "minmagnitude": 1.0,
              "limit": 2000}
    resp = requests.get(USGS_EVENT, params=params, timeout=30)
    if resp.status_code != 200:
        raise ConnectionError(f"USGS event HTTP {resp.status_code}")
    feats = resp.json().get("features", [])
    nbins = days * 24
    now = datetime.now(timezone.utc)
    energy = np.zeros(nbins)
    latest = None
    for f in feats:
        p = f.get("properties", {})
        mag = p.get("mag")
        t = p.get("time")
        if mag is None or t is None:
            continue
        dt = datetime.fromtimestamp(t / 1000.0, tz=timezone.utc)
        age_h = (now - dt).total_seconds() / 3600.0
        b = int(nbins - 1 - age_h)
        if 0 <= b < nbins:
            energy[b] += 10.0 ** (1.5 * mag + 4.8)  # joules
        if latest is None or dt > latest:
            latest = dt
    ts = [(now - timedelta(hours=nbins-1-i)).isoformat() for i in range(nbins)]
    return ts, energy.tolist(), latest


def evaluate():
    """Run the seismic modality. Never raises — degrades to STALE."""
    now = datetime.now(timezone.utc)
    # --- primary: waveform RSAM ---
    try:
        ts, rsam, data_end = fetch_waveform_rsam()
        age_min = (now - data_end).total_seconds() / 60.0
        z0 = _calibrate_z0(rsam, WINDOW_BINS, Z0_FLOOR_COUNTS)
        m = _triad(rsam, z0)
        return {"modality": MODALITY_NAME,
                "label": "UWE HHZ RSAM (summit tremor)",
                "source": "EarthScope FDSN waveform",
                "series_n": len(rsam), "z0": z0,
                "stale": age_min > STALE_WAVEFORM_MIN,
                "obs_age_min": age_min, **m}
    except Exception as e:
        wave_err = str(e)
    # --- fallback: catalog energy rate ---
    try:
        ts, energy, latest = fetch_catalog_energy_rate()
        age_min = (now - latest).total_seconds() / 60.0 if latest else None
        z0 = _calibrate_z0(energy, WINDOW_BINS, 1.0)
        m = _triad(energy, z0)
        return {"modality": MODALITY_NAME,
                "label": "USGS catalog energy rate (fallback)",
                "source": f"USGS fdsnws/event fallback ({wave_err[:80]})",
                "series_n": len(energy), "z0": z0,
                "stale": (age_min is None) or (age_min > STALE_CATALOG_HOURS * 60),
                "obs_age_min": age_min, **m}
    except Exception as e2:
        return {"modality": MODALITY_NAME, "label": "seismic offline",
                "source": f"both paths failed: {wave_err[:60]} / {str(e2)[:60]}",
                "series_n": 0, "z0": 0.0, "stale": True, "obs_age_min": None,
                "v_sys": 0.0, "m_sys": 0.0, "ratio": 0.0, "v_dot": 0.0,
                "p_plus": 0.0, "p_minus": 0.0, "z0_dyn": 0.0}


if __name__ == "__main__":
    import json
    print(json.dumps(evaluate(), indent=1, default=str))
