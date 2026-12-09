import asyncio
import base64
import datetime
import json
import os
import random
import re
import subprocess
import edge_tts
import requests
from PIL import Image, ImageDraw, ImageFont

import config
from config import (
    CHANNEL_NAME,
    GEMINI_API_KEY,
    CLIP_MIN_SEC,
    CLIP_MAX_SEC,
    TRENDING_GAME_KEYWORDS,
)
from learning_engine import (
    pick_smart_publish_time,
    pick_thumbnail_experiment_config,
    record_scheduled_slot,
    record_thumbnail_experiment,
)
from thumbnail_maker import create_thumbnail
from trending_engine import load_history, save_history
from youtube_uploader import post_engagement_comment, upload_video_with_thumbnail

LANCZOS = getattr(Image, "Resampling", Image).LANCZOS

CLIP_MODELS = [
    "gemini-2.5-flash",
    "gemini-3.5-flash-lite",
    "gemini-3.6-flash",
    "gemini-2.0-flash",
    "gemini-flash-latest",
]

CLIP_OUTRO_LINES = [
    f"If you enjoyed this clip, hit like, share, and subscribe to {CHANNEL_NAME}. Thank you for watching.",
    f"Drop a like, share this with a friend, and subscribe to {CHANNEL_NAME} for daily gaming clips. Thank you for watching.",
    f"Want more viral gaming moments like this? Hit like, share, and subscribe to {CHANNEL_NAME}. Thank you for watching.",
]


def _run_cmd(cmd, timeout=210):
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if res.returncode != 0:
        err = (res.stderr or res.stdout or "")[-900:]
        raise RuntimeError(f"Command failed ({cmd[0]}): {err}")
    return res.stdout


def _probe_duration(path):
    try:
        out = subprocess.check_output(
            [
                "ffprobe", "-v", "error",
                "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1",
                path,
            ],
            text=True,
            timeout=15,
        ).strip()
        return max(0.5, float(out))
    except Exception:
        return 0.0


def _normalize_handle(handle, fallback_name="Creator"):
    h = str(handle or "").strip()
    if not h:
        clean = re.sub(r"[^a-zA-Z0-9_]", "", str(fallback_name or "Creator"))
        return f"@{clean or 'Creator'}"
    return h if h.startswith("@") else f"@{h}"


def _setup_ytdlp_cookies(work_dir):
    b64 = os.getenv("YT_DLP_COOKIES_B64", "").strip()
    if not b64:
        print("[ClipEngine] YT_DLP_COOKIES_B64 secret empty hai!")
        return None
    try:
        cookie_path = os.path.join(work_dir, "yt_cookies.txt")
        with open(cookie_path, "wb") as f:
            f.write(base64.b64decode(b64))
        size = os.path.getsize(cookie_path)
        print(f"[ClipEngine] Cookies loaded successfully ({size} bytes)")
        if size > 50:
            return cookie_path
    except Exception as e:
        print(f"[ClipEngine] Cookie decode warning: {e}")
    return None


def _ytdlp_client_profiles(cookie_path=None):
    """Returns ordered (use_cookies, player_client) fallback profiles for reliable YouTube extraction."""
    profiles = []
    if cookie_path and os.path.exists(cookie_path):
        profiles.extend([
            (True, None),
            (True, "tv,mweb,web_safari"),
            (True, "web,tv"),
        ])
    profiles.extend([
        (False, None),
        (False, "android_vr,web"),
    ])
    return profiles


def _ytdlp_base_args(cookie_path=None, player_client=None, use_cookies=True):
    args = [
        "yt-dlp",
        "--no-warnings",
        "--geo-bypass",
        "--js-runtimes", "node",
    ]
    if player_client:
        args.extend(["--extractor-args", f"youtube:player_client={player_client}"])
    if use_cookies and cookie_path and os.path.exists(cookie_path):
        args.extend(["--cookies", cookie_path])
    return args


def _get_recent_clipped_records():
    """Tracks recently clipped video IDs (allows re-clipping live streams after 6 hours)."""
    hist = load_history()
    blocked_ids = set()
    now = datetime.datetime.now(datetime.timezone.utc)
    for v in hist.get("videos", []):
        src_id = str(v.get("source_video_id", "")).strip()
        if not src_id:
            continue
        if v.get("was_live"):
            pub_raw = v.get("published_at", "")
            try:
                pub_dt = datetime.datetime.fromisoformat(pub_raw.replace("Z", "+00:00"))
                if (now - pub_dt).total_seconds() < 6 * 3600:
                    blocked_ids.add(src_id)
            except Exception:
                pass
        else:
            blocked_ids.add(src_id)
    return blocked_ids


def _score_stream_or_video_momentum(entry, is_live_tab=False, topic_filter=""):
    """
    Calculates live watching & view-engagement momentum score so the hottest stream/video
    across GTA 6 and all trending games gets picked first.
    """
    title = str(entry.get("title", "")).strip()
    low_t = title.lower()
    live_status = str(entry.get("live_status", "")).lower()
    is_live = bool(entry.get("is_live")) or live_status == "is_live" or is_live_tab
    concurrent = int(entry.get("concurrent_view_count") or 0)
    views = int(entry.get("view_count") or 0)
    dur = float(entry.get("duration") or 0)

    if not is_live and dur and dur < 75:
        return -1.0

    score = 0.0
    if is_live:
        score += 5000.0 + (concurrent * 3.5) + (views * 0.05)
    else:
        score += (views ** 0.65)

    game_hits = sum(1 for kw in TRENDING_GAME_KEYWORDS if kw in low_t)
    if "gta 6" in low_t or "gta vi" in low_t or "grand theft auto" in low_t:
        score *= 1.45
    elif game_hits > 0:
        score *= (1.15 + min(0.30, game_hits * 0.06))

    if topic_filter:
        f_words = [w for w in topic_filter.lower().split() if len(w) > 2]
        if f_words and any(w in low_t for w in f_words):
            score *= 2.5

    return round(score, 2)


def _discover_trending_gaming_streams_and_videos(cookie_path=None, topic_filter=""):
    """
    Scans whitelisted creators' LIVE STREAMS (/streams) AND TOP VIDEOS (/videos)
    and ranks them by live watching + view engagement momentum.
    """
    creators = list(getattr(config, "CLIP_CREATORS_WHITELIST", []) or [])
    if not creators:
        creators = [
            {"name": "Asmongold TV", "handle": "@AsmongoldTV", "channel_url": "https://www.youtube.com/@AsmongoldTV"},
            {"name": "Ludwig", "handle": "@ludwig", "channel_url": "https://www.youtube.com/@ludwig"},
            {"name": "MoistCr1TiKaL", "handle": "@penguinz0", "channel_url": "https://www.youtube.com/@penguinz0"},
            {"name": "CaseOh", "handle": "@CaseOhGames", "channel_url": "https://www.youtube.com/@CaseOhGames"},
            {"name": "IShowSpeed", "handle": "@IShowSpeed", "channel_url": "https://www.youtube.com/@IShowSpeed"},
        ]

    blocked_ids = _get_recent_clipped_records()
    pool = []

    for cr in creators:
        c_name = cr.get("name", "Creator")
        c_handle = _normalize_handle(cr.get("handle", ""), c_name)
        base_ch = cr.get("channel_url") or f"https://www.youtube.com/{c_handle}"

        tabs = [
            (f"{base_ch.rstrip('/')}/streams", True),
            (f"{base_ch.rstrip('/')}/videos", False),
        ]
        for tab_url, is_streams_tab in tabs:
            try:
                cmd = _ytdlp_base_args(cookie_path) + [
                    "--flat-playlist",
                    "--playlist-end", "8" if is_streams_tab else "10",
                    "--dump-single-json",
                    tab_url,
                ]
                raw_json = _run_cmd(cmd, timeout=35)
                data = json.loads(raw_json)
                for ent in (data.get("entries") or []):
                    vid_id = str(ent.get("id", "")).strip()
                    title = str(ent.get("title", "")).strip()
                    if not vid_id or vid_id in blocked_ids or not title:
                        continue

                    live_st = str(ent.get("live_status", "")).lower()
                    is_live_now = bool(ent.get("is_live")) or live_st == "is_live"
                    mom_score = _score_stream_or_video_momentum(
                        ent, is_live_tab=is_live_now, topic_filter=topic_filter
                    )
                    if mom_score <= 0:
                        continue

                    if any(x["video_id"] == vid_id for x in pool):
                        continue

                    pool.append({
                        "video_id": vid_id,
                        "url": f"https://www.youtube.com/watch?v={vid_id}",
                        "title": title,
                        "duration": float(ent.get("duration") or 0),
                        "view_count": int(ent.get("view_count") or 0),
                        "concurrent_viewers": int(ent.get("concurrent_view_count") or 0),
                        "is_live": is_live_now,
                        "momentum_score": mom_score,
                        "creator_name": c_name,
                        "creator_handle": c_handle,
                        "channel_url": base_ch.rstrip("/"),
                    })
            except Exception:
                continue

    pool.sort(key=lambda x: x["momentum_score"], reverse=True)
    live_cnt = sum(1 for x in pool if x["is_live"])
    print(f"[ClipEngine] Momentum Scan -> {len(pool)} gaming candidates ({live_cnt} LIVE streams active).")
    for top_it in pool[:5]:
        tag = f"LIVE ({top_it['concurrent_viewers']} watching)" if top_it["is_live"] else f"{top_it['view_count']:,} views"
        print(f"   -> Score {top_it['momentum_score']} | [{top_it['creator_handle']}] {top_it['title'][:54]} | {tag}")
    return pool


def _parse_json3_transcript(json3_data):
    segments = []
    for ev in (json3_data or {}).get("events", []):
        t_start = float(ev.get("tStartMs", 0)) / 1000.0
        d_dur = float(ev.get("dDurationMs", 2000)) / 1000.0
        segs = ev.get("segs") or []
        txt = "".join(str(s.get("utf8", "")) for s in segs)
        txt = re.sub(r"\s+", " ", txt).strip()
        if txt and txt not in ("[Music]", "[Applause]", "[Laughter]"):
            segments.append({
                "start": round(t_start, 2),
                "end": round(t_start + max(0.5, d_dur), 2),
                "text": txt,
            })
    return segments


def _extract_video_intel_and_transcript(video_url, work_dir, cookie_path=None):
    last_err = None
    for use_cookies, player_client in _ytdlp_client_profiles(cookie_path):
        for old_sub in ("src_meta.en.json3", "src_meta.en-US.json3"):
            p = os.path.join(work_dir, old_sub)
            if os.path.exists(p):
                os.remove(p)

        info_cmd = _ytdlp_base_args(
            cookie_path=cookie_path,
            player_client=player_client,
            use_cookies=use_cookies,
        ) + [
            "--dump-single-json",
            "--write-auto-subs",
            "--write-subs",
            "--sub-langs", "en,en-US",
            "--sub-format", "json3",
            "--skip-download",
            "-o", os.path.join(work_dir, "src_meta"),
            video_url,
        ]
        try:
            raw = _run_cmd(info_cmd, timeout=55)
            info = json.loads(raw)
        except Exception as e:
            print(f"[ClipEngine] Profile (cookies={use_cookies}, client={player_client or 'default'}) failed: {str(e)[:250]}")
            last_err = e
            continue

        transcript = []
        for sub_ext in ("src_meta.en.json3", "src_meta.en-US.json3"):
            sub_file = os.path.join(work_dir, sub_ext)
            if os.path.exists(sub_file):
                try:
                    with open(sub_file, "r", encoding="utf-8") as f:
                        transcript = _parse_json3_transcript(json.load(f))
                    if transcript:
                        break
                except Exception:
                    pass

        print(f"[ClipEngine] Extracted via profile cookies={use_cookies}, client={player_client or 'default'}")
        return info, transcript, (use_cookies, player_client)

    raise RuntimeError(str(last_err or "Failed to extract video info"))


def _build_candidate_windows(duration, heatmap, transcript, target_len=74.0):
    """
    Builds candidate 60-to-84 second (1 to 1.5 minute) clip windows using:
    1) YouTube 'Most Replayed' engagement heatmap peaks
    2) Transcript reaction & excitement density
    """
    clip_len = max(float(CLIP_MIN_SEC), min(float(CLIP_MAX_SEC), float(target_len)))
    dur = float(duration or 0)
    if dur <= clip_len + 8.0:
        return [{"start": 0.0, "end": max(float(CLIP_MIN_SEC), dur - 1.0), "heatmap_score": 1.0, "snippet": ""}]

    safe_end_limit = max(clip_len + 5.0, dur - 10.0)
    windows = []

    if isinstance(heatmap, list) and heatmap:
        sorted_hm = sorted(heatmap, key=lambda x: float(x.get("value", 0)), reverse=True)
        for peak in sorted_hm[:10]:
            p_start = float(peak.get("start_time", 0))
            val = float(peak.get("value", 0))
            st = max(5.0, min(safe_end_limit - clip_len, p_start - 12.0))
            en = min(dur - 2.0, st + clip_len)
            if any(abs(w["start"] - st) < 35.0 for w in windows):
                continue
            windows.append({"start": round(st, 1), "end": round(en, 1), "heatmap_score": round(val, 3), "snippet": ""})

    if transcript:
        step = max(45.0, (safe_end_limit - 10.0) / 12.0)
        t = 10.0
        while t + clip_len <= safe_end_limit:
            en = t + clip_len
            lines = [s["text"] for s in transcript if s["end"] >= t and s["start"] <= en]
            joined = " ".join(lines)
            if len(joined) >= 90 and not any(abs(w["start"] - t) < 35.0 for w in windows):
                windows.append({"start": round(t, 1), "end": round(en, 1), "heatmap_score": 0.5, "snippet": joined[:750]})
            t += step

    for w in windows:
        if not w["snippet"] and transcript:
            lines = [s["text"] for s in transcript if s["end"] >= w["start"] and s["start"] <= w["end"]]
            w["snippet"] = " ".join(lines)[:750]

    if not windows:
        st = min(45.0, max(0.0, dur * 0.25))
        windows.append({"start": round(st, 1), "end": round(min(dur - 1.0, st + clip_len), 1), "heatmap_score": 0.5, "snippet": ""})

    return windows[:8]


def _gemini_rate_and_select_clip(video_meta, windows):
    """
    Gemini evaluates live stream stats, view momentum, Most Replayed score, and transcript
    to rate each 1-to-1.5 minute window (1-100) and pick the highest-engagement reaction clip.
    """
    creator_name = video_meta["creator_name"]
    creator_handle = video_meta["creator_handle"]
    orig_title = video_meta["title"]
    views = video_meta.get("view_count", 0)
    likes = video_meta.get("like_count", 0)
    is_live = video_meta.get("is_live", False)

    fallback_win = max(windows, key=lambda x: x.get("heatmap_score", 0))
    fallback_result = {
        "chosen_start": fallback_win["start"],
        "chosen_end": fallback_win["end"],
        "rating_score": 86,
        "detected_game": "GTA 6" if "gta" in orig_title.lower() else "TRENDING GAME",
        "hook_banner": f"{creator_name.upper()} INSANE REACTION",
        "title": f"{creator_name}'s Wildest Gaming Moment Caught Live! #Shorts",
        "description": f"Watch {creator_name} ({creator_handle}) deliver an epic gaming moment from {orig_title}.",
        "tags": ["gta 6", "gaming clips", "streamer reaction", creator_name.lower(), "gaming shorts"],
        "pinned_comment": f"W or L moment from {creator_handle}? Comment 1 for W or 2 for L! 👇",
        "thumbnail_headline": "INSANE CLIP",
    }

    if not GEMINI_API_KEY:
        return fallback_result

    prompt = f"""You are the Head Viral Gaming Shorts Producer for '{CHANNEL_NAME}'.
We are cutting ONE standalone 60-to-84 second (1 to 1.5 minute) YouTube Short from an approved creator's stream/video (keeping the creator's original voice — ZERO AI voiceover).

CREATOR & STREAM SCORING DATA:
- Creator: {creator_name} ({creator_handle})
- Source Title: {orig_title}
- Live Status: {'LIVE STREAMING NOW' if is_live else 'Recent High-Momentum Stream/Video'}
- Momentum Score: {video_meta.get('momentum_score', 0)} | Views: {views:,} | Likes: {likes:,}

CANDIDATE 1 TO 1.5 MINUTE WINDOWS (with YouTube 'Most Replayed' Heatmap Score 0-1 & Transcript):
{json.dumps(windows, indent=2)}

Task:
1. Score each window from 1 to 100 based on viral hook strength, emotional/funny reaction, and standalone clarity.
2. Pick the SINGLE HIGHEST-SCORED window (`chosen_start` and `chosen_end` strictly between {int(CLIP_MIN_SEC)} and {int(CLIP_MAX_SEC)} seconds).
3. Identify the game (`detected_game`, e.g., "GTA 6", "VALORANT", "MINECRAFT", "ELDEN RING", or "GAMING").
4. Write:
   - `hook_banner`: 3-5 punchy uppercase words for the top banner (e.g. "ASMONGOLD SHOCKED BY GTA 6").
   - `title`: High-CTR YouTube Shorts title under 90 chars ending with `#Shorts`.
   - `description`: Engaging 2-sentence summary mentioning {creator_handle} naturally (our system also appends the full Shoutout & Credit block below it).
   - `tags`: 14 clean US gaming search tags.
   - `pinned_comment`: Engaging 1-vs-2 viewer poll question.
   - `thumbnail_headline`: 2-3 bold uppercase power words for the thumbnail.

Return ONLY valid JSON:
{{
  "chosen_start": 120.0,
  "chosen_end": 195.0,
  "rating_score": 95,
  "detected_game": "GTA 6",
  "hook_banner": "string",
  "title": "string",
  "description": "string",
  "tags": ["gta 6", "gaming"],
  "pinned_comment": "string",
  "thumbnail_headline": "NO WAY"
}}"""

    for model in CLIP_MODELS:
        try:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={GEMINI_API_KEY}"
            resp = requests.post(
                url,
                json={
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"temperature": 0.35, "responseMimeType": "application/json"},
                },
                timeout=30,
            )
            if resp.status_code != 200:
                continue
            raw = (
                resp.json()
                .get("candidates", [{}])[0]
                .get("content", {})
                .get("parts", [{}])[0]
                .get("text", "")
                .strip()
            )
            raw = re.sub(r"^```(?:json)?\s*", "", raw, flags=re.IGNORECASE)
            raw = re.sub(r"\s*```$", "", raw)
            data = json.loads(raw)
            st = float(data.get("chosen_start", fallback_win["start"]))
            en = float(data.get("chosen_end", fallback_win["end"]))
            span = en - st
            if span < CLIP_MIN_SEC or span > CLIP_MAX_SEC:
                en = st + 74.0
            data["chosen_start"] = round(st, 1)
            data["chosen_end"] = round(en, 1)
            title = str(data.get("title", fallback_result["title"])).strip()[:98]
            if "#shorts" not in title.lower():
                title = (title[:88] + " #Shorts").strip()
            data["title"] = title
            print(
                f"[ClipEngine] Gemini ({model}) rated {data.get('detected_game', 'GAME')} clip "
                f"{data.get('rating_score', 92)}/100 -> [{data['chosen_start']}s - {data['chosen_end']}s] "
                f"({round(data['chosen_end'] - data['chosen_start'], 1)}s)"
            )
            return data
        except Exception:
            continue

    return fallback_result


def _write_creator_clip_captions_ass(transcript, start_sec, end_sec, ass_path):
    """Creates bold, pop-style ASS captions from the creator's real spoken words."""
    header = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: CreatorCap,DejaVu Sans,68,&H00FFFFFF,&H0000D7FF,&H00080A0E,&H90000000,-1,0,0,0,100,100,0,0,1,6,2,2,60,60,360,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    def _fmt(t):
        t = max(0.0, float(t))
        h = int(t // 3600)
        m = int((t % 3600) // 60)
        s = int(t % 60)
        cs = min(99, int(round((t - int(t)) * 100)))
        return f"{h}:{m:02d}:{s:02d}.{cs:02d}"

    lines = [header]
    for seg in (transcript or []):
        if seg["end"] <= start_sec or seg["start"] >= end_sec:
            continue
        rel_s = max(0.0, seg["start"] - start_sec)
        rel_e = min(end_sec - start_sec, seg["end"] - start_sec)
        if rel_e - rel_s < 0.25:
            continue
        words = [w for w in seg["text"].replace("{", "").replace("}", "").split() if w]
        if not words:
            continue
        chunks = [words[i:i + 4] for i in range(0, len(words), 4)]
        step = (rel_e - rel_s) / len(chunks)
        for idx, ch in enumerate(chunks):
            c0 = rel_s + idx * step
            c1 = rel_s + (idx + 1) * step
            txt = " ".join(ch).upper()
            lines.append(f"Dialogue: 0,{_fmt(c0)},{_fmt(c1)},CreatorCap,,0,0,0,,{txt}\n")

    with open(ass_path, "w", encoding="utf-8") as f:
        f.writelines(lines)


def _find_font(size):
    for sys_f in (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    ):
        if os.path.exists(sys_f):
            try:
                return ImageFont.truetype(sys_f, size)
            except Exception:
                pass
    return ImageFont.load_default()


def _create_clip_frame_overlay_png(out_png, hook_banner, creator_handle, game_badge="GAMING SPOTLIGHT"):
    """Creates 1080x1920 vertical frame overlay with dynamic game badge, hook header, and creator shoutout badge."""
    w, h = 1080, 1920
    canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)
    cx = w // 2

    gold = (250, 204, 21, 255)
    cyan = (34, 211, 238, 255)
    dark_card = (10, 14, 22, 235)
    white = (248, 250, 252, 255)

    draw.rounded_rectangle([54, 110, w - 54, 295], radius=24, fill=dark_card, outline=gold, width=3)
    badge = str(game_badge or "GAMING SPOTLIGHT").upper()[:22]
    f_tag = _find_font(22)
    t_w = draw.textlength(badge, font=f_tag)
    pill_half = max(170, int(t_w // 2) + 28)
    draw.rounded_rectangle([cx - pill_half, 88, cx + pill_half, 130], radius=12, fill=gold)
    draw.text((cx - t_w / 2, 96), badge, fill=(10, 12, 16, 255), font=f_tag)

    banner = str(hook_banner or "VIRAL GAMING MOMENT").upper()[:34]
    f_head = _find_font(42)
    b_w = draw.textlength(banner, font=f_head)
    if b_w > w - 150:
        f_head = _find_font(34)
        b_w = draw.textlength(banner, font=f_head)
    draw.text((cx - b_w / 2, 178), banner, fill=white, font=f_head)

    cred_lbl = f"CREDIT: {creator_handle}".upper()[:32]
    f_cred = _find_font(24)
    c_w = draw.textlength(cred_lbl, font=f_cred)
    pill_w = int(c_w) + 48
    draw.rounded_rectangle(
        [cx - pill_w // 2, 1290, cx + pill_w // 2, 1340],
        radius=14,
        fill=(10, 14, 22, 225),
        outline=cyan,
        width=2,
    )
    draw.text((cx - c_w / 2, 1301), cred_lbl, fill=cyan, font=f_cred)

    canvas.save(out_png, "PNG")
    return out_png


def _create_subscribe_outro_clip(work_dir, out_mp4):
    """Generates the 3.8-second end card with Subscribe, Like & Share CTA at the end of the clip."""
    w, h = 1080, 1920
    outro_png = os.path.join(work_dir, "clip_outro_card.png")
    canvas = Image.new("RGB", (w, h), (10, 13, 22))
    draw = ImageDraw.Draw(canvas)
    cx = w // 2

    gold = (250, 204, 21)
    yt_red = (235, 32, 48)
    white = (248, 250, 252)
    muted = (185, 196, 214)

    draw.rounded_rectangle([64, 480, w - 64, 1360], radius=34, fill=(15, 20, 32), outline=gold, width=4)
    draw.rounded_rectangle([64, 480, w - 64, 496], radius=8, fill=gold)

    def _center(y, txt, sz, col):
        f = _find_font(sz)
        tw = draw.textlength(txt, font=f)
        draw.text((cx - tw / 2, y), txt, fill=col, font=f)

    _center(560, "ENJOYED THIS CLIP?", 54, white)
    _center(645, (CHANNEL_NAME or "QUICK SHIFT CREATIVE").upper(), 34, gold)

    pills = [
        ("LIKE THIS SHORT", (26, 35, 52), white, gold),
        ("SHARE WITH FRIENDS", (26, 35, 52), white, gold),
        ("SUBSCRIBE NOW", yt_red, white, (255, 160, 170)),
    ]
    py = 760
    for lbl, p_bg, p_fg, p_out in pills:
        draw.rounded_rectangle([170, py, w - 170, py + 96], radius=22, fill=p_bg, outline=p_out, width=3)
        _center(py + 30, lbl, 32, p_fg)
        py += 132

    _center(1220, "Thank you for watching!", 30, muted)
    canvas.save(outro_png, "PNG")

    raw_outro_mp3 = os.path.join(work_dir, "outro_cta_raw.mp3")
    outro_text = random.choice(CLIP_OUTRO_LINES)

    async def _gen_cta():
        comm = edge_tts.Communicate(outro_text, voice="en-US-AndrewNeural", rate="+4%")
        await comm.save(raw_outro_mp3)

    try:
        asyncio.run(_gen_cta())
    except Exception:
        from gtts import gTTS
        gTTS(text=outro_text, lang="en", tld="us").save(raw_outro_mp3)

    cta_dur = max(3.4, min(5.0, _probe_duration(raw_outro_mp3) + 0.45))
    _run_cmd([
        "ffmpeg", "-y",
        "-loop", "1", "-t", f"{cta_dur:.2f}", "-i", outro_png,
        "-i", raw_outro_mp3,
        "-filter_complex",
        f"[0:v]scale={w}:{h},fps=30,setsar=1,fade=t=in:st=0:d=0.25[v];"
        f"[1:a]aresample=44100,aformat=sample_fmts=fltp:channel_layouts=stereo,apad=pad_dur=0.5[a]",
        "-map", "[v]", "-map", "[a]",
        "-t", f"{cta_dur:.2f}",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k",
        out_mp4,
    ], timeout=60)
    return out_mp4


def _build_creator_shoutout_description(ai_desc, chosen_meta, detected_game):
    """Builds YouTube description with clear shoutout, clickable @mention, channel URL & full video link."""
    c_name = chosen_meta["creator_name"]
    c_handle = _normalize_handle(chosen_meta.get("creator_handle", ""), c_name)
    c_url = chosen_meta.get("channel_url") or f"https://www.youtube.com/{c_handle}"
    src_url = chosen_meta["url"]
    game_tag = re.sub(r"[^a-zA-Z0-9]", "", detected_game) or "Gaming"

    shoutout_block = (
        "========================================\n"
        f"🔥 HUGE SHOUTOUT & CREDIT TO {c_name} ({c_handle})!\n"
        f"👉 Go subscribe & show love to {c_handle}: {c_url}\n"
        f"🎬 Watch the Full Original Video / Stream: {src_url}\n"
        "========================================\n"
        f"All gameplay & reaction credit goes to {c_name} ({c_handle}).\n"
        f"Clip selected, captioned & edited for {CHANNEL_NAME}."
    )

    clean_summary = str(ai_desc or chosen_meta["title"]).strip()
    if c_handle.lower() not in clean_summary.lower():
        clean_summary = f"Shoutout to {c_handle}! {clean_summary}"

    return (
        f"{clean_summary}\n\n"
        f"{shoutout_block}\n\n"
        f"#Shorts #{game_tag} #GTA6 #GamingClips #QuickShiftCreative"
    )


def run_gaming_creator_clip_pipeline(youtube, work_dir, output_dir, topic_filter=""):
    """
    End-to-End Gaming & GTA 6 Creator Clip Pipeline (3 Shorts/Day):
    1. Scans whitelisted creators' LIVE STREAMS + highest-view recent videos using Momentum Scoring.
    2. Rates candidate 1 to 1.5 minute (60-84s) windows via Heatmap + Gemini 1-100 Engagement AI.
    3. Cuts & edits the #1 clip into 9:16 keeping creator's original voice (NO AI voiceover).
    4. Appends Like/Share/Subscribe outro + uploads with full creator shoutout & @mention.
    """
    os.makedirs(work_dir, exist_ok=True)
    os.makedirs(output_dir, exist_ok=True)

    cookie_path = _setup_ytdlp_cookies(work_dir)
    candidates = _discover_trending_gaming_streams_and_videos(
        cookie_path=cookie_path,
        topic_filter=topic_filter,
    )
    if not candidates:
        raise RuntimeError(
            "No new gaming streams/videos found across whitelisted creators. "
            "Add more creator handles to CLIP_CREATORS_WHITELIST in config.py."
        )

    selected_clip_mp4 = None
    chosen_meta = None
    ai_plan = None
    transcript = []

    for cand in candidates[:5]:
        try:
            mode_lbl = "LIVE STREAM" if cand["is_live"] else "TOP VIDEO"
            print(f"[ClipEngine] Evaluating {mode_lbl} (Score {cand['momentum_score']}): '{cand['title'][:58]}' ({cand['creator_handle']})...")
            info, transcript, (win_cookies, win_client) = _extract_video_intel_and_transcript(
                cand["url"], work_dir, cookie_path=cookie_path
            )

            cand["view_count"] = int(info.get("view_count") or cand.get("view_count") or 0)
            cand["like_count"] = int(info.get("like_count") or 0)
            is_live_stream = bool(info.get("is_live")) or cand["is_live"]
            cand["is_live"] = is_live_stream
            dur = float(info.get("duration") or cand.get("duration") or 0)
            heatmap = info.get("heatmap") or []

            raw_cut = os.path.join(work_dir, "raw_creator_cut.mp4")
            if os.path.exists(raw_cut):
                os.remove(raw_cut)

            if is_live_stream:
                live_win = [{"start": 0.0, "end": 74.0, "heatmap_score": 1.0, "snippet": f"LIVE STREAM: {cand['title']}"}]
                ai_plan = _gemini_rate_and_select_clip(cand, live_win)
                dl_extra = [
                    "-f", "bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best",
                    "--merge-output-format", "mp4",
                    "--download-sections", "*-90--15",
                    "-o", raw_cut,
                    cand["url"],
                ]
            else:
                windows = _build_candidate_windows(dur, heatmap, transcript, target_len=74.0)
                ai_plan = _gemini_rate_and_select_clip(cand, windows)
                st = ai_plan["chosen_start"]
                en = ai_plan["chosen_end"]
                dl_extra = [
                    "-f", "bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best",
                    "--merge-output-format", "mp4",
                    "--download-sections", f"*{st}-{en}",
                    "--force-keyframes-at-cuts",
                    "-o", raw_cut,
                    cand["url"],
                ]

            dl_profiles = [(win_cookies, win_client)] + [
                p for p in _ytdlp_client_profiles(cookie_path) if p != (win_cookies, win_client)
            ]
            dl_err = None
            for use_c, p_cli in dl_profiles:
                try:
                    if os.path.exists(raw_cut):
                        os.remove(raw_cut)
                    dl_cmd = _ytdlp_base_args(
                        cookie_path=cookie_path,
                        player_client=p_cli,
                        use_cookies=use_c,
                    ) + dl_extra
                    _run_cmd(dl_cmd, timeout=160)
                    if os.path.exists(raw_cut) and os.path.getsize(raw_cut) > 100000:
                        dl_err = None
                        break
                except Exception as e:
                    dl_err = e
                    continue

            if dl_err is not None:
                raise dl_err

            if os.path.exists(raw_cut) and os.path.getsize(raw_cut) > 100000:
                selected_clip_mp4 = raw_cut
                chosen_meta = cand
                break
        except Exception as e:
            print(f"[ClipEngine] Candidate skipped ({cand['title'][:45]}): {e}")
            continue

    if not selected_clip_mp4 or not chosen_meta or not ai_plan:
        raise RuntimeError(
            "Unable to slice gaming clip from YouTube on this runner IP. "
            "Tip: Add YT_DLP_COOKIES_B64 in GitHub Secrets for 100% reliable stream/video downloads."
        )

    clip_dur = _probe_duration(selected_clip_mp4)
    if clip_dur > float(CLIP_MAX_SEC):
        trimmed_cut = os.path.join(work_dir, "trimmed_creator_cut.mp4")
        _run_cmd([
            "ffmpeg", "-y", "-i", selected_clip_mp4,
            "-t", f"{float(CLIP_MAX_SEC):.2f}",
            "-c", "copy",
            trimmed_cut,
        ], timeout=45)
        selected_clip_mp4 = trimmed_cut
        clip_dur = _probe_duration(selected_clip_mp4)

    st = ai_plan["chosen_start"]
    en = st + clip_dur
    detected_game = str(ai_plan.get("detected_game", "GAMING")).upper().strip()[:20]

    peak_frame_jpg = os.path.join(work_dir, "clip_peak_frame.jpg")
    _run_cmd([
        "ffmpeg", "-y",
        "-ss", f"{min(clip_dur * 0.45, max(1.0, clip_dur - 1.5)):.2f}",
        "-i", selected_clip_mp4,
        "-frames:v", "1", "-q:v", "2",
        peak_frame_jpg,
    ], timeout=30)

    ass_path = os.path.join(work_dir, "creator_captions.ass")
    _write_creator_clip_captions_ass(transcript, st, en, ass_path)

    overlay_png = os.path.join(work_dir, "clip_overlay.png")
    _create_clip_frame_overlay_png(
        overlay_png,
        hook_banner=ai_plan.get("hook_banner", "VIRAL GAMING MOMENT"),
        creator_handle=chosen_meta["creator_handle"],
        game_badge=f"{detected_game} SPOTLIGHT",
    )

    escaped_ass = os.path.abspath(ass_path).replace("\\", "/").replace(":", "\\:")
    edited_body_mp4 = os.path.join(work_dir, "edited_clip_body.mp4")

    filter_complex = (
        "[0:v]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,"
        "boxblur=24:4,eq=brightness=-0.12:saturation=1.15[bg];"
        "[0:v]scale=1040:-2:force_original_aspect_ratio=decrease[fg];"
        "[bg][fg]overlay=(W-w)/2:(H-h)/2[comp];"
        "[comp][1:v]overlay=0:0[ov];"
        f"[ov]ass='{escaped_ass}',fps=30,setsar=1[vout];"
        "[0:a]aresample=44100,aformat=sample_fmts=fltp:channel_layouts=stereo,"
        "loudnorm=I=-15:TP=-1.5:LRA=11[aout]"
    )

    _run_cmd([
        "ffmpeg", "-y",
        "-i", selected_clip_mp4,
        "-loop", "1", "-t", f"{clip_dur:.2f}", "-i", overlay_png,
        "-filter_complex", filter_complex,
        "-map", "[vout]", "-map", "[aout]",
        "-t", f"{clip_dur:.2f}",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k",
        edited_body_mp4,
    ], timeout=180)

    outro_mp4 = _create_subscribe_outro_clip(work_dir, os.path.join(work_dir, "clip_outro.mp4"))
    final_video_path = os.path.join(output_dir, "final_video.mp4")

    _run_cmd([
        "ffmpeg", "-y",
        "-i", edited_body_mp4,
        "-i", outro_mp4,
        "-filter_complex", "[0:v][0:a][1:v][1:a]concat=n=2:v=1:a=1[v][a]",
        "-map", "[v]", "-map", "[a]",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k",
        final_video_path,
    ], timeout=140)

    thumb_cfg = pick_thumbnail_experiment_config(topic_text=ai_plan["title"], category="gaming")
    thumbnail_path = os.path.join(output_dir, "thumbnail.jpg")
    create_thumbnail(
        bg_image_path=peak_frame_jpg if os.path.exists(peak_frame_jpg) else "",
        headline=ai_plan.get("thumbnail_headline", "INSANE CLIP"),
        output_path=thumbnail_path,
        bulletin_badge=detected_game,
        font_name=thumb_cfg["font"],
        layout=thumb_cfg["layout"],
        accent=thumb_cfg["accent"],
        topic_prompt="",
        gemini_api_key=GEMINI_API_KEY,
    )

    full_desc = _build_creator_shoutout_description(
        ai_desc=ai_plan.get("description", ""),
        chosen_meta=chosen_meta,
        detected_game=detected_game,
    )

    privacy = os.getenv("PRIVACY_STATUS", "unlisted").strip().lower()
    lead_mins = int(os.getenv("SCHEDULE_LEAD_MINUTES", "30") or "30")
    publish_at_iso, sched_hour_et, sched_date_key = None, None, None

    if privacy == "public":
        publish_at_iso, sched_summary, sched_hour_et, sched_date_key = pick_smart_publish_time(
            video_format="shorts",
            min_lead_minutes=max(30, lead_mins),
        )
        print(f"[SmartSchedule] {sched_summary}")

    video_id = upload_video_with_thumbnail(
        video_path=final_video_path,
        thumbnail_path=thumbnail_path,
        title=ai_plan["title"],
        description=full_desc,
        tags=ai_plan.get("tags", ["gta 6", "gaming clips", "gaming shorts"]),
        category="gaming",
        publish_at_iso=publish_at_iso,
        credit_footer="",
        pinned_comment="",
    )

    if privacy == "public":
        record_thumbnail_experiment(video_id=video_id, thumb_cfg=thumb_cfg, topic=ai_plan["title"], is_shorts=True)
    if privacy != "private" and not publish_at_iso:
        post_engagement_comment(youtube, video_id, ai_plan.get("pinned_comment", ""))
    if publish_at_iso and sched_hour_et is not None and sched_date_key:
        record_scheduled_slot("shorts", sched_hour_et, sched_date_key, publish_at_iso)

    save_history(
        topic=chosen_meta["title"],
        title=ai_plan["title"],
        video_id=video_id,
        category="gaming",
        slot="gaming_clip_short",
        extra={
            "source_video_id": chosen_meta["video_id"],
            "creator_handle": chosen_meta["creator_handle"],
            "detected_game": detected_game,
            "was_live": bool(chosen_meta["is_live"]),
            "momentum_score": chosen_meta.get("momentum_score", 0),
            "clip_duration_sec": round(clip_dur, 1),
            "clip_rating": ai_plan.get("rating_score", 90),
        },
    )

    return video_id, ai_plan["title"]


# Backward-compatible alias
def run_gta6_creator_clip_pipeline(youtube, work_dir, output_dir):
    return run_gaming_creator_clip_pipeline(youtube, work_dir, output_dir)
