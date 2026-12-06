import asyncio
import io
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import edge_tts
import gspread
import requests
from google import genai
from google.genai import types
from google.oauth2.credentials import Credentials as UserCredentials
from google.oauth2.service_account import Credentials as ServiceCredentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload, MediaIoBaseDownload

from remotion_builder import write_remotion_project

ROOT_DIR = Path(__file__).resolve().parent
WORK_DIR = ROOT_DIR / "work"
OUT_DIR = ROOT_DIR / "output"
REMOTION_DIR = ROOT_DIR / "remotion_app"
SKILL_PATH = ROOT_DIR / "editing_skill.json"

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]


def log(msg: str) -> None:
    print(f"[AUTOPILOT v4.1] {msg}", flush=True)


def run_cmd(cmd: List[str], cwd: Optional[Path] = None, check: bool = True) -> subprocess.CompletedProcess:
    log(f"RUN: {' '.join(cmd)}")
    proc = subprocess.run(cmd, cwd=str(cwd) if cwd else None, capture_output=True, text=True)
    if check and proc.returncode != 0:
        log(f"STDERR:\n{proc.stderr[-2000:]}")
        raise RuntimeError(f"Command failed ({proc.returncode}): {' '.join(cmd)}")
    return proc


def load_skill() -> Dict[str, Any]:
    if not SKILL_PATH.exists():
        raise FileNotFoundError("editing_skill.json not found in repo root!")
    return json.loads(SKILL_PATH.read_text(encoding="utf-8"))


def get_google_clients() -> Tuple[gspread.Client, Any]:
    sa_raw = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
    if not sa_raw:
        raise RuntimeError("Missing GOOGLE_SERVICE_ACCOUNT_JSON secret.")
    sa_info = json.loads(sa_raw)
    creds = ServiceCredentials.from_service_account_info(sa_info, scopes=SCOPES)
    gc = gspread.authorize(creds)
    drive = build("drive", "v3", credentials=creds, cache_discovery=False)
    return gc, drive


def pick_col(row: Dict[str, Any], candidates: List[str]) -> str:
    lower_map = {str(k).strip().lower(): str(v).strip() for k, v in row.items()}
    for c in candidates:
        val = lower_map.get(c.lower(), "")
        if val:
            return val
    return ""


def get_next_pending_product(gc: gspread.Client) -> Tuple[Any, int, Dict[str, str], List[str]]:
    sheet_id = os.environ.get("SHEET_ID", "").strip()
    if not sheet_id:
        raise RuntimeError("Missing SHEET_ID secret.")
    sh = gc.open_by_key(sheet_id)
    ws = sh.sheet1
    headers = [h.strip() for h in ws.row_values(1)]
    rows = ws.get_all_records()

    for idx, row in enumerate(rows, start=2):
        status = pick_col(row, ["status", "state", "posted"]).upper()
        product = pick_col(row, ["product name", "product", "title", "name", "item"])
        if product and status not in {"DONE", "POSTED", "UPLOADED", "PUBLISHED", "SKIP"}:
            info = {
                "product_name": product,
                "video_name": pick_col(row, ["video file", "video", "filename", "clip", "drive file"]),
                "us_link": pick_col(row, ["us link", "amazon us", "amazon.com", "affiliate link", "link", "us affiliate link"]),
                "in_link": pick_col(row, ["india link", "in link", "amazon india", "amazon.in", "india affiliate link"]),
                "price": pick_col(row, ["price", "us price", "cost"]),
                "notes": pick_col(row, ["notes", "features", "description", "highlights"]),
            }
            return ws, idx, info, headers
    raise RuntimeError("No pending product rows found in Google Sheet (all marked DONE/POSTED).")


def download_drive_file(drive: Any, file_id: str, dest: Path) -> Path:
    req = drive.files().get_media(fileId=file_id)
    fh = io.FileIO(str(dest), "wb")
    downloader = MediaIoBaseDownload(fh, req)
    done = False
    while not done:
        _, done = downloader.next_chunk()
    fh.close()
    return dest


def find_video_in_drive(drive: Any, folder_id: str, video_hint: str, product_name: str) -> Dict[str, Any]:
    q = f"'{folder_id}' in parents and trashed = false and mimeType contains 'video/'"
    res = drive.files().list(q=q, fields="files(id,name,mimeType,modifiedTime)", orderBy="modifiedTime desc", pageSize=50).execute()
    files = res.get("files", [])
    if not files:
        raise RuntimeError("No video files found in DRIVE_FOLDER_ID.")
    if video_hint:
        hint_low = video_hint.lower().strip()
        for f in files:
            if f["name"].lower() == hint_low or hint_low in f["name"].lower():
                return f
    prod_words = [w for w in re.findall(r"[a-z0-9]+", product_name.lower()) if len(w) > 2]
    for f in files:
        fname = f["name"].lower()
        if any(w in fname for w in prod_words):
            return f
    return files[0]


def find_bgm_in_drive(drive: Any, bgm_name: str, folder_id: str) -> Optional[Dict[str, Any]]:
    targets = [bgm_name.strip().lower(), bgm_name.replace(" ", "").lower()]
    queries = [
        f"'{folder_id}' in parents and trashed = false and mimeType contains 'audio/'",
        "trashed = false and mimeType contains 'audio/'",
    ]
    for q in queries:
        try:
            res = drive.files().list(q=q, fields="files(id,name,mimeType)", pageSize=50).execute()
            for f in res.get("files", []):
                fname = f["name"].lower().strip()
                stem = Path(fname).stem.strip()
                if any(t in fname or t == stem for t in targets):
                    return f
        except Exception as e:
            log(f"Drive BGM search warning: {e}")
    return None


def probe_video(path: Path) -> Dict[str, Any]:
    cmd = [
        "ffprobe", "-v", "error",
        "-select_streams", "v:0",
        "-show_entries", "stream=width,height:format=duration",
        "-of", "json", str(path),
    ]
    out = json.loads(run_cmd(cmd).stdout)
    stream = (out.get("streams") or [{}])[0]
    w = int(stream.get("width", 1080))
    h = int(stream.get("height", 1920))
    dur = float((out.get("format") or {}).get("duration", 20.0))
    return {"width": w, "height": h, "duration": dur, "is_vertical": h >= w}


def probe_audio_duration(path: Path) -> float:
    cmd = [
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", str(path),
    ]
    return float(run_cmd(cmd).stdout.strip())


def wait_gemini_file(client: genai.Client, uploaded: Any) -> Any:
    f = uploaded
    for _ in range(45):
        if getattr(f.state, "name", str(f.state)) == "ACTIVE":
            return f
        if "FAIL" in str(f.state).upper():
            raise RuntimeError(f"Gemini file processing failed: {f.state}")
        time.sleep(2)
        f = client.files.get(name=f.name)
    return f


def extract_json_block(text: str) -> Dict[str, Any]:
    cleaned = text.strip()
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, re.DOTALL)
    if m:
        cleaned = m.group(1)
    else:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end != -1:
            cleaned = cleaned[start : end + 1]
    return json.loads(cleaned)


def director_agent_plan(
    client: genai.Client,
    raw_video: Path,
    video_info: Dict[str, Any],
    product: Dict[str, str],
    skill: Dict[str, Any],
) -> Dict[str, Any]:
    log("Director Agent: Uploading raw clip to Gemini to watch & script full video...")
    uploaded = wait_gemini_file(client, client.files.upload(file=str(raw_video)))
    dur = round(video_info["duration"], 1)
    target_words = max(28, min(int(dur * 2.55), 145))
    rules = skill["strict_content_rules"]
    has_price = bool(product["price"])

    prompt = f"""
You are a viral US/Global Amazon Kitchen Finds creator & video director.
Watch this ENTIRE {dur}-second product video carefully.

PRODUCT NAME: {product["product_name"]}
PRICE SUPPLIED: {product["price"] or "NONE (DO NOT invent any price!)"}
NOTES: {product["notes"] or "None"}

REQUIREMENTS:
1. BOTH Short and Long videos will play the FULL {dur}-second source clip (no cutting/trimming).
2. Write `short_script` (~{target_words} words) and `long_script` (~{max(target_words, int(dur * 2.4))} words) that match what is ACTUALLY shown on screen from start to finish.
3. Tone: Natural, energetic human creator talking to a friend. Zero robotic words ("delve", "elevate", "game-changing revolution").
4. NEVER say "link in bio".
5. End `short_script` naturally with: "{rules['short_cta_spoken']}"
6. End `long_script` naturally with: "{rules['long_cta_spoken']}"
7. Pick 3 short, punchy 2-3 word `spotlight_labels` (ALL CAPS, e.g. "6-QUART CAPACITY", "450°F HI-FRY", "EASY CLEAN") based on real features visible in the video.
8. Generate viral SEO metadata (`short_title`, `long_title`, `summary_hook`, `tags` list of 12-15 high-search keywords, `ig_caption` for Instagram/Facebook Reels).

Return STRICT JSON ONLY with keys:
{{
  "hook_accent": "2-word badge like SMART FIND or PRICE if supplied",
  "spotlight_labels": ["LABEL 1", "LABEL 2", "LABEL 3"],
  "short_script": "...",
  "long_script": "...",
  "short_title": "Catchy <75 char YouTube Shorts title with #Shorts",
  "long_title": "SEO <85 char YouTube video title",
  "summary_hook": "2-sentence engaging description hook",
  "tags": ["tag1", "tag2", ...],
  "ig_caption": "Engaging Instagram & Facebook Reel caption with relevant hashtags"
}}
"""
    resp = client.models.generate_content(
        model="gemini-2.5-flash",
        contents=[uploaded, prompt],
        config=types.GenerateContentConfig(temperature=0.6),
    )
    try:
        client.files.delete(name=uploaded.name)
    except Exception:
        pass

    plan = extract_json_block(resp.text)
    if not has_price and "$" in str(plan.get("hook_accent", "")):
        plan["hook_accent"] = rules.get("default_hook_accent", "SMART FIND")
    return plan


async def synthesize_tts_with_words(text: str, out_mp3: Path, voice: str, rate: str) -> List[Dict[str, Any]]:
    communicate = edge_tts.Communicate(text=text, voice=voice, rate=rate)
    words: List[Dict[str, Any]] = []
    with open(out_mp3, "wb") as f:
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                f.write(chunk["data"])
            elif chunk["type"] == "WordBoundary":
                start = chunk["offset"] / 10_000_000.0
                dur = chunk["duration"] / 10_000_000.0
                w_text = str(chunk["text"]).strip()
                if w_text:
                    words.append({"text": w_text, "start": round(start, 3), "end": round(start + dur, 3)})
    return words


def build_caption_chunks(words: List[Dict[str, Any]], words_per_chunk: int) -> List[Dict[str, Any]]:
    chunks: List[Dict[str, Any]] = []
    for i in range(0, len(words), words_per_chunk):
        group = words[i : i + words_per_chunk]
        if not group:
            continue
        chunks.append({
            "start": group[0]["start"],
            "end": group[-1]["end"],
            "words": group,
        })
    return chunks


def prepare_full_video_and_audio(
    raw_video: Path,
    raw_dur: float,
    tts_mp3: Path,
    bgm_mp3: Optional[Path],
    out_video: Path,
    out_audio: Path,
    bgm_vol: float,
) -> float:
    tts_dur = probe_audio_duration(tts_mp3)
    # Keep 100% FULL source video duration (never cut the product video!)
    target_dur = max(raw_dur, tts_dur + 0.4)

    if target_dur > raw_dur + 0.15:
        # Gently slow down or hold last frame slightly so FULL video covers voiceover without cutting
        pad_sec = round(target_dur - raw_dur, 3)
        run_cmd([
            "ffmpeg", "-y", "-i", str(raw_video),
            "-vf", f"tpad=stop_mode=clone:stop_duration={pad_sec}",
            "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
            str(out_video),
        ])
    else:
        run_cmd([
            "ffmpeg", "-y", "-i", str(raw_video),
            "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
            str(out_video),
        ])

    fade_start = max(0.5, target_dur - 1.2)
    if bgm_mp3 and bgm_mp3.exists():
        log(f"Mixing Drive BGM '{bgm_mp3.name}' at volume {bgm_vol} under voiceover...")
        filter_complex = (
            f"[0:a]apad=whole_dur={target_dur:.3f},volume=1.05[vo];"
            f"[1:a]aloop=loop=-1:size=2e+09,atrim=0:{target_dur:.3f},"
            f"volume={bgm_vol},afade=t=in:st=0:d=0.6,afade=t=out:st={fade_start:.3f}:d=1.2[bgm];"
            f"[vo][bgm]amix=inputs=2:duration=first:dropout_transition=2,dynaudnorm[aout]"
        )
        run_cmd([
            "ffmpeg", "-y",
            "-i", str(tts_mp3),
            "-i", str(bgm_mp3),
            "-filter_complex", filter_complex,
            "-map", "[aout]",
            "-t", f"{target_dur:.3f}",
            "-c:a", "libmp3lame", "-b:a", "192k",
            str(out_audio),
        ])
    else:
        log("No BGM found; using clean padded voiceover.")
        run_cmd([
            "ffmpeg", "-y", "-i", str(tts_mp3),
            "-af", f"apad=whole_dur={target_dur:.3f}",
            "-t", f"{target_dur:.3f}",
            "-c:a", "libmp3lame", "-b:a", "192k",
            str(out_audio),
        ])
    return target_dur


def build_spotlight_beats(labels: List[str], total_dur: float) -> List[Dict[str, Any]]:
    clean_labels = [str(x).strip().upper()[:24] for x in (labels or []) if str(x).strip()][:3]
    if not clean_labels:
        return []
    start_t = min(3.2, total_dur * 0.18)
    end_t = max(start_t + 3.0, total_dur - 4.0)
    span = (end_t - start_t) / len(clean_labels)
    beats = []
    for idx, label in enumerate(clean_labels):
        s = round(start_t + idx * span, 2)
        e = round(min(s + min(2.4, span * 0.72), end_t), 2)
        beats.append({"label": label, "start": s, "end": e})
    return beats


def render_remotion(comp_id: str, props: Dict[str, Any], out_mp4: Path) -> None:
    props_file = REMOTION_DIR / f"{comp_id}_props.json"
    props_file.write_text(json.dumps(props, indent=2), encoding="utf-8")
    run_cmd([
        "npx", "remotion", "render", "src/index.ts", comp_id, str(out_mp4),
        f"--props={props_file}",
        "--codec=h264",
        "--concurrency=2",
        "--gl=angle",
    ], cwd=REMOTION_DIR)


def qa_check_video(client: genai.Client, video_path: Path, skill: Dict[str, Any]) -> Dict[str, Any]:
    log(f"QA Agent: Inspecting {video_path.name} with Gemini Multimodal...")
    uploaded = wait_gemini_file(client, client.files.upload(file=str(video_path)))
    checks = "\n".join(f"- {c}" for c in skill["qa_agent"]["strict_fail_checks"])
    prompt = f"""
Inspect this rendered video strictly against these checks:
{checks}

Return STRICT JSON ONLY:
{{
  "score": 0-100,
  "passed": true/false,
  "issues": ["..."],
  "caption_scale_adjust": 1.0
}}
"""
    resp = client.models.generate_content(
        model="gemini-2.5-flash",
        contents=[uploaded, prompt],
        config=types.GenerateContentConfig(temperature=0.2),
    )
    try:
        client.files.delete(name=uploaded.name)
    except Exception:
        pass
    return extract_json_block(resp.text)


def build_affiliate_description(plan: Dict[str, Any], product: Dict[str, str], is_short: bool) -> str:
    lines = [plan.get("summary_hook", f"Check out the {product['product_name']}!"), ""]
    if product["us_link"]:
        lines.append(f"🇺🇸 Amazon US Link: {product['us_link']}")
    if product["in_link"]:
        lines.append(f"🇮🇳 Amazon India Link: {product['in_link']}")
    if not product["us_link"] and not product["in_link"]:
        lines.append("🔗 Product link coming soon in pinned comment!")

    lines += [
        "",
        "✨ Why we love it:",
        *[f"• {lbl.title()}" for lbl in plan.get("spotlight_labels", [])[:3]],
        "",
        "🔔 Subscribe to Smart Kitchen Finds for daily Amazon kitchen upgrades!",
        "",
        "Affiliate Disclosure: As an Amazon Associate, we earn from qualifying purchases at no extra cost to you.",
    ]
    hashtags = " ".join(f"#{re.sub(r'[^a-zA-Z0-9]', '', t)}" for t in plan.get("tags", [])[:6])
    if is_short and "#Shorts" not in hashtags:
        hashtags = f"#Shorts {hashtags}"
    lines += ["", hashtags.strip()]
    return "\n".join(lines).strip()


def upload_to_youtube(video_path: Path, title: str, description: str, tags: List[str]) -> Optional[str]:
    cid = os.environ.get("YT_CLIENT_ID", "").strip()
    csec = os.environ.get("YT_CLIENT_SECRET", "").strip()
    rtok = os.environ.get("YT_REFRESH_TOKEN", "").strip()
    if not (cid and csec and rtok):
        log("YouTube secrets missing — skipping YouTube upload.")
        return None
    creds = UserCredentials(
        token=None,
        refresh_token=rtok,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=cid,
        client_secret=csec,
        scopes=["https://www.googleapis.com/auth/youtube.upload"],
    )
    yt = build("youtube", "v3", credentials=creds, cache_discovery=False)
    body = {
        "snippet": {
            "title": title[:99],
            "description": description[:4900],
            "tags": tags[:15],
            "categoryId": "26",
        },
        "status": {"privacyStatus": "public", "selfDeclaredMadeForKids": False},
    }
    media = MediaFileUpload(str(video_path), chunksize=-1, resumable=True, mimetype="video/mp4")
    req = yt.videos().insert(part="snippet,status", body=body, media_body=media)
    resp = req.execute()
    vid_id = resp.get("id")
    url = f"https://youtu.be/{vid_id}" if vid_id else None
    log(f"YouTube uploaded: {url}")
    return url


def upload_to_facebook(video_path: Path, title: str, caption: str) -> Optional[str]:
    page_id = os.environ.get("FB_PAGE_ID", "").strip()
    token = os.environ.get("META_PAGE_ACCESS_TOKEN", "").strip()
    if not (page_id and token):
        log("Facebook Page secrets missing — skipping Facebook upload.")
        return None
    url = f"https://graph-video.facebook.com/v20.0/{page_id}/videos"
    with open(video_path, "rb") as vf:
        resp = requests.post(
            url,
            data={"access_token": token, "title": title[:95], "description": caption[:2000]},
            files={"source": (video_path.name, vf, "video/mp4")},
            timeout=180,
        )
    if resp.ok:
        vid_id = resp.json().get("id")
        log(f"Facebook uploaded video ID: {vid_id}")
        return f"https://www.facebook.com/{page_id}/videos/{vid_id}" if vid_id else "UPLOADED"
    log(f"Facebook upload failed ({resp.status_code}): {resp.text[:300]}")
    return None


def upload_to_instagram_reel(drive: Any, folder_id: str, video_path: Path, caption: str) -> Optional[str]:
    ig_id = os.environ.get("IG_USER_ID", "").strip()
    token = os.environ.get("META_ACCESS_TOKEN", "").strip()
    if not (ig_id and token):
        log("Instagram secrets missing — skipping Instagram upload.")
        return None
    # Temporarily host rendered short on Drive with public reader link for Meta Graph API fetch
    meta = {"name": f"ig_reel_{int(time.time())}.mp4", "parents": [folder_id]}
    media = MediaFileUpload(str(video_path), mimetype="video/mp4", resumable=True)
    uploaded = drive.files().create(body=meta, media_body=media, fields="id").execute()
    tmp_id = uploaded["id"]
    try:
        drive.permissions().create(fileId=tmp_id, body={"type": "anyone", "role": "reader"}).execute()
        video_url = f"https://drive.google.com/uc?export=download&id={tmp_id}"
        c_resp = requests.post(
            f"https://graph.facebook.com/v20.0/{ig_id}/media",
            data={
                "media_type": "REELS",
                "video_url": video_url,
                "caption": caption[:2100],
                "access_token": token,
            },
            timeout=60,
        )
        if not c_resp.ok:
            log(f"IG container error: {c_resp.text[:300]}")
            return None
        creation_id = c_resp.json().get("id")
        for _ in range(25):
            time.sleep(5)
            st = requests.get(
                f"https://graph.facebook.com/v20.0/{creation_id}",
                params={"fields": "status_code", "access_token": token},
                timeout=30,
            ).json()
            code = st.get("status_code")
            if code == "FINISHED":
                break
            if code == "ERROR":
                log(f"IG processing error: {st}")
                return None
        p_resp = requests.post(
            f"https://graph.facebook.com/v20.0/{ig_id}/media_publish",
            data={"creation_id": creation_id, "access_token": token},
            timeout=60,
        )
        if p_resp.ok:
            ig_media_id = p_resp.json().get("id")
            log(f"Instagram Reel published: {ig_media_id}")
            return str(ig_media_id)
        log(f"IG publish failed: {p_resp.text[:300]}")
        return None
    finally:
        try:
            drive.files().delete(fileId=tmp_id).execute()
        except Exception:
            pass


def main() -> None:
    dry_run = os.environ.get("DRY_RUN", "true").lower() == "true"
    log(f"Starting pipeline | DRY_RUN={dry_run}")

    WORK_DIR.mkdir(parents=True, exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    skill = load_skill()
    gc, drive = get_google_clients()
    folder_id = os.environ.get("DRIVE_FOLDER_ID", "").strip()
    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not gemini_key:
        raise RuntimeError("Missing GEMINI_API_KEY secret.")
    client = genai.Client(api_key=gemini_key)

    ws, row_idx, product, headers = get_next_pending_product(gc)
    log(f"Selected Row {row_idx}: {product['product_name']}")

    vid_meta = find_video_in_drive(drive, folder_id, product["video_name"], product["product_name"])
    raw_video = WORK_DIR / "raw_source.mp4"
    log(f"Downloading source video: {vid_meta['name']}")
    download_drive_file(drive, vid_meta["id"], raw_video)
    vinfo = probe_video(raw_video)
    log(f"Source video: {vinfo['width']}x{vinfo['height']} | {vinfo['duration']:.2f}s | vertical={vinfo['is_vertical']}")

    # Download 'music 1' BGM from Drive
    bgm_name = skill.get("audio_style", {}).get("bgm_drive_filename", "music 1")
    bgm_meta = find_bgm_in_drive(drive, bgm_name, folder_id)
    bgm_path: Optional[Path] = None
    if bgm_meta:
        bgm_path = WORK_DIR / "bgm_music1.mp3"
        log(f"Downloading Drive BGM: {bgm_meta['name']}")
        download_drive_file(drive, bgm_meta["id"], bgm_path)
    else:
        log(f"WARNING: Drive BGM '{bgm_name}' not found — proceeding with clean voiceover only.")

    # Director Agent
    plan = director_agent_plan(client, raw_video, vinfo, product, skill)
    vs = skill["visual_style"]
    au = skill["audio_style"]

    # Setup Remotion project (reuse node_modules if cached!)
    write_remotion_project(REMOTION_DIR)
    if not (REMOTION_DIR / "node_modules").exists():
        run_cmd(["npm", "install", "--no-audit", "--no-fund"], cwd=REMOTION_DIR)
    else:
        log("Using cached Remotion node_modules!")

    public_dir = REMOTION_DIR / "public"
    outputs: Dict[str, Path] = {}

    for mode in ("short", "long"):
        is_short = mode == "short"
        tts_mp3 = WORK_DIR / f"{mode}_tts.mp3"
        rate = au["short_tts_rate"] if is_short else au["long_tts_rate"]
        script_text = plan["short_script"] if is_short else plan["long_script"]
        words = asyncio.run(synthesize_tts_with_words(script_text, tts_mp3, "en-US-AndrewNeural", rate))

        bg_mp4 = public_dir / f"{mode}_bg.mp4"
        mix_mp3 = public_dir / f"{mode}_audio.mp3"
        final_dur = prepare_full_video_and_audio(
            raw_video=raw_video,
            raw_dur=vinfo["duration"],
            tts_mp3=tts_mp3,
            bgm_mp3=bgm_path,
            out_video=bg_mp4,
            out_audio=mix_mp3,
            bgm_vol=float(au.get("bgm_volume", 0.14)),
        )

        chunks = build_caption_chunks(words, vs["short_words_per_chunk"] if is_short else vs["long_words_per_chunk"])
        beats = build_spotlight_beats(plan.get("spotlight_labels", []), final_dur)
        props = {
            "videoFile": bg_mp4.name,
            "audioFile": mix_mp3.name,
            "durationInFrames": max(90, int(round(final_dur * 30))),
            "isShort": is_short,
            "sourceIsVertical": vinfo["is_vertical"],
            "channelName": skill["brand"]["channel_name"].upper(),
            "productName": product["product_name"].upper(),
            "hookAccent": str(plan.get("hook_accent") or skill["strict_content_rules"]["default_hook_accent"]).upper(),
            "hasRealPrice": bool(product["price"]),
            "spotlightBeats": beats,
            "flashTimes": [round(final_dur * 0.35, 2), round(final_dur * 0.7, 2)],
            "punchTimes": [],
            "chunks": chunks,
            "theme": {
                "activeWordColor": vs["active_word_color"],
                "numberHighlightColor": vs["number_highlight_color"],
                "spotlightWordColor": vs["spotlight_word_color"],
                "spotlightBgPrimary": vs["spotlight_bg_primary"],
                "spotlightBgSecondary": vs["spotlight_bg_secondary"],
                "lightLeakColor": vs["light_leak_color"],
                "hookAccentColor": vs["hook_accent_color"],
                "baseZoomEnd": vs["base_zoom_end"],
                "microPunchZoomMax": 1.0,
                "captionFontSize": vs["short_caption_font_size"] if is_short else vs["long_caption_font_size"],
                "captionBottomPx": vs["short_caption_bottom_px"] if is_short else vs["long_caption_bottom_px"],
                "calloutScale": 1.0,
                "captionScale": 1.0,
            },
        }
        out_mp4 = OUT_DIR / f"{mode}_video.mp4"
        render_remotion("ShortVideo" if is_short else "LongVideo", props, out_mp4)
        outputs[mode] = out_mp4

    # Gemini QA Agent (check Short video for speed + accuracy)
    qa_report: Dict[str, Any] = {"skipped": False}
    if skill.get("qa_agent", {}).get("enabled", True):
        qa_report = qa_check_video(client, outputs["short"], skill)
        log(f"QA Report: {json.dumps(qa_report)}")
    (OUT_DIR / "qa_report.json").write_text(json.dumps(qa_report, indent=2), encoding="utf-8")

    # Build full metadata with US + India affiliate links
    short_desc = build_affiliate_description(plan, product, is_short=True)
    long_desc = build_affiliate_description(plan, product, is_short=False)
    ig_fb_caption = (
        f"{plan.get('ig_caption', plan.get('summary_hook', ''))}\n\n"
        + (f"🇺🇸 Amazon US: {product['us_link']}\n" if product["us_link"] else "")
        + (f"🇮🇳 Amazon India: {product['in_link']}\n" if product["in_link"] else "")
    ).strip()

    metadata = {
        "product_name": product["product_name"],
        "short_title": plan.get("short_title", f"{product['product_name']} #Shorts"),
        "long_title": plan.get("long_title", f"{product['product_name']} Review"),
        "short_description": short_desc,
        "long_description": long_desc,
        "tags": plan.get("tags", []),
        "ig_fb_caption": ig_fb_caption,
        "us_link": product["us_link"],
        "in_link": product["in_link"],
        "bgm_used": bgm_meta["name"] if bgm_meta else None,
        "dry_run": dry_run,
    }
    (OUT_DIR / "metadata.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")

    if not dry_run:
        yt_long_url = upload_to_youtube(outputs["long"], metadata["long_title"], long_desc, metadata["tags"])
        yt_short_url = upload_to_youtube(outputs["short"], metadata["short_title"], short_desc, metadata["tags"])
        fb_url = upload_to_facebook(outputs["short"], metadata["short_title"], ig_fb_caption)
        ig_id = upload_to_instagram_reel(drive, folder_id, outputs["short"], ig_fb_caption)

        # Mark Status = DONE in Sheet
        lower_headers = [h.lower() for h in headers]
        if "status" in lower_headers:
            status_col = lower_headers.index("status") + 1
            ws.update_cell(row_idx, status_col, "DONE")
        log(f"LIVE POST COMPLETE | YT Long={yt_long_url} | YT Short={yt_short_url} | FB={fb_url} | IG={ig_id}")
    else:
        log("DRY_RUN=true — Skipping live uploads and Sheet status update.")


if __name__ == "__main__":
    main()
