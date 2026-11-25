#!/usr/bin/env python3
"""
P-3 PANTRY ARCHIVER — Kilauea Runner tilt-series dump + append.

Purpose: every Runner run already digitizes the USGS UWD 2-day tilt PNG
(scrape_single_usgs_png in Kilauea_ALERT_bot) to build its Discord/YouTube
state panels — then throws the numbers away. This module saves them, so
the P-3 pantry's long-form tilt shelf refills from the Runner's own runs.

Two halves, both failure-isolated from the bot:

1. dump_uwd_series(df, src_label, run_ts) — called from Kilauea_ALERT_bot
   at the END of run_check(), AFTER the video upload and the Discord
   dispatch have already happened. Writes the run's in-memory UWD
   DataFrame (the exact values the panel was computed from — no
   re-tracing, no second fetch) to uwd_series_dump.csv in the repo root,
   but ONLY when those values came from the live PNG scrape
   (src_label == "USGS Real-time PNG"). When UWD fell back to the
   madisonrickert tracker archive CSV, nothing is dumped: that series is
   a different provenance (and already archived locally as the Bed A
   snapshot), and it is the tracker's trace, not the Runner's.

2. Append mode (this file run as a script by the workflow's archive step,
   after the bot step): reads uwd_series_dump.csv if present and appends
   rows whose timestamp_utc is not already in data/tilt_series_runner.csv.
   Append-only, dedup by timestamp, first-traced value wins — a later
   run's re-trace of the same window never revises an archived point.
   Creates data/ and the CSV (with header) if needed. Exits 0 even when
   there is nothing to do, and the workflow step also runs with
   continue-on-error, so an archive failure can never fail the run or
   touch the Discord/YouTube posts, which have already gone out.

Timestamp convention: the bot builds its 192 timestamps with
pd.date_range(end=<run time>, freq="15min"), so the seconds component is
whatever second the run happened to start at. The dump therefore floors
timestamps to the 15-minute grid, so consecutive runs dedup exactly onto
one clean 15-min series instead of accumulating second-jittered
near-duplicates. Values are the bot's own, formatted %.4f, unchanged.
Column layout mirrors the local pantry CSV
(~/workspace/bnbi/p3-pantry/tilt-capture/tilt_series.csv).
"""
import csv
import os
import sys

PROVENANCE_PNG = ("plot-traced: USGS UWD 2-day PNG, "
                  "Runner in-run scrape (scrape_single_usgs_png)")
DUMP_PATH = "uwd_series_dump.csv"
ARCHIVE_PATH = os.path.join("data", "tilt_series_runner.csv")
FIELDNAMES = ["timestamp_utc", "tilt_urad", "provenance",
              "first_traced_in_capture_utc"]
LIVE_PNG_SRC_LABEL = "USGS Real-time PNG"


def dump_uwd_series(df, src_label, run_ts, dump_path=DUMP_PATH):
    """Write the run's live-traced UWD series to the staging dump.

    Returns True if a dump was written. Never raises.
    """
    try:
        if src_label != LIVE_PNG_SRC_LABEL:
            print(f"[*] Tilt archive: UWD source is '{src_label}', not the "
                  "live PNG scrape; no dump written.")
            return False
        import pandas as pd
        out = df[["timestamp_utc", "tilt_urad"]].copy()
        ts = pd.to_datetime(out["timestamp_utc"], utc=True).dt.floor("15min")
        out["timestamp_utc"] = ts.dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        out["tilt_urad"] = out["tilt_urad"].map(lambda v: f"{float(v):.4f}")
        out["provenance"] = PROVENANCE_PNG
        out["first_traced_in_capture_utc"] = run_ts.strftime("%Y-%m-%dT%H:%M:%SZ")
        out = out[FIELDNAMES].sort_values("timestamp_utc")
        out.to_csv(dump_path, index=False)
        print(f"[+] Tilt archive: dumped {len(out)} UWD points to {dump_path}")
        return True
    except Exception as e:
        print(f"[!] Tilt archive dump failed (non-fatal): {e}")
        return False


def append_dump_to_archive(dump_path=DUMP_PATH, archive_path=ARCHIVE_PATH):
    """Append dump rows with new timestamps to the archive CSV.

    Returns the number of rows appended. Never raises.
    """
    try:
        if not os.path.exists(dump_path):
            print("[*] Tilt archive: no dump file this run; nothing to append.")
            return 0
        with open(dump_path, newline="") as f:
            dump_rows = list(csv.DictReader(f))
        existing = set()
        if os.path.exists(archive_path):
            with open(archive_path, newline="") as f:
                for row in csv.DictReader(f):
                    existing.add(row["timestamp_utc"])
        new_rows = [
            {k: row[k] for k in FIELDNAMES}
            for row in dump_rows
            if row["timestamp_utc"] not in existing
        ]
        if new_rows:
            os.makedirs(os.path.dirname(archive_path), exist_ok=True)
            write_header = not os.path.exists(archive_path)
            with open(archive_path, "a", newline="") as f:
                w = csv.DictWriter(f, fieldnames=FIELDNAMES)
                if write_header:
                    w.writeheader()
                w.writerows(sorted(new_rows, key=lambda r: r["timestamp_utc"]))
        print(f"[+] Tilt archive: {len(new_rows)} new points appended to "
              f"{archive_path} ({len(dump_rows)} in dump, "
              f"{len(existing)} already archived).")
        return len(new_rows)
    except Exception as e:
        print(f"[!] Tilt archive append failed (non-fatal): {e}")
        return 0


if __name__ == "__main__":
    append_dump_to_archive()
    sys.exit(0)
