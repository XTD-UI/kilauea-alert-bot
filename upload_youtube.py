import os
import sys
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

def upload_alert_video(video_path, state, v_net, m_net, tremor_ratio, timestamp_str):
    client_id = os.environ.get("YOUTUBE_CLIENT_ID", "").strip()
    client_secret = os.environ.get("YOUTUBE_CLIENT_SECRET", "").strip()
    refresh_token = os.environ.get("YOUTUBE_REFRESH_TOKEN", "").strip()
    print(f"--- DEBUG INFO ---")
    print(f"Client ID length: {len(client_id)} | Starts with: '{client_id[:8]}' | Ends with: '{client_id[-20:]}'")
    print(f"Client Secret length: {len(client_secret)} | Starts with: '{client_secret[:7]}' | Ends with: '{client_secret[-4:]}'")
    print(f"Refresh Token length: {len(refresh_token)} | Starts with: '{refresh_token[:6]}'")
    print(f"------------------")

    if not all([client_id, client_secret, refresh_token]):
        print("[!] YouTube secrets not fully configured. Skipping YouTube upload.")
        return None

    try:
        credentials = Credentials(
            None,
            refresh_token=refresh_token,
            token_uri="https://oauth2.googleapis.com/token",
            client_id=client_id,
            client_secret=client_secret,
            scopes=["https://www.googleapis.com/auth/youtube.upload"]
        )
        youtube = build("youtube", "v3", credentials=credentials)

        video_title = f"Kīlauea Telemetry: {state} ({timestamp_str})"
        # Keep title under 100 characters for YouTube rules
        if len(video_title) > 95:
            video_title = f"Kīlauea: {state[:40]}... ({timestamp_str})"

        description = (
            f"AUTOMATED KĪLAUEA GEODETIC & SEISMIC TELEMETRY\n\n"
            f"State Verdict: {state}\n"
            f"Network Balance (V): {v_net:+.4f}\n"
            f"Network Momentum (M): {m_net:.4f}\n"
            f"Tremor Amplification: {tremor_ratio:.1f}x Baseline\n\n"
            f"--- DISCLAIMER & ATTRIBUTION ---\n"
            f"This automated video presents an experimental computational data model (BNBI) for scientific research and educational demonstration only.\n"
            f"It is NOT an official volcano hazard warning, forecast, or evacuation advisory.\n"
            f"For all official volcano alerts and safety directives, consult the USGS Hawaiian Volcano Observatory (HVO): https://www.usgs.gov/observatories/hvo\n"
            f"Raw tilt and seismic telemetry provided courtesy of the U.S. Geological Survey."
        )

        body = {
            "snippet": {
                "title": video_title,
                "description": description,
                "tags": ["Kilauea", "Volcano", "Hawaii", "Geophysics", "Earthquake", "Telemetry", "BNBI"],
                "categoryId": "28"  # Science & Technology
            },
            "status": {
                "privacyStatus": "public",  # Set to "unlisted" if you want to test first!
                "selfDeclaredMadeForKids": False
            }
        }

        media = MediaFileUpload(video_path, mimetype="video/mp4", resumable=True)
        print(f"[+] Uploading {video_path} to YouTube...")
        request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)
        response = request.execute()
        
        video_url = f"https://youtu.be/{response.get('id')}"
        print(f"[+] YouTube Upload Successful: {video_url}")
        return video_url

    except Exception as e:
        print(f"[!] YouTube upload error: {e}")
        return None
