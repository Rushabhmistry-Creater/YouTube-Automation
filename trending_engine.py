import datetime
import json
import os
import re
import xml.etree.ElementTree as ET
import requests

import config
from config import (
    HISTORY_FILE,
    PROJECT_NAME,
    CHANNEL_NAME,
    NEWS_CATEGORY,
    GEMINI_API_KEY,
    YOUTUBE_API_KEY,
    ANTI_REPEAT_LOOKBACK,
    TOPIC_COOLDOWN_HOURS,
    WEEKLY_SLOT_TARGETS,
    GAMING_SUBREDDITS,
    AI_TUTORIAL_TOPICS_SEED,
)

# ==============================================================================
# 1. MULTI-SOURCE US & GAMING FEEDS (No single-company Nvidia bias)
# ==============================================================================
FEED_GROUPS = {
    "us_trends": [
        ("Google Trends US", "https://trends.google.com/trending/rss?geo=US"),
        ("Google News US Top", "https://news.google.com/rss?hl=en-US&gl=US&ceid=US:en"),
    ],
    "tech": [
        ("Google News US Tech", "https://news.google.com/rss/headlines/section/topic/TECHNOLOGY?hl=en-US&gl=US&ceid=US:en"),
        ("Google News US Science", "https://news.google.com/rss/headlines/section/topic/SCIENCE?hl=en-US&gl=US&ceid=US:en"),
        ("TechCrunch Global", "https://techcrunch.com/feed/"),
        ("The Verge", "https://www.theverge.com/rss/index.xml"),
    ],
    "ai": [
        ("AI Automation & Workflows", "https://news.google.com/rss/search?q=AI+automation+workflow+OR+AI+agents+OR+free+AI+tools+OR+ChatGPT+OR+Gemini+OR+Claude+when:4d&hl=en-US&gl=US&ceid=US:en"),
        ("TechCrunch AI", "https://techcrunch.com/category/artificial-intelligence/feed/"),
    ],
    "gta6": [
        ("GTA 6 Breaking News", "https://news.google.com/rss/search?q=%22GTA+6%22+OR+%22Grand+Theft+Auto+VI%22+OR+%22Rockstar+Games%22+when:4d&hl=en-US&gl=US&ceid=US:en"),
    ],
    "gaming": [
        ("US Viral Gaming News", "https://news.google.com/rss/search?q=Steam+viral+game+OR+PS5+news+OR+Xbox+OR+Nintendo+OR+Valorant+OR+Minecraft+update+when:3d&hl=en-US&gl=US&ceid=US:en"),
        ("IGN Worldwide Gaming", "https://feeds.feedburner.com/ign/games-all"),
    ],
}

SLOT_YOUTUBE_SEEDS = {
    "news_long": ["breaking tech news today", "viral news usa today", "biggest news this week"],
    "ai_tutorial_long": ["ai automation tutorial", "best free ai tools", "how to automate work with ai"],
    "news_short": ["tech news shorts", "viral news today", "crazy tech update"],
    "gta6_short": ["gta 6 news", "gta 6 leaks", "gta 6 gameplay"],
    "trending_game_short": ["trending games right now", "viral gaming clips", "new game blowing up"],
}

COMMON_STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "are", "was", "were",
    "have", "has", "had", "not", "but", "what", "why", "how", "when", "where",
    "who", "will", "just", "new", "now", "out", "into", "over", "after", "about",
    "more", "than", "its", "your", "you", "they", "their", "all", "can", "could",
    "would", "should", "says", "said", "gets", "got", "make", "makes", "video",
    "shorts", "news", "update", "2025", "2026", "2027",
}

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
}


# ==============================================================================
# 2. HISTORY & WEEKLY SLOT TRACKING
# ==============================================================================
def load_history():
    default_doc = {
        "project": PROJECT_NAME,
        "channel": CHANNEL_NAME,
        "region": "US (Gaming, GTA 6, AI Automation & Viral News)",
        "videos": [],
    }
    if not os.path.exists(HISTORY_FILE):
        return default_doc
    try:
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            if not isinstance(data, dict):
                return default_doc
            data.setdefault("videos", [])
            return data
    except Exception:
        return default_doc


def save_history(topic, title, video_id, category="tech", slot=None, extra=None):
    data = load_history()
    if "videos" not in data or not isinstance(data["videos"], list):
        data["videos"] = []

    resolved_slot = slot or resolve_active_slot(data)
    entry = {
        "topic": topic,
        "title": title,
        "category": category,
        "slot": resolved_slot,
        "video_id": video_id,
        "published_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }
    if isinstance(extra, dict):
        entry.update(extra)

    data["videos"].append(entry)
    data["videos"] = data["videos"][-300:]
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def resolve_active_slot(history_data=None):
    """Determines the active content slot from env override or weekly balance."""
    explicit_slot = os.getenv("VIDEO_SLOT", getattr(config, "VIDEO_SLOT", "auto")).strip().lower()
    if explicit_slot and explicit_slot != "auto" and explicit_slot in WEEKLY_SLOT_TARGETS:
        return explicit_slot

    fmt = os.getenv("VIDEO_FORMAT", getattr(config, "VIDEO_FORMAT", "horizontal")).strip().lower()
    cat = os.getenv("NEWS_CATEGORY", NEWS_CATEGORY).strip().lower()

    # Respect explicit category overrides if set
    if cat == "ai":
        return "ai_tutorial_long" if fmt != "shorts" else "news_short"
    if cat == "gaming":
        return "gta6_short" if fmt == "shorts" else "news_long"

    data = history_data if isinstance(history_data, dict) else load_history()
    recent_videos = data.get("videos", [])[-7:]

    # Filter candidate slots matching requested format (if VIDEO_FORMAT was explicitly set)
    if fmt == "shorts":
        candidate_slots = ["gta6_short", "trending_game_short", "news_short"]
    elif explicit_slot == "auto" and os.getenv("VIDEO_FORMAT", "").strip():
        candidate_slots = ["news_long", "ai_tutorial_long"]
    else:
        candidate_slots = list(WEEKLY_SLOT_TARGETS.keys())

    counts = {s: 0 for s in candidate_slots}
    for v in recent_videos:
        v_slot = str(v.get("slot", "")).strip().lower()
        if v_slot in counts:
            counts[v_slot] += 1
        else:
            # Infer slot from legacy history entries
            v_cat = str(v.get("category", "")).lower()
            v_title = str(v.get("title", "")).lower()
            if "gta" in v_title and "gta6_short" in counts:
                counts["gta6_short"] += 1
            elif v_cat == "gaming" and "trending_game_short" in counts:
                counts["trending_game_short"] += 1
            elif ("ai" in v_title or "automate" in v_title) and "ai_tutorial_long" in counts:
                counts["ai_tutorial_long"] += 1

    # Pick the slot with the biggest deficit vs WEEKLY_SLOT_TARGETS
    best_slot = candidate_slots[0]
    best_deficit = -999.0
    for s in candidate_slots:
        target = max(1, WEEKLY_SLOT_TARGETS.get(s, 1))
        deficit = (target - counts[s]) / float(target)
        if deficit > best_deficit:
            best_deficit = deficit
            best_slot = s

    return best_slot


# ==============================================================================
# 3. SEMANTIC & ENTITY ANTI-REPEAT LOCK (Prevents repeated Nvidia / same-story runs)
# ==============================================================================
def _normalize(text):
    return re.sub(r"[^a-z0-9]+", " ", str(text or "").lower()).strip()


def _extract_entities(text):
    """Extracts capitalized proper nouns / brands / game names from headlines."""
    raw_words = re.findall(r"\b[A-Za-z0-9][A-Za-z0-9\-\+]{1,24}\b", str(text or ""))
    entities = set()
    for w in raw_words:
        low = w.lower()
        if low in COMMON_STOPWORDS or len(low) < 3:
            continue
        # Proper nouns, acronyms, or game titles with digits
        if w[0].isupper() or any(ch.isdigit() for ch in w):
            entities.add(low)
    return entities


def get_recent_blocked_entities(history_data=None):
    data = history_data if isinstance(history_data, dict) else load_history()
    recent = data.get("videos", [])[-max(5, int(ANTI_REPEAT_LOOKBACK)):]
    now = datetime.datetime.now(datetime.timezone.utc)

    blocked = {}
    for idx, v in enumerate(reversed(recent)):
        # Check timestamp if available
        pub_raw = v.get("published_at", "")
        if pub_raw:
            try:
                pub_dt = datetime.datetime.fromisoformat(pub_raw.replace("Z", "+00:00"))
                age_hours = (now - pub_dt).total_seconds() / 3600.0
                if age_hours > TOPIC_COOLDOWN_HOURS:
                    continue
            except Exception:
                pass
        elif idx >= 8:
            # For legacy entries without timestamps, block last 8 runs
            continue

        combined = f"{v.get('topic', '')} {v.get('title', '')}"
        for ent in _extract_entities(combined):
            # Allow "gta" across gta6_short slots, but still block identical leak angles
            if ent in ("gta", "grand", "theft", "auto", "rockstar", "game", "games", "gaming"):
                continue
            blocked[ent] = blocked.get(ent, 0) + 1

    # Any entity covered even once in cooldown window is blocked for news/tech
    return set(blocked.keys())


def _is_duplicate(candidate, past_topics, blocked_entities):
    norm_cand = _normalize(candidate)
    if not norm_cand:
        return True

    cand_words = {w for w in norm_cand.split() if w not in COMMON_STOPWORDS and len(w) > 2}
    cand_entities = _extract_entities(candidate)

    # Hard block if headline centers on a recently covered brand/company (e.g. Nvidia, Broadcom)
    if cand_entities & blocked_entities:
        return True

    for past in past_topics:
        norm_past = _normalize(past)
        if not norm_past:
            continue
        if norm_cand == norm_past:
            return True
        past_words = {w for w in norm_past.split() if w not in COMMON_STOPWORDS and len(w) > 2}
        if len(cand_words) >= 3 and len(past_words) >= 3:
            overlap = len(cand_words & past_words) / max(1, min(len(cand_words), len(past_words)))
            if overlap >= 0.50:
                return True
    return False


# ==============================================================================
# 4. LIVE YOUTUBE DEMAND & REDDIT / RSS FETCHERS
# ==============================================================================
def parse_feed_titles(xml_bytes, limit=8):
    """Parses both RSS (<item><title>) and Atom (<entry><title>) XML feeds safely."""
    titles = []
    root = ET.fromstring(xml_bytes)

    rss_items = root.findall(".//item")
    if rss_items:
        for item in rss_items[:limit]:
            title_el = item.find("title")
            if title_el is not None and title_el.text:
                titles.append(title_el.text.strip())
        return titles

    for elem in root.iter():
        if elem.tag.endswith("entry"):
            for child in elem:
                if child.tag.endswith("title") and child.text:
                    titles.append(child.text.strip())
                    break
            if len(titles) >= limit:
                break
    return titles


def _fetch_reddit_hot(subreddit, limit=8):
    url = f"https://www.reddit.com/r/{subreddit}/hot.json?limit={limit}"
    results = []
    try:
        resp = requests.get(url, headers={"User-Agent": "QuickShiftCreativeBot/2.0 (US Gaming Research)"}, timeout=12)
        if resp.status_code != 200:
            return results
        posts = resp.json().get("data", {}).get("children", [])
        for p in posts:
            d = p.get("data", {})
            if d.get("stickied"):
                continue
            title = str(d.get("title", "")).strip()
            score = int(d.get("score", 0))
            if title and score >= 80:
                results.append(f"[Reddit r/{subreddit} | {score} upvotes] {title}")
    except Exception as e:
        print(f"[Trends] Reddit r/{subreddit} skipped: {e}")
    return results


def fetch_youtube_demand_signals(slot):
    """Pulls live US YouTube Autocomplete + YouTube Trending titles (if API key set)."""
    signals = []
    seeds = SLOT_YOUTUBE_SEEDS.get(slot, SLOT_YOUTUBE_SEEDS["news_long"])

    for seed in seeds:
        try:
            r = requests.get(
                "https://suggestqueries.google.com/complete/search",
                params={"client": "firefox", "ds": "yt", "hl": "en", "gl": "us", "q": seed},
                headers=HEADERS,
                timeout=8,
            )
            if r.status_code == 200:
                arr = r.json()
                if isinstance(arr, list) and len(arr) > 1 and isinstance(arr[1], list):
                    for q in arr[1][:4]:
                        if q not in signals:
                            signals.append(q)
        except Exception:
            pass

    if YOUTUBE_API_KEY:
        cat_id = "20" if slot in ("gta6_short", "trending_game_short") else "28"
        try:
            yt_resp = requests.get(
                "https://www.googleapis.com/youtube/v3/videos",
                params={
                    "part": "snippet",
                    "chart": "mostPopular",
                    "regionCode": "US",
                    "videoCategoryId": cat_id,
                    "maxResults": 8,
                    "key": YOUTUBE_API_KEY,
                },
                timeout=10,
            )
            if yt_resp.status_code == 200:
                for item in yt_resp.json().get("items", []):
                    t = item.get("snippet", {}).get("title", "").strip()
                    if t:
                        signals.append(f"YT Trending: {t}")
        except Exception as e:
            print(f"[Trends] YouTube Data API trending check skipped: {e}")

    return signals[:14]


def _select_feeds_for_slot(slot):
    if slot == "gta6_short":
        return FEED_GROUPS["gta6"] + FEED_GROUPS["gaming"][:1]
    if slot == "trending_game_short":
        return FEED_GROUPS["gaming"] + FEED_GROUPS["us_trends"][:1]
    if slot == "ai_tutorial_long":
        return FEED_GROUPS["ai"] + FEED_GROUPS["tech"][:1]
    if slot == "news_short":
        return FEED_GROUPS["us_trends"] + FEED_GROUPS["tech"][:2] + FEED_GROUPS["gaming"][:1]
    # Default "news_long": broad US viral, tech, science & gaming mix
    return (
        FEED_GROUPS["us_trends"]
        + FEED_GROUPS["tech"][:2]
        + FEED_GROUPS["gaming"][:1]
        + FEED_GROUPS["ai"][:1]
    )


def _gemini_rank_and_dedupe(candidates, past_titles, yt_signals, slot):
    """Uses Gemini API to filter semantic repeats and rank topics by US YouTube demand."""
    if not GEMINI_API_KEY or len(candidates) <= 3:
        return candidates

    prompt = f"""You are the Head YouTube Trend & Programming Strategist for '{CHANNEL_NAME}' (Target Audience: United States).
Active Weekly Slot: {slot}

Slot Rules:
- news_long: Broad, high-curiosity US viral/tech/science/culture news (DO NOT pick Nvidia or repeat any recent topic).
- ai_tutorial_long: Actionable AI tutorial / workflow / tools video showing viewers what they can build or automate with AI.
- news_short: Fast, shocking 45-sec US breaking news or tech/culture discovery.
- gta6_short: GTA 6 leaks, Rockstar details, gameplay breakdowns, or fan theories.
- trending_game_short: Hottest trending video game right now (Steam breakout, PS5/Xbox hit, or viral gaming moment).

LIVE US YOUTUBE SEARCH & TRENDING DEMAND:
{json.dumps(yt_signals, indent=2)}

RECENTLY UPLOADED VIDEOS ON OUR CHANNEL (STRICTLY BLOCK ANY SIMILAR TOPIC OR SAME COMPANY):
{json.dumps(past_titles[-15:], indent=2)}

CANDIDATE HEADLINES:
{json.dumps(candidates, indent=2)}

Task:
1. Remove any candidate that covers the same company, leak, or story angle as our recent uploads.
2. Pick the top 10 highest-CTR, highest-retention candidates that best fit '{slot}' and match current US YouTube search demand.
3. Return ONLY a JSON array of strings (exact selected candidate lines, ordered from #1 best to #10). No markdown."""

    for model in ("gemini-2.5-flash", "gemini-2.0-flash"):
        try:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={GEMINI_API_KEY}"
            payload = {
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {"temperature": 0.25, "responseMimeType": "application/json"},
            }
            resp = requests.post(url, json=payload, timeout=20)
            if resp.status_code != 200:
                continue
            raw_text = (
                resp.json()
                .get("candidates", [{}])[0]
                .get("content", {})
                .get("parts", [{}])[0]
                .get("text", "")
                .strip()
            )
            ranked = json.loads(raw_text)
            if isinstance(ranked, list) and ranked:
                cleaned = [str(x).strip() for x in ranked if str(x).strip()]
                if cleaned:
                    print(f"[Trends] Gemini ({model}) ranked {len(cleaned)} non-duplicate US-demand topics for slot '{slot}'.")
                    return cleaned
        except Exception as e:
            print(f"[Trends] Gemini ranker ({model}) fallback: {e}")

    return candidates


def fetch_trending_topics(max_items=24):
    """Fetches US Trends, Gaming/GTA6 Reddit & News, filters repeats, and ranks via YouTube demand."""
    history = load_history()
    active_slot = resolve_active_slot(history)
    os.environ["RESOLVED_VIDEO_SLOT"] = active_slot

    past_videos = history.get("videos", [])
    past_topics = [v.get("topic", "") for v in past_videos] + [v.get("title", "") for v in past_videos]
    blocked_entities = get_recent_blocked_entities(history)

    print(f"[Trends] Active Slot: '{active_slot}' | Blocked recent entities: {len(blocked_entities)}")

    yt_signals = fetch_youtube_demand_signals(active_slot)
    if yt_signals:
        print(f"[Trends] Live US YouTube Search Demand: {', '.join(yt_signals[:6])}")

    collected = []
    seen = set()

    def _add_candidate(tag, raw_title):
        clean_title = re.sub(r"\s+[-|]\s+[^-|]{2,40}$", "", str(raw_title or "")).strip()
        norm = _normalize(clean_title)
        if not norm or norm in seen:
            return
        if _is_duplicate(clean_title, past_topics, blocked_entities):
            return
        seen.add(norm)
        collected.append(f"[{tag}] {clean_title}")

    # 1. Pull live Reddit Gaming / GTA 6 / AI communities when slot matches
    if active_slot == "gta6_short":
        for sub in ("GTA6", "GTA"):
            for item in _fetch_reddit_hot(sub, limit=10):
                tag, title = item.split("] ", 1)
                _add_candidate(tag.lstrip("["), title)
    elif active_slot == "trending_game_short":
        for sub in GAMING_SUBREDDITS[2:]:
            for item in _fetch_reddit_hot(sub, limit=7):
                tag, title = item.split("] ", 1)
                _add_candidate(tag.lstrip("["), title)
    elif active_slot == "ai_tutorial_long":
        for sub in ("AI_Agents", "ChatGPT", "Automate"):
            for item in _fetch_reddit_hot(sub, limit=6):
                tag, title = item.split("] ", 1)
                _add_candidate(tag.lstrip("["), title)
        for seed_topic in AI_TUTORIAL_TOPICS_SEED:
            _add_candidate("AI Workflow Guide", seed_topic)

    # 2. Pull RSS / Atom feeds for the active slot
    feeds = _select_feeds_for_slot(active_slot)
    for source_name, url in feeds:
        try:
            resp = requests.get(url, headers=HEADERS, timeout=15)
            if resp.status_code != 200:
                print(f"[Trends] {source_name} returned HTTP {resp.status_code}, skipping.")
                continue
            raw_titles = parse_feed_titles(resp.content, limit=8)
            for raw_title in raw_titles:
                _add_candidate(source_name, raw_title)
                if len(collected) >= max_items:
                    break
        except Exception as e:
            print(f"[Trends] Warning reading {source_name}: {e}")
        if len(collected) >= max_items:
            break

    # 3. Attach YouTube Search Demand context for ScriptAI
    if yt_signals:
        collected.append(f"[YouTube US Rising Searches] {' | '.join(yt_signals[:6])}")

    # 4. Safe slot-specific fallbacks if feeds are temporarily empty
    if len(collected) <= 1:
        fallbacks = {
            "gta6_short": [
                "[GTA 6 Breakdown] Why GTA 6 Vice City Map Density Will Change Open-World Games Forever",
                "[GTA 6 Community] Top 5 Hidden Details Fans Spotted in Official GTA 6 Footage",
            ],
            "trending_game_short": [
                "[US Gaming Spotlight] The Indie Steam Hit Taking Over Twitch and YouTube This Week",
                "[Gaming Radar] Why Players Are Flocking Back to Open-World Co-Op Survival Games",
            ],
            "ai_tutorial_long": [
                "[AI Automation Masterclass] 5 Real AI Workflows That Automate Hours of Daily Computer Work",
                "[Practical AI Guide] How Anyone Can Build Smart AI Assistants Without Writing Code",
            ],
        }
        for fb in fallbacks.get(
            active_slot,
            [
                "[Google News US Tech] Next-Gen Space & Robotics Breakthroughs Shocking Silicon Valley",
                "[US Viral Science] Scientists Reveal Major Clean-Energy and Battery Milestone",
            ],
        ):
            collected.insert(0, fb)

    # 5. Gemini semantic anti-repeat & YouTube demand ranking
    ranked = _gemini_rank_and_dedupe(
        collected,
        [v.get("title", "") for v in past_videos],
        yt_signals,
        active_slot,
    )

    print(f"[Trends] Ready with {len(ranked)} fresh US-targeted topics for slot '{active_slot}'.")
    return ranked[:max_items]
