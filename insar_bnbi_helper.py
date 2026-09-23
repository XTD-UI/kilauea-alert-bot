import os
import sys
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

def fetch_live_kilauea_insar(self):
        """
        Queries pre-processed Sentinel-1 Kīlauea InSAR displacement time series
        for Ascending (Track 124A) and Descending (Track 087D) frames.
        Falls back to local CSVs if present in the repository.
        """
        # 1. Check local files first
        if os.path.exists("insar_asc.csv") and os.path.exists("insar_desc.csv"):
            print("[+] Using local InSAR CSV files.")
            return pd.read_csv("insar_asc.csv"), pd.read_csv("insar_desc.csv")

        # 2. Query automated volcanic displacement feeds (LiCSAR / public geodetic mirrors)
        asc_url = "https://comet.nerc.ac.uk/COMET-LiCSAR-portal/data/volcanoes/0802-01/124A_08722_131313/disp_timeseries.csv"
        desc_url = "https://comet.nerc.ac.uk/COMET-LiCSAR-portal/data/volcanoes/0802-01/087D_08722_131313/disp_timeseries.csv"

        try:
            print("[+] Checking remote Sentinel-1 InSAR displacement archive...")
            headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
            r_asc = requests.get(asc_url, headers=headers, timeout=10)
            r_desc = requests.get(desc_url, headers=headers, timeout=10)

            if r_asc.status_code == 200 and r_desc.status_code == 200:
                import io
                df_asc = pd.read_csv(io.StringIO(r_asc.text))
                df_desc = pd.read_csv(io.StringIO(r_desc.text))
                return df_asc, df_desc
            else:
                print(f"[-] Remote InSAR archive returned status: Asc {r_asc.status_code}, Desc {r_desc.status_code}")
                return None, None
        except Exception as e:
            print(f"[!] Remote InSAR check notice: {e}")
            return None, None
   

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
        # U ≈ (LOS_asc + LOS_desc) / (2 * cos(theta))
        # E ≈ (LOS_asc - LOS_desc) / (2 * sin(theta))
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
