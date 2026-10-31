import os
import sys
import io
import numpy as np
import pandas as pd
from datetime import datetime, timezone
import requests

class InSARTiltIntegrator:
    """
    Fuses continuous ground tiltmeter telemetry (USGS HVO) with satellite InSAR
    line-of-sight (LOS) displacement pairs (Ascending & Descending).
    Applies the BNBI Triadic Operator across both spatial and temporal domains.
    """

    def __init__(self, incidence_angle_deg=35.0, caldera_coords=(19.41, -155.28)):
        self.inc_angle_rad = np.radians(incidence_angle_deg)
        self.caldera_coords = caldera_coords

    def load_tilt_telemetry(self, file_path_or_url):
        """Loads continuous tiltmeter data (e.g., UWD Az 300° or HVO stream)."""
        print(f"[+] Ingesting tilt telemetry from: {file_path_or_url}")
        df = pd.read_csv(file_path_or_url)

        # Locate timestamp
        time_col = None
        for c in df.columns:
            if any(k in str(c).lower() for k in ("time", "date", "utc")):
                time_col = c
                break
        if time_col is None:
            raise KeyError(f"No timestamp column detected. Columns: {list(df.columns)}")

        df["timestamp_utc"] = pd.to_datetime(df[time_col], utc=True, errors="coerce")
        df = df.dropna(subset=["timestamp_utc"]).sort_values("timestamp_utc").reset_index(drop=True)

        # Locate tilt sensor column
        candidates = [c for c in df.columns if any(k in str(c).lower() for k in ("tilt", "radial", "urad", "µrad"))]
        tilt_col = candidates[0] if candidates else df.select_dtypes(include=[np.number]).columns[0]

        df["tilt_urad"] = pd.to_numeric(df[tilt_col], errors="coerce").ffill().bfill()
        return df[["timestamp_utc", "tilt_urad"]]

    # Successor LiCSAR source (verified live 2026-10-31). The old
    # COMET-LiCSAR-portal CSVs were retired with the portal, and Kīlauea was
    # re-framed: the 08722 frames no longer exist. Current frames are
    # 124A_06996_091406 (ascending) and 087D_07004_060904 (descending).
    # The COMET Volcanic and Magmatic Deformation Portal serves the filtered
    # LiCSBAS displacement cube as JSON; only the _filt export exists (_raw
    # returns 404 for every frame checked).
    INSAR_CUBE_URLS = {
        "asc": "https://comet-volcanodb.org/data/disp_data/pacific_island/kilauea_124A_06996_091406_web_x50_filt.json",
        "desc": "https://comet-volcanodb.org/data/disp_data/pacific_island/kilauea_087D_07004_060904_web_x50_filt.json",
    }

    def _fetch_cube_series(self, url):
        """
        Downloads one portal displacement cube and extracts the LOS time
        series (mm) as the mean of the 5x5 grid window centred on the
        caldera, skipping masked ('null') cells. Returns a DataFrame with
        columns [date, los_mm], or None if the cube cannot be retrieved.
        """
        headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
        cube = None
        for attempt in range(2):
            try:
                r = requests.get(url, headers=headers, timeout=60)
                if r.status_code == 200:
                    cube = r.json()
                    break
                print(f"[-] InSAR cube returned HTTP {r.status_code} (attempt {attempt + 1}): {url}")
            except Exception as e:
                print(f"[!] InSAR cube fetch error (attempt {attempt + 1}): {e}")
        if cube is None:
            return None

        xs = np.asarray(cube["x"], dtype=float)
        ys = np.asarray(cube["y"], dtype=float)
        lat0, lon0 = self.caldera_coords
        ix = int(np.argmin(np.abs(xs - lon0)))
        iy = int(np.argmin(np.abs(ys - lat0)))

        rows = []
        for date, grid in zip(cube["dates"], cube["data_filt"]):
            vals = []
            for j in range(max(0, iy - 2), min(len(ys), iy + 3)):
                for i in range(max(0, ix - 2), min(len(xs), ix + 3)):
                    v = grid[j][i]
                    if v is not None and v != "null":
                        vals.append(float(v))
            if len(vals) >= 5:
                rows.append({"date": date, "los_mm": float(np.mean(vals))})

        if not rows:
            return None
        return pd.DataFrame(rows)

    def fetch_live_kilauea_insar(self):
        """
        Queries pre-processed Sentinel-1 Kīlauea InSAR displacement time series
        for Ascending (Track 124A) and Descending (Track 087D) frames from the
        COMET volcano deformation portal (LiCSAR/LiCSBAS filtered cubes).
        Falls back to local CSVs if present in the repository.
        Returns (df_asc, df_desc), or (None, None) when the source cannot be
        reached — callers must report that as DOWN, not as standby.
        """
        # 1. Check local files first
        if os.path.exists("insar_asc.csv") and os.path.exists("insar_desc.csv"):
            print("[+] Using local InSAR CSV files.")
            return pd.read_csv("insar_asc.csv"), pd.read_csv("insar_desc.csv")

        # 2. Query the portal displacement cubes
        print("[+] Checking COMET portal Sentinel-1 InSAR displacement cubes...")
        df_asc = self._fetch_cube_series(self.INSAR_CUBE_URLS["asc"])
        df_desc = self._fetch_cube_series(self.INSAR_CUBE_URLS["desc"])

        if df_asc is None or df_desc is None:
            print("[-] InSAR source unreachable: one or both displacement cubes failed to load.")
            return None, None

        print(f"[+] InSAR cubes loaded: Asc {len(df_asc)} epochs to {df_asc['date'].iloc[-1]}, "
              f"Desc {len(df_desc)} epochs to {df_desc['date'].iloc[-1]}")
        return df_asc, df_desc

    def parse_insar_pairs(self, asc_data, desc_data):
        """
        Parses Ascending and Descending InSAR time series.
        Expected columns: UTC timestamp and Line-Of-Sight (LOS) displacement in mm.
        """
        df_asc = asc_data if isinstance(asc_data, pd.DataFrame) else pd.read_csv(asc_data)
        df_desc = desc_data if isinstance(desc_data, pd.DataFrame) else pd.read_csv(desc_data)

        for df in [df_asc, df_desc]:
            time_col = [c for c in df.columns if any(k in str(c).lower() for k in ("time", "date", "utc"))][0]
            df["timestamp_utc"] = pd.to_datetime(df[time_col], utc=True, errors="coerce")
            disp_col = [c for c in df.columns if any(k in str(c).lower() for k in ("los", "disp", "mm", "cm"))][0]
            df["los_mm"] = pd.to_numeric(df[disp_col], errors="coerce")

        df_asc = df_asc[["timestamp_utc", "los_mm"]].rename(columns={"los_mm": "los_asc_mm"}).dropna()
        df_desc = df_desc[["timestamp_utc", "los_mm"]].rename(columns={"los_mm": "los_desc_mm"}).dropna()

        # Merge Ascending and Descending on closest epoch (within 3 days)
        merged = pd.merge_asof(
            df_asc.sort_values("timestamp_utc"),
            df_desc.sort_values("timestamp_utc"),
            on="timestamp_utc",
            direction="nearest",
            tolerance=pd.Timedelta(days=3)
        ).dropna()

        if len(merged) == 0:
            return None

        # Decompose into Vertical (U) and Horizontal East-West (E)
        cos_inc = np.cos(self.inc_angle_rad)
        sin_inc = np.sin(self.inc_angle_rad)

        merged["vertical_disp_mm"] = (merged["los_asc_mm"] + merged["los_desc_mm"]) / (2.0 * cos_inc)
        merged["east_west_disp_mm"] = (merged["los_asc_mm"] - merged["los_desc_mm"]) / (2.0 * sin_inc)

        print(f"[+] Processed {len(merged)} synchronized dual-pair InSAR epochs.")
        return merged

    def align_insar_with_tilt(self, df_tilt, df_insar):
        """Synchronizes episodic InSAR epochs with the continuous tilt time series."""
        if df_insar is None or len(df_insar) == 0:
            return df_tilt.copy()

        df_tilt_sorted = df_tilt.sort_values("timestamp_utc").copy()
        df_insar_sorted = df_insar.sort_values("timestamp_utc").copy()

        aligned = pd.merge_asof(
            df_tilt_sorted,
            df_insar_sorted,
            on="timestamp_utc",
            direction="backward"
        )
        return aligned
