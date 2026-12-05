import asyncio
import io
import json
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import edge_tts
import gspread
from google import genai
from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload

# Paths & Config
OUTPUT_DIR = Path("output")
WORK_DIR = Path("work")
RAW_VIDEO = WORK_DIR / "raw_clip.mp4"
LONG_AUDIO = WORK_DIR / "long_voice.mp3"
SHORT_AUDIO = WORK_DIR / "short_voice.mp3"
LONG_VIDEO = OUTPUT_DIR / "long_video.mp4"
SHORT_VIDEO = OUTPUT_DIR / "short_video.mp4"
METADATA_FILE = OUTPUT_DIR / "metadata.json"

GEMINI_MODELS = [
    "gemini-3.5-flash-lite",
    "gemini-2.5-flash-lite",
]
TTS_VOICES = ["en-US-AndrewNeural", "en-US-GuyNeural"]

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]


def log(msg: str) -> None:
    ts = datetime.now().strftime("%H:%M:%S")
    print(f"[{ts}] {msg}", flush=True)


def get_env(name: str, required: bool = True, default: str = "") -> str:
    val = os.environ.get(name, default).strip()
    if required and not val:
        raise EnvironmentError(f"Missing required environment variable: {name}")
    return val


def get_google_clients():
    sa_json = json.loads(get_env("GOOGLE_SERVICE_ACCOUNT_JSON"))
    creds = Credentials.from_service_account_info(sa_json, scopes=SCOPES)
    gc = gspread.authorize(creds)
    drive = build("drive", "v3", credentials=creds)
    return gc, drive


def normalize_row(row: Dict[str, Any]) -> Dict[str, str]:
    return {str(k).strip().lower().replace(" ", "_"): str(v).strip() for k, v in row.items()}


def pick_field(norm: Dict[str, str], keys: List[str], default: str = "") -> str:
    for k in keys:
        if norm.get(k):
            return norm[k]
    return default


def get_next_pending_row(sheet_id: str, gc: gspread.Client):
    sh = gc.open_by_key(sheet_id)
    ws = sh.sheet1
    records = ws.get_all_records()

    for idx, raw_row in enumerate(records, start=2):
        norm = normalize_row(raw_row)
        status = pick_field(norm, ["status", "post_status", "state"], "pending").lower()
        if status in ("pending", "", "ready", "todo"):
            product_name = pick_field(
                norm,
                ["product_name", "product", "title", "item_name", "name"],
                f"Kitchen Gadget Row {idx}",
            )
            video_file = pick_field(
                norm,
                ["video_file_name", "video_file", "video_name", "clip_name", "filename", "file_name"],
            )
            affiliate_link = pick_field(
                norm,
                ["affiliate_link", "amazon_link", "product_link", "link", "url"],
            )
            price = pick_field(norm, ["price", "cost"], "")
            features = pick_field(norm, ["features", "key_features", "notes", "description"], "")
            return ws, idx, {
                "product_name": product_name,
                "video_file_name": video_file,
                "affiliate_link": affiliate_link,
                "price": price,
                "features": features,
            }

    return ws, None, None


def download_drive_file(drive, folder_id: str, filename: str, dest: Path) -> None:
    if not filename:
        raise ValueError("video_file_name is empty in the Google Sheet row.")

    query = f"'{folder_id}' in parents and trashed = false"
    results = (
        drive.files()
        .list(
            q=query,
            fields="files(id, name)",
            supportsAllDrives=True,
            includeItemsFromAllDrives=True,
            pageSize=200,
        )
        .execute()
    )
    files = results.get("files", [])
    target = None
    for f in files:
        if f["name"].strip().lower() == filename.strip().lower():
            target = f
            break

    if not target:
        available = [f["name"] for f in files]
        raise FileNotFoundError(
            f"File '{filename}' not found in Drive folder '{folder_id}'. Available: {available}"
        )

    log(f"Downloading '{target['name']}' from Google Drive...")
    request = drive.files().get_media(fileId=target["id"], supportsAllDrives=True)
    with io.FileIO(dest, "wb") as fh:
        downloader = MediaIoBaseDownload(fh, request)
        done = False
        while not done:
            _, done = downloader.next_chunk()
    log(f"Downloaded to {dest} ({dest.stat().st_size} bytes)")


def generate_scripts(product: Dict[str, str]) -> Dict[str, str]:
    api_key = get_env("GEMINI_API_KEY")
    client = genai.Client(api_key=api_key)

    prompt = f"""
You are a top US Amazon Kitchen Gadgets creator for Smart Kitchen Finds.
Create natural, high-retention spoken scripts for this product:
- Product: {product['product_name']}
- Price: {product['price'] or 'Affordable Amazon find'}
- Extra Details: {product['features'] or 'Compact, time-saving kitchen upgrade'}

Return ONLY valid JSON with these exact keys (no markdown, no emojis in scripts):
{{
  "long_title": "Catchy YouTube video title under 75 chars",
  "long_script": "Spoken 85 to 110 word engaging review script. Natural US English, clear benefits, call to action to check the link in description.",
  "short_title": "Punchy YouTube Shorts / Reels title under 60 chars",
  "short_hook": "4 to 6 word uppercase on-screen hook",
  "short_script": "Spoken 40 to 55 word fast-paced viral Short script with strong hook and CTA to check the link in bio or description.",
  "description": "2 short sentences + Amazon affiliate disclosure",
  "hashtags": "#amazonfinds #kitchengadgets #smartkitchen #amazonkitchen"
}}
""".strip()

    raw_text = ""
    last_error = None
    for model_name in GEMINI_MODELS:
        try:
            log(f"Generating script with Gemini model: {model_name}")
            resp = client.models.generate_content(model=model_name, contents=prompt)
            raw_text = (resp.text or "").strip()
            if raw_text:
                break
        except Exception as exc:
            last_error = exc
            log(f"Model {model_name} failed: {exc}")

    if not raw_text:
        raise RuntimeError(f"All Gemini models failed. Last error: {last_error}")

    match = re.search(r"\{.*\}", raw_text, re.DOTALL)
    if match:
        try:
            data = json.loads(match.group(0))
            if data.get("long_script") and data.get("short_script"):
                return data
        except json.JSONDecodeError:
            pass

    # Safe fallback if JSON formatting is slightly off
    name = product["product_name"]
    return {
        "long_title": f"{name} Review - Worth Buying on Amazon?",
        "long_script": (
            f"If you want faster, easier meals every day, take a look at the {name}. "
            f"It saves counter space, heats up fast, and gives you crispy results without the mess of traditional cooking. "
            f"Whether you are making quick weeknight dinners or meal prepping, this compact gadget makes cooking effortless. "
            f"Cleanup takes seconds, and it fits neatly in almost any kitchen. "
            f"Check the link in the description below to see today's Amazon price and reviews."
        ),
        "short_title": f"This {name} Is a Kitchen Game Changer",
        "short_hook": "AMAZON KITCHEN MUST-HAVE",
        "short_script": (
            f"Stop wasting time in the kitchen! The {name} cooks crispy, delicious meals in minutes "
            f"without taking up your whole counter. Cleanup is effortless and it is one of the smartest "
            f"Amazon upgrades you can grab right now. Check the link in the description to get yours."
        ),
        "description": f"Check out the {name} on Amazon! As an Amazon Associate, we earn from qualifying purchases.",
        "hashtags": "#amazonfinds #kitchengadgets #smartkitchen #cookinghacks",
    }


async def _tts_generate(text: str, out_file: Path) -> None:
    clean_text = re.sub(r"\s+", " ", text).strip()
    last_err = None
    for voice in TTS_VOICES:
        try:
            comm = edge_tts.Communicate(text=clean_text, voice=voice, rate="+4%")
            await comm.save(str(out_file))
            return
        except Exception as exc:
            last_err = exc
            log(f"TTS voice {voice} failed: {exc}")
    raise RuntimeError(f"TTS generation failed: {last_err}")


def get_audio_duration(audio_path: Path) -> float:
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "default=noprint_wrappers=1:nokey=1",
        str(audio_path),
    ]
    out = subprocess.check_output(cmd, text=True).strip()
    return max(float(out), 3.0)


def find_font() -> Optional[str]:
    preferred = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    ]
    for path in preferred:
        if Path(path).exists():
            return path
    fonts_dir = Path("/usr/share/fonts")
    if fonts_dir.exists():
        for ttf in fonts_dir.rglob("*.ttf"):
            return str(ttf)
    return None


def render_video(
    raw_video: Path,
    audio_path: Path,
    output_path: Path,
    width: int,
    height: int,
    banner_text: str,
) -> None:
    duration = get_audio_duration(audio_path) + 0.4
    base_vf = (
        f"scale={width}:{height}:force_original_aspect_ratio=increase,"
        f"crop={width}:{height},setsar=1,fps=30"
    )

    font_path = find_font()
    text_file = WORK_DIR / f"caption_{width}x{height}.txt"
    clean_banner = banner_text.replace("\n", " ").strip()[:42]
    text_file.write_text(clean_banner, encoding="utf-8")

    vf_with_text = base_vf
    if font_path and clean_banner:
        fontsize = 44 if width > height else 52
        y_pos = "h-120" if width > height else "180"
        vf_with_text = (
            f"{base_vf},"
            f"drawtext=fontfile='{font_path}':textfile='{text_file}':"
            f"fontcolor=white:fontsize={fontsize}:x=(w-text_w)/2:y={y_pos}:"
            f"box=1:boxcolor=black@0.65:boxborderw=18"
        )

    def _run_ffmpeg(vf_chain: str) -> subprocess.CompletedProcess:
        cmd = [
            "ffmpeg",
            "-y",
            "-stream_loop",
            "-1",
            "-i",
            str(raw_video),
            "-i",
            str(audio_path),
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-vf",
            vf_chain,
            "-t",
            f"{duration:.2f}",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "23",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-movflags",
            "+faststart",
            str(output_path),
        ]
        return subprocess.run(cmd, capture_output=True, text=True)

    log(f"Rendering {output_path.name} ({width}x{height}, {duration:.1f}s)...")
    res = _run_ffmpeg(vf_with_text)
    if res.returncode != 0:
        log("drawtext filter failed, retrying clean render without overlay...")
        res = _run_ffmpeg(base_vf)
        if res.returncode != 0:
            raise RuntimeError(f"FFmpeg failed for {output_path.name}:\n{res.stderr[-800:]}")

    log(f"Created {output_path} ({output_path.stat().st_size} bytes)")


def mark_sheet_done(ws, row_idx: int) -> None:
    headers = [str(h).strip().lower().replace(" ", "_") for h in ws.row_values(1)]
    for col_name in ("status", "post_status", "state"):
        if col_name in headers:
            col_idx = headers.index(col_name) + 1
            ws.update_cell(row_idx, col_idx, "Generated")
            log(f"Updated Row {row_idx} status to 'Generated'.")
            return


def main() -> None:
    dry_run = get_env("DRY_RUN", required=False, default="true").lower() == "true"
    sheet_id = get_env("SHEET_ID")
    drive_folder_id = get_env("DRIVE_FOLDER_ID")

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    WORK_DIR.mkdir(parents=True, exist_ok=True)

    log(f"Starting Dual (Long + Short) Kitchen Autopilot | DRY_RUN={dry_run}")

    gc, drive = get_google_clients()
    ws, row_idx, product = get_next_pending_row(sheet_id, gc)
    if not product:
        log("No Pending rows found in Google Sheet. Exiting cleanly.")
        return

    log(f"Processing Row {row_idx}: {product['product_name']}")
    download_drive_file(drive, drive_folder_id, product["video_file_name"], RAW_VIDEO)

    scripts = generate_scripts(product)
    log(f"Long Title: {scripts['long_title']}")
    log(f"Short Title: {scripts['short_title']}")

    log("Generating Long & Short voiceovers with edge-tts...")
    asyncio.run(_tts_generate(scripts["long_script"], LONG_AUDIO))
    asyncio.run(_tts_generate(scripts["short_script"], SHORT_AUDIO))

    render_video(
        RAW_VIDEO,
        LONG_AUDIO,
        LONG_VIDEO,
        width=1280,
        height=720,
        banner_text=product["product_name"],
    )
    render_video(
        RAW_VIDEO,
        SHORT_AUDIO,
        SHORT_VIDEO,
        width=1080,
        height=1920,
        banner_text=scripts.get("short_hook", "AMAZON KITCHEN FIND"),
    )

    METADATA_FILE.write_text(
        json.dumps({"row": row_idx, "product": product, "scripts": scripts}, indent=2),
        encoding="utf-8",
    )

    if not dry_run and row_idx:
        mark_sheet_done(ws, row_idx)
    else:
        log("DRY_RUN=True: Skipped Sheet status update and social uploads.")

    log("SUCCESS! Long & Short videos are ready in output/.")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        log(f"FATAL ERROR: {e}")
        sys.exit(1)
    
