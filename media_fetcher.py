import glob
import os
import random
import re
import subprocess
import urllib.parse
import requests
from bs4 import BeautifulSoup
from PIL import Image

import config
from config import PIXABAY_API_KEY

PEXELS_API_KEY = os.getenv("PEXELS_API_KEY", "").strip()
FREESOUND_API_KEY = os.getenv("FREESOUND_API_KEY", "").strip()
UNSPLASH_ACCESS_KEY = os.getenv("UNSPLASH_ACCESS_KEY", "").strip()
YOUTUBE_API_KEY = getattr(config, "YOUTUBE_API_KEY", os.getenv("YOUTUBE_API_KEY", "")).strip()
APPROVED_GAMING_CREATORS = getattr(config, "APPROVED_GAMING_CREATORS", [])
GAMING_SUBREDDITS = getattr(config, "GAMING_SUBREDDITS", ["GTA6", "GTA", "gaming", "pcgaming", "PS5"])
AUTO_CREDIT_FOOTER = getattr(
    config,
    "AUTO_CREDIT_FOOTER",
    "\n----------------------------------------\n"
    "🎮 Gameplay / Reaction Credit: {creator_name} ({creator_handle})\n"
    "🔗 Original Source: {source_url}\n"
    "Commentary, editing, and analysis by {channel_name}.\n"
    "----------------------------------------\n",
)

USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
REDDIT_USER_AGENT = "QuickShiftCreativeMediaBot/3.0 (US Gaming & Tech Editorial)"
WIKI_USER_AGENT = "QuickShiftCreativeBot/3.0 (https://github.com/quickshiftcreative; editorial-media)"

GAMEPLAY_BANK_DIR = "gameplay_bank"
_REDDIT_VIDEO_CACHE = {}

STOP_VISUAL_WORDS = {
    "a", "an", "the", "with", "over", "in", "on", "of", "and", "or", "for", "to", "at", "by",
    "from", "into", "about", "appearing", "centered", "screen", "text", "bold", "snippet",
    "capture", "message", "icon", "photo", "photos", "side", "wearing", "holding", "during",
    "background", "showing", "made", "single", "headline", "error", "warning", "scene", "clip",
    "video", "footage", "shot", "demonstrating", "close", "view", "very", "high",
}

GAMING_QUERY_HINTS = {
    "gta", "rockstar", "vice city", "gameplay", "gamer", "gaming", "ps5", "xbox",
    "nintendo", "valorant", "minecraft", "cyberpunk", "fortnite", "steam", "esports",
    "controller", "console", "open world", "trailer",
}


def _extract_core_keywords(query, max_words=4):
    clean = re.sub(r"['\"].*?['\"]", " ", str(query or ""))
    clean = re.sub(r"[^a-zA-Z0-9\s]", " ", clean)
    words = [w.lower() for w in clean.split() if len(w) > 2 and w.lower() not in STOP_VISUAL_WORDS]
    if not words:
        words = [w.lower() for w in clean.split() if len(w) > 2]
    return words[:max_words] or ["technology"]


def _simplify_stock_query(query, max_words=3):
    return " ".join(_extract_core_keywords(query, max_words=max_words))


def _score_text_relevance(target_keywords, candidate_text):
    """Scores how closely a stock clip's tags/URL match the exact spoken visual concept."""
    cand_low = str(candidate_text or "").lower()
    if not target_keywords or not cand_low:
        return 0.0
    hits = 0.0
    for idx, kw in enumerate(target_keywords):
        weight = 1.6 if idx == 0 else (1.2 if idx == 1 else 0.9)
        if re.search(rf"\b{re.escape(kw)}", cand_low):
            hits += weight
        elif len(kw) >= 5 and kw[:5] in cand_low:
            hits += weight * 0.6
    return hits


def _is_gaming_context(query="", alt_query=""):
    active_slot = os.getenv("RESOLVED_VIDEO_SLOT", os.getenv("VIDEO_SLOT", "")).strip().lower()
    if active_slot in ("gta6_short", "trending_game_short"):
        return True
    combined = f"{query} {alt_query}".lower()
    return any(h in combined for h in GAMING_QUERY_HINTS)


def _download_file(url, dest_path, timeout=20, min_bytes=1024, user_agent=USER_AGENT):
    resp = requests.get(url, headers={"User-Agent": user_agent}, timeout=timeout, stream=True)
    resp.raise_for_status()
    with open(dest_path, "wb") as f:
        for chunk in resp.iter_content(chunk_size=65536):
            if chunk:
                f.write(chunk)
    return os.path.exists(dest_path) and os.path.getsize(dest_path) > min_bytes


def _is_valid_raster_image(path, min_w=320, min_h=200):
    try:
        with Image.open(path) as im:
            im.load()
            return im.width >= min_w and im.height >= min_h
    except Exception:
        return False


def _probe_video_duration(mp4_path):
    try:
        out = subprocess.check_output(
            [
                "ffprobe", "-v", "error",
                "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1",
                mp4_path,
            ],
            text=True,
            timeout=10,
        ).strip()
        return float(out)
    except Exception:
        return 0.0


# ==============================================================================
# 1. GTA 6 / GAMING GAMEPLAY & WHITELISTED CREATOR ATTRIBUTION HELPERS
# ==============================================================================
def _slice_from_local_gameplay_bank(out_mp4, used_urls=None, clip_sec=8.0):
    """Slices a random silent subclip from local gameplay_bank/*.mp4 if available."""
    if not os.path.isdir(GAMEPLAY_BANK_DIR):
        return None
    bank_files = sorted(glob.glob(os.path.join(GAMEPLAY_BANK_DIR, "*.mp4")))
    if not bank_files:
        return None

    random.shuffle(bank_files)
    for src_file in bank_files:
        dur = _probe_video_duration(src_file)
        if dur < 4.0:
            continue
        max_start = max(0.0, dur - clip_sec - 0.5)
        start_at = round(random.uniform(0.0, max_start), 2)
        tag = f"local_bank:{os.path.basename(src_file)}@{int(start_at)}"
        if used_urls is not None and tag in used_urls:
            continue
        try:
            subprocess.run(
                [
                    "ffmpeg", "-y",
                    "-ss", f"{start_at:.2f}",
                    "-i", src_file,
                    "-t", f"{clip_sec:.2f}",
                    "-an",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
                    "-pix_fmt", "yuv420p",
                    out_mp4,
                ],
                capture_output=True,
                check=True,
                timeout=25,
            )
            if os.path.exists(out_mp4) and os.path.getsize(out_mp4) > 35000:
                if used_urls is not None:
                    used_urls.add(tag)
                print(f"[GameplayBank] Sliced {clip_sec:.0f}s clip from {os.path.basename(src_file)} @{start_at:.1f}s")
                return out_mp4
        except Exception:
            continue
    return None


def _fetch_reddit_gaming_pool(subreddits):
    key = ",".join(subreddits)
    if key in _REDDIT_VIDEO_CACHE:
        return _REDDIT_VIDEO_CACHE[key]

    pool = []
    for sub in subreddits:
        try:
            url = f"https://www.reddit.com/r/{sub}/hot.json?limit=20"
            r = requests.get(url, headers={"User-Agent": REDDIT_USER_AGENT}, timeout=12)
            if r.status_code != 200:
                continue
            for child in r.json().get("data", {}).get("children", []):
                d = child.get("data", {})
                if d.get("over_18") or d.get("stickied"):
                    continue
                media = d.get("secure_media") or d.get("media") or {}
                rv = media.get("reddit_video") or {}
                fb_url = rv.get("fallback_url", "")
                dur = int(rv.get("duration") or 0)
                if fb_url and 3 <= dur <= 90:
                    pool.append({
                        "url": fb_url,
                        "title": str(d.get("title", "")),
                        "author": str(d.get("author", "")),
                        "permalink": f"https://www.reddit.com{d.get('permalink', '')}",
                        "subreddit": sub,
                        "duration": dur,
                    })
        except Exception:
            continue

    _REDDIT_VIDEO_CACHE[key] = pool
    return pool


def fetch_gaming_gameplay_clip(query, out_mp4, used_urls=None, is_shorts=False):
    """
    Fetches real GTA 6 / Gaming gameplay footage from:
    1) Local gameplay_bank/ folder (if user uploaded raw gameplay clips)
    2) Public Reddit gaming communities (r/GTA6, r/GTA, r/gaming, r/pcgaming, r/PS5)
    """
    os.makedirs(os.path.dirname(out_mp4), exist_ok=True)
    if used_urls is None:
        used_urls = set()

    # 1. Try local gameplay bank first (fastest, zero network blocks)
    local_hit = _slice_from_local_gameplay_bank(out_mp4, used_urls=used_urls, clip_sec=7.5 if is_shorts else 9.0)
    if local_hit:
        return local_hit

    # 2. Try Reddit gaming MP4 streams (v.redd.it fallback_url is clean silent MP4)
    active_slot = os.getenv("RESOLVED_VIDEO_SLOT", os.getenv("VIDEO_SLOT", "")).strip().lower()
    is_gta = "gta" in f"{query} {active_slot}".lower()
    subs = ["GTA6", "GTA", "gaming"] if is_gta else GAMING_SUBREDDITS

    pool = _fetch_reddit_gaming_pool(subs)
    if not pool:
        return None

    kws = _extract_core_keywords(query, max_words=3)
    scored = []
    for item in pool:
        if item["url"] in used_urls:
            continue
        rel = _score_text_relevance(kws, item["title"])
        if is_gta and item["subreddit"] in ("GTA6", "GTA"):
            rel += 1.0
        scored.append((rel + random.uniform(0.0, 0.35), item))

    scored.sort(key=lambda x: x[0], reverse=True)
    raw_tmp = out_mp4 + ".raw.mp4"

    for _, item in scored[:5]:
        try:
            if _download_file(item["url"], raw_tmp, timeout=20, min_bytes=40000, user_agent=REDDIT_USER_AGENT):
                # Trim to 8s max and ensure standard H.264 yuv420p silent MP4
                subprocess.run(
                    [
                        "ffmpeg", "-y",
                        "-i", raw_tmp,
                        "-t", "8.0",
                        "-an",
                        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
                        "-pix_fmt", "yuv420p",
                        out_mp4,
                    ],
                    capture_output=True,
                    check=True,
                    timeout=25,
                )
                if os.path.exists(raw_tmp):
                    os.remove(raw_tmp)
                if os.path.exists(out_mp4) and os.path.getsize(out_mp4) > 35000:
                    used_urls.add(item["url"])
                    print(f"[GameplayMatch] r/{item['subreddit']}: {item['title'][:55]}")
                    return out_mp4
        except Exception:
            if os.path.exists(raw_tmp):
                try:
                    os.remove(raw_tmp)
                except Exception:
                    pass
            continue

    return None


def resolve_creator_attribution(blueprint, slot=""):
    """
    Resolves whitelisted gaming creator details (name, @handle, source_url) and returns
    formatted credit footer text for YouTube description attribution.
    """
    ci = (blueprint or {}).get("credit_info") or {}
    c_name = str(ci.get("creator_name", "")).strip()
    c_handle = str(ci.get("creator_handle", "")).strip()
    src_url = str(ci.get("source_url", "")).strip()

    # Match against APPROVED_GAMING_CREATORS if partial info was provided
    matched_creator = None
    if APPROVED_GAMING_CREATORS:
        search_blob = f"{c_name} {c_handle} {(blueprint or {}).get('title', '')}".lower()
        for cr in APPROVED_GAMING_CREATORS:
            if cr.get("name", "").lower() in search_blob or cr.get("handle", "").lower() in search_blob:
                matched_creator = cr
                break

        # For gaming slots, if YouTube Data API key is set and no creator matched yet, check latest approved upload
        if not matched_creator and slot in ("gta6_short", "trending_game_short") and YOUTUBE_API_KEY:
            pick = random.choice(APPROVED_GAMING_CREATORS)
            ch_id = pick.get("channel_id", "")
            if ch_id:
                try:
                    r = requests.get(
                        "https://www.googleapis.com/youtube/v3/search",
                        params={
                            "part": "snippet",
                            "channelId": ch_id,
                            "order": "date",
                            "type": "video",
                            "maxResults": 1,
                            "key": YOUTUBE_API_KEY,
                        },
                        timeout=8,
                    )
                    if r.status_code == 200:
                        items = r.json().get("items", [])
                        if items:
                            vid_id = items[0].get("id", {}).get("videoId", "")
                            if vid_id:
                                matched_creator = pick
                                if not src_url:
                                    src_url = f"https://www.youtube.com/watch?v={vid_id}"
                except Exception:
                    pass

    if matched_creator:
        c_name = c_name or matched_creator.get("name", "")
        c_handle = c_handle or matched_creator.get("handle", "")
        if not src_url:
            src_url = f"https://www.youtube.com/{c_handle}" if c_handle.startswith("@") else "https://www.youtube.com"

    if not c_name and not src_url:
        return ""

    return AUTO_CREDIT_FOOTER.format(
        creator_name=c_name or "Featured Gaming Creator",
        creator_handle=c_handle or "@YouTubeGaming",
        source_url=src_url or "https://www.youtube.com",
        channel_name=getattr(config, "CHANNEL_NAME", "Quick Shift Creative"),
    )


# ==============================================================================
# 2. WIKIMEDIA, FREESOUND, UNSPLASH, PEXELS & PIXABAY FETCHERS
# ==============================================================================
def fetch_wikimedia_entity_image(entity_name, out_path):
    if not entity_name:
        return None
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    clean_ent = re.sub(r"[^a-zA-Z0-9\s\-\.&]", " ", str(entity_name)).strip()
    if not clean_ent:
        return None

    headers = {"User-Agent": WIKI_USER_AGENT}
    candidate_urls = []

    try:
        slug = urllib.parse.quote(clean_ent.replace(" ", "_"))
        r = requests.get(f"https://en.wikipedia.org/api/rest_v1/page/summary/{slug}", headers=headers, timeout=8)
        if r.status_code == 200:
            data = r.json()
            for k in ("originalimage", "thumbnail"):
                src = (data.get(k) or {}).get("source", "")
                if src and not src.lower().endswith(".svg"):
                    candidate_urls.append(src)
    except Exception:
        pass

    if not candidate_urls:
        try:
            sr = requests.get(
                "https://en.wikipedia.org/w/api.php",
                params={
                    "action": "query",
                    "generator": "search",
                    "gsrsearch": clean_ent,
                    "gsrlimit": 3,
                    "prop": "pageimages",
                    "pithumbsize": 1200,
                    "format": "json",
                },
                headers=headers,
                timeout=8,
            )
            if sr.status_code == 200:
                pages = (sr.json().get("query") or {}).get("pages") or {}
                for pg in pages.values():
                    src = (pg.get("thumbnail") or {}).get("source", "")
                    if src and not src.lower().endswith(".svg"):
                        candidate_urls.append(src)
        except Exception:
            pass

    for u in candidate_urls[:3]:
        try:
            if _download_file(u, out_path, timeout=12, min_bytes=4096, user_agent=WIKI_USER_AGENT):
                if _is_valid_raster_image(out_path, min_w=320, min_h=200):
                    print(f"[WikiEntity] Real photo matched for '{clean_ent}'")
                    return out_path
        except Exception:
            pass

    if os.path.exists(out_path):
        try:
            os.remove(out_path)
        except Exception:
            pass
    return None


def fetch_freesound_sfx(query, out_mp3):
    if not FREESOUND_API_KEY:
        return None
    os.makedirs(os.path.dirname(out_mp3), exist_ok=True)
    try:
        r = requests.get(
            "https://freesound.org/apiv2/search/text/",
            params={
                "query": query,
                "filter": 'license:"Creative Commons 0" duration:[0.2 TO 3.5]',
                "fields": "id,name,previews",
                "sort": "rating_desc",
                "page_size": 8,
                "token": FREESOUND_API_KEY,
            },
            headers={"User-Agent": USER_AGENT},
            timeout=12,
        )
        if r.status_code != 200:
            return None
        results = r.json().get("results", [])
        if not results:
            return None
        random.shuffle(results)
        for item in results[:4]:
            previews = item.get("previews", {})
            mp3_url = previews.get("preview-hq-mp3") or previews.get("preview-lq-mp3")
            if mp3_url and _download_file(mp3_url, out_mp3, timeout=18, min_bytes=1024):
                print(f"[Freesound] CC0 SFX: {item.get('name', query)}")
                return out_mp3
    except Exception as e:
        print(f"[Freesound] SFX warning ({query}): {e}")
    return None


def fetch_freesound_music(query, out_mp3):
    if not FREESOUND_API_KEY:
        return None
    os.makedirs(os.path.dirname(out_mp3), exist_ok=True)
    search_queries = [
        (query or "ambient technology background").strip(),
        "ambient electronic background loop",
    ]
    for q in search_queries:
        try:
            r = requests.get(
                "https://freesound.org/apiv2/search/text/",
                params={
                    "query": q,
                    "filter": 'license:"Creative Commons 0" duration:[35 TO 240]',
                    "fields": "id,name,duration,previews",
                    "sort": "rating_desc",
                    "page_size": 10,
                    "token": FREESOUND_API_KEY,
                },
                headers={"User-Agent": USER_AGENT},
                timeout=15,
            )
            if r.status_code != 200:
                continue
            results = r.json().get("results", [])
            if not results:
                continue
            random.shuffle(results)
            for item in results[:5]:
                previews = item.get("previews", {})
                mp3_url = previews.get("preview-hq-mp3") or previews.get("preview-lq-mp3")
                if mp3_url and _download_file(mp3_url, out_mp3, timeout=30, min_bytes=40960):
                    dur_val = float(item.get("duration", 0))
                    print(f"[FreesoundMusic] Downloaded CC0 BGM: {item.get('name', q)} ({dur_val:.0f}s)")
                    return out_mp3
        except Exception as e:
            print(f"[FreesoundMusic] Warning ({q}): {e}")
    return None


def fetch_unsplash_photo(query, out_path, orientation="landscape", used_urls=None):
    if not UNSPLASH_ACCESS_KEY:
        return None
    if used_urls is None:
        used_urls = set()
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    kws = _extract_core_keywords(query, max_words=3)
    q = " ".join(kws)
    try:
        r = requests.get(
            "https://api.unsplash.com/search/photos",
            headers={
                "Authorization": f"Client-ID {UNSPLASH_ACCESS_KEY}",
                "Accept-Version": "v1",
                "User-Agent": USER_AGENT,
            },
            params={
                "query": q,
                "per_page": 12,
                "orientation": orientation,
                "content_filter": "high",
            },
            timeout=10,
        )
        if r.status_code == 200:
            ranked = []
            for item in r.json().get("results", []):
                urls = item.get("urls", {})
                u = urls.get("regular") or urls.get("full")
                if not u or u in used_urls:
                    continue
                desc_txt = f"{item.get('alt_description', '')} {item.get('description', '')}"
                sc = _score_text_relevance(kws, desc_txt)
                ranked.append((sc, u))
            ranked.sort(key=lambda x: x[0], reverse=True)
            for _, u in ranked[:4]:
                if _download_file(u, out_path, timeout=16) and _is_valid_raster_image(out_path, 360, 220):
                    used_urls.add(u)
                    return out_path
    except Exception as e:
        print(f"[Unsplash] Photo warning ({q}): {e}")
    return None


def fetch_stock_image(query, out_path, orientation="landscape", used_urls=None, alt_query=""):
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    queries_to_try = [q for q in (query, alt_query) if str(q or "").strip()] or ["technology"]

    for raw_q in queries_to_try:
        kws = _extract_core_keywords(raw_q, max_words=3)
        q = " ".join(kws)

        u_hit = fetch_unsplash_photo(q, out_path, orientation=orientation, used_urls=used_urls)
        if u_hit:
            return u_hit

        if PEXELS_API_KEY:
            try:
                r = requests.get(
                    "https://api.pexels.com/v1/search",
                    headers={"Authorization": PEXELS_API_KEY, "User-Agent": USER_AGENT},
                    params={"query": q, "per_page": 10, "orientation": orientation},
                    timeout=9,
                )
                if r.status_code == 200:
                    ranked = []
                    for p in r.json().get("photos", []):
                        src_url = p.get("src", {}).get("large2x") or p.get("src", {}).get("large")
                        if not src_url or (used_urls is not None and src_url in used_urls):
                            continue
                        sc = _score_text_relevance(kws, f"{p.get('alt', '')} {p.get('url', '')}")
                        ranked.append((sc, src_url))
                    ranked.sort(key=lambda x: x[0], reverse=True)
                    for _, src_url in ranked[:3]:
                        if _download_file(src_url, out_path, timeout=16) and _is_valid_raster_image(out_path, 360, 220):
                            if used_urls is not None:
                                used_urls.add(src_url)
                            return out_path
            except Exception as e:
                print(f"[Media] Pexels image fallback: {e}")

        if PIXABAY_API_KEY:
            try:
                r = requests.get(
                    "https://pixabay.com/api/",
                    params={
                        "key": PIXABAY_API_KEY,
                        "q": q,
                        "image_type": "photo",
                        "per_page": 12,
                        "safesearch": "true",
                    },
                    timeout=9,
                )
                if r.status_code == 200:
                    ranked = []
                    for h in r.json().get("hits", []):
                        u = h.get("largeImageURL") or h.get("webformatURL")
                        if not u or (used_urls is not None and u in used_urls):
                            continue
                        sc = _score_text_relevance(kws, h.get("tags", ""))
                        ranked.append((sc, u))
                    ranked.sort(key=lambda x: x[0], reverse=True)
                    for _, u in ranked[:3]:
                        if _download_file(u, out_path, timeout=16) and _is_valid_raster_image(out_path, 360, 220):
                            if used_urls is not None:
                                used_urls.add(u)
                            return out_path
            except Exception as e:
                print(f"[Media] Pixabay image fallback ({q}): {e}")

    img = Image.new("RGB", (1920, 1080), (12, 15, 22))
    img.save(out_path, "JPEG", quality=90)
    return out_path


def fetch_broll_clip(query, out_mp4, used_urls=None, is_shorts=False, alt_query=""):
    """
    Semantic Relevance-Scored B-Roll & Gameplay Fetcher:
    - For GTA 6 / Gaming slots or queries, pulls real gameplay clips from local gameplay_bank/
      or public Reddit gaming communities first, then falls back to Pexels/Pixabay B-roll.
    """
    os.makedirs(os.path.dirname(out_mp4), exist_ok=True)
    if used_urls is None:
        used_urls = set()

    if _is_gaming_context(query, alt_query):
        gp_hit = fetch_gaming_gameplay_clip(query, out_mp4, used_urls=used_urls, is_shorts=is_shorts)
        if gp_hit:
            return gp_hit

    orientation = "portrait" if is_shorts else "landscape"
    queries_to_try = []
    for raw_q in (query, alt_query):
        q_clean = _simplify_stock_query(raw_q, max_words=3)
        if q_clean and q_clean not in queries_to_try:
            queries_to_try.append(q_clean)
    if not queries_to_try:
        queries_to_try = ["technology"]

    candidates = []  # (relevance_score, link, source_label)

    for q_idx, q in enumerate(queries_to_try):
        kws = _extract_core_keywords(q, max_words=3)
        q_bonus = 0.5 if q_idx == 0 else 0.0

        if PEXELS_API_KEY:
            try:
                r = requests.get(
                    "https://api.pexels.com/videos/search",
                    headers={"Authorization": PEXELS_API_KEY, "User-Agent": USER_AGENT},
                    params={"query": q, "per_page": 12, "orientation": orientation},
                    timeout=9,
                )
                if r.status_code == 200:
                    for v in r.json().get("videos", []):
                        dur_v = int(v.get("duration") or 0)
                        if dur_v < 3 or dur_v > 45:
                            continue
                        slug_txt = str(v.get("url", "")).replace("-", " ").replace("/", " ")
                        rel = _score_text_relevance(kws, slug_txt) + q_bonus
                        files = v.get("video_files", [])
                        mp4s = [vf for vf in files if vf.get("file_type") == "video/mp4" and vf.get("link")]
                        mp4s.sort(key=lambda x: abs((x.get("width") or 1280) - (1080 if is_shorts else 1920)))
                        for vf in mp4s[:2]:
                            link = vf["link"]
                            if link not in used_urls:
                                candidates.append((rel + 0.4, link, f"Pexels:{q}"))
                                break
            except Exception as e:
                print(f"[Media] Pexels video warning ({q}): {e}")

        if PIXABAY_API_KEY:
            try:
                r = requests.get(
                    "https://pixabay.com/api/videos/",
                    params={"key": PIXABAY_API_KEY, "q": q, "per_page": 12, "safesearch": "true"},
                    timeout=9,
                )
                if r.status_code == 200:
                    for h in r.json().get("hits", []):
                        dur_v = int(h.get("duration") or 0)
                        if dur_v < 3 or dur_v > 50:
                            continue
                        tags_txt = str(h.get("tags", ""))
                        rel = _score_text_relevance(kws, tags_txt) + q_bonus
                        vdict = h.get("videos", {})
                        for quality in ("medium", "large", "small"):
                            vinfo = vdict.get(quality, {})
                            link = vinfo.get("url")
                            if link and link not in used_urls:
                                vw, vh = int(vinfo.get("width") or 1280), int(vinfo.get("height") or 720)
                                orient_ok = (vh >= vw) if is_shorts else (vw >= vh)
                                candidates.append((rel + (0.35 if orient_ok else 0.0), link, f"Pixabay:{q}"))
                                break
            except Exception as e:
                print(f"[Media] Pixabay video warning ({q}): {e}")

        if candidates and max(c[0] for c in candidates) >= 1.5:
            break

    candidates.sort(key=lambda x: x[0], reverse=True)
    for score, link, src_lbl in candidates[:5]:
        try:
            if _download_file(link, out_mp4, timeout=20, min_bytes=35000):
                used_urls.add(link)
                print(f"[B-Roll Match] {src_lbl} (relevance={score:.2f})")
                return out_mp4
        except Exception:
            continue

    return None


def fetch_article_image(topic_query, out_path):
    if not topic_query:
        return None
    try:
        q_enc = urllib.parse.quote_plus(topic_query[:90])
        rss_url = f"https://news.google.com/rss/search?q={q_enc}&hl=en-US&gl=US&ceid=US:en"
        r = requests.get(rss_url, headers={"User-Agent": USER_AGENT}, timeout=9)
        if r.status_code != 200:
            return None
        m = re.search(r"<link>(https?://[^<]+)</link>", r.text)
        if not m:
            return None
        art_url = m.group(1)
        page = requests.get(art_url, headers={"User-Agent": USER_AGENT}, timeout=9, allow_redirects=True)
        if page.status_code != 200:
            return None
        soup = BeautifulSoup(page.text, "html.parser")
        og = soup.find("meta", property="og:image") or soup.find("meta", attrs={"name": "twitter:image"})
        img_url = og.get("content") if og else ""
        if img_url and img_url.startswith("http"):
            if _download_file(img_url, out_path, timeout=14, min_bytes=5000):
                if _is_valid_raster_image(out_path, 400, 220):
                    return out_path
    except Exception:
        pass
    if os.path.exists(out_path):
        try:
            os.remove(out_path)
        except Exception:
            pass
    return None
