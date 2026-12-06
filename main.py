#!/usr/bin/env python3
"""
Smart Kitchen Finds - Autopilot Pro Max v5.1 (Double-Rechecked Master Script)
-----------------------------------------------------------------------------
Features:
  1. Google Sheets & Drive Sync (flexible header matching, auto-creates ID columns)
  2. Optional Background Music ("music 1" from Drive folder, softly ducked under voiceover)
  3. High-Converting Direct-Response Sales Copy via Gemini 2.5 Flash
  4. Strict Dual-Platform Voiceover & CTA Split:
       - YouTube (Long + Short): Product Name + "link in our bio" (zero description magajmaari)
       - Instagram & Facebook (Reels only): "Comment KITCHEN for DM link, or link in bio"
  5. Pro Max FFmpeg Editing (Zero Mid-Clip Trimming, Color Grading, Vignette,
     Animated Retention Progress Bar, Word-by-Word Kinetic Gold-Pop ASS Captions)
  6. Unique Ultra-Detailed AI Character Promotional Thumbnail (1280x720, <2MB)
  7. Double Recheck Agent (Pre-Render & Post-Render Verification Gates)
  8. Resilient Live Publishing (YouTube Long+Short+Thumbnail, Instagram Reel, Facebook Reel)
"""

import os
import io
import re
import sys
import json
import time
import asyncio
import subprocess
import requests
import gspread
import edge_tts
from PIL import Image, ImageDraw, ImageFont, ImageEnhance
from google import genai
from google.genai import types
from google.oauth2 import service_account
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload, MediaFileUpload


# ==========================================
# GLOBAL CONFIGURATION
# ==========================================
OUTPUT_DIR = "output"
os.makedirs(OUTPUT_DIR, exist_ok=True)

FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
]
FONT_PATH = next((p for p in FONT_CANDIDATES if os.path.exists(p)), FONT_CANDIDATES[0])

DRY_RUN = os.environ.get("DRY_RUN", "true").strip().lower() == "true"
TTS_VOICE = os.environ.get("TTS_VOICE", "en-US-AndrewNeural")
META_GRAPH_VERSION = "v21.0"

US_STORE_LINK = "https://www.amazon.com/?tag=smartkitch09f-20"
IN_STORE_LINK = "https://www.amazon.in/?tag=smartkitc035a-21"


# ==========================================
# 1. GOOGLE SHEETS & DRIVE HELPERS
# ==========================================
def get_gcp_creds():
    raw_sa = os.environ.get("GCP_SA_KEY", "").strip()
    if not raw_sa:
        raise RuntimeError("Missing required environment variable: GCP_SA_KEY")
    sa_info = json.loads(raw_sa)
    scopes = [
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/drive.readonly",
    ]
    return service_account.Credentials.from_service_account_info(sa_info, scopes=scopes)


def norm_key(text):
    return re.sub(r"[^a-z0-9]+", "_", str(text).strip().lower()).strip("_")


def find_col(headers, aliases):
    norm_headers = [norm_key(h) for h in headers]
    for alias in aliases:
        target = norm_key(alias)
        if target in norm_headers:
            return norm_headers.index(target)
    return -1


def ensure_output_columns(sheet, headers):
    needed = ["Status", "YT_Long_ID", "YT_Short_ID", "IG_Media_ID", "FB_Video_ID"]
    updated = list(headers)
    for col_name in needed:
        if find_col(updated, [col_name]) == -1:
            updated.append(col_name)
            sheet.update_cell(1, len(updated), col_name)
            print(f"[SHEET] Auto-created missing column: {col_name}")
    return updated


def get_next_pending_product(creds):
    sheet_id = os.environ.get("SHEET_ID", "").strip()
    if not sheet_id:
        raise RuntimeError("Missing required environment variable: SHEET_ID")

    gc = gspread.authorize(creds)
    sheet = gc.open_by_key(sheet_id).sheet1
    all_rows = sheet.get_all_values()
    if len(all_rows) < 2:
        raise RuntimeError("Google Sheet has no product data rows.")

    headers = ensure_output_columns(sheet, all_rows[0])

    c_name = find_col(headers, ["Product_Name", "Product", "Name", "Title", "Item"])
    c_vid = find_col(headers, ["Video_File", "Video", "Clip", "File_Name", "Filename"])
    c_us = find_col(headers, ["US_Link", "Amazon_US", "US_Affiliate", "US_URL", "Link_US"])
    c_in = find_col(headers, ["India_Link", "Amazon_India", "IN_Link", "India_URL", "Link_India"])
    c_status = find_col(headers, ["Status"])

    if c_name == -1 or c_vid == -1:
        raise RuntimeError(
            f"Sheet headers must include Product_Name and Video_File. Found: {headers}"
        )

    def cell(row, idx):
        return row[idx].strip() if (idx != -1 and idx < len(row)) else ""

    for row_idx, row in enumerate(all_rows[1:], start=2):
        status = cell(row, c_status).lower()
        name = cell(row, c_name)
        video_file = cell(row, c_vid)
        if name and video_file and status in ("", "pending"):
            return sheet, headers, {
                "row_idx": row_idx,
                "name": name,
                "video_file": video_file,
                "us_link": cell(row, c_us) or US_STORE_LINK,
                "in_link": cell(row, c_in) or IN_STORE_LINK,
            }

    raise RuntimeError("No 'Pending' product rows found in Google Sheet.")


def download_drive_file_by_id(drive, file_id, dest_path):
    request = drive.files().get_media(fileId=file_id)
    with io.FileIO(dest_path, "wb") as fh:
        downloader = MediaIoBaseDownload(fh, request)
        done = False
        while not done:
            _, done = downloader.next_chunk()


def download_drive_clip(creds, filename, dest_path):
    folder_id = os.environ.get("DRIVE_FOLDER_ID", "").strip()
    if not folder_id:
        raise RuntimeError("Missing required environment variable: DRIVE_FOLDER_ID")

    drive = build("drive", "v3", credentials=creds)
    safe_name = filename.replace("'", "\\'")
    query = f"name='{safe_name}' and '{folder_id}' in parents and trashed=false"
    res = drive.files().list(q=query, fields="files(id, name)").execute()
    files = res.get("files", [])

    # Fallback: case-insensitive search inside folder if exact match fails
    if not files:
        all_in_folder = drive.files().list(
            q=f"'{folder_id}' in parents and trashed=false",
            fields="files(id, name)",
            pageSize=100,
        ).execute().get("files", [])
        files = [f for f in all_in_folder if f["name"].strip().lower() == filename.strip().lower()]

    if not files:
        raise FileNotFoundError(
            f"Clip '{filename}' not found inside Drive folder ({folder_id}). "
            "Check exact filename and folder sharing permissions."
        )

    download_drive_file_by_id(drive, files[0]["id"], dest_path)
    if os.path.getsize(dest_path) < 10_000:
        raise RuntimeError(f"Downloaded clip '{filename}' is empty or corrupted.")
    print(f"[OK] Downloaded raw clip from Drive: {files[0]['name']}")


def download_optional_bgm(creds, dest_path):
    """Optionally fetches 'music 1' (mp3/wav/m4a) from Drive folder for subtle background music."""
    folder_id = os.environ.get("DRIVE_FOLDER_ID", "").strip()
    if not folder_id:
        return None
    try:
        drive = build("drive", "v3", credentials=creds)
        res = drive.files().list(
            q=f"'{folder_id}' in parents and trashed=false",
            fields="files(id, name, mimeType)",
            pageSize=100,
        ).execute()
        candidates = res.get("files", [])
        audio_exts = (".mp3", ".wav", ".m4a", ".aac", ".ogg")
        bgm_file = None

        # Priority 1: file starting with "music 1" or "music_1"
        for f in candidates:
            lname = f["name"].strip().lower()
            if (lname.startswith("music 1") or lname.startswith("music_1")) and (
                lname.endswith(audio_exts) or "audio" in f.get("mimeType", "")
            ):
                bgm_file = f
                break

        # Priority 2: any audio file inside folder
        if not bgm_file:
            for f in candidates:
                lname = f["name"].strip().lower()
                if lname.endswith(audio_exts) or "audio" in f.get("mimeType", ""):
                    bgm_file = f
                    break

        if not bgm_file:
            print("[INFO] No BGM audio file found in Drive folder; rendering clean voiceover only.")
            return None

        download_drive_file_by_id(drive, bgm_file["id"], dest_path)
        if os.path.getsize(dest_path) > 5_000:
            print(f"[OK] Loaded Drive BGM track: {bgm_file['name']}")
            return dest_path
    except Exception as e:
        print(f"[WARN] Optional BGM load skipped: {e}")
    return None


def probe_media(filepath):
    cmd = [
        "ffprobe", "-v", "quiet", "-print_format", "json",
        "-show_format", "-show_streams", filepath
    ]
    out = subprocess.check_output(cmd).decode("utf-8")
    data = json.loads(out)
    dur = float(data["format"]["duration"])
    v_stream = next((s for s in data["streams"] if s["codec_type"] == "video"), None)
    a_stream = next((s for s in data["streams"] if s["codec_type"] == "audio"), None)
    return {
        "duration": dur,
        "width": int(v_stream["width"]) if v_stream else 0,
        "height": int(v_stream["height"]) if v_stream else 0,
        "has_video": v_stream is not None,
        "has_audio": a_stream is not None,
        "size": os.path.getsize(filepath),
    }


# ==========================================
# 2. HIGH-CONVERTING SALES SCRIPT (GEMINI)
# ==========================================
def generate_sales_package(product_name, clip_duration):
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("Missing required environment variable: GEMINI_API_KEY")

    client = genai.Client(api_key=api_key)
    # Pace body words to smoothly cover the full clip leaving ~5.5s for the CTA
    usable_sec = max(8.0, clip_duration - 5.5)
    target_words = max(26, min(115, int(usable_sec * 2.65)))

    prompt = f"""
You are an elite US direct-response e-commerce video copywriter who writes viral Amazon kitchen product scripts that convert viewers into immediate buyers.

Product Name: "{product_name}"
Target spoken body length: ~{target_words} words.
Style: Energetic, crisp, conversational US English. Short punchy sentences. High emotional desire and curiosity. Zero corporate fluff.

STRICT RULES for "spoken_body":
- NO emojis, NO hashtags, NO markdown, NO stage directions like [Cut to] or (pause).
- DO NOT include ANY call-to-action (do NOT mention link, bio, description, comment, DM, or subscribe) — platform-specific CTAs are appended programmatically.

Follow this exact 4-beat high-converting structure inside "spoken_body":
1. Pattern-Interrupt Hook: Call out an annoying everyday kitchen struggle or wasted money/time.
2. Instant Solution Reveal: Introduce "{product_name}" as the genius upgrade everyone is switching to.
3. Vivid Benefits & Micro-Proof: Highlight 2-3 specific time-saving, mess-free, or healthier cooking benefits.
4. Desire Payoff: One punchy sentence making it feel like an absolute must-have kitchen upgrade today.

Return ONLY valid raw JSON with these EXACT keys:
{{
  "spoken_body": "...",
  "yt_title": "High-CTR curiosity YouTube title under 62 chars featuring product name",
  "thumb_top_line": "2 to 3 uppercase shock words, e.g. STOP WASTING MONEY!",
  "thumb_badge_1": "2 short uppercase words, e.g. SUPER FAST",
  "thumb_badge_2": "2 short uppercase words, e.g. MUST HAVE",
  "meta_hook_caption": "2 engaging lines for Instagram/Facebook caption before CTA"
}}
"""
    text_models = [
        "gemini-3.5-flash-lite",
        "gemini-3.5-flash",
        "gemini-3-flash-preview",
        "gemini-2.5-flash",
        "gemini-2.0-flash",
    ]
    raw_txt = None
    last_err = None
    for m_name in text_models:
        try:
            resp = client.models.generate_content(
                model=m_name,
                contents=prompt,
                config=types.GenerateContentConfig(response_mime_type="application/json"),
            )
            raw_txt = resp.text.strip()
            print(f"[OK] Script generated using model: {m_name}")
            break
        except Exception as e:
            last_err = e
            print(f"[INFO] Model {m_name} skipped: {e}")

    if not raw_txt:
        print(f"[WARN] All Gemini text models unavailable ({last_err}); using high-converting fallback copy.")
        raw_txt = json.dumps({
            "spoken_body": (
                f"Stop wasting time with outdated kitchen tools. Meet the {product_name}, "
                f"the smart upgrade everyone is obsessed with right now. It cuts your prep and cooking time in half "
                f"while keeping your kitchen spotless and effortless every single day."
            ),
            "yt_title": f"Stop Wasting Time! This {product_name} Is Insane"[:62],
            "thumb_top_line": "STOP WASTING MONEY!",
            "thumb_badge_1": "SUPER FAST",
            "thumb_badge_2": "MUST HAVE",
            "meta_hook_caption": f"Stop wasting time in the kitchen! ✨ This {product_name} makes daily cooking faster, cleaner, and 10x easier.",
        })
    raw_txt = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_txt, flags=re.DOTALL)
    data = json.loads(raw_txt)

    # Clean spoken body and strip accidental CTA leaks
    body = re.sub(r"\s+", " ", str(data.get("spoken_body", ""))).strip()
    body = re.sub(r"[\*#_`~]", "", body)
    if body and body[-1] not in ".!?":
        body += "."

    # Clean short product reference for natural spoken outro
    short_prod = product_name.strip()

    # Exact Platform-Specific Voiceovers
    data["yt_full_voiceover"] = (
        f"{body} Grab the {short_prod} right now! "
        f"Just search {short_prod}, or tap the link in our bio."
    )
    data["meta_full_voiceover"] = (
        f"{body} Want this {short_prod}? "
        f"Comment KITCHEN below and I will send the direct link straight to your DM, "
        f"or grab it anytime from the link in bio!"
    )

    print(f"[OK] High-converting sales script generated ({len(body.split())} body words).")
    return data


# ==========================================
# 3. RECHECK AGENT - PASS 1 (PRE-RENDER)
# ==========================================
def run_prerender_recheck(prod, clip_dur, script_data):
    print("\n=== RECHECK AGENT (PASS 1/2): SCRIPT & ASSET VALIDATION ===")
    errors = []

    if clip_dur < 3.0:
        errors.append(f"Raw clip duration too short ({clip_dur:.2f}s).")

    yt_vo = script_data.get("yt_full_voiceover", "").lower()
    meta_vo = script_data.get("meta_full_voiceover", "").lower()

    if "link in our bio" not in yt_vo:
        errors.append("YouTube voiceover missing 'link in our bio' CTA.")
    if "description" in yt_vo or "related video" in yt_vo:
        errors.append("YouTube voiceover leaked forbidden 'description/related video' phrasing.")
    if "comment kitchen" in yt_vo:
        errors.append("YouTube voiceover leaked Instagram 'comment kitchen' phrasing.")

    if "comment kitchen" not in meta_vo or "dm" not in meta_vo or "bio" not in meta_vo:
        errors.append("Meta voiceover missing required 'Comment KITCHEN + DM + link in bio' CTA.")

    if not prod["us_link"].startswith("http") or not prod["in_link"].startswith("http"):
        errors.append("Invalid US or India affiliate link URL in Sheet.")

    if errors:
        raise RuntimeError("RECHECK AGENT PASS 1 FAILED:\n- " + "\n- ".join(errors))
    print("[PASS] Recheck Agent Pass 1 succeeded (Scripts, CTAs & Raw Assets verified).")


# ==========================================
# 4. NEURAL VOICEOVER + KINETIC ASS CAPTIONS
# ==========================================
async def synthesize_voice_and_words(text, mp3_path):
    try:
        communicate = edge_tts.Communicate(
            text, voice=TTS_VOICE, rate="+5%", pitch="+2Hz", boundary="WordBoundary"
        )
    except TypeError:
        communicate = edge_tts.Communicate(
            text, voice=TTS_VOICE, rate="+5%", pitch="+2Hz"
        )

    words = []
    with open(mp3_path, "wb") as f:
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                f.write(chunk["data"])
            elif chunk["type"] == "WordBoundary":
                start = chunk["offset"] / 10_000_000.0
                dur = chunk["duration"] / 10_000_000.0
                words.append({"word": chunk["text"], "start": start, "end": start + dur})
    return words


def fmt_ass_time(sec):
    sec = max(0.0, float(sec))
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = int(sec % 60)
    cs = int(round((sec - int(sec)) * 100))
    if cs >= 100:
        s += 1
        cs = 0
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def build_pro_ass(words, full_text, total_dur, audio_dur, ass_path, product_name, cta_badge, is_vertical=True):
    if not words:
        tokens = full_text.split()
        step = audio_dur / max(1, len(tokens))
        words = [{"word": w, "start": i * step, "end": (i + 1) * step} for i, w in enumerate(tokens)]

    play_res_x, play_res_y = (1080, 1920) if is_vertical else (1920, 1080)
    font_size = 78 if is_vertical else 68
    margin_v = 405 if is_vertical else 118
    top_margin = 160 if is_vertical else 50
    cta_margin = 235 if is_vertical else 42

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {play_res_x}
PlayResY: {play_res_y}

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Caption,Liberation Sans,{font_size},&H00FFFFFF,&H0000D7FF,&H00000000,&H80000000,-1,0,0,0,100,100,1,0,1,7,3,2,60,60,{margin_v},1
Style: TopTag,Liberation Sans,40,&H0000D7FF,&H00FFFFFF,&H00000000,&HC0000000,-1,0,0,0,100,100,2,0,3,15,0,8,40,40,{top_margin},1
Style: CtaPill,Liberation Sans,45,&H00000000,&H00000000,&H0000D7FF,&H0000D7FF,-1,0,0,0,100,100,1,0,3,18,0,2,40,40,{cta_margin},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    events = []

    # Clean Editorial Top Product Badge
    clean_prod = re.sub(r"[{}]", "", product_name.upper())
    if len(clean_prod) > 34:
        clean_prod = clean_prod[:31].rstrip() + "..."
    events.append(
        f"Dialogue: 1,0:00:00.25,{fmt_ass_time(total_dur - 0.15)},TopTag,,0,0,0,,  {clean_prod}  "
    )

    # Final 4.8s High-Impact Golden CTA Pill
    cta_start = max(0.5, total_dur - 4.8)
    clean_cta = re.sub(r"[{}]", "", cta_badge)
    events.append(
        f"Dialogue: 2,{fmt_ass_time(cta_start)},{fmt_ass_time(total_dur - 0.10)},CtaPill,,0,0,0,,  {clean_cta}  "
    )

    # Word-by-Word Kinetic 3-Word Captions with Active Gold Pop
    chunk_size = 3
    for i in range(0, len(words), chunk_size):
        chunk = words[i : i + chunk_size]
        for j, active in enumerate(chunk):
            parts = []
            for k, w in enumerate(chunk):
                cw = re.sub(r"[{}]", "", w["word"].upper())
                if k == j:
                    parts.append(
                        r"{\c&H0000D7FF&\t(0,65,\fscx114\fscy114)\t(65,140,\fscx106\fscy106)}"
                        + cw
                        + r"{\c&H00FFFFFF&\fscx100\fscy100}"
                    )
                else:
                    parts.append(cw)
            s_t = fmt_ass_time(active["start"])
            e_t = fmt_ass_time(
                chunk[j + 1]["start"] if j + 1 < len(chunk) else chunk[-1]["end"] + 0.10
            )
            events.append(f"Dialogue: 0,{s_t},{e_t},Caption,,0,0,0,,{' '.join(parts)}")

    with open(ass_path, "w", encoding="utf-8") as f:
        f.write(header + "\n".join(events))


# ==========================================
# 5. PRO MAX FFMPEG RENDERER (ZERO MID-CLIP TRIM)
# ==========================================
def render_video(raw_clip, audio_mp3, ass_path, out_mp4, target_dur, is_vertical=True, bgm_path=None):
    w, h = (1080, 1920) if is_vertical else (1920, 1080)
    esc_ass = ass_path.replace("\\", "/").replace(":", "\\:")
    fade_out_st = max(0.5, target_dur - 0.35)

    video_chain = (
        f"[0:v]split=2[bg][fg];"
        f"[bg]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},"
        f"boxblur=28:6,eq=brightness=-0.24:saturation=0.85[bg_done];"
        f"[fg]scale={w}:{h}:force_original_aspect_ratio=decrease,"
        f"eq=contrast=1.09:saturation=1.18:brightness=0.02,"
        f"unsharp=5:5:0.85:5:5:0.4[fg_done];"
        f"[bg_done][fg_done]overlay=(W-w)/2:(H-h)/2,vignette=PI/5[comp];"
        f"[comp][2:v]overlay=x='-w+(w*t/{target_dur:.2f})':y=H-14[with_bar];"
        f"[with_bar]ass='{esc_ass}',"
        f"fade=t=in:st=0:d=0.30,fade=t=out:st={fade_out_st:.2f}:d=0.35,"
        f"format=yuv420p[vout]"
    )

    cmd = [
        "ffmpeg", "-y",
        "-stream_loop", "-1", "-i", raw_clip,
        "-i", audio_mp3,
        "-f", "lavfi", "-i", f"color=c=0xFFCC00:s={w}x14:r=30",
    ]

    if bgm_path and os.path.exists(bgm_path):
        cmd.extend(["-stream_loop", "-1", "-i", bgm_path])
        audio_chain = (
            f"[1:a]apad,loudnorm=I=-14:TP=-1.5:LRA=11[vo];"
            f"[3:a]volume=0.14[bgm];"
            f"[vo][bgm]amix=inputs=2:duration=first:dropout_transition=2,"
            f"afade=t=in:st=0:d=0.20,afade=t=out:st={fade_out_st:.2f}:d=0.35[aout]"
        )
    else:
        audio_chain = (
            f"[1:a]apad,loudnorm=I=-14:TP=-1.5:LRA=11,"
            f"afade=t=in:st=0:d=0.20,afade=t=out:st={fade_out_st:.2f}:d=0.35[aout]"
        )

    cmd.extend([
        "-filter_complex", f"{video_chain};{audio_chain}",
        "-map", "[vout]",
        "-map", "[aout]",
        "-t", f"{target_dur:.2f}",
        "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-r", "30",
        "-c:a", "aac", "-b:a", "192k", "-ar", "44100",
        "-movflags", "+faststart",
        out_mp4,
    ])
    subprocess.run(cmd, check=True)
    print(f"[OK] Rendered Pro Max Video: {out_mp4} ({target_dur:.1f}s)")


# ==========================================
# 6. ULTRA-DETAILED AI CHARACTER THUMBNAIL
# ==========================================
def fit_font(draw, text, max_width, start_size, min_size=24):
    size = start_size
    while size >= min_size:
        font = ImageFont.truetype(FONT_PATH, size)
        bbox = draw.textbbox((0, 0), text, font=font, stroke_width=6)
        if (bbox[2] - bbox[0]) <= max_width:
            return font
        size -= 3
    return ImageFont.truetype(FONT_PATH, min_size)


def generate_ai_base_image(product_name, raw_clip, clip_dur):
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])

    thumb_prompt = (
        f"Ultra-detailed viral YouTube thumbnail photography, 16:9 widescreen composition. "
        f"On the left side, a charismatic, highly detailed young woman home chef with expressive amazed eyes, "
        f"excited open-mouth smile, realistic hair strands and skin texture, wearing a stylish cream knit sweater "
        f"and black linen kitchen apron, leaning slightly forward and pointing enthusiastically toward a sleek modern "
        f"{product_name} standing prominently in the center-left on a polished marble kitchen counter. "
        f"Subtle dramatic golden rim glow and soft spark accents around the {product_name}, appetizing gourmet food plates "
        f"in the foreground, warm cinematic blurred luxury modern kitchen background with bokeh under-cabinet lights. "
        f"Keep the right 42 percent darker and clean for bold overlay typography. "
        f"8k photorealistic commercial DSLR lighting, razor-sharp focus, vivid color contrast. "
        f"STRICT NEGATIVE RULE: ZERO text, ZERO letters, ZERO numbers, ZERO words, ZERO logos, ZERO watermarks."
    )

    for model_name in ("imagen-4.0-generate-001", "imagen-3.0-generate-002", "imagen-3.0-generate-001"):
        try:
            res = client.models.generate_images(
                model=model_name,
                prompt=thumb_prompt,
                config=types.GenerateImagesConfig(
                    number_of_images=1,
                    aspect_ratio="16:9",
                    output_mime_type="image/jpeg",
                ),
            )
            img_bytes = res.generated_images[0].image.image_bytes
            print(f"[OK] Unique AI Character Thumbnail base generated via {model_name}")
            return Image.open(io.BytesIO(img_bytes)).convert("RGB")
        except Exception as e:
            print(f"[INFO] {model_name} unavailable ({e})")

    try:
        resp = client.models.generate_content(
            model="gemini-2.5-flash-image",
            contents=thumb_prompt,
            config=types.GenerateContentConfig(response_modalities=["IMAGE"]),
        )
        for part in resp.candidates[0].content.parts:
            if getattr(part, "inline_data", None) and part.inline_data.data:
                print("[OK] Unique AI Character Thumbnail base generated via gemini-2.5-flash-image")
                return Image.open(io.BytesIO(part.inline_data.data)).convert("RGB")
    except Exception as e:
        print(f"[INFO] gemini-2.5-flash-image unavailable ({e})")

    print("[WARN] Falling back to high-res studio frame extraction from raw clip.")
    frame_path = os.path.join(OUTPUT_DIR, "frame_fallback.jpg")
    seek_t = f"{min(2.5, max(0.5, clip_dur / 3.0)):.2f}"
    subprocess.run(
        ["ffmpeg", "-y", "-ss", seek_t, "-i", raw_clip, "-vframes", "1", "-q:v", "2", frame_path],
        check=True,
    )
    return Image.open(frame_path).convert("RGB")


def generate_ai_thumbnail(product_name, raw_clip, clip_dur, script_data, out_jpg):
    base_img = generate_ai_base_image(product_name, raw_clip, clip_dur)
    img = base_img.resize((1280, 720), Image.Resampling.LANCZOS)
    img = ImageEnhance.Contrast(img).enhance(1.12)
    img = ImageEnhance.Color(img).enhance(1.15)
    img = ImageEnhance.Sharpness(img).enhance(1.22)

    # Editorial dark right-side gradient so text pops cleanly on mobile & desktop
    overlay = Image.new("RGBA", (1280, 720), (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)
    for x in range(560, 1280):
        alpha = int(((x - 560) / 720) * 212)
        odraw.line([(x, 0), (x, 720)], fill=(8, 8, 12, alpha))
    img = Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")
    draw = ImageDraw.Draw(img)

    x_start = 660
    max_text_w = 580  # Safe 40px right margin

    # 1. Suspense Shock Top Hook
    top_text = str(script_data.get("thumb_top_line", "STOP WASTING MONEY!")).upper().strip()
    f_top = fit_font(draw, top_text, max_text_w, start_size=54, min_size=30)
    draw.text(
        (x_start, 78), top_text, font=f_top,
        fill=(255, 255, 255), stroke_width=7, stroke_fill=(0, 0, 0)
    )

    # Golden accent divider line
    draw.rounded_rectangle([x_start, 150, x_start + 240, 158], radius=4, fill=(255, 204, 0))

    # 2. Big Golden Product Name (Wrapped cleanly into up to 3 lines)
    words = product_name.upper().split()
    lines, cur = [], ""
    for w in words:
        if len((cur + " " + w).strip()) <= 13:
            cur = (cur + " " + w).strip()
        else:
            if cur:
                lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)

    y_pos = 180
    for line in lines[:3]:
        f_line = fit_font(draw, line, max_text_w, start_size=82, min_size=44)
        draw.text(
            (x_start, y_pos), line, font=f_line,
            fill=(255, 204, 0), stroke_width=8, stroke_fill=(0, 0, 0)
        )
        bbox = draw.textbbox((0, 0), line, font=f_line, stroke_width=8)
        y_pos += (bbox[3] - bbox[1]) + 20

    # 3. High-CTR Feature Pills (Bottom-Right)
    b1 = str(script_data.get("thumb_badge_1", "SUPER FAST")).upper().strip()
    b2 = str(script_data.get("thumb_badge_2", "MUST HAVE")).upper().strip()
    badge_w, badge_h, gap = 276, 78, 26
    for idx, btxt in enumerate([b1, b2]):
        bx = x_start + idx * (badge_w + gap)
        by = 572
        draw.rounded_rectangle(
            [bx, by, bx + badge_w, by + badge_h],
            radius=18, fill=(255, 204, 0), outline=(0, 0, 0), width=5
        )
        fb = fit_font(draw, btxt, badge_w - 26, start_size=32, min_size=18)
        bb = draw.textbbox((0, 0), btxt, font=fb)
        tx = bx + (badge_w - (bb[2] - bb[0])) // 2
        ty = by + (badge_h - (bb[3] - bb[1])) // 2 - 4
        draw.text((tx, ty), btxt, font=fb, fill=(0, 0, 0))

    # Compress cleanly under YouTube's strict 2MB thumbnail limit
    for quality in (92, 85, 78, 70):
        img.save(out_jpg, "JPEG", quality=quality, optimize=True)
        if os.path.getsize(out_jpg) <= 1_900_000:
            break
    print(f"[OK] Pro Thumbnail saved: {out_jpg} ({os.path.getsize(out_jpg) // 1024} KB)")


# ==========================================
# 7. RECHECK AGENT - PASS 2 (POST-RENDER GATE)
# ==========================================
def run_postrender_recheck(clip_dur, files_map):
    print("\n=== RECHECK AGENT (PASS 2/2): FINAL RENDER & UPLOAD SAFETY CHECK ===")
    errors = []

    video_specs = [
        ("short_yt", files_map["short_yt"], 1080, 1920),
        ("long_yt", files_map["long_yt"], 1920, 1080),
        ("reel_meta", files_map["reel_meta"], 1080, 1920),
    ]
    for label, path, exp_w, exp_h in video_specs:
        if not os.path.exists(path):
            errors.append(f"{label} missing at {path}")
            continue
        info = probe_media(path)
        if not info["has_video"] or not info["has_audio"]:
            errors.append(f"{label} missing video or audio stream.")
        if info["width"] != exp_w or info["height"] != exp_h:
            errors.append(
                f"{label} resolution mismatch: {info['width']}x{info['height']} (expected {exp_w}x{exp_h})."
            )
        if info["duration"] + 0.5 < clip_dur:
            errors.append(
                f"{label} was trimmed mid-clip! ({info['duration']:.1f}s < raw {clip_dur:.1f}s)"
            )
        if info["size"] < 150_000:
            errors.append(f"{label} file size suspiciously small ({info['size']} bytes).")

    tpath = files_map["thumbnail"]
    if not os.path.exists(tpath):
        errors.append("Thumbnail image file is missing.")
    else:
        tsize = os.path.getsize(tpath)
        with Image.open(tpath) as im:
            tw, th = im.size
        if tw != 1280 or th != 720:
            errors.append(f"Thumbnail dimensions invalid: {tw}x{th} (expected 1280x720).")
        if tsize > 2_000_000:
            errors.append(f"Thumbnail exceeds YouTube 2MB limit ({tsize} bytes).")

    if errors:
        raise RuntimeError("RECHECK AGENT PASS 2 FAILED:\n- " + "\n- ".join(errors))
    print("[PASS] ALL DOUBLE-RECHECK GATES PASSED 100%! SAFE TO PUBLISH.")


# ==========================================
# 8. PLATFORM PUBLISHERS (YT + IG + FB)
# ==========================================
def upload_to_youtube(video_path, title, description, thumb_path=None):
    creds = Credentials(
        token=None,
        refresh_token=os.environ["YT_REFRESH_TOKEN"],
        token_uri="https://oauth2.googleapis.com/token",
        client_id=os.environ["YT_CLIENT_ID"],
        client_secret=os.environ["YT_CLIENT_SECRET"],
        scopes=["https://www.googleapis.com/auth/youtube.upload"],
    )
    yt = build("youtube", "v3", credentials=creds)
    body = {
        "snippet": {
            "title": title[:98],
            "description": description,
            "tags": [
                "kitchen gadgets", "amazon finds", "smart kitchen finds",
                "kitchen hacks", "home upgrades", "viral kitchen gadgets"
            ],
            "categoryId": "26",
        },
        "status": {"privacyStatus": "public", "selfDeclaredMadeForKids": False},
    }
    media = MediaFileUpload(video_path, chunksize=-1, resumable=True, mimetype="video/mp4")
    res = yt.videos().insert(part="snippet,status", body=body, media_body=media).execute()
    vid_id = res["id"]

    if thumb_path and os.path.exists(thumb_path):
        try:
            yt.thumbnails().set(
                videoId=vid_id,
                media_body=MediaFileUpload(thumb_path, mimetype="image/jpeg"),
            ).execute()
            print(f"[OK] Custom AI thumbnail set on YouTube video: {vid_id}")
        except Exception as e:
            print(f"[WARN] Video live, custom thumbnail skipped (verify phone/features): {e}")

    print(f"[LIVE] YouTube Published: https://youtu.be/{vid_id}")
    return vid_id


def upload_instagram_reel(video_path, caption):
    ig_id = os.environ["IG_USER_ID"]
    token = os.environ["META_PAGE_ACCESS_TOKEN"]
    fsize = os.path.getsize(video_path)

    r1 = requests.post(
        f"https://graph.facebook.com/{META_GRAPH_VERSION}/{ig_id}/media",
        data={
            "media_type": "REELS",
            "upload_type": "resumable",
            "caption": caption,
            "access_token": token,
        },
        timeout=60,
    ).json()
    if "error" in r1 or "id" not in r1:
        raise RuntimeError(f"Instagram container start failed: {r1}")

    container_id = r1["id"]
    upload_uri = r1["uri"]

    with open(video_path, "rb") as f:
        up = requests.post(
            upload_uri,
            headers={"Authorization": f"OAuth {token}", "offset": "0", "file_size": str(fsize)},
            data=f.read(),
            timeout=180,
        )
        up.raise_for_status()

    # Wait until Meta finishes transcoding
    finished = False
    for _ in range(36):
        st = requests.get(
            f"https://graph.facebook.com/{META_GRAPH_VERSION}/{container_id}",
            params={"fields": "status_code,status", "access_token": token},
            timeout=30,
        ).json()
        code = st.get("status_code")
        if code == "FINISHED":
            finished = True
            break
        if code == "ERROR":
            raise RuntimeError(f"Instagram Reel processing error: {st}")
        time.sleep(5)

    if not finished:
        raise RuntimeError("Instagram Reel processing timed out before FINISHED.")

    pub = requests.post(
        f"https://graph.facebook.com/{META_GRAPH_VERSION}/{ig_id}/media_publish",
        data={"creation_id": container_id, "access_token": token},
        timeout=60,
    ).json()
    if "error" in pub or "id" not in pub:
        raise RuntimeError(f"Instagram Reel publish failed: {pub}")

    media_id = pub["id"]
    print(f"[LIVE] Instagram Reel Published: {media_id}")
    return media_id


def upload_facebook_reel(video_path, description):
    page_id = os.environ["FB_PAGE_ID"]
    token = os.environ["META_PAGE_ACCESS_TOKEN"]
    fsize = os.path.getsize(video_path)

    r1 = requests.post(
        f"https://graph.facebook.com/{META_GRAPH_VERSION}/{page_id}/video_reels",
        data={"upload_phase": "start", "access_token": token},
        timeout=60,
    ).json()
    if "error" in r1 or "video_id" not in r1:
        raise RuntimeError(f"Facebook Reel start failed: {r1}")

    video_id = r1["video_id"]
    upload_url = r1["upload_url"]

    with open(video_path, "rb") as f:
        up = requests.post(
            upload_url,
            headers={"Authorization": f"OAuth {token}", "offset": "0", "file_size": str(fsize)},
            data=f.read(),
            timeout=180,
        )
        up.raise_for_status()

    fin = requests.post(
        f"https://graph.facebook.com/{META_GRAPH_VERSION}/{page_id}/video_reels",
        data={
            "upload_phase": "finish",
            "video_id": video_id,
            "video_state": "PUBLISHED",
            "description": description,
            "access_token": token,
        },
        timeout=60,
    ).json()
    if "error" in fin:
        raise RuntimeError(f"Facebook Reel finish/publish failed: {fin}")

    print(f"[LIVE] Facebook Reel Published: {video_id}")
    return video_id


def update_sheet_row(sheet, headers, row_idx, updates):
    for col_name, val in updates.items():
        c_idx = find_col(headers, [col_name])
        if c_idx != -1:
            sheet.update_cell(row_idx, c_idx + 1, str(val))


# ==========================================
# 9. MAIN ORCHESTRATOR
# ==========================================
def main():
    creds = get_gcp_creds()
    sheet, headers, prod = get_next_pending_product(creds)
    print(f"=== SMART KITCHEN AUTOPILOT PRO MAX | ROW {prod['row_idx']}: {prod['name']} ===")

    # 1. Fetch Raw Clip & Optional Drive BGM
    raw_clip = os.path.join(OUTPUT_DIR, "raw_clip.mp4")
    download_drive_clip(creds, prod["video_file"], raw_clip)
    bgm_path = download_optional_bgm(creds, os.path.join(OUTPUT_DIR, "bgm_track.audio"))

    clip_dur = probe_media(raw_clip)["duration"]
    print(f"[INFO] Raw clip duration: {clip_dur:.2f}s")

    # 2. Generate High-Converting Sales Script + Thumbnail Texts
    script_data = generate_sales_package(prod["name"], clip_dur)

    # 3. Recheck Agent - Pass 1 (Pre-Render Gate)
    run_prerender_recheck(prod, clip_dur, script_data)

    # 4. Synthesize Separate Neural Voiceovers (YouTube vs Meta)
    yt_mp3 = os.path.join(OUTPUT_DIR, "yt_voice.mp3")
    meta_mp3 = os.path.join(OUTPUT_DIR, "meta_voice.mp3")
    yt_words = asyncio.run(synthesize_voice_and_words(script_data["yt_full_voiceover"], yt_mp3))
    meta_words = asyncio.run(synthesize_voice_and_words(script_data["meta_full_voiceover"], meta_mp3))

    yt_aud_dur = probe_media(yt_mp3)["duration"]
    meta_aud_dur = probe_media(meta_mp3)["duration"]
    yt_target_dur = max(clip_dur, yt_aud_dur + 0.5)
    meta_target_dur = max(clip_dur, meta_aud_dur + 0.5)

    # 5. Build Word-by-Word Kinetic Gold-Pop ASS Captions
    yt_short_ass = os.path.join(OUTPUT_DIR, "yt_short.ass")
    yt_long_ass = os.path.join(OUTPUT_DIR, "yt_long.ass")
    meta_reel_ass = os.path.join(OUTPUT_DIR, "meta_reel.ass")

    build_pro_ass(
        yt_words, script_data["yt_full_voiceover"], yt_target_dur, yt_aud_dur,
        yt_short_ass, prod["name"], "LINK IN BIO", is_vertical=True
    )
    build_pro_ass(
        yt_words, script_data["yt_full_voiceover"], yt_target_dur, yt_aud_dur,
        yt_long_ass, prod["name"], "LINK IN BIO", is_vertical=False
    )
    build_pro_ass(
        meta_words, script_data["meta_full_voiceover"], meta_target_dur, meta_aud_dur,
        meta_reel_ass, prod["name"], 'COMMENT "KITCHEN" FOR LINK', is_vertical=True
    )

    # 6. Render All 3 Pro Max Videos (Zero Mid-Clip Trim)
    files_map = {
        "short_yt": os.path.join(OUTPUT_DIR, "short_yt.mp4"),
        "long_yt": os.path.join(OUTPUT_DIR, "long_yt.mp4"),
        "reel_meta": os.path.join(OUTPUT_DIR, "reel_meta.mp4"),
        "thumbnail": os.path.join(OUTPUT_DIR, "thumbnail.jpg"),
    }
    render_video(raw_clip, yt_mp3, yt_short_ass, files_map["short_yt"], yt_target_dur, is_vertical=True, bgm_path=bgm_path)
    render_video(raw_clip, yt_mp3, yt_long_ass, files_map["long_yt"], yt_target_dur, is_vertical=False, bgm_path=bgm_path)
    render_video(raw_clip, meta_mp3, meta_reel_ass, files_map["reel_meta"], meta_target_dur, is_vertical=True, bgm_path=bgm_path)

    # 7. Generate Unique Detailed AI Character Thumbnail
    generate_ai_thumbnail(prod["name"], raw_clip, clip_dur, script_data, files_map["thumbnail"])

    # 8. Recheck Agent - Pass 2 (Post-Render Final Gate)
    run_postrender_recheck(clip_dur, files_map)

    if DRY_RUN:
        print("\n=== DRY RUN PASSED 100%! Download 'rendered-outputs' Artifact to review files. ===")
        return

    # 9. LIVE MULTI-PLATFORM PUBLISH (Fault-Isolated)
    yt_desc = (
        f"{script_data['meta_hook_caption']}\n\n"
        f"Shop {prod['name']}:\n"
        f"US Direct Link: {prod['us_link']}\n"
        f"India Direct Link: {prod['in_link']}\n\n"
        f"Browse Full Stores:\n"
        f"US Store: {US_STORE_LINK}\n"
        f"India Store: {IN_STORE_LINK}\n\n"
        f"As an Amazon Associate, I earn from qualifying purchases.\n"
        f"#kitchenfinds #amazongadgets #smartkitchen #homeupgrades"
    )
    meta_caption = (
        f"{script_data['meta_hook_caption']}\n\n"
        f'Comment "KITCHEN" below and I\'ll send the direct link straight to your DM!\n'
        f"Or grab it anytime from the link in bio.\n\n"
        f"#kitchenfinds #amazonfinds #smartkitchen #homehacks #kitchengadgets"
    )

    sheet_updates = {}
    publish_errors = []

    # YouTube (Long + Thumbnail + Short)
    if all(os.environ.get(k) for k in ("YT_CLIENT_ID", "YT_CLIENT_SECRET", "YT_REFRESH_TOKEN")):
        try:
            sheet_updates["YT_Long_ID"] = upload_to_youtube(
                files_map["long_yt"], script_data["yt_title"], yt_desc, files_map["thumbnail"]
            )
            sheet_updates["YT_Short_ID"] = upload_to_youtube(
                files_map["short_yt"], f"{script_data['yt_title']} #Shorts", yt_desc
            )
        except Exception as e:
            publish_errors.append(f"YouTube upload error: {e}")
    else:
        print("[SKIP] YouTube secrets not configured.")

    # Instagram (Reels Only)
    if os.environ.get("META_PAGE_ACCESS_TOKEN") and os.environ.get("IG_USER_ID"):
        try:
            sheet_updates["IG_Media_ID"] = upload_instagram_reel(files_map["reel_meta"], meta_caption)
        except Exception as e:
            publish_errors.append(f"Instagram upload error: {e}")
    else:
        print("[SKIP] Instagram secrets not configured.")

    # Facebook (Reels Only)
    if os.environ.get("META_PAGE_ACCESS_TOKEN") and os.environ.get("FB_PAGE_ID"):
        try:
            sheet_updates["FB_Video_ID"] = upload_facebook_reel(files_map["reel_meta"], meta_caption)
        except Exception as e:
            publish_errors.append(f"Facebook upload error: {e}")
    else:
        print("[SKIP] Facebook secrets not configured.")

    if sheet_updates:
        sheet_updates["Status"] = "Posted" if not publish_errors else "Partial"
        update_sheet_row(sheet, headers, prod["row_idx"], sheet_updates)
        print(f"[OK] Google Sheet updated for Row {prod['row_idx']}: {sheet_updates}")

    if publish_errors:
        raise RuntimeError("Some platforms failed to publish:\n- " + "\n- ".join(publish_errors))

    print("\n=== ALL CONFIGURED PLATFORMS LIVE & SHEET UPDATED! ===")


if __name__ == "__main__":
    main()
