"""
================================================================================
BNBI THERMAL MODALITY — Kilauea radiant heat via satellite hotspot detections
Author: Tod Kizer | Framework: Baseline-Normalized Balance Index (BNBI)
================================================================================
Source: NASA FIRMS NOAA-20 VIIRS 7-day active-fire CSV (no key required).
        Fire Radiative Power (FRP, MW) per hotspot detection, filtered to the
        Kilauea summit bounding box, summed into 6-hour bins. FRP is the same
        physical quantity MIROVA reports as VRP (volcanic radiative power);
        MIROVA's NRT page is used as an independent sanity reference.
A failed fetch degrades to STALE and never crashes the run.
"""

from datetime import datetime, timezone, timedelta
import csv
import numpy as np
import requests

FIRMS_7D_CSV = ("https://firms.modaps.eosdis.nasa.gov/data/active_fire/"
                "noaa-20-viirs-c2/csv/J1_VIIRS_C2_Global_7d.csv")
LAT_MIN, LAT_MAX = 19.25, 19.55
LON_MIN, LON_MAX = -155.45, -155.15
BIN_HOURS = 6
WINDOW_BINS = 8          # 8 x 6h = 48h scoring window
Z0_FLOOR_MW = 2.0        # honest floor: sub-detection flicker is sensor noise
STALE_HOURS = 24         # VIIRS pass cadence budget
MODALITY_NAME = "THERMAL"


def _triad(series, z0):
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
    prev = deltas[-(WINDOW_BINS*2):-WINDOW_BINS] if n >= WINDOW_BINS*2 else deltas[:-WINDOW_BINS] if n > WINDOW_BINS else deltas
    pp = float(np.sum(np.maximum(prev, 0.0)))
    pm = float(np.sum(np.abs(np.minimum(prev, 0.0))))
    dprev = pp + pm + z0
    v_prev = (pp - pm) / dprev if dprev else 0.0
    return {"v_sys": float(v_sys), "m_sys": float(m_sys),
            "ratio": float((p_plus + p_minus) / z0) if z0 else 0.0,
            "v_dot": float(v_sys - v_prev),
            "p_plus": p_plus, "p_minus": p_minus,
            "z0_dyn": float(p_plus + p_minus)}


def fetch_frp_series():
    """Download FIRMS 7d CSV, filter Kilauea bbox, sum FRP per 6h bin.
    Returns (bin_start_isos, mw_per_bin, latest_overpass_utc)."""
    import tempfile
    import os as _os
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".csv")
    tmp_path = tmp.name
    try:
        with requests.get(FIRMS_7D_CSV, timeout=180, stream=True) as resp:
            if resp.status_code != 200:
                raise ConnectionError(f"FIRMS HTTP {resp.status_code}")
            for chunk in resp.iter_content(chunk_size=1 << 20):
                tmp.write(chunk)
        tmp.close()
        now = datetime.now(timezone.utc)
        nbins = int(7 * 24 / BIN_HOURS)
        frp = np.zeros(nbins)
        latest = None
        with open(tmp_path, encoding="utf-8") as fh:
            reader = csv.DictReader(fh)
            for r in reader:
                try:
                    lat, lon = float(r["latitude"]), float(r["longitude"])
                except (ValueError, KeyError):
                    continue
                if not (LAT_MIN <= lat <= LAT_MAX and LON_MIN <= lon <= LON_MAX):
                    continue
                try:
                    dt = datetime.strptime(r["acq_date"] + r["acq_time"].zfill(4),
                                           "%Y-%m-%d%H%M").replace(tzinfo=timezone.utc)
                    mw = float(r["frp"])
                except (ValueError, KeyError):
                    continue
                age_h = (now - dt).total_seconds() / 3600.0
                if age_h < 0 or age_h >= 7 * 24:
                    continue
                b = int(nbins - 1 - age_h // BIN_HOURS)
                if 0 <= b < nbins:
                    frp[b] += mw
                if latest is None or dt > latest:
                    latest = dt
        ts = [(now - timedelta(hours=(nbins - 1 - i) * BIN_HOURS)).isoformat()
              for i in range(nbins)]
        return ts, frp.tolist(), latest
    finally:
        try:
            _os.unlink(tmp_path)
        except Exception:
            pass


def _calibrate_z0(series, floor):
    x = np.asarray(series, dtype=float)
    x = x[~np.isnan(x)]
    if len(x) < WINDOW_BINS + 2:
        return float(floor)
    deltas = np.diff(x, prepend=x[0])
    totals = [float(np.sum(np.abs(deltas[i:i+WINDOW_BINS])))
              for i in range(len(deltas) - WINDOW_BINS + 1)]
    return float(max(np.median(totals), floor))


def evaluate():
    """Run the thermal modality. Never raises — degrades to STALE."""
    now = datetime.now(timezone.utc)
    try:
        ts, frp, latest = fetch_frp_series()
        age_min = (now - latest).total_seconds() / 60.0 if latest else None
        z0 = _calibrate_z0(frp, Z0_FLOOR_MW)
        m = _triad(frp, z0)
        cur = float(frp[-1]) if frp else 0.0
        return {"modality": MODALITY_NAME,
                "label": "VIIRS FRP radiant heat (satellite)",
                "source": "NASA FIRMS NOAA-20 VIIRS",
                "series_n": len(frp), "z0": z0,
                "current_mw": cur,
                "stale": (age_min is None) or (age_min > STALE_HOURS * 60),
                "obs_age_min": age_min, **m}
    except Exception as e:
        return {"modality": MODALITY_NAME, "label": "thermal offline",
                "source": f"FIRMS fetch failed: {str(e)[:100]}",
                "series_n": 0, "z0": 0.0, "current_mw": 0.0,
                "stale": True, "obs_age_min": None,
                "v_sys": 0.0, "m_sys": 0.0, "ratio": 0.0, "v_dot": 0.0,
                "p_plus": 0.0, "p_minus": 0.0, "z0_dyn": 0.0}


if __name__ == "__main__":
    import json
    print(json.dumps(evaluate(), indent=1, default=str))
