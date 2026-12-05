import asyncio
import io
import json
import math
import os
import random
import re
import struct
import subprocess
import sys
import wave
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import edge_tts
import gspread
from google import genai
from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload

# ==========================================
# PATHS & MASTER CONFIG
# ==========================================
OUTPUT_DIR = Path("output")
WORK_DIR = Path("work")
ASSETS_DIR = Path("assets")

LONG_VIDEO = OUTPUT_DIR / "long_video.mp4"
SHORT_VIDEO = OUTPUT_DIR / "short_video.mp4"
METADATA_FILE = OUTPUT_DIR / "metadata.json"

GEMINI_MODELS = [
    "gemini-3.5-flash-lite",
    "gemini-2.5-flash-lite",
]

TTS_VOICES = [
    "en-US-AndrewMultilingualNeural",
    "en-US-AndrewNeural",
    "en-US-BrianNeural",
    "en-US-GuyNeural",
]

SHORT_CTA = (
    "Check the link in the description, or tap the attached video "
    "to copy the clickable Amazon link."
)
LONG_CTA = (
    "Grab yours using the clickable link in the description below, "
    "and subscribe for more smart kitchen upgrades."
)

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


def run_cmd(cmd: List[str], check: bool = True) -> subprocess.CompletedProcess:
    res = subprocess.run(cmd, capture_output=True, text=True)
    if check and res.returncode != 0:
        raise RuntimeError(
            f"Command failed ({res.returncode}): {' '.join(cmd[:8])}\n"
            f"STDERR:\n{res.stderr[-1000:]}"
        )
    return res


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


def download_drive_clips(
    drive, folder_id: str, filenames_csv: str
) -> List[Path]:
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
# GEMINI PRO-MAX SCRIPT ENGINE
# ==========================================
def clean_script_cta(script: str, is_short: bool) -> str:
    # Remove any accidental 'link in bio' phrasing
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
            cleaned = f"{cleaned} {SHORT_CTA}"
    else:
        if "description" not in cleaned.lower():
            if cleaned and cleaned[-1] not in ".!?":
                cleaned += "."
            cleaned = f"{cleaned} {LONG_CTA}"
    return cleaned.strip()


def generate_scripts(product: Dict[str, str]) -> Dict[str, Any]:
    api_key = get_env("GEMINI_API_KEY")
    client = genai.Client(api_key=api_key)

    prompt = f"""
You are a top viral US Amazon Kitchen Gadgets creator for Smart Kitchen Finds.
Write super engaging, natural, non-robotic spoken scripts for this product:
- Product: {product['product_name']}
- Price: {product['price'] or 'Not specified'}
- Details: {product['features'] or 'Compact, smart, time-saving kitchen upgrade'}

STRICT RULES:
1. Sound like a real energetic US human creator, NEVER robotic or formal. Use short punchy sentences.
2. NEVER mention "link in bio" anywhere.
3. End short_script with this EXACT meaning (smooth & natural): "{SHORT_CTA}"
4. End long_script with this EXACT meaning (smooth & natural): "{LONG_CTA}"
5. NO emojis anywhere in JSON values.

Return ONLY valid JSON with these exact keys:
{{
  "long_title": "High-CTR YouTube title under 70 chars",
  "long_script": "95 to 115 words spoken review. Hook in first sentence, 3 specific real-life benefits, quick verdict, ending with the description link CTA.",
  "short_title": "Viral YouTube Shorts / Reels title under 55 chars",
  "short_script": "48 to 60 words fast-paced viral script. Killer 1-line hook, 2 rapid benefits, ending with: {SHORT_CTA}",
  "price_badge": "Short 1-2 word badge like '$39' if price given, else 'MUST HAVE'",
  "callouts": ["2-WORD PUNCH 1", "2-WORD PUNCH 2", "2-WORD PUNCH 3"],
  "description": "2 engaging lines + As an Amazon Associate, we earn from qualifying purchases.",
  "hashtags": "#amazonfinds #kitchengadgets #smartkitchen #amazonkitchen"
}}
""".strip()

    raw_text = ""
    last_error = None
    for model_name in GEMINI_MODELS:
        try:
            log(f"Generating viral scripts with {model_name}...")
            resp = client.models.generate_content(model=model_name, contents=prompt)
            raw_text = (resp.text or "").strip()
            if raw_text:
                break
        except Exception as exc:
            last_error = exc
            log(f"Model {model_name} failed: {exc}")

    data: Dict[str, Any] = {}
    if raw_text:
        match = re.search(r"\{.*\}", raw_text, re.DOTALL)
        if match:
            try:
                data = json.loads(match.group(0))
            except json.JSONDecodeError:
                data = {}

    name = product["product_name"]
    price_clean = product["price"].strip()
    default_badge = price_clean if price_clean else "SMART FIND"

    if not data.get("long_script") or not data.get("short_script"):
        log(f"Using high-converting fallback script (last_error={last_error})")
        data = {
            "long_title": f"{name} Review - Best Amazon Kitchen Upgrade?",
            "long_script": (
                f"Stop wasting time cooking the hard way. This {name} completely changes "
                f"how fast you make everyday meals. First, it heats up in seconds and delivers "
                f"crispy, even results without drowning your food in oil. Second, the compact "
                f"design fits neatly on tight counters while still handling full family portions. "
                f"Best of all, cleanup takes less than thirty seconds so you actually enjoy cooking "
                f"after a busy day. If you want an affordable kitchen upgrade that pays for itself "
                f"every single week, this is easily worth it. {LONG_CTA}"
            ),
            "short_title": f"This {name} Is a Total Game Changer",
            "short_script": (
                f"This {name} is the smartest kitchen upgrade on Amazon right now. "
                f"It cooks crispy meals in half the time, barely takes up any counter space, "
                f"and cleans up in literally seconds. Once you try it, you will never go back. "
                f"{SHORT_CTA}"
            ),
            "price_badge": default_badge,
            "callouts": ["FAST COOKING", "SPACE SAVER", "EASY CLEAN"],
            "description": (
                f"Upgrade your kitchen with the {name}! "
                f"As an Amazon Associate, we earn from qualifying purchases."
            ),
            "hashtags": "#amazonfinds #kitchengadgets #smartkitchen #cookinghacks",
        }

    data["short_script"] = clean_script_cta(str(data["short_script"]), is_short=True)
    data["long_script"] = clean_script_cta(str(data["long_script"]), is_short=False)

    callouts = data.get("callouts")
    if not isinstance(callouts, list) or len(callouts) < 3:
        callouts = ["TIME SAVER", "PRO QUALITY", "EASY CLEAN"]
    data["callouts"] = [
        re.sub(r"[^A-Za-z0-9 $%+-]", "", str(c)).upper().strip()[:18] or "SMART FIND"
        for c in callouts[:3]
    ]

    badge = str(data.get("price_badge") or default_badge)
    badge = re.sub(r"[^A-Za-z0-9 $%+-]", "", badge).upper().strip()[:14]
    data["price_badge"] = badge or "SMART FIND"
    return data


# ==========================================
# EDGE-TTS WITH WORD-LEVEL TIMESTAMPS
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
                                    "start": start_s,
                                    "end": start_s + max(dur_s, 0.08),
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
        words.append({"text": tok, "start": cur, "end": cur + dur})
        cur += dur
    return words


# ==========================================
# BUILT-IN PRO SOUND DESIGN (AUTO BGM + SFX)
# ==========================================
def write_wav_mono(path: Path, samples: List[float], sr: int = 44100) -> None:
    clamped = [max(-0.98, min(0.98, s)) for s in samples]
    pcm = struct.pack(f"<{len(clamped)}h", *[int(s * 32767) for s in clamped])
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm)


def ensure_audio_assets() -> Tuple[Path, Path, Path]:
    # Uses your custom MP3s if you add assets/bgm.mp3, assets/pop.mp3, assets/whoosh.mp3
    # Otherwise synthesizes smooth modern upbeat BGM + crisp SFX automatically!
    sr = 44100

    # 1) BGM (Warm modern lo-fi/upbeat chord groove at 112 BPM, 8.57s loop)
    custom_bgm = ASSETS_DIR / "bgm.mp3"
    if custom_bgm.exists():
        bgm_path = custom_bgm
        log("Using custom assets/bgm.mp3")
    else:
        bgm_path = WORK_DIR / "auto_bgm.wav"
        if not bgm_path.exists():
            bpm = 112.0
            beat = 60.0 / bpm
            bar = beat * 4.0
            total_s = bar * 4.0  # 4-bar chord loop
            n_samples = int(sr * total_s)
            # Am9 -> Fmaj7 -> Cmaj7 -> G6 (warm viral review progression)
            chords = [
                (110.0, [220.0, 261.63, 329.63, 392.0]),
                (87.31, [174.61, 220.0, 261.63, 329.63]),
                (130.81, [261.63, 329.63, 392.0, 493.88]),
                (98.0, [196.0, 246.94, 293.66, 329.63]),
            ]
            rng = random.Random(42)
            samples = [0.0] * n_samples
            prev_noise = 0.0
            for i in range(n_samples):
                t = i / sr
                bar_idx = min(int(t // bar), 3)
                t_bar = t % bar
                t_beat = t % beat
                bass_f, notes = chords[bar_idx]

                # Smooth electric-piano pad envelope per bar
                pad_env = min(t_bar / 0.08, 1.0) * math.exp(-t_bar * 0.45)
                chord_val = 0.0
                for nf in notes:
                    chord_val += math.sin(2.0 * math.pi * nf * t) * 0.14
                    chord_val += math.sin(2.0 * math.pi * nf * 2.0 * t) * 0.03
                chord_val *= pad_env

                # Warm pulsing bass on beats 1 & 3
                bass_env = math.exp(-(t % (beat * 2.0)) * 3.5)
                bass_val = math.sin(2.0 * math.pi * bass_f * t) * 0.28 * bass_env

                # Soft muted kick on every beat
                kick_env = math.exp(-t_beat * 22.0)
                kick_f = 52.0 + 75.0 * math.exp(-t_beat * 35.0)
                kick_val = math.sin(2.0 * math.pi * kick_f * t_beat) * 0.30 * kick_env

                # Gentle off-beat shaker
                t_off = (t + beat * 0.5) % beat
                shaker_env = math.exp(-t_off * 48.0) * 0.06
                raw_n = rng.uniform(-1.0, 1.0)
                hp_n = raw_n - prev_noise * 0.85
                prev_noise = raw_n
                shaker_val = hp_n * shaker_env

                samples[i] = chord_val + bass_val + kick_val + shaker_val

            write_wav_mono(bgm_path, samples, sr)
            log("Synthesized smooth upbeat auto_bgm.wav")

    # 2) Pop SFX (Crisp UI bubble pop)
    custom_pop = ASSETS_DIR / "pop.mp3"
    if custom_pop.exists():
        pop_path = custom_pop
    else:
        pop_path = WORK_DIR / "auto_pop.wav"
        if not pop_path.exists():
            dur = 0.14
            n = int(sr * dur)
            samples = []
            phase = 0.0
            for i in range(n):
                t = i / sr
                freq = 360.0 + 680.0 * (1.0 - math.exp(-t * 28.0))
                phase += 2.0 * math.pi * freq / sr
                env = min(t / 0.008, 1.0) * math.exp(-t * 26.0)
                samples.append(math.sin(phase) * env * 0.85)
            write_wav_mono(pop_path, samples, sr)

    # 3) Whoosh SFX (Soft air sweep)
    custom_whoosh = ASSETS_DIR / "whoosh.mp3"
    if custom_whoosh.exists():
        whoosh_path = custom_whoosh
    else:
        whoosh_path = WORK_DIR / "auto_whoosh.wav"
        if not whoosh_path.exists():
            dur = 0.28
            n = int(sr * dur)
            rng = random.Random(7)
            samples = []
            lp = 0.0
            for i in range(n):
                t = i / sr
                prog = t / dur
                env = math.sin(math.pi * prog) ** 1.6
                alpha = 0.04 + 0.22 * math.sin(math.pi * prog)
                lp = lp + alpha * (rng.uniform(-1.0, 1.0) - lp)
                samples.append(lp * env * 0.75)
            write_wav_mono(whoosh_path, samples, sr)

    return bgm_path, pop_path, whoosh_path


def build_master_audio(
    voice_mp3: Path,
    bgm_path: Path,
    pop_path: Path,
    whoosh_path: Path,
    out_audio: Path,
    total_dur: float,
    pop_times: List[float],
    whoosh_times: List[float],
) -> None:
    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(voice_mp3),
        "-stream_loop",
        "-1",
        "-i",
        str(bgm_path),
    ]

    filter_parts = [
        (
            "[0:a]aformat=sample_rates=44100:channel_layouts=stereo,"
            "highpass=f=85,equalizer=f=3000:t=q:w=1.4:g=2.5,"
            "acompressor=threshold=-18dB:ratio=3:attack=5:release=60,"
            "volume=1.18[v0]"
        ),
        (
            f"[1:a]aformat=sample_rates=44100:channel_layouts=stereo,"
            f"atrim=0:{total_dur:.2f},afade=t=in:st=0:d=0.4,"
            f"afade=t=out:st={max(total_dur - 1.1, 0.2):.2f}:d=1.0,"
            f"volume=0.17[bgm]"
        ),
    ]
    mix_labels = ["[v0]", "[bgm]"]
    input_idx = 2

    for pt in pop_times:
        if 0.05 <= pt < total_dur - 0.3:
            cmd.extend(["-i", str(pop_path)])
            ms = int(pt * 1000)
            filter_parts.append(
                f"[{input_idx}:a]aformat=sample_rates=44100:channel_layouts=stereo,"
                f"volume=0.45,adelay={ms}|{ms}[sfx{input_idx}]"
            )
            mix_labels.append(f"[sfx{input_idx}]")
            input_idx += 1

    for wt in whoosh_times:
        if 0.2 <= wt < total_dur - 0.3:
            cmd.extend(["-i", str(whoosh_path)])
            ms = int(wt * 1000)
            filter_parts.append(
                f"[{input_idx}:a]aformat=sample_rates=44100:channel_layouts=stereo,"
                f"volume=0.38,adelay={ms}|{ms}[sfx{input_idx}]"
            )
            mix_labels.append(f"[sfx{input_idx}]")
            input_idx += 1

    n_mix = len(mix_labels)
    fc_norm0 = (
        ";".join(filter_parts)
        + f";{''.join(mix_labels)}amix=inputs={n_mix}:duration=first:dropout_transition=0:normalize=0,"
        + "alimiter=limit=0.95[aout]"
    )
    full_cmd = cmd + [
        "-filter_complex",
        fc_norm0,
        "-map",
        "[aout]",
        "-t",
        f"{total_dur:.2f}",
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        str(out_audio),
    ]
    res = run_cmd(full_cmd, check=False)
    if res.returncode != 0:
        log("Retrying audio mix with compatibility fallback...")
        fc_compat = (
            ";".join(filter_parts)
            + f";{''.join(mix_labels)}amix=inputs={n_mix}:duration=first:dropout_transition=0,"
            + f"volume={min(n_mix * 0.75, 4.0):.2f},alimiter=limit=0.95[aout]"
        )
        run_cmd(
            cmd
            + [
                "-filter_complex",
                fc_compat,
                "-map",
                "[aout]",
                "-t",
                f"{total_dur:.2f}",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                str(out_audio),
            ]
        )


# ==========================================
# PRO-MAX ASS CAPTIONS + OVERLAYS ENGINE
# ==========================================
def ass_ts(seconds: float) -> str:
    s = max(0.0, seconds)
    hrs = int(s // 3600)
    mins = int((s % 3600) // 60)
    secs = s % 60.0
    return f"{hrs}:{mins:02d}:{secs:05.2f}"


def sanitize_ass(text: str) -> str:
    t = re.sub(r"[\\{}\r\n]", " ", text)
    t = re.sub(r"[^\x20-\x7E]", "", t)
    return re.sub(r"\s+", " ", t).strip()


def build_ass_overlays(
    ass_path: Path,
    words: List[Dict[str, Any]],
    total_dur: float,
    width: int,
    height: int,
    is_short: bool,
    price_badge: str,
    callouts: List[str],
) -> Tuple[List[float], List[float]]:
    pop_times: List[float] = []
    whoosh_times: List[float] = []

    if is_short:
        cap_size, cap_out, cap_margin_v = 78, 7, 430
        badge_size, badge_y = 112, 260
        callout_size, callout_y = 104, 520
        cta_size, cta_y = 48, 1650
        words_per_chunk = 3
    else:
        cap_size, cap_out, cap_margin_v = 44, 4, 54
        badge_size, badge_y = 66, 95
        callout_size, callout_y = 68, 175
        cta_size, cta_y = 34, 635
        words_per_chunk = 6

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Caption,DejaVu Sans,{cap_size},&H00FFFFFF,&H0000FFFF,&H00000000,&H90000000,-1,0,0,0,100,100,1,0,1,{cap_out},4,2,70,70,{cap_margin_v},1
Style: PriceBadge,DejaVu Sans,{badge_size},&H0055FF00,&H00FFFFFF,&H00000000,&H90000000,-1,0,0,0,100,100,2,0,1,9,5,5,40,40,40,1
Style: Particle,DejaVu Sans,{int(badge_size * 0.52)},&H0066FF88,&H00FFFFFF,&H00000000,&H00000000,-1,0,0,0,100,100,0,0,1,3,1,5,10,10,10,1
Style: Callout,DejaVu Sans,{callout_size},&H0000E6FF,&H00FFFFFF,&H00000000,&HA0000000,-1,0,0,0,100,100,2,0,1,10,5,5,40,40,40,1
Style: CTABar,DejaVu Sans,{cta_size},&H00FFFFFF,&H00FFFFFF,&H00000000,&H88000000,-1,0,0,0,100,100,1,0,3,12,0,5,40,40,40,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    events: List[str] = []

    badge_clean = sanitize_ass(price_badge)
    if badge_clean and total_dur > 3.5:
        b_start, b_end = 0.35, 2.75
        pop_times.append(b_start)
        cx = width // 2
        events.append(
            f"Dialogue: 3,{ass_ts(b_start)},{ass_ts(b_end)},PriceBadge,,0,0,0,,"
            f"{{\\an5\\pos({cx},{badge_y})\\fscx50\\fscy50"
            f"\\t(0,140,\\fscx112\\fscy112)\\t(140,240,\\fscx100\\fscy100)"
            f"\\fad(0,220)}}{badge_clean}"
        )
        rng = random.Random(101)
        symbols = ["$", "$", "+", "$", "*"]
        for p in range(12):
            px1 = int(width * (0.12 + 0.76 * (p / 11.0))) + rng.randint(-35, 35)
            px2 = px1 + rng.randint(-60, 60)
            py1 = int(height * 0.02) + rng.randint(-20, 40)
            py2 = int(height * 0.45) + rng.randint(-30, 80)
            ps = b_start + rng.uniform(0.0, 0.55)
            pe = min(ps + rng.uniform(1.1, 1.7), b_end + 0.15)
            sym = symbols[p % len(symbols)]
            col = "&H0055FF00&" if sym == "$" else "&H0000E6FF&"
            events.append(
                f"Dialogue: 2,{ass_ts(ps)},{ass_ts(pe)},Particle,,0,0,0,,"
                f"{{\\c{col}\\move({px1},{py1},{px2},{py2})\\fad(120,250)}}{sym}"
            )

    if total_dur > 8.0 and callouts:
        usable_start = 3.4
        usable_end = max(total_dur - 4.2, usable_start + 3.0)
        step = (usable_end - usable_start) / max(len(callouts), 1)
        cx = width // 2
        for idx, c_txt in enumerate(callouts):
            c_clean = sanitize_ass(c_txt)
            if not c_clean:
                continue
            cs = usable_start + idx * step
            ce = min(cs + 1.55, total_dur - 3.6)
            if ce <= cs + 0.5:
                continue
            pop_times.append(cs)
            whoosh_times.append(max(cs - 0.12, 0.25))
            events.append(
                f"Dialogue: 3,{ass_ts(cs)},{ass_ts(ce)},Callout,,0,0,0,,"
                f"{{\\an5\\pos({cx},{callout_y})\\fscx55\\fscy55"
                f"\\t(0,120,\\fscx108\\fscy108)\\t(120,200,\\fscx100\\fscy100)"
                f"\\fad(0,180)}}{c_clean}"
            )

    cta_start = max(total_dur - 3.6, 1.0)
    cta_end = total_dur - 0.05
    whoosh_times.append(cta_start)
    cta_text = (
        "LINK IN DESCRIPTION  |  ATTACHED VIDEO"
        if is_short
        else "CLICKABLE LINK IN DESCRIPTION BELOW"
    )
    events.append(
        f"Dialogue: 4,{ass_ts(cta_start)},{ass_ts(cta_end)},CTABar,,0,0,0,,"
        f"{{\\an5\\pos({width // 2},{cta_y})\\c&H0000E6FF&\\fscx85\\fscy85"
        f"\\t(0,150,\\fscx102\\fscy102)\\fad(120,150)}}{cta_text}"
    )

    chunks: List[List[Dict[str, Any]]] = []
    cur_chunk: List[Dict[str, Any]] = []
    for w in words:
        clean_w = sanitize_ass(w["text"])
        if not clean_w:
            continue
        item = {"text": clean_w, "start": w["start"], "end": w["end"]}
        cur_chunk.append(item)
        ends_sentence = clean_w[-1] in ".!?"
        if len(cur_chunk) >= words_per_chunk or ends_sentence:
            chunks.append(cur_chunk)
            cur_chunk = []
    if cur_chunk:
        chunks.append(cur_chunk)

    for c_idx, ch in enumerate(chunks):
        next_chunk_start = (
            chunks[c_idx + 1][0]["start"] if c_idx + 1 < len(chunks) else total_dur
        )
        for i, active_w in enumerate(ch):
            ev_start = active_w["start"]
            if i + 1 < len(ch):
                ev_end = ch[i + 1]["start"]
            else:
                ev_end = min(max(active_w["end"] + 0.12, ev_start + 0.15), next_chunk_start)
            if ev_end <= ev_start + 0.03:
                ev_end = ev_start + 0.08

            styled_parts = []
            for j, w_obj in enumerate(ch):
                disp = w_obj["text"].upper() if is_short else w_obj["text"]
                if j == i:
                    hl_col = (
                        "&H0055FF00&"
                        if re.search(r"[\$\d]", disp)
                        else "&H00FFF000&"
                    )
                    styled_parts.append(
                        f"{{\\c{hl_col}\\fscx108\\fscy108}}{disp}{{\\c&H00FFFFFF&\\fscx100\\fscy100}}"
                    )
                else:
                    styled_parts.append(disp)

            line_text = " ".join(styled_parts)
            events.append(
                f"Dialogue: 1,{ass_ts(ev_start)},{ass_ts(ev_end)},Caption,,0,0,0,,{line_text}"
            )

    ass_path.write_text(header + "\n".join(events) + "\n", encoding="utf-8")
    return pop_times, whoosh_times
    # ==========================================
# PRO-MAX FAST-CUT & ZOOM VIDEO BUILDER
# ==========================================
def build_dynamic_video_track(
    clips: List[Path],
    total_dur: float,
    width: int,
    height: int,
    is_short: bool,
    out_track: Path,
) -> List[float]:
    clip_infos = [probe_media(c) for c in clips]
    seg_dur = 2.25 if is_short else 3.4
    num_segs = max(1, math.ceil(total_dur / seg_dur))
    frames_per_seg = max(int(round(seg_dur * 30)), 30)

    seg_paths: List[Path] = []
    cut_whooshes: List[float] = []
    cur_t = 0.0

    for k in range(num_segs):
        this_dur = min(seg_dur, max(total_dur - cur_t, 0.5))
        this_frames = max(int(round(this_dur * 30)), 15)
        c_idx = k % len(clips)
        clip = clips[c_idx]
        c_info = clip_infos[c_idx]
        c_dur = c_info["duration"]

        if c_dur > this_dur + 0.4:
            max_start = c_dur - this_dur - 0.1
            frac = ((k * 0.381966) % 1.0)
            ss = frac * max_start
        else:
            ss = 0.0

        if k % 2 == 0:
            z_expr = f"1+0.11*min(on/{frames_per_seg},1)"
        else:
            z_expr = f"1.11-0.11*min(on/{frames_per_seg},1)"

        seg_file = WORK_DIR / f"{'s' if is_short else 'l'}_seg_{k:03d}.mp4"

        if is_short:
            vf = (
                f"fps=30,scale={width}:{height}:force_original_aspect_ratio=increase,"
                f"crop={width}:{height},setsar=1,"
                f"zoompan=z='{z_expr}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
                f"d=1:s={width}x{height}:fps=30,"
                f"eq=contrast=1.06:saturation=1.18:brightness=0.01,"
                f"vignette=PI/7"
            )
            cmd = [
                "ffmpeg",
                "-y",
                "-stream_loop",
                "-1",
                "-ss",
                f"{ss:.2f}",
                "-i",
                str(clip),
                "-t",
                f"{this_dur:.2f}",
                "-an",
                "-vf",
                vf,
                "-frames:v",
                str(this_frames),
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "22",
                "-pix_fmt",
                "yuv420p",
                str(seg_file),
            ]
        else:
            src_w, src_h = c_info["width"], c_info["height"]
            if src_w < src_h:
                fg_w = int(round(height * (src_w / src_h)))
                fg_w = max(360, min(width - 40, fg_w))
                fg_w -= fg_w % 2
                fc = (
                    f"[0:v]fps=30,split=2[bg][fg];"
                    f"[bg]scale={width}:{height}:force_original_aspect_ratio=increase,"
                    f"crop={width}:{height},gblur=sigma=26,"
                    f"eq=brightness=-0.16:saturation=1.2[bgb];"
                    f"[fg]scale={fg_w}:{height}:force_original_aspect_ratio=increase,"
                    f"crop={fg_w}:{height},"
                    f"zoompan=z='{z_expr}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
                    f"d=1:s={fg_w}x{height}:fps=30,"
                    f"eq=contrast=1.06:saturation=1.16,"
                    f"pad=iw+16:ih:8:0:color=black@0.45[fgz];"
                    f"[bgb][fgz]overlay=(W-w)/2:(H-h)/2,setsar=1[vout]"
                )
                cmd = [
                    "ffmpeg",
                    "-y",
                    "-stream_loop",
                    "-1",
                    "-ss",
                    f"{ss:.2f}",
                    "-i",
                    str(clip),
                    "-t",
                    f"{this_dur:.2f}",
                    "-an",
                    "-filter_complex",
                    fc,
                    "-map",
                    "[vout]",
                    "-frames:v",
                    str(this_frames),
                    "-c:v",
                    "libx264",
                    "-preset",
                    "veryfast",
                    "-crf",
                    "22",
                    "-pix_fmt",
                    "yuv420p",
                    str(seg_file),
                ]
            else:
                vf = (
                    f"fps=30,scale={width}:{height}:force_original_aspect_ratio=increase,"
                    f"crop={width}:{height},setsar=1,"
                    f"zoompan=z='{z_expr}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
                    f"d=1:s={width}x{height}:fps=30,"
                    f"eq=contrast=1.06:saturation=1.16:brightness=0.01"
                )
                cmd = [
                    "ffmpeg",
                    "-y",
                    "-stream_loop",
                    "-1",
                    "-ss",
                    f"{ss:.2f}",
                    "-i",
                    str(clip),
                    "-t",
                    f"{this_dur:.2f}",
                    "-an",
                    "-vf",
                    vf,
                    "-frames:v",
                    str(this_frames),
                    "-c:v",
                    "libx264",
                    "-preset",
                    "veryfast",
                    "-crf",
                    "22",
                    "-pix_fmt",
                    "yuv420p",
                    str(seg_file),
                ]

        run_cmd(cmd)
        seg_paths.append(seg_file)
        if k > 0 and k % 2 == 0:
            cut_whooshes.append(cur_t)
        cur_t += this_dur

    concat_list = WORK_DIR / f"{'short' if is_short else 'long'}_concat.txt"
    concat_list.write_text(
        "\n".join(f"file '{p.resolve()}'" for p in seg_paths) + "\n",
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
            str(concat_list),
            "-c",
            "copy",
            str(out_track),
        ]
    )
    return cut_whooshes


def render_pro_max_video(
    clips: List[Path],
    script_text: str,
    output_path: Path,
    width: int,
    height: int,
    is_short: bool,
    price_badge: str,
    callouts: List[str],
    bgm_path: Path,
    pop_path: Path,
    whoosh_path: Path,
) -> None:
    tag = "short" if is_short else "long"
    voice_mp3 = WORK_DIR / f"{tag}_voice.mp3"
    ass_path = WORK_DIR / f"{tag}_overlays.ass"
    visual_track = WORK_DIR / f"{tag}_visual.mp4"
    master_audio = WORK_DIR / f"{tag}_master.m4a"

    rate = "+9%" if is_short else "+4%"
    log(f"[{tag.upper()}] Generating voiceover + word timings...")
    words = asyncio.run(_tts_generate_with_words(script_text, voice_mp3, rate=rate))
    voice_dur = probe_media(voice_mp3)["duration"]
    total_dur = voice_dur + 0.45

    if not words:
        log(f"[{tag.upper()}] Using proportional fallback word timings...")
        words = fallback_word_timings(script_text, voice_dur)

    log(f"[{tag.upper()}] Building active-word captions & visual overlays...")
    pop_times, overlay_whooshes = build_ass_overlays(
        ass_path=ass_path,
        words=words,
        total_dur=total_dur,
        width=width,
        height=height,
        is_short=is_short,
        price_badge=price_badge,
        callouts=callouts,
    )

    log(f"[{tag.upper()}] Building fast-cut dynamic zoom video ({total_dur:.1f}s)...")
    cut_whooshes = build_dynamic_video_track(
        clips=clips,
        total_dur=total_dur,
        width=width,
        height=height,
        is_short=is_short,
        out_track=visual_track,
    )

    all_whooshes = sorted(set(round(t, 2) for t in (overlay_whooshes + cut_whooshes[:4])))
    log(f"[{tag.upper()}] Mixing Studio Voice + BGM + Pop/Whoosh SFX...")
    build_master_audio(
        voice_mp3=voice_mp3,
        bgm_path=bgm_path,
        pop_path=pop_path,
        whoosh_path=whoosh_path,
        out_audio=master_audio,
        total_dur=total_dur,
        pop_times=pop_times,
        whoosh_times=all_whooshes,
    )

    log(f"[{tag.upper()}] Final Pro-Max master render -> {output_path.name}...")
    ass_rel = ass_path.as_posix()
    res = run_cmd(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(visual_track),
            "-i",
            str(master_audio),
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-vf",
            f"ass={ass_rel}",
            "-t",
            f"{total_dur:.2f}",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "21",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "copy",
            "-movflags",
            "+faststart",
            str(output_path),
        ],
        check=False,
    )
    if res.returncode != 0:
        log(f"[{tag.upper()}] ASS burn warning, retrying clean video+audio mux...")
        run_cmd(
            [
                "ffmpeg",
                "-y",
                "-i",
                str(visual_track),
                "-i",
                str(master_audio),
                "-map",
                "0:v:0",
                "-map",
                "1:a:0",
                "-t",
                f"{total_dur:.2f}",
                "-c:v",
                "copy",
                "-c:a",
                "copy",
                "-movflags",
                "+faststart",
                str(output_path),
            ]
        )

    log(f"[{tag.upper()}] READY: {output_path} ({output_path.stat().st_size} bytes)")


# ==========================================
# SHEET UPDATE & MAIN PIPELINE
# ==========================================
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

    log(f"Starting Pro-Max Dual Kitchen Autopilot | DRY_RUN={dry_run}")

    gc, drive = get_google_clients()
    ws, row_idx, product = get_next_pending_row(sheet_id, gc)
    if not product:
        log("No Pending rows found in Google Sheet. Exiting cleanly.")
        return

    log(f"Processing Row {row_idx}: {product['product_name']}")
    clips = download_drive_clips(drive, drive_folder_id, product["video_file_name"])
    bgm_path, pop_path, whoosh_path = ensure_audio_assets()

    scripts = generate_scripts(product)
    log(f"Short Title: {scripts['short_title']}")
    log(f"Long Title:  {scripts['long_title']}")
    log(f"Price Badge: {scripts['price_badge']} | Callouts: {scripts['callouts']}")

    render_pro_max_video(
        clips=clips,
        script_text=scripts["short_script"],
        output_path=SHORT_VIDEO,
        width=1080,
        height=1920,
        is_short=True,
        price_badge=scripts["price_badge"],
        callouts=scripts["callouts"],
        bgm_path=bgm_path,
        pop_path=pop_path,
        whoosh_path=whoosh_path,
    )

    render_pro_max_video(
        clips=clips,
        script_text=scripts["long_script"],
        output_path=LONG_VIDEO,
        width=1280,
        height=720,
        is_short=False,
        price_badge=scripts["price_badge"],
        callouts=scripts["callouts"],
        bgm_path=bgm_path,
        pop_path=pop_path,
        whoosh_path=whoosh_path,
    )

    METADATA_FILE.write_text(
        json.dumps({"row": row_idx, "product": product, "scripts": scripts}, indent=2),
        encoding="utf-8",
    )

    if not dry_run and row_idx:
        mark_sheet_done(ws, row_idx)
    else:
        log("DRY_RUN=True: Skipped Sheet status update and social uploads.")

    log("SUCCESS! Pro-Max Long & Short videos ready in output/.")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        log(f"FATAL ERROR: {e}")
        sys.exit(1)

    
