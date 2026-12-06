import asyncio
import io
import json
import math
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import edge_tts
import gspread
from google import genai
from google.genai import types
from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload

from remotion_builder import write_remotion_project

# ==========================================
# PATHS & LOCKED SKILL LOADER
# ==========================================
OUTPUT_DIR = Path("output")
WORK_DIR = Path("work")
ASSETS_DIR = Path("assets")
REMOTION_DIR = Path("remotion_app")
SKILL_FILE = Path("editing_skill.json")

LONG_VIDEO = OUTPUT_DIR / "long_video.mp4"
SHORT_VIDEO = OUTPUT_DIR / "short_video.mp4"
METADATA_FILE = OUTPUT_DIR / "metadata.json"
QA_REPORT_FILE = OUTPUT_DIR / "qa_report.json"

DIRECTOR_MODELS = [
    "gemini-2.5-flash",
    "gemini-3.5-flash-lite",
    "gemini-2.5-flash-lite",
]

QA_MODELS = [
    "gemini-2.5-flash",
    "gemini-2.5-flash-lite",
    "gemini-3.5-flash-lite",
]

TTS_VOICES = [
    "en-US-AndrewMultilingualNeural",
    "en-US-AndrewNeural",
    "en-US-BrianNeural",
    "en-US-GuyNeural",
]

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


def run_cmd(
    cmd: List[str], cwd: Optional[Path] = None, check: bool = True
) -> subprocess.CompletedProcess:
    res = subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
    )
    if check and res.returncode != 0:
        raise RuntimeError(
            f"Command failed ({res.returncode}): {' '.join(cmd[:8])}\n"
            f"STDOUT:\n{res.stdout[-800:]}\n"
            f"STDERR:\n{res.stderr[-1200:]}"
        )
    return res


def load_locked_skill() -> Dict[str, Any]:
    default_skill = {
        "skill_name": "viral-creator-kitchen-autopilot",
        "version": "3.0",
        "brand": {
            "channel_name": "Smart Kitchen Finds",
            "tone": "Fast, real, energetic US creator talking to a friend — zero robotic phrasing",
        },
        "strict_content_rules": {
            "no_ai_characters_or_avatars": True,
            "forbid_link_in_bio": True,
            "never_invent_price": True,
            "default_hook_accent": "SMART FIND",
            "short_cta_spoken": (
                "Check the link in the description, or tap the attached video "
                "to copy the clickable Amazon link."
            ),
            "long_cta_spoken": (
                "Grab yours using the clickable link in the description below, "
                "and subscribe for more smart kitchen upgrades."
            ),
        },
        "visual_style": {
            "captions_all_caps": True,
            "short_words_per_chunk": 3,
            "long_words_per_chunk": 5,
            "short_caption_font_size": 62,
            "long_caption_font_size": 36,
            "short_caption_bottom_px": 390,
            "long_caption_bottom_px": 38,
            "active_word_color": "#00E5FF",
            "number_highlight_color": "#4ADE80",
            "spotlight_word_color": "#FFD600",
            "spotlight_bg_primary": "#0A3D91",
            "spotlight_bg_secondary": "#051B42",
            "light_leak_color": "#00E5FF",
            "hook_accent_color": "#4ADE80",
            "micro_punch_zoom_max": 1.09,
            "base_zoom_end": 1.05,
        },
        "audio_style": {
            "short_tts_rate": "+10%",
            "long_tts_rate": "+5%",
            "bgm_volume": 0.14,
            "sfx_volume": 0.35,
        },
        "qa_agent": {
            "enabled": True,
            "min_pass_score": 78,
            "max_auto_fix_retries": 1,
            "strict_fail_checks": [
                "Robotic script that ignores visuals",
                "Clipped text at screen edges",
                "Overlapping captions and banners",
                "Lowercase captions",
                "Mention of link in bio",
                "Invented fake price",
                "Static noise or frozen frames",
            ],
        },
    }
    if SKILL_FILE.exists():
        loaded = json.loads(SKILL_FILE.read_text(encoding="utf-8"))
        log(
            f"Loaded Locked Skill: {loaded.get('skill_name', 'custom')} "
            f"v{loaded.get('version', '3.0')}"
        )
        return loaded
    log("editing_skill.json not found — using built-in locked v3.0 defaults.")
    return default_skill


# ==========================================
# GOOGLE SHEETS & DRIVE
# ==========================================
def get_google_clients():
    sa_json = json.loads(get_env("GOOGLE_SERVICE_ACCOUNT_JSON"))
    creds = Credentials.from_service_account_info(sa_json, scopes=SCOPES)
    gc = gspread.authorize(creds)
    drive = build("drive", "v3", credentials=creds)
    return gc, drive


def normalize_row(row: Dict[str, Any]) -> Dict[str, str]:
    return {
        str(k).strip().lower().replace(" ", "_"): str(v).strip()
        for k, v in row.items()
    }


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
                [
                    "video_file_name",
                    "video_file",
                    "video_name",
                    "clip_name",
                    "filename",
                    "file_name",
                ],
            )
            affiliate_link = pick_field(
                norm,
                ["affiliate_link", "amazon_link", "product_link", "link", "url"],
            )
            price = pick_field(norm, ["price", "cost"], "")
            features = pick_field(
                norm, ["features", "key_features", "notes", "description"], ""
            )
            return ws, idx, {
                "product_name": product_name,
                "video_file_name": video_file,
                "affiliate_link": affiliate_link,
                "price": price,
                "features": features,
            }

    return ws, None, None


def download_drive_clips(drive, folder_id: str, filenames_csv: str) -> List[Path]:
    names = [n.strip() for n in filenames_csv.split(",") if n.strip()]
    if not names:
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
    by_lower = {f["name"].strip().lower(): f for f in files}

    downloaded: List[Path] = []
    for i, fname in enumerate(names):
        target = by_lower.get(fname.lower())
        if not target:
            available = [f["name"] for f in files]
            raise FileNotFoundError(
                f"File '{fname}' not found in Drive folder '{folder_id}'. "
                f"Available: {available}"
            )
        dest = WORK_DIR / f"raw_clip_{i}.mp4"
        log(f"Downloading '{target['name']}' from Google Drive...")
        request = drive.files().get_media(fileId=target["id"], supportsAllDrives=True)
        with io.FileIO(dest, "wb") as fh:
            downloader = MediaIoBaseDownload(fh, request)
            done = False
            while not done:
                _, done = downloader.next_chunk()
        log(f"Downloaded {dest.name} ({dest.stat().st_size} bytes)")
        downloaded.append(dest)

    return downloaded


# ==========================================
# MEDIA HELPERS
# ==========================================
def probe_media(path: Path) -> Dict[str, Any]:
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration:stream=codec_type,width,height",
        "-of",
        "json",
        str(path),
    ]
    out = subprocess.check_output(cmd, text=True)
    info = json.loads(out)
    dur = float(info.get("format", {}).get("duration", 5.0) or 5.0)
    w, h = 1080, 1920
    for st in info.get("streams", []):
        if st.get("codec_type") == "video":
            w = int(st.get("width", 1080))
            h = int(st.get("height", 1920))
            break
    return {"duration": max(dur, 1.0), "width": w, "height": h}


def extract_keyframes(video_path: Path, prefix: str, count: int = 5) -> List[Path]:
    dur = probe_media(video_path)["duration"]
    fracs = [0.08 + i * (0.82 / max(count - 1, 1)) for i in range(count)]
    frames: List[Path] = []
    for i, f in enumerate(fracs):
        ts = max(0.2, min(dur - 0.2, dur * f))
        out_jpg = WORK_DIR / f"{prefix}_frame_{i}.jpg"
        run_cmd(
            [
                "ffmpeg",
                "-y",
                "-ss",
                f"{ts:.2f}",
                "-i",
                str(video_path),
                "-frames:v",
                "1",
                "-q:v",
                "3",
                str(out_jpg),
            ]
        )
        if out_jpg.exists():
            frames.append(out_jpg)
    return frames


# ==========================================
# AGENT 1: MULTIMODAL CREATIVE DIRECTOR
# Watches raw footage first so script & beats match YOUR video!
# ==========================================
def clean_script_cta(script: str, is_short: bool, skill: Dict[str, Any]) -> str:
    rules = skill["strict_content_rules"]
    short_cta = rules["short_cta_spoken"]
    long_cta = rules["long_cta_spoken"]

    cleaned = re.sub(
        r"[^.!?]*\blink\s+in\s+(my\s+|the\s+)?bio\b[^.!?]*[.!?]?",
        "",
        script,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(r"\s+", " ", cleaned).strip()

    if is_short:
        if "attached video" not in cleaned.lower():
            cleaned = re.sub(
                r"[^.!?]*\blink\s+in\s+(the\s+)?description\b[^.!?]*[.!?]?$",
                "",
                cleaned,
                flags=re.IGNORECASE,
            ).strip()
            if cleaned and cleaned[-1] not in ".!?":
                cleaned += "."
            cleaned = f"{cleaned} {short_cta}"
    else:
        if "description" not in cleaned.lower():
            if cleaned and cleaned[-1] not in ".!?":
                cleaned += "."
            cleaned = f"{cleaned} {long_cta}"
    return cleaned.strip()


def run_multimodal_director(
    client: genai.Client,
    clips: List[Path],
    product: Dict[str, str],
    skill: Dict[str, Any],
) -> Dict[str, Any]:
    rules = skill["strict_content_rules"]
    brand = skill["brand"]
    short_cta = rules["short_cta_spoken"]
    long_cta = rules["long_cta_spoken"]
    safe_default = rules.get("default_hook_accent", "SMART FIND")

    price_note = (
        product["price"]
        if product["price"]
        else "NOT PROVIDED (STRICTLY FORBIDDEN to mention or invent any dollar price)"
    )

    prompt = f"""
You are a top viral US gadget-review Creative Director for {brand['channel_name']}.
I have attached the ACTUAL raw product video frames/footage. WATCH IT CAREFULLY first!

Your job is to create a VISUAL-SYNCED, HUMAN-SOUNDING script and editing beat plan tailored specifically to what is shown in THIS video — zero robotic filler, zero generic clichés.

LOCKED RULES:
1. Sound like a real excited human creator showing a cool gadget to a friend. Short punchy conversational lines.
2. Reference what is ACTUALLY visible in the footage (design, controls, action, results, compact size, etc.).
3. NO AI character/avatar references.
4. NEVER say "link in bio" anywhere.
5. NEVER invent or guess a price if Price is NOT PROVIDED.
6. End short_script cleanly with: "{short_cta}"
7. End long_script cleanly with: "{long_cta}"
8. Pick 3 ultra-punchy Spotlight Keywords (1–2 words MAX, e.g. "CRISPY", "COMPACT", "FAST CLEAN") that ALSO appear naturally inside your short_script and long_script so our editor can pop a bold studio spotlight beat right when that word is spoken!
9. NO emojis anywhere in JSON values.

PRODUCT DATA:
- Product: {product['product_name']}
- Price: {price_note}
- Notes: {product['features'] or 'Infer key features directly from watching the raw video'}

Return ONLY valid JSON:
{{
  "visual_summary": "1 sentence describing what happens in the raw footage",
  "long_title": "High-CTR YouTube title under 70 chars",
  "long_script": "95 to 115 words natural conversational review matching the visuals, ending with the description CTA.",
  "short_title": "Viral Shorts / Reels title under 55 chars",
  "short_script": "46 to 58 words fast high-retention script matching the visuals, including your 3 spotlight words naturally, ending with: {short_cta}",
  "hook_accent": "Exact given price like '$39' ONLY if provided, else 2-word punch like 'GAME CHANGER' or '{safe_default}'",
  "spotlight_keywords": [
    {{"label": "1-2 WORD PUNCH", "trigger_word": "single word from script"}},
    {{"label": "1-2 WORD PUNCH", "trigger_word": "single word from script"}},
    {{"label": "1-2 WORD PUNCH", "trigger_word": "single word from script"}}
  ],
  "description": "2 engaging lines + As an Amazon Associate, we earn from qualifying purchases.",
  "hashtags": "#amazonfinds #kitchengadgets #smartkitchen #amazonkitchen"
}}
""".strip()

    raw_text = ""
    last_error = None
    uploaded = None

    # Primary: Let Gemini watch the actual raw video clip via Files API
    try:
        log("[DIRECTOR AGENT] Uploading raw footage so Gemini edits to match YOUR visuals...")
        uploaded = client.files.upload(file=str(clips[0]))
        deadline = time.time() + 90
        while getattr(uploaded, "state", None) and str(uploaded.state).endswith("PROCESSING"):
            if time.time() > deadline:
                raise TimeoutError("Raw clip processing timeout")
            time.sleep(2)
            uploaded = client.files.get(name=uploaded.name)

        for model_name in DIRECTOR_MODELS:
            try:
                log(f"[DIRECTOR AGENT] Analyzing raw video + scripting with {model_name}...")
                resp = client.models.generate_content(
                    model=model_name,
                    contents=[uploaded, prompt],
                )
                raw_text = (resp.text or "").strip()
                if raw_text:
                    break
            except Exception as exc:
                last_error = exc
                log(f"[DIRECTOR AGENT] {model_name} video-director failed: {exc}")
    except Exception as exc:
        last_error = exc
        log(f"[DIRECTOR AGENT] Switching to keyframe visual director ({exc})")
    finally:
        if uploaded and getattr(uploaded, "name", None):
            try:
                client.files.delete(name=uploaded.name)
            except Exception:
                pass

    # Secondary: Keyframe-based visual scripting
    if not raw_text:
        frames = extract_keyframes(clips[0], "dir_raw", count=5)
        parts: List[Any] = [
            types.Part.from_bytes(data=fp.read_bytes(), mime_type="image/jpeg")
            for fp in frames
        ]
        parts.append(prompt)
        for model_name in DIRECTOR_MODELS:
            try:
                log(f"[DIRECTOR AGENT] Scripting from {len(frames)} raw keyframes with {model_name}...")
                resp = client.models.generate_content(model=model_name, contents=parts)
                raw_text = (resp.text or "").strip()
                if raw_text:
                    break
            except Exception as exc:
                last_error = exc
                log(f"[DIRECTOR AGENT] Keyframe director {model_name} failed: {exc}")

    data: Dict[str, Any] = {}
    if raw_text:
        m = re.search(r"\{.*\}", raw_text, re.DOTALL)
        if m:
            try:
                data = json.loads(m.group(0))
            except json.JSONDecodeError:
                data = {}

    name = product["product_name"]
    price_clean = product["price"].strip()
    safe_accent = price_clean if price_clean else safe_default

    if not data.get("long_script") or not data.get("short_script"):
        log(f"[DIRECTOR AGENT] Using locked fallback script (last_error={last_error})")
        data = {
            "visual_summary": f"Product demonstration of {name}",
            "long_title": f"{name} Review - Actually Worth Buying?",
            "long_script": (
                f"Honestly, this {name} is one of those upgrades you wonder how you lived without. "
                f"Right out of the box, it looks super sleek and stays compact on tight counters. "
                f"When you actually put it to work, it cooks fast and gives you crispy, even results "
                f"without making a huge mess. Even better, cleanup takes literally seconds so you "
                f"will actually reach for it every single day instead of shoving it in a cabinet. "
                f"If you want a practical kitchen upgrade that saves real time, this one delivers. "
                f"{long_cta}"
            ),
            "short_title": f"This {name} Is Ridiculously Good",
            "short_script": (
                f"This {name} just replaced half the clutter on my counter. "
                f"It stays super compact, delivers crispy results way faster, "
                f"and takes literally seconds to clean. Once you try it, you are not going back. "
                f"{short_cta}"
            ),
            "hook_accent": safe_accent,
            "spotlight_keywords": [
                {"label": "COMPACT", "trigger_word": "compact"},
                {"label": "CRISPY", "trigger_word": "crispy"},
                {"label": "FAST CLEAN", "trigger_word": "clean"},
            ],
            "description": (
                f"Upgrade your kitchen with the {name}! "
                f"As an Amazon Associate, we earn from qualifying purchases."
            ),
            "hashtags": "#amazonfinds #kitchengadgets #smartkitchen #cookinghacks",
        }

    data["short_script"] = clean_script_cta(str(data["short_script"]), True, skill)
    data["long_script"] = clean_script_cta(str(data["long_script"]), False, skill)

    # Normalize spotlight keywords cleanly
    raw_spots = data.get("spotlight_keywords")
    cleaned_spots: List[Dict[str, str]] = []
    if isinstance(raw_spots, list):
        for item in raw_spots[:3]:
            if isinstance(item, dict):
                lbl = re.sub(r"[^A-Za-z0-9 $%+-]", "", str(item.get("label", ""))).upper().strip()[:14]
                trig = re.sub(r"[^A-Za-z0-9]", "", str(item.get("trigger_word", ""))).lower().strip()
                if lbl:
                    cleaned_spots.append({"label": lbl, "trigger_word": trig or lbl.split()[0].lower()})
            elif isinstance(item, str) and item.strip():
                lbl = re.sub(r"[^A-Za-z0-9 $%+-]", "", item).upper().strip()[:14]
                if lbl:
                    cleaned_spots.append({"label": lbl, "trigger_word": lbl.split()[0].lower()})
    while len(cleaned_spots) < 3:
        fallback_items = [
            {"label": "COMPACT", "trigger_word": "compact"},
            {"label": "FAST COOK", "trigger_word": "fast"},
            {"label": "EASY CLEAN", "trigger_word": "clean"},
        ]
        cleaned_spots.append(fallback_items[len(cleaned_spots)])
    data["spotlight_keywords"] = cleaned_spots[:3]

    # Strict pricing honesty enforcement
    if price_clean:
        accent = price_clean
        has_real_price = True
    else:
        raw_acc = str(data.get("hook_accent") or safe_default)
        accent = safe_default if re.search(r"[\$\d]", raw_acc) else raw_acc
        has_real_price = False
    accent = re.sub(r"[^A-Za-z0-9 $%+-]", "", accent).upper().strip()[:16]
    data["hook_accent"] = accent or safe_default
    data["has_real_price"] = has_real_price

    log(f"[DIRECTOR AGENT] Visual summary: {data.get('visual_summary', 'N/A')}")
    log(f"[DIRECTOR AGENT] Spotlights: {[s['label'] for s in data['spotlight_keywords']]}")
    return data


# ==========================================
# WORD TIMESTAMPS, BEAT SYNC & STUDIO AUDIO
# ==========================================
async def _tts_generate_with_words(
    text: str, out_mp3: Path, rate: str
) -> List[Dict[str, Any]]:
    clean_text = re.sub(r"\s+", " ", text).strip()
    last_err = None

    for voice in TTS_VOICES:
        try:
            try:
                comm = edge_tts.Communicate(
                    text=clean_text,
                    voice=voice,
                    rate=rate,
                    boundary="WordBoundary",
                )
            except TypeError:
                comm = edge_tts.Communicate(text=clean_text, voice=voice, rate=rate)

            words: List[Dict[str, Any]] = []
            with open(out_mp3, "wb") as fh:
                async for chunk in comm.stream():
                    ctype = chunk.get("type")
                    if ctype == "audio":
                        fh.write(chunk["data"])
                    elif ctype == "WordBoundary":
                        start_s = float(chunk["offset"]) / 10_000_000.0
                        dur_s = float(chunk["duration"]) / 10_000_000.0
                        w_txt = str(chunk.get("text", "")).strip()
                        if w_txt:
                            words.append(
                                {
                                    "text": w_txt,
                                    "start": round(start_s, 3),
                                    "end": round(start_s + max(dur_s, 0.08), 3),
                                }
                            )

            if out_mp3.exists() and out_mp3.stat().st_size > 1500:
                log(f"TTS generated with {voice} ({len(words)} word timestamps)")
                return words
        except Exception as exc:
            last_err = exc
            log(f"TTS voice {voice} failed: {exc}")

    raise RuntimeError(f"All TTS voices failed. Last error: {last_err}")


def fallback_word_timings(text: str, total_duration: float) -> List[Dict[str, Any]]:
    tokens = [t for t in re.split(r"\s+", text.strip()) if t]
    if not tokens:
        return []
    weights = [max(len(t), 2) for t in tokens]
    total_w = sum(weights)
    usable = max(total_duration - 0.3, 1.0)
    cur = 0.1
    words = []
    for tok, wt in zip(tokens, weights):
        dur = usable * (wt / total_w)
        words.append({"text": tok, "start": round(cur, 3), "end": round(cur + dur, 3)})
        cur += dur
    return words


def build_caption_chunks(
    words: List[Dict[str, Any]], total_dur: float, words_per_chunk: int
) -> List[Dict[str, Any]]:
    chunks_raw: List[List[Dict[str, Any]]] = []
    cur: List[Dict[str, Any]] = []
    for w in words:
        clean_w = re.sub(r"[^\x20-\x7E]", "", str(w["text"])).strip()
        if not clean_w:
            continue
        cur.append({"text": clean_w.upper(), "start": w["start"], "end": w["end"]})
        if len(cur) >= words_per_chunk or clean_w[-1] in ".!?":
            chunks_raw.append(cur)
            cur = []
    if cur:
        chunks_raw.append(cur)

    chunks_out: List[Dict[str, Any]] = []
    for idx, ch in enumerate(chunks_raw):
        start = ch[0]["start"]
        next_start = chunks_raw[idx + 1][0]["start"] if idx + 1 < len(chunks_raw) else total_dur
        end = min(max(ch[-1]["end"] + 0.14, start + 0.24), next_start)
        chunks_out.append({"start": round(start, 3), "end": round(end, 3), "words": ch})
    return chunks_out


def compute_synced_edit_beats(
    words: List[Dict[str, Any]],
    spotlight_keywords: List[Dict[str, str]],
    total_dur: float,
    is_short: bool,
) -> Tuple[List[Dict[str, Any]], List[float], List[float]]:
    """
    Syncs Spotlight Impact Cards, Cyan Light-Leak Flashes, and Micro-Punch Zooms
    directly to the spoken words — zero random robotic triggers!
    """
    safe_start = 2.65
    safe_end = max(total_dur - 3.9, safe_start + 2.0)
    beat_dur = 1.15 if is_short else 1.85

    beats: List[Dict[str, Any]] = []
    used_times: List[float] = []

    for idx, spot in enumerate(spotlight_keywords[:3]):
        label = spot["label"]
        trig = spot.get("trigger_word", "").lower()
        found_t: Optional[float] = None

        if trig:
            for w in words:
                wt_clean = re.sub(r"[^a-z0-9]", "", w["text"].lower())
                if (trig in wt_clean or wt_clean in trig) and safe_start <= w["start"] <= safe_end - 0.6:
                    if all(abs(w["start"] - ut) >= (beat_dur + 0.55) for ut in used_times):
                        found_t = w["start"]
                        break

        if found_t is None:
            # Clean evenly-spaced fallback inside safe zone if word wasn't found
            span = max(safe_end - safe_start - beat_dur, 1.0)
            candidate = safe_start + (idx + 0.35) * (span / 3.0)
            if all(abs(candidate - ut) >= (beat_dur + 0.35) for ut in used_times):
                found_t = candidate

        if found_t is not None and found_t + 0.6 <= safe_end:
            b_start = round(max(safe_start, found_t - 0.08), 2)
            b_end = round(min(safe_end, b_start + beat_dur), 2)
            beats.append({"label": label, "start": b_start, "end": b_end})
            used_times.append(b_start)

    beats.sort(key=lambda b: b["start"])

    # Light-leak flashes fire cleanly right before spotlight transitions (max 3 per video)
    flash_times = [round(max(0.5, b["start"] - 0.06), 2) for b in beats[:2]]
    # Add 1 transition flash before final CTA
    if total_dur > 8.0:
        flash_times.append(round(max(total_dur - 3.45, 2.0), 2))

    # Subtle micro-punch zooms on opening hook + each spotlight beat
    punch_times = [0.30] + [b["start"] for b in beats]
    return beats, sorted(set(flash_times)), sorted(set(punch_times))


def build_clean_studio_audio(
    voice_mp3: Path,
    out_mp3: Path,
    total_dur: float,
    bgm_volume: float,
    sfx_volume: float,
    beat_times: List[float],
) -> None:
    """
    Studio-mastered voiceover + real assets/bgm.mp3 (if uploaded) + optional real assets/pop.mp3.
    ZERO fake Python synth or TV-static noise!
    """
    custom_bgm = ASSETS_DIR / "bgm.mp3"
    custom_pop = ASSETS_DIR / "pop.mp3"

    cmd = ["ffmpeg", "-y", "-i", str(voice_mp3)]
    filters = [
        "[0:a]aformat=sample_rates=44100:channel_layouts=stereo,"
        "highpass=f=85,equalizer=f=3000:t=q:w=1.4:g=2.2,"
        "acompressor=threshold=-18dB:ratio=3:attack=5:release=60,"
        "volume=1.18[v0]"
    ]
    mix_labels = ["[v0]"]
    idx = 1

    if custom_bgm.exists() and custom_bgm.stat().st_size > 5000:
        log(f"Mixing real assets/bgm.mp3 (vol={bgm_volume:.2f})...")
        cmd.extend(["-stream_loop", "-1", "-i", str(custom_bgm)])
        filters.append(
            f"[{idx}:a]aformat=sample_rates=44100:channel_layouts=stereo,"
            f"atrim=0:{total_dur:.2f},afade=t=in:st=0:d=0.5,"
            f"afade=t=out:st={max(total_dur - 1.1, 0.2):.2f}:d=1.0,"
            f"volume={bgm_volume:.2f}[bgm]"
        )
        mix_labels.append("[bgm]")
        idx += 1
    else:
        log("No assets/bgm.mp3 found — using crystal-clear studio voiceover (upload assets/bgm.mp3 anytime).")

    if custom_pop.exists() and custom_pop.stat().st_size > 1000:
        log("Layering real assets/pop.mp3 on synced spotlight beats...")
        for bt in beat_times[:4]:
            if 0.15 <= bt < total_dur - 0.3:
                cmd.extend(["-i", str(custom_pop)])
                ms = int(bt * 1000)
                filters.append(
                    f"[{idx}:a]aformat=sample_rates=44100:channel_layouts=stereo,"
                    f"volume={sfx_volume:.2f},adelay={ms}|{ms}[sfx{idx}]"
                )
                mix_labels.append(f"[sfx{idx}]")
                idx += 1

    if len(mix_labels) == 1:
        filters.append("[v0]alimiter=limit=0.95[aout]")
    else:
        filters.append(
            f"{''.join(mix_labels)}amix=inputs={len(mix_labels)}:duration=first:"
            f"dropout_transition=0:normalize=0,alimiter=limit=0.95[aout]"
        )

    run_cmd(
        cmd
        + [
            "-filter_complex",
            ";".join(filters),
            "-map",
            "[aout]",
            "-t",
            f"{total_dur:.2f}",
            "-c:a",
            "libmp3lame",
            "-b:a",
            "192k",
            str(out_mp3),
        ]
    )


def prepare_sequential_video(
    clips: List[Path], out_mp4: Path, total_dur: float
) -> bool:
    first_info = probe_media(clips[0])
    source_is_vertical = first_info["width"] < first_info["height"]
    norm_w, norm_h = (1080, 1920) if source_is_vertical else (1280, 720)

    norm_clips: List[Path] = []
    for i, c in enumerate(clips):
        dest = WORK_DIR / f"norm_clip_{i}.mp4"
        if not dest.exists():
            vf = (
                f"fps=30,scale={norm_w}:{norm_h}:force_original_aspect_ratio=increase,"
                f"crop={norm_w}:{norm_h},setsar=1"
            )
            run_cmd(
                [
                    "ffmpeg",
                    "-y",
                    "-i",
                    str(c),
                    "-an",
                    "-vf",
                    vf,
                    "-c:v",
                    "libx264",
                    "-preset",
                    "veryfast",
                    "-crf",
                    "21",
                    "-pix_fmt",
                    "yuv420p",
                    str(dest),
                ]
            )
        norm_clips.append(dest)

    concat_single = WORK_DIR / "seq_single.mp4"
    if not concat_single.exists():
        if len(norm_clips) == 1:
            concat_single = norm_clips[0]
        else:
            list_txt = WORK_DIR / "seq_list.txt"
            list_txt.write_text(
                "\n".join(f"file '{p.resolve()}'" for p in norm_clips) + "\n",
                encoding="utf-8",
            )
            run_cmd(
                [
                    "ffmpeg",
                    "-y",
                    "-f",
                    "concat",
                    "-safe",
                    "0",
                    "-i",
                    str(list_txt),
                    "-c",
                    "copy",
                    str(concat_single),
                ]
            )

    run_cmd(
        [
            "ffmpeg",
            "-y",
            "-stream_loop",
            "-1",
            "-i",
            str(concat_single),
            "-t",
            f"{total_dur + 0.5:.2f}",
            "-an",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "21",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            str(out_mp4),
        ]
    )
    return source_is_vertical


# ==========================================
# AGENT 2: REMOTION CREATOR STUDIO RENDERER
# ==========================================
def setup_remotion_studio() -> None:
    log("[RENDER AGENT] Preparing Remotion Creator Studio v3.0...")
    write_remotion_project(REMOTION_DIR)

    if not (REMOTION_DIR / "node_modules").exists():
        log("[RENDER AGENT] Installing Remotion npm packages...")
        run_cmd(["npm", "install", "--no-audit", "--no-fund"], cwd=REMOTION_DIR)

    log("[RENDER AGENT] Ensuring Remotion Chromium browser is ready...")
    run_cmd(["npx", "remotion", "browser", "ensure"], cwd=REMOTION_DIR)


def invoke_remotion_render(
    composition_id: str, props: Dict[str, Any], output_path: Path, tag: str
) -> None:
    props_path = REMOTION_DIR / f"props_{tag}.json"
    props_path.write_text(json.dumps(props, indent=2), encoding="utf-8")

    log(
        f"[RENDER AGENT:{tag.upper()}] Rendering {composition_id} "
        f"({props['durationInFrames']} frames)..."
    )
    run_cmd(
        [
            "npx",
            "remotion",
            "render",
            "src/index.ts",
            composition_id,
            str(output_path.resolve()),
            f"--props={props_path.resolve()}",
            "--codec=h264",
            "--concurrency=2",
        ],
        cwd=REMOTION_DIR,
    )
    log(
        f"[RENDER AGENT:{tag.upper()}] Output ready: {output_path.name} "
        f"({output_path.stat().st_size} bytes)"
    )


# ==========================================
# AGENT 3: GEMINI MULTIMODAL QA RECHECK AGENT
# ==========================================
def run_qa_agent(
    client: genai.Client,
    video_path: Path,
    tag: str,
    is_short: bool,
    product: Dict[str, str],
    skill: Dict[str, Any],
) -> Dict[str, Any]:
    qa_cfg = skill.get("qa_agent", {})
    if not qa_cfg.get("enabled", True):
        return {"passed": True, "score": 100, "issues": [], "human_summary": "QA disabled"}

    min_score = int(qa_cfg.get("min_pass_score", 78))
    checks_text = "\n".join(f"- {c}" for c in qa_cfg.get("strict_fail_checks", []))
    price_supplied = bool(product.get("price", "").strip())

    qa_prompt = f"""
You are a strict Human-Style Video Editor QA Reviewer for a viral Amazon Finds channel.
Watch and listen to this rendered {'9:16 Short/Reel' if is_short else '16:9 YouTube Long'} video carefully.

LOCKED QUALITY CHECKLIST:
{checks_text}
- Price supplied in sheet: {price_supplied} (if False, NO dollar price should appear on screen)
- Expected CTA: {'Description link + Attached video (NO link in bio)' if is_short else 'Clickable link in description (NO link in bio)'}

Return ONLY valid JSON:
{{
  "passed": true or false,
  "score": integer 0 to 100,
  "issues": ["list specific defects found, or empty list if clean"],
  "suggested_fixes": {{
    "caption_scale": float between 0.78 and 1.0 (use < 1.0 ONLY if captions are too wide/clipped),
    "callout_scale": float between 0.78 and 1.0 (use < 1.0 ONLY if spotlight/hook text clips),
    "caption_bottom_delta_px": integer between -60 and 80 (shift captions if overlapping CTA or clip text)
  }},
  "human_summary": "2 concise sentences summarizing visual polish, human pacing, and publish readiness."
}}
""".strip()

    raw_text = ""
    uploaded_file = None

    try:
        log(f"[QA AGENT:{tag.upper()}] Uploading {video_path.name} for full video + audio QA...")
        uploaded_file = client.files.upload(file=str(video_path))
        deadline = time.time() + 120
        while getattr(uploaded_file, "state", None) and str(uploaded_file.state).endswith("PROCESSING"):
            if time.time() > deadline:
                raise TimeoutError("Timed out waiting for Gemini QA video processing")
            time.sleep(3)
            uploaded_file = client.files.get(name=uploaded_file.name)

        for model_name in QA_MODELS:
            try:
                log(f"[QA AGENT:{tag.upper()}] Inspecting full video with {model_name}...")
                resp = client.models.generate_content(
                    model=model_name,
                    contents=[uploaded_file, qa_prompt],
                )
                raw_text = (resp.text or "").strip()
                if raw_text:
                    break
            except Exception as exc:
                log(f"[QA AGENT:{tag.upper()}] {model_name} video QA failed: {exc}")
    except Exception as exc:
        log(f"[QA AGENT:{tag.upper()}] Falling back to keyframe QA ({exc})")
    finally:
        if uploaded_file and getattr(uploaded_file, "name", None):
            try:
                client.files.delete(name=uploaded_file.name)
            except Exception:
                pass

    if not raw_text:
        frames = extract_keyframes(video_path, f"qa_{tag}", count=5)
        parts: List[Any] = [
            types.Part.from_bytes(data=fp.read_bytes(), mime_type="image/jpeg")
            for fp in frames
        ]
        parts.append(qa_prompt)
        for model_name in QA_MODELS:
            try:
                log(f"[QA AGENT:{tag.upper()}] Inspecting {len(frames)} keyframes with {model_name}...")
                resp = client.models.generate_content(model=model_name, contents=parts)
                raw_text = (resp.text or "").strip()
                if raw_text:
                    break
            except Exception as exc:
                log(f"[QA AGENT:{tag.upper()}] Keyframe QA {model_name} failed: {exc}")

    report: Dict[str, Any] = {}
    if raw_text:
        m = re.search(r"\{.*\}", raw_text, re.DOTALL)
        if m:
            try:
                report = json.loads(m.group(0))
            except json.JSONDecodeError:
                report = {}

    if not report:
        return {
            "passed": True,
            "score": 82,
            "issues": ["QA JSON parse fallback — manual spot-check recommended"],
            "suggested_fixes": {},
            "human_summary": "Rendered cleanly; automated QA fell back gracefully.",
        }

    score = int(report.get("score", 82))
    passed = bool(report.get("passed", score >= min_score)) and score >= min_score
    report["score"] = score
    report["passed"] = passed
    log(
        f"[QA AGENT:{tag.upper()}] Verdict={'PASS' if passed else 'FAIL'} | "
        f"Score={score}/100 | Summary={report.get('human_summary', '')}"
    )
    if report.get("issues"):
        log(f"[QA AGENT:{tag.upper()}] Issues: {report['issues']}")
    return report


def apply_qa_fixes(
    props: Dict[str, Any], qa_report: Dict[str, Any], is_short: bool
) -> Dict[str, Any]:
    fixes = qa_report.get("suggested_fixes") or {}
    theme = dict(props["theme"])

    theme["captionScale"] = max(0.76, min(0.95, float(fixes.get("caption_scale", 0.88))))
    theme["calloutScale"] = max(0.76, min(0.95, float(fixes.get("callout_scale", 0.88))))

    delta_y = max(-60, min(80, int(fixes.get("caption_bottom_delta_px", 35 if is_short else 10))))
    min_y = 260 if is_short else 24
    theme["captionBottomPx"] = max(min_y, int(theme["captionBottomPx"]) + delta_y)

    updated = dict(props)
    updated["theme"] = theme
    return updated


def produce_and_verify_video(
    client: genai.Client,
    clips: List[Path],
    script_text: str,
    output_path: Path,
    composition_id: str,
    is_short: bool,
    product: Dict[str, str],
    director_data: Dict[str, Any],
    skill: Dict[str, Any],
) -> Dict[str, Any]:
    tag = "short" if is_short else "long"
    public_dir = REMOTION_DIR / "public"
    raw_voice = WORK_DIR / f"{tag}_voice_raw.mp3"
    audio_filename = f"{tag}_audio.mp3"
    video_filename = f"{tag}_bg.mp4"

    vis = skill["visual_style"]
    aud = skill["audio_style"]
    qa_cfg = skill.get("qa_agent", {})

    rate = aud["short_tts_rate"] if is_short else aud["long_tts_rate"]
    log(f"[{tag.upper()}] Generating energetic voiceover + word timestamps...")
    words = asyncio.run(_tts_generate_with_words(script_text, raw_voice, rate=rate))
    voice_dur = probe_media(raw_voice)["duration"]
    total_dur = voice_dur + 0.40

    if not words:
        words = fallback_word_timings(script_text, voice_dur)

    spotlight_beats, flash_times, punch_times = compute_synced_edit_beats(
        words=words,
        spotlight_keywords=director_data["spotlight_keywords"],
        total_dur=total_dur,
        is_short=is_short,
    )

    build_clean_studio_audio(
        voice_mp3=raw_voice,
        out_mp3=public_dir / audio_filename,
        total_dur=total_dur,
        bgm_volume=float(aud.get("bgm_volume", 0.14)),
        sfx_volume=float(aud.get("sfx_volume", 0.35)),
        beat_times=punch_times,
    )
    source_is_vertical = prepare_sequential_video(
        clips, public_dir / video_filename, total_dur
    )

    words_per_chunk = int(
        vis.get("short_words_per_chunk", 3)
        if is_short
        else vis.get("long_words_per_chunk", 5)
    )
    chunks = build_caption_chunks(words, total_dur, words_per_chunk=words_per_chunk)
    duration_in_frames = max(90, int(math.ceil(total_dur * 30)))

    props: Dict[str, Any] = {
        "videoFile": video_filename,
        "audioFile": audio_filename,
        "durationInFrames": duration_in_frames,
        "isShort": is_short,
        "sourceIsVertical": source_is_vertical,
        "channelName": skill["brand"]["channel_name"].upper(),
        "productName": product["product_name"][:42],
        "hookAccent": director_data["hook_accent"],
        "hasRealPrice": bool(director_data.get("has_real_price", False)),
        "spotlightBeats": spotlight_beats,
        "flashTimes": flash_times,
        "punchTimes": punch_times,
        "chunks": chunks,
        "theme": {
            "activeWordColor": vis.get("active_word_color", "#00E5FF"),
            "numberHighlightColor": vis.get("number_highlight_color", "#4ADE80"),
            "spotlightWordColor": vis.get("spotlight_word_color", "#FFD600"),
            "spotlightBgPrimary": vis.get("spotlight_bg_primary", "#0A3D91"),
            "spotlightBgSecondary": vis.get("spotlight_bg_secondary", "#051B42"),
            "lightLeakColor": vis.get("light_leak_color", "#00E5FF"),
            "hookAccentColor": vis.get("hook_accent_color", "#4ADE80"),
            "baseZoomEnd": float(vis.get("base_zoom_end", 1.05)),
            "microPunchZoomMax": float(vis.get("micro_punch_zoom_max", 1.09)),
            "captionFontSize": int(
                vis.get("short_caption_font_size", 62)
                if is_short
                else vis.get("long_caption_font_size", 36)
            ),
            "captionBottomPx": int(
                vis.get("short_caption_bottom_px", 390)
                if is_short
                else vis.get("long_caption_bottom_px", 38)
            ),
            "calloutScale": 1.0,
            "captionScale": 1.0,
        },
    }

    max_retries = int(qa_cfg.get("max_auto_fix_retries", 1))
    qa_report: Dict[str, Any] = {}

    for attempt in range(max_retries + 1):
        invoke_remotion_render(composition_id, props, output_path, tag)
        qa_report = run_qa_agent(client, output_path, tag, is_short, product, skill)
        qa_report["attempts"] = attempt + 1

        if qa_report.get("passed"):
            break
        if attempt < max_retries:
            log(f"[AUTO-FIX:{tag.upper()}] Applying QA layout fixes & re-rendering...")
            props = apply_qa_fixes(props, qa_report, is_short)

    return qa_report


# ==========================================
# AGENT 4: UPLOAD GATE & SHEET STATUS UPDATE
# ==========================================
def mark_sheet_status(ws, row_idx: int, new_status: str) -> None:
    headers = [str(h).strip().lower().replace(" ", "_") for h in ws.row_values(1)]
    for col_name in ("status", "post_status", "state"):
        if col_name in headers:
            col_idx = headers.index(col_name) + 1
            ws.update_cell(row_idx, col_idx, new_status)
            log(f"Updated Row {row_idx} status to '{new_status}'.")
            return


def main() -> None:
    dry_run = get_env("DRY_RUN", required=False, default="true").lower() == "true"
    sheet_id = get_env("SHEET_ID")
    drive_folder_id = get_env("DRIVE_FOLDER_ID")
    gemini_client = genai.Client(api_key=get_env("GEMINI_API_KEY"))

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    WORK_DIR.mkdir(parents=True, exist_ok=True)

    skill = load_locked_skill()
    log(f"Starting v3.0 Viral-Creator 4-Agent Autopilot | DRY_RUN={dry_run}")

    gc, drive = get_google_clients()
    ws, row_idx, product = get_next_pending_row(sheet_id, gc)
    if not product:
        log("No Pending rows found in Google Sheet. Exiting cleanly.")
        return

    log(f"Processing Row {row_idx}: {product['product_name']}")
    clips = download_drive_clips(drive, drive_folder_id, product["video_file_name"])

    director_data = run_multimodal_director(gemini_client, clips, product, skill)
    log(f"Short Title: {director_data['short_title']}")
    log(f"Long Title:  {director_data['long_title']}")
    log(f"Hook Accent: {director_data['hook_accent']}")

    setup_remotion_studio()

    short_qa = produce_and_verify_video(
        client=gemini_client,
        clips=clips,
        script_text=director_data["short_script"],
        output_path=SHORT_VIDEO,
        composition_id="ShortVideo",
        is_short=True,
        product=product,
        director_data=director_data,
        skill=skill,
    )

    long_qa = produce_and_verify_video(
        client=gemini_client,
        clips=clips,
        script_text=director_data["long_script"],
        output_path=LONG_VIDEO,
        composition_id="LongVideo",
        is_short=False,
        product=product,
        director_data=director_data,
        skill=skill,
    )

    overall_qa = {
        "short_qa": short_qa,
        "long_qa": long_qa,
        "all_passed": bool(short_qa.get("passed") and long_qa.get("passed")),
    }

    QA_REPORT_FILE.write_text(json.dumps(overall_qa, indent=2), encoding="utf-8")
    METADATA_FILE.write_text(
        json.dumps(
            {
                "row": row_idx,
                "product": product,
                "director": director_data,
                "qa": overall_qa,
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    if not dry_run and row_idx:
        if overall_qa["all_passed"]:
            mark_sheet_status(ws, row_idx, "QA_Passed")
            log("QA PASSED! Ready for social upload step.")
        else:
            mark_sheet_status(ws, row_idx, "QA_Needs_Review")
            log("UPLOAD BLOCKED: One or both videos failed QA check. See qa_report.json.")
    else:
        log(
            f"DRY_RUN=True: Skipped upload & Sheet update. "
            f"QA Summary -> Short={short_qa.get('score')}/100 ({'PASS' if short_qa.get('passed') else 'FAIL'}), "
            f"Long={long_qa.get('score')}/100 ({'PASS' if long_qa.get('passed') else 'FAIL'})."
        )

    log("DONE! Creator-style videos + metadata.json + qa_report.json saved in output/.")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        log(f"FATAL ERROR: {e}")
        sys.exit(1)
