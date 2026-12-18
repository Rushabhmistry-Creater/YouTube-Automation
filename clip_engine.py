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
        d
