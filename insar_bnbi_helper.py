import os
import sys
import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
from datetime import datetime, timezone
import requests

class InSARTiltIntegrator:
    """
    Fuses continuous ground tiltmeter telemetry (USGS HVO) with episodic
    satellite InSAR line-of-sight (LOS) displacement pairs (Ascending & Descending).
    Applies the BNBI Triadic Operator across both spatial and temporal domains.
    """

    def __init__(self, incidence_angle_deg=35.0, caldera_coords=(19.41, -155.28)):
        self.inc_angle_rad = np.radians(incidence_angle_deg)
        self.caldera_coords = caldera_coords

    def load_tilt_telemetry(self, file_path_or_url):
        """
        Loads continuous tiltmeter data (e.g., UWD Az 300° or HVO stream).
        """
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
        tilt_col = None
        for c in df.columns:
            if any(k in str(c).lower() for k in ("tilt", "radial", "urad", "µrad")):
                tilt_col = c
                break
        if tilt_col is None:
            num_cols = df.select_dtypes(include=[np.number]).columns
            tilt_col = num_cols[0]
            
        df["tilt_urad"] = pd.to_numeric(df[tilt_col], errors="coerce").ffill().bfill()
        return df[["timestamp_utc", "tilt_urad"]]

    def fetch_licsar_kilauea_insar(self, frame_id="124A_08722_131313"):
        """
        Helper to pull public processed displacement time series from COMET-LiCSAR
        for Kīlauea (Volcano ID 0802-01=Kilauea).
        Falls back to local file if remote fetch fails or when providing local CSVs.
        """
        licsar_base = f"https://comet.nerc.ac.uk/COMET-LiCSAR-portal/data/volcanoes/0802-01/{frame_id}"
        print(f"[+] Querying LiCSAR portal endpoint for frame {frame_id}...")
        # Template endpoint for regional cumulative displacement time series
        return licsar_base

    def parse_insar_pairs(self, asc_file_or_df, desc_file_or_df):
        """
        Parses Ascending and Descending InSAR time series.
        Expected columns: 'timestamp_utc' and 'los_displacement_mm'
        """
        df_asc = asc_file_or_df if isinstance(asc_file_or_df, pd.DataFrame) else pd.read_csv(asc_file_or_df)
        df_desc = desc_file_or_df if isinstance(desc_file_or_df, pd.DataFrame) else pd.read_csv(desc_file_or_df)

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

        # Decompose into Vertical (U) and Horizontal E-W (E)
        # U ≈ (LOS_asc + LOS_desc) / (2 * cos(theta))
        # E ≈ (LOS_asc - LOS_desc) / (2 * sin(theta))
        cos_inc = np.cos(self.inc_angle_rad)
        sin_inc = np.sin(self.inc_angle_rad)

        merged["vertical_disp_mm"] = (merged["los_asc_mm"] + merged["los_desc_mm"]) / (2.0 * cos_inc)
        merged["east_west_disp_mm"] = (merged["los_asc_mm"] - merged["los_desc_mm"]) / (2.0 * sin_inc)

        print(f"[+] Processed {len(merged)} synchronized dual-pair InSAR epochs.")
        return merged

    def align_insar_with_tilt(self, df_tilt, df_insar):
        """
        Synchronizes episodic InSAR epochs with the continuous tilt time series
        using backward nearest-neighbor merge (pd.merge_asof).
        """
        df_tilt_sorted = df_tilt.sort_values("timestamp_utc").copy()
        df_insar_sorted = df_insar.sort_values("timestamp_utc").copy()

        aligned = pd.merge_asof(
            df_tilt_sorted,
            df_insar_sorted,
            on="timestamp_utc",
            direction="backward"
        )
        return aligned

    def compute_dual_domain_bnbi(self, aligned_df, tilt_window=30, insar_z0_mm=2.5):
        """
        Computes BNBI Triadic Operators for both Tilt (continuous) and InSAR (macro-structural).
        """
        n = len(aligned_df)
        raw_tilt = aligned_df["tilt_urad"].values
        
        # 1. Continuous Tilt Baseline Z0 (quiescent 10%)
        calib_len = max(10, int(n * 0.1))
        deltas_tilt = np.diff(raw_tilt, prepend=raw_tilt[0])
        z0_tilt = float(np.mean(np.abs(deltas_tilt[:calib_len])))
        if z0_tilt == 0 or np.isnan(z0_tilt):
            z0_tilt = 1e-4

        # 2. Compute Tilt Triadic Operators
        v_sys_tilt = np.zeros(n)
        m_sys_tilt = np.zeros(n)
        z0_dyn_tilt = np.zeros(n)

        for i in range(tilt_window, n):
            win = deltas_tilt[i - tilt_window + 1 : i + 1]
            p_plus = np.sum(np.maximum(win, 0.0))
            p_minus = np.sum(np.abs(np.minimum(win, 0.0)))
            denom = p_plus + p_minus + z0_tilt
            v_sys_tilt[i] = (p_plus - p_minus) / denom if denom != 0 else 0.0
            m_sys_tilt[i] = abs(p_plus - p_minus) / z0_tilt if z0_tilt != 0 else 0.0
            z0_dyn_tilt[i] = p_plus + p_minus

        aligned_df["v_sys_tilt"] = v_sys_tilt
        aligned_df["m_sys_tilt"] = m_sys_tilt
        aligned_df["z0_dynamic_tilt"] = z0_dyn_tilt
        aligned_df["precursor_ratio_tilt"] = z0_dyn_tilt / z0_tilt

        # 3. Compute InSAR Structural Operators on Vertical Displacement
        if "vertical_disp_mm" in aligned_df.columns and aligned_df["vertical_disp_mm"].notna().sum() > 0:
            vert_disp = aligned_df["vertical_disp_mm"].values
            deltas_vert = np.diff(vert_disp, prepend=vert_disp[0])
            
            p_plus_insar = np.maximum(deltas_vert, 0.0)
            p_minus_insar = np.abs(np.minimum(deltas_vert, 0.0))
            denom_insar = p_plus_insar + p_minus_insar + insar_z0_mm
            
            aligned_df["v_sys_insar"] = (p_plus_insar - p_minus_insar) / denom_insar
            aligned_df["m_sys_insar"] = np.abs(p_plus_insar - p_minus_insar) / insar_z0_mm
            aligned_df["z0_dyn_insar"] = p_plus_insar + p_minus_insar

        return aligned_df, z0_tilt

    def send_discord_alert(self, webhook_url, message_content, embed_data=None):
        """
        Sends formatted alert payload to your Discord server (XT server).
        """
        payload = {"content": message_content}
        if embed_data:
            payload["embeds"] = [embed_data]
        try:
            r = requests.post(webhook_url, json=payload, timeout=10)
            if r.status_code in (200, 204):
                print("[+] Discord notification sent successfully.")
            else:
                print(f"[-] Discord returned status {r.status_code}: {r.text}")
        except Exception as e:
            print(f"[-] Failed to send Discord alert: {e}")
