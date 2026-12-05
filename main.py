import asyncio
import io
import json
import os
import subprocess
import sys
import textwrap
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import edge_tts
import gspread
import requests
from google import genai
from google.genai import types
from google.auth.transport.requests import Request as GoogleAuthRequest
from google.oauth2.credentials import Credentials as OAuthCredentials
from google.oauth2.service_account import Credentials as ServiceAccountCredentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload, MediaIoBaseDownload
from PIL import Image, ImageDraw, ImageFont

# ==========================================
# CONFIGURATION (Easy Tweaks)
# ==========================================
DRY_RUN = os.getenv("DRY_RUN", "false").strip().lower() == "true"
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GOOGLE_SA_JSON = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
SHEET_ID = os.getenv("SHEET_ID", "").strip()
DRIVE_FOLDER_ID = os.getenv("DRIVE_FOLDER_ID", "").strip()

YT_CLIENT_ID = os.getenv("YT_CLIENT_ID", "").strip()
YT_CLIENT_SECRET = os.getenv("YT_CLIENT_SECRET", "").strip()
YT_REFRESH_TOKEN = os.getenv("YT_REFRESH_TOKEN", "").strip()

IG_USER_ID = os.getenv("IG_USER_ID", "").strip()
META_ACCESS_TOKEN = os.getenv("META_ACCESS_TOKEN", "").strip()
FB_PAGE_ID = os.getenv("FB_PAGE_ID", "").strip()
META_PAGE_ACCESS_TOKEN = os.getenv("META_PAGE_ACCESS_TOKEN", "").strip()

VOICE_NAME = "en-US-AndrewNeural"
PUBLISH_DELAY_HOURS = 3          # Gives time to attach Related Video in YT Studio before going live
CROP_BOTTOM_PCT = 0.12           # Trims bottom 12% to remove Pinterest text bars/watermarks
SHORT_CTA_X = 40                 # Bottom-left X (aligned directly over YT Shorts Related Video link)
SHORT_CTA_Y = 1335               # Y on 1080x1920 (adjust +/-30 if needed after dry-run check)

OUTPUT_DIR = Path("output")
RAW_VIDEO = OUTPUT_DIR / "raw_clip.mp4"
BGM_AUDIO = OUTPUT_DIR / "bgm.mp3"
FINAL_SHORT = OUTPUT_DIR / "final_short.mp4"
FINAL_LONG = OUTPUT_DIR / "final_long.mp4"

FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
]


def log(msg: str) -> None:
    print(f"[{datetime.now(timezone.utc).strftime('%H:%M:%S')}] {msg}", flush=True)


def load_font(size: int) -> ImageFont.FreeTypeFont:
    for fp in FONT_CANDIDATES:
        if Path(fp).exists():
            return ImageFont.truetype(fp, size)
    return ImageFont.load_default()


def run_cmd(cmd: List[str]) -> str:
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"Command failed: {' '.join(cmd[:6])}\n{res.stderr[-1200:]}")
    return res.stdout.strip()


def get_media_duration(path: Path) -> float:
    out = run_cmd([
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", str(path),
    ])
    return max(1.0, float(out))


# ==========================================
# GOOGLE SHEETS & DRIVE
# ==========================================
def get_google_clients():
    if not (GOOGLE_SA_JSON and SHEET_ID and DRIVE_FOLDER_ID):
        raise ValueError("Missing GOOGLE_SERVICE_ACCOUNT_JSON, SHEET_ID, or DRIVE_FOLDER_ID.")
    creds = ServiceAccountCredentials.from_service_account_info(
        json.loads(GOOGLE_SA_JSON),
        scopes=[
            "https://www.googleapis.com/auth/spreadsheets",
            "https://www.googleapis.com/auth/drive.readonly",
        ],
    )
    sheet = gspread.authorize(creds).open_by_key(SHEET_ID).sheet1
    drive = build("drive", "v3", credentials=creds)
    return sheet, drive


def find_pending_row(sheet) -> Optional[Tuple[int, Dict[str, str], Dict[str, int]]]:
    rows = sheet.get_all_values()
    if len(rows) < 2:
        return None
    headers = [h.strip().lower() for h in rows[0]]
    col_map = {h: idx + 1 for idx, h in enumerate(headers) if h}
    for row_idx, row in enumerate(rows[1:], start=2):
        data = {h: (row[i].strip() if i < len(row) else "") for i, h in enumerate(headers)}
        if data.get("status", "").lower() == "pending" and data.get("product_name"):
            return row_idx, data, col_map
    return None


def download_drive_file(drive, filename: str, dest: Path, required: bool = True) -> bool:
    safe_name = filename.replace("'", "\\'")
    q = f"'{DRIVE_FOLDER_ID}' in parents and name = '{safe_name}' and trashed = false"
    files = drive.files().list(q=q, fields="files(id, name)", pageSize=5).execute().get("files", [])
    if not files:
        if required:
            raise FileNotFoundError(f"File '{filename}' not found in Drive folder.")
        return False
    req = drive.files().get_media(fileId=files[0]["id"])
    with io.FileIO(dest, "wb") as fh:
        dl = MediaIoBaseDownload(fh, req)
        done = False
        while not done:
            _, done = dl.next_chunk()
    log(f"Downloaded from Drive: {filename} ({dest.stat().st_size // 1024} KB)")
    return True


# ==========================================
# GEMINI AI: DUAL SCRIPT & SEO GENERATOR
# ==========================================
def generate_dual_content(row: Dict[str, str]) -> Dict:
    if not GEMINI_API_KEY:
        raise ValueError("Missing GEMINI_API_KEY secret.")
    client = genai.Client(api_key=GEMINI_API_KEY)
    product = row["product_name"]
    prompt = f"""You are a viral US Amazon Affiliate kitchen gadget scriptwriter for "Smart Kitchen Finds".
Product: {product}

Return ONLY valid JSON with these exact keys:
- "short_hook": 3 to 5 punchy uppercase words to stop scrolling (no emojis).
- "short_script": 45 to 60 words (~18-23s). Fast, energetic, natural English hook + 2 key benefits. MUST end with: "Tap the link right above my channel name to watch the full review and grab yours!"
- "long_script": 115 to 140 words (~48-55s). Engaging mini-review covering the problem, 3 standout features, who it is best for, and ending with: "Check the Amazon US and India links right below in the description to grab yours today, and subscribe to Smart Kitchen Finds for daily upgrades!"
- "highlights": array of EXACTLY 4 short bullet points (max 34 characters each, no emojis) for on-screen review card.
- "short_title": catchy YouTube Shorts title under 75 chars including #shorts #amazonfinds
- "long_title": SEO YouTube review title under 85 chars (e.g. "{product} Review - Worth Buying?")
- "tags": array of 12 high-search YouTube tags (strings).
- "social_caption": 2-line caption with 5 hashtags for Instagram/Facebook Reels.
"""
    resp = client.models.generate_content(
        model="gemini-2.5-flash",
        contents=prompt,
        config=types.GenerateContentConfig(response_mime_type="application/json"),
    )
    data = json.loads(resp.text.strip())
    if len(data.get("highlights", [])) < 4:
        data["highlights"] = (data.get("highlights", []) + [
            "Fast & Even Cooking", "Compact Countertop Design",
            "Easy Digital Controls", "Dishwasher-Safe Cleanup"
        ])[:4]
    return data


def build_descriptions(row: Dict[str, str], seo: Dict, long_url: str = "") -> Tuple[str, str]:
    links_block = []
    if row.get("us_affiliate_link"):
        links_block.append(f"US Amazon Link: {row['us_affiliate_link']}")
    if row.get("in_affiliate_link"):
        links_block.append(f"India Alternative on Amazon.in: {row['in_affiliate_link']}")
    if row.get("bio_link"):
        links_block.append(f"All Kitchen Finds: {row['bio_link']}")
    links_text = "\n".join(links_block) if links_block else "Links coming soon!"
    disclosure = "Disclosure: As an Amazon Associate I earn from qualifying purchases at no extra cost to you."

    long_desc = (
        f"Check out the {row['product_name']}!\n\n"
        f"{links_text}\n\n"
        f"Why we love it:\n"
        + "\n".join(f"- {h}" for h in seo["highlights"])
        + f"\n\n{disclosure}\n#kitchenfinds #amazonfinds #smartkitchen"
    )
    short_extra = f"Full Review & Clickable Links: {long_url}\n\n" if long_url else ""
    short_desc = (
        f"Tap the Related Video link right above our channel name to open clickable links!\n\n"
        f"{short_extra}{links_text}\n\n{disclosure}\n#shorts #amazonfinds #kitchenhacks"
    )
    return long_desc, short_desc


# ==========================================
# EDGE-TTS VOICEOVER & SYNCED ASS SUBTITLES
# ==========================================
def fmt_ass_time(sec: float) -> str:
    cs = max(0, int(round(sec * 100)))
    h, rem = divmod(cs, 360000)
    m, rem = divmod(rem, 6000)
    s, c = divmod(rem, 100)
    return f"{h}:{m:02d}:{s:02d}.{c:02d}"


async def _tts_async(text: str, mp3_path: Path, rate: str) -> List[Tuple[str, float, float]]:
    try:
        comm = edge_tts.Communicate(text, VOICE_NAME, rate=rate, boundary="WordBoundary")
    except TypeError:
        comm = edge_tts.Communicate(text, VOICE_NAME, rate=rate)
    words: List[Tuple[str, float, float]] = []
    with open(mp3_path, "wb") as f:
        async for chunk in comm.stream():
            ctype = chunk.get("type")
            if ctype == "audio":
                f.write(chunk["data"])
            elif ctype in ("WordBoundary", "SentenceBoundary"):
                start = chunk["offset"] / 1e7
                dur = max(0.08, chunk["duration"] / 1e7)
                words.append((chunk["text"].strip(), start, start + dur))
    return words


def generate_voice_and_ass(
    script: str, mp3_path: Path, ass_path: Path, is_short: bool
) -> float:
    rate = "+10%" if is_short else "+3%"
    events = asyncio.run(_tts_async(script, mp3_path, rate))
    audio_dur = get_media_duration(mp3_path)

    if not events:
        tokens = script.split()
        step = audio_dur / max(1, len(tokens))
        events = [(w, i * step, (i + 1) * step) for i, w in enumerate(tokens)]

    chunk_size = 3 if is_short else 6
    chunks = []
    for i in range(0, len(events), chunk_size):
        grp = events[i : i + chunk_size]
        txt = " ".join(w[0] for w in grp).replace("{", "").replace("}", "")
        chunks.append((txt.upper() if is_short else txt, grp[0][1], grp[-1][2]))

    res_x, res_y = (1080, 1920) if is_short else (1920, 1080)
    font_size = 74 if is_short else 50
    margin_v = 670 if is_short else 42
    primary = "&H0000EAFF" if is_short else "&H00FFFFFF"

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {res_x}
PlayResY: {res_y}

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,DejaVu Sans,{font_size},{primary},&H00FFFFFF,&H00000000,&H96000000,-1,0,0,0,100,100,0,0,1,6,3,2,50,50,{margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = [header]
    for txt, st, en in chunks:
        lines.append(f"Dialogue: 0,{fmt_ass_time(st)},{fmt_ass_time(en)},Default,,0,0,0,,{txt}\n")
    ass_path.write_text("".join(lines), encoding="utf-8")
    return audio_dur


# ==========================================
# PILLOW OVERLAY GRAPHICS (Zero Emoji Bugs)
# ==========================================
def create_short_hook_png(hook_text: str, out_path: Path) -> None:
    w, h = 960, 190
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([10, 10, w - 10, h - 10], radius=34, fill=(15, 18, 28, 225), outline=(255, 212, 0, 255), width=6)
    font = load_font(54)
    wrapped = "\n".join(textwrap.wrap(hook_text.upper(), width=24)[:2])
    bbox = draw.multiline_textbbox((0, 0), wrapped, font=font, align="center", spacing=10)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    draw.multiline_text(((w - tw) / 2, (h - th) / 2 - 4), wrapped, font=font, fill=(255, 255, 255, 255), align="center", spacing=10)
    img.save(out_path)


def create_short_cta_png(out_path: Path) -> None:
    """High-visibility badge + downward arrow positioned directly above YT Shorts Related Video."""
    w, h = 640, 155
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([8, 8, w - 8, 96], radius=24, fill=(255, 212, 0, 250), outline=(20, 20, 20, 255), width=6)
    font = load_font(40)
    label = "CLICK HERE FOR LINK"
    bbox = draw.textbbox((0, 0), label, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    draw.text(((w - tw) / 2, 52 - th / 2 - 4), label, font=font, fill=(15, 15, 15, 255))
    ax = 165
    draw.polygon(
        [(ax - 14, 96), (ax + 14, 96), (ax + 14, 120), (ax + 34, 120), (ax, 152), (ax - 34, 120), (ax - 14, 120)],
        fill=(255, 45, 45, 255), outline=(255, 255, 255, 255),
    )
    img.save(out_path)


def create_long_card_png(product_name: str, highlights: List[str], out_path: Path) -> None:
    """Right-side review card for 16:9 YouTube Long video."""
    w, h = 1130, 960
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([0, 0, w - 1, h - 1], radius=36, fill=(14, 18, 28, 225), outline=(255, 212, 0, 210), width=4)

    draw.rounded_rectangle([48, 44, 510, 108], radius=18, fill=(255, 212, 0, 255))
    draw.text((74, 58), "SMART KITCHEN FINDS", font=load_font(32), fill=(15, 15, 15, 255))

    title_font = load_font(56)
    wrapped_title = "\n".join(textwrap.wrap(product_name, width=28)[:2])
    draw.multiline_text((48, 138), wrapped_title, font=title_font, fill=(255, 255, 255, 255), spacing=12)

    draw.line([(48, 305), (w - 48, 305)], fill=(255, 255, 255, 65), width=3)

    item_font = load_font(38)
    y = 345
    for hl in highlights[:4]:
        draw.ellipse([52, y + 10, 78, y + 36], fill=(52, 211, 153, 255))
        draw.text((100, y), hl[:38], font=item_font, fill=(240, 244, 248, 255))
        y += 102

    draw.rounded_rectangle([48, 795, w - 48, 905], radius=24, fill=(255, 212, 0, 255))
    cta_font = load_font(36)
    cta_txt = "US & INDIA LINKS IN DESCRIPTION"
    bbox = draw.textbbox((0, 0), cta_txt, font=cta_font)
    tw = bbox[2] - bbox[0]
    draw.text(((w - tw) / 2 - 18, 830), cta_txt, font=cta_font, fill=(15, 15, 15, 255))
    ax = int((w + tw) / 2 + 12)
    draw.polygon([(ax - 16, 836), (ax + 16, 836), (ax, 868)], fill=(15, 15, 15, 255))
    img.save(out_path)


# ==========================================
# FFMPEG RENDERERS (SHORT 9:16 + LONG 16:9)
# ==========================================
def render_short(voice_mp3: Path, ass_file: Path, hook_png: Path, cta_png: Path, dur: float, has_bgm: bool) -> None:
    log(f"Rendering 9:16 Short ({dur:.1f}s)...")
    keep_h = 1.0 - CROP_BOTTOM_PCT
    inputs = ["-stream_loop", "-1", "-i", str(RAW_VIDEO), "-i", str(voice_mp3), "-i", str(hook_png), "-i", str(cta_png)]
    if has_bgm:
        inputs += ["-stream_loop", "-1", "-i", str(BGM_AUDIO)]

    v_filter = (
        f"[0:v]crop=iw:ih*{keep_h:.2f}:0:0,setpts=0.95*PTS,"
        f"scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,"
        f"eq=contrast=1.07:saturation=1.16:brightness=0.01,unsharp=5:5:0.7:5:5:0.0,"
        f"ass={ass_file.as_posix()}[vsub];"
        f"[vsub][2:v]overlay=(W-w)/2:150:repeatlast=1:enable='between(t,0,3.5)'[vhook];"
        f"[vhook][3:v]overlay={SHORT_CTA_X}:'{SHORT_CTA_Y}+10*sin(5*t)':repeatlast=1:enable='gte(t,1.5)'[vout]"
    )
    if has_bgm:
        a_filter = ";[4:a]volume=0.10[bgm];[1:a][bgm]amix=inputs=2:duration=first:dropout_transition=2[aout]"
        a_map = "[aout]"
    else:
        a_filter = ""
        a_map = "1:a"

    run_cmd([
        "ffmpeg", "-y", *inputs,
        "-filter_complex", v_filter + a_filter,
        "-map", "[vout]", "-map", a_map,
        "-t", f"{dur + 0.4:.2f}",
        "-c:v", "libx264", "-preset", "fast", "-crf", "22", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(FINAL_SHORT),
    ])


def render_long(voice_mp3: Path, ass_file: Path, card_png: Path, dur: float, has_bgm: bool) -> None:
    log(f"Rendering 16:9 Long Video ({dur:.1f}s)...")
    keep_h = 1.0 - CROP_BOTTOM_PCT
    inputs = ["-stream_loop", "-1", "-i", str(RAW_VIDEO), "-i", str(voice_mp3), "-i", str(card_png)]
    if has_bgm:
        inputs += ["-stream_loop", "-1", "-i", str(BGM_AUDIO)]

    v_filter = (
        f"[0:v]crop=iw:ih*{keep_h:.2f}:0:0,split=2[v1][v2];"
        f"[v1]scale=1920:1080:force_original_aspect_ratio=increase,crop=1920:1080,"
        f"gblur=sigma=32,eq=brightness=-0.18:contrast=1.05[bg];"
        f"[v2]scale=550:950:force_original_aspect_ratio=increase,crop=550:950,"
        f"eq=contrast=1.06:saturation=1.15,unsharp=5:5:0.7:5:5:0.0,"
        f"pad=558:958:4:4:color=white@0.85[fg];"
        f"[bg][fg]overlay=90:61[base];"
        f"[base][2:v]overlay=705:60:repeatlast=1,ass={ass_file.as_posix()}[vout]"
    )
    if has_bgm:
        a_filter = ";[3:a]volume=0.09[bgm];[1:a][bgm]amix=inputs=2:duration=first:dropout_transition=2[aout]"
        a_map = "[aout]"
    else:
        a_filter = ""
        a_map = "1:a"

    run_cmd([
        "ffmpeg", "-y", *inputs,
        "-filter_complex", v_filter + a_filter,
        "-map", "[vout]", "-map", a_map,
        "-t", f"{dur + 0.5:.2f}",
        "-c:v", "libx264", "-preset", "fast", "-crf", "22", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(FINAL_LONG),
    ])


# ==========================================
# UPLOADS: YOUTUBE (LONG + SHORT), IG, FB
# ==========================================
def get_youtube_client():
    if not (YT_CLIENT_ID and YT_CLIENT_SECRET and YT_REFRESH_TOKEN):
        return None
    creds = OAuthCredentials(
        token=None,
        refresh_token=YT_REFRESH_TOKEN,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=YT_CLIENT_ID,
        client_secret=YT_CLIENT_SECRET,
        scopes=["https://www.googleapis.com/auth/youtube.upload"],
    )
    creds.refresh(GoogleAuthRequest())
    return build("youtube", "v3", credentials=creds)


def upload_youtube_video(yt, video_path: Path, title: str, desc: str, tags: List[str], delay_hrs: int) -> Tuple[str, str]:
    publish_at = (datetime.now(timezone.utc) + timedelta(hours=delay_hrs)).strftime("%Y-%m-%dT%H:%M:%SZ")
    body = {
        "snippet": {
            "title": title[:99],
            "description": desc[:4900],
            "tags": tags[:15],
            "categoryId": "26",
            "defaultLanguage": "en",
            "defaultAudioLanguage": "en-US",
        },
        "status": {
            "privacyStatus": "private",
            "publishAt": publish_at,
            "selfDeclaredMadeForKids": False,
        },
    }
    media = MediaFileUpload(str(video_path), mimetype="video/mp4", chunksize=4 * 1024 * 1024, resumable=True)
    req = yt.videos().insert(part="snippet,status", body=body, media_body=media)
    resp = None
    while resp is None:
        _, resp = req.next_chunk()
    return resp["id"], publish_at


def upload_instagram_reel(caption: str) -> Optional[str]:
    if not (IG_USER_ID and META_ACCESS_TOKEN):
        return None
    fsize = FINAL_SHORT.stat().st_size
    init = requests.post(
        f"https://graph.facebook.com/v21.0/{IG_USER_ID}/media",
        data={"media_type": "REELS", "upload_type": "resumable", "caption": caption, "share_to_feed": "true", "access_token": META_ACCESS_TOKEN},
        timeout=60,
    )
    init.raise_for_status()
    cid, uri = init.json()["id"], init.json()["uri"]
    with open(FINAL_SHORT, "rb") as vf:
        up = requests.post(
            uri,
            headers={"Authorization": f"OAuth {META_ACCESS_TOKEN}", "offset": "0", "file_size": str(fsize), "Content-Type": "application/octet-stream"},
            data=vf,
            timeout=300,
        )
        up.raise_for_status()
    for _ in range(30):
        st = requests.get(f"https://graph.facebook.com/v21.0/{cid}", params={"fields": "status_code", "access_token": META_ACCESS_TOKEN}, timeout=30).json().get("status_code")
        if st == "FINISHED":
            break
        if st == "ERROR":
            raise RuntimeError("Instagram Reel processing failed.")
        time.sleep(10)
    else:
        raise TimeoutError("Instagram Reel timed out waiting for FINISHED.")
    pub = requests.post(f"https://graph.facebook.com/v21.0/{IG_USER_ID}/media_publish", data={"creation_id": cid, "access_token": META_ACCESS_TOKEN}, timeout=60)
    pub.raise_for_status()
    return f"IG:{pub.json()['id']}"


def upload_facebook_reel(caption: str) -> Optional[str]:
    if not (FB_PAGE_ID and META_PAGE_ACCESS_TOKEN):
        return None
    fsize = FINAL_SHORT.stat().st_size
    st = requests.post(f"https://graph.facebook.com/v21.0/{FB_PAGE_ID}/video_reels", data={"upload_phase": "start", "access_token": META_PAGE_ACCESS_TOKEN}, timeout=60)
    st.raise_for_status()
    vid, url = st.json()["video_id"], st.json()["upload_url"]
    with open(FINAL_SHORT, "rb") as vf:
        up = requests.post(
            url,
            headers={"Authorization": f"OAuth {META_PAGE_ACCESS_TOKEN}", "offset": "0", "file_size": str(fsize), "Content-Type": "application/octet-stream"},
            data=vf,
            timeout=300,
        )
        up.raise_for_status()
    fin = requests.post(
        f"https://graph.facebook.com/v21.0/{FB_PAGE_ID}/video_reels",
        data={"upload_phase": "finish", "video_id": vid, "video_state": "PUBLISHED", "description": caption, "access_token": META_PAGE_ACCESS_TOKEN},
        timeout=60,
    )
    fin.raise_for_status()
    return f"https://www.facebook.com/reel/{vid}"


# ==========================================
# MAIN PIPELINE
# ==========================================
def main() -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    log(f"Starting Dual (Long + Short) Kitchen Autopilot | DRY_RUN={DRY_RUN}")

    sheet, drive = get_google_clients()
    pending = find_pending_row(sheet)
    if not pending:
        log("No 'Pending' rows found in Sheet. Exiting.")
        sys.exit(0)

    row_idx, row, col_map = pending
    log(f"Processing Row {row_idx}: {row['product_name']}")

    download_drive_file(drive, row["video_file_name"], RAW_VIDEO, required=True)
    has_bgm = download_drive_file(drive, "bgm.mp3", BGM_AUDIO, required=False)

    seo = generate_dual_content(row)
    log(f"Hook: {seo['short_hook']} | Long Title: {seo['long_title']}")

    short_mp3, short_ass = OUTPUT_DIR / "short.mp3", OUTPUT_DIR / "short.ass"
    long_mp3, long_ass = OUTPUT_DIR / "long.mp3", OUTPUT_DIR / "long.ass"
    hook_png, cta_png, card_png = OUTPUT_DIR / "short_hook.png", OUTPUT_DIR / "short_cta.png", OUTPUT_DIR / "long_card.png"

    short_dur = generate_voice_and_ass(seo["short_script"], short_mp3, short_ass, is_short=True)
    long_dur = generate_voice_and_ass(seo["long_script"], long_mp3, long_ass, is_short=False)

    create_short_hook_png(seo["short_hook"], hook_png)
    create_short_cta_png(cta_png)
    create_long_card_png(row["product_name"], seo["highlights"], card_png)

    render_short(short_mp3, short_ass, hook_png, cta_png, short_dur, has_bgm)
    render_long(long_mp3, long_ass, card_png, long_dur, has_bgm)
    log("Both videos rendered successfully: output/final_short.mp4 & output/final_long.mp4")

    if DRY_RUN:
        log("DRY_RUN=true -> Skipping uploads. Download artifacts from GitHub Actions to preview!")
        return

    published: List[str] = []
    yt = get_youtube_client()
    if yt:
        try:
            long_desc, _ = build_descriptions(row, seo)
            long_id, pub_at = upload_youtube_video(yt, FINAL_LONG, seo["long_title"], long_desc, seo["tags"], PUBLISH_DELAY_HOURS)
            long_url = f"https://youtu.be/{long_id}"
            published.append(f"Long: {long_url}")
            log(f"YouTube Long scheduled ({pub_at}): {long_url}")

            _, short_desc = build_descriptions(row, seo, long_url=long_url)
            short_id, _ = upload_youtube_video(yt, FINAL_SHORT, seo["short_title"], short_desc, seo["tags"], PUBLISH_DELAY_HOURS)
            short_url = f"https://youtube.com/shorts/{short_id}"
            published.append(f"Short: {short_url}")
            log(f"YouTube Short scheduled ({pub_at}): {short_url}")
        except Exception as exc:
            log(f"YouTube upload error: {exc}")

    for name, fn in [
        ("Instagram", lambda: upload_instagram_reel(seo["social_caption"])),
        ("Facebook", lambda: upload_facebook_reel(seo["social_caption"])),
    ]:
        try:
            res = fn()
            if res:
                published.append(res)
        except Exception as exc:
            log(f"{name} upload error: {exc}")

    if published:
        sheet.update_cell(row_idx, col_map["status"], "Posted")
        if "posted_date" in col_map:
            sheet.update_cell(row_idx, col_map["posted_date"], datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"))
        if "published_urls" in col_map:
            sheet.update_cell(row_idx, col_map["published_urls"], " | ".join(published))
        log(f"Row {row_idx} marked Posted.")
    else:
        log("Nothing uploaded (check secrets). Status left as Pending.")


if __name__ == "__main__":
    main()
