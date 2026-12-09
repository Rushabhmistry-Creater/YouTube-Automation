import json
import os
import random
import re
import time
import xml.etree.ElementTree as ET
import requests

import config
from config import GEMINI_API_KEY, CHANNEL_NAME
from learning_engine import fetch_youtube_autocomplete_keywords, load_strategy_memory

try:
    from trending_engine import resolve_active_slot, get_recent_blocked_entities
except Exception:
    resolve_active_slot = None
    get_recent_blocked_entities = None

# Updated for late-2026 Gemini 3.x endpoints
PRIORITY_MODELS = [
    "gemini-3.5-flash-lite",
    "gemini-3.8-flash",
    "gemini-3.6-flash",
    "gemini-3.1-flash-lite",
    "gemini-3-flash-preview",
    "gemini-flash-latest",
    "gemma-3-27b-it",
]

SLOT_RSS_FEEDS = {
    "news_long": [
        "https://trends.google.com/trending/rss?geo=US",
        "https://news.google.com/rss/headlines/section/topic/TECHNOLOGY?hl=en-US&gl=US&ceid=US:en",
        "https://news.google.com/rss/headlines/section/topic/SCIENCE?hl=en-US&gl=US&ceid=US:en",
        "https://news.google.com/rss/search?q=viral+tech+OR+space+OR+robotics+OR+gaming+industry+when:2d&hl=en-US&gl=US&ceid=US:en",
    ],
    "ai_tutorial_long": [
        "https://news.google.com/rss/search?q=AI+automation+workflow+OR+free+AI+tools+OR+AI+agents+tutorial+when:4d&hl=en-US&gl=US&ceid=US:en",
        "https://news.google.com/rss/search?q=ChatGPT+OR+Gemini+OR+Claude+productivity+automation+when:4d&hl=en-US&gl=US&ceid=US:en",
    ],
    "news_short": [
        "https://trends.google.com/trending/rss?geo=US",
        "https://news.google.com/rss/headlines/section/topic/TECHNOLOGY?hl=en-US&gl=US&ceid=US:en",
    ],
    "gta6_short": [
        "https://news.google.com/rss/search?q=%22GTA+6%22+OR+%22Grand+Theft+Auto+VI%22+OR+%22Rockstar+Games%22+when:4d&hl=en-US&gl=US&ceid=US:en",
    ],
    "trending_game_short": [
        "https://news.google.com/rss/search?q=viral+Steam+game+OR+PS5+news+OR+Xbox+OR+Nintendo+OR+Valorant+OR+Minecraft+when:3d&hl=en-US&gl=US&ceid=US:en",
        "https://feeds.feedburner.com/ign/games-all",
    ],
}

SHORTS_CASUAL_OUTROS = [
    f"If you enjoyed this quick breakdown, go ahead and hit like, share it with a friend, and subscribe to {CHANNEL_NAME}. Thank you for watching.",
    f"What's your take on this? Drop a quick like, share this video, and subscribe to {CHANNEL_NAME} for more. Thank you for watching.",
    f"Stay ahead of the next big shift. Tap like, share this with someone who needs to see it, and subscribe to {CHANNEL_NAME}. Thank you for watching.",
]

LONG_CASUAL_OUTROS = [
    f"If this video gave you a clearer picture of what's really happening, go ahead and hit like, share it with a friend, and subscribe to {CHANNEL_NAME} so you don't miss the next deep dive. Thank you for watching.",
    f"I'd love to hear your side in the comments below. If you found this breakdown useful, please like, share, and subscribe to {CHANNEL_NAME} for daily updates. Thank you for watching.",
    f"That wraps up today's breakdown. If you liked hanging out with us, drop a like, share this episode, and hit subscribe on {CHANNEL_NAME}. Thank you for watching.",
]

KNOWN_ENTITIES = [
    ("sam houser", "Sam Houser"),
    ("rockstar games", "Rockstar Games"),
    ("gta 6", "Grand Theft Auto VI"),
    ("grand theft auto", "Grand Theft Auto VI"),
    ("valorant", "Valorant"),
    ("minecraft", "Minecraft"),
    ("cyberpunk", "Cyberpunk 2077"),
    ("unreal engine", "Unreal Engine"),
    ("jensen huang", "Jensen Huang"),
    ("sam altman", "Sam Altman"),
    ("elon musk", "Elon Musk"),
    ("tim cook", "Tim Cook"),
    ("satya nadella", "Satya Nadella"),
    ("sundar pichai", "Sundar Pichai"),
    ("mark zuckerberg", "Mark Zuckerberg"),
    ("dario amodei", "Dario Amodei"),
    ("nvidia", "Nvidia"),
    ("tsmc", "TSMC"),
    ("openai", "OpenAI"),
    ("anthropic", "Anthropic"),
    ("playstation", "PlayStation 5"),
    ("xbox", "Xbox Series X"),
    ("nintendo", "Nintendo Switch"),
    ("tesla", "Tesla, Inc."),
    ("apple", "Apple Inc."),
    ("microsoft", "Microsoft"),
    ("google", "Google"),
    ("amazon", "Amazon"),
    ("intel", "Intel"),
    ("amd", "Advanced Micro Devices"),
    ("bitcoin", "Bitcoin"),
    ("wall street", "Wall Street"),
    ("steam", "Steam (service)"),
]

VALID_VISUAL_TYPES = {
    "chart_down", "chart_up", "kpi_slam", "entity_photo", "news_card", "stock_video", "editorial_photo"
}


def _get_active_slot():
    env_resolved = os.getenv("RESOLVED_VIDEO_SLOT", "").strip().lower()
    if env_resolved:
        return env_resolved
    if resolve_active_slot:
        try:
            return resolve_active_slot()
        except Exception:
            pass
    slot = os.getenv("VIDEO_SLOT", getattr(config, "VIDEO_SLOT", "auto")).strip().lower()
    if slot and slot != "auto":
        return slot
    fmt = os.getenv("VIDEO_FORMAT", "horizontal").strip().lower()
    return "gta6_short" if fmt == "shorts" else "news_long"


def _check_is_shorts(active_slot):
    if hasattr(config, "is_short_slot") and config.is_short_slot():
        return True
    fmt = os.getenv("VIDEO_FORMAT", "horizontal").strip().lower()
    return fmt == "shorts" or active_slot.endswith("_short")


def _fetch_extra_slot_headlines(slot):
    feeds = SLOT_RSS_FEEDS.get(slot, SLOT_RSS_FEEDS["news_long"])
    collected = []
    headers = {"User-Agent": "Mozilla/5.0"}
    for url in feeds:
        try:
            resp = requests.get(url, headers=headers, timeout=10)
            if resp.status_code != 200:
                continue
            root = ET.fromstring(resp.content)
            for item in root.findall(".//item")[:8]:
                title_el = item.find("title")
                if title_el is not None and title_el.text:
                    clean_title = re.sub(r"\s+[-|]\s+[^-|]{2,40}$", "", title_el.text).strip()
                    clean_title = re.sub(r"\s+", " ", clean_title).strip()
                    if clean_title and clean_title not in collected:
                        collected.append(clean_title)
        except Exception as e:
            print(f"[Trends+] Extra RSS skipped ({slot}): {e}")
    return collected[:16]


def _discover_gemini_models():
    available = set()
    try:
        url = f"https://generativelanguage.googleapis.com/v1beta/models?key={GEMINI_API_KEY}"
        resp = requests.get(url, timeout=15)
        if resp.status_code == 200:
            skip_keywords = (
                "embedding", "aqa", "image", "veo", "tts", "audio",
                "robotics", "computer-use", "live", "vision", "learnlm", "transcribe",
            )
            for m in resp.json().get("models", []):
                name = m.get("name", "").replace("models/", "").strip()
                methods = m.get("supportedGenerationMethods", [])
                lname = name.lower()
                if "generateContent" in methods and not any(k in lname for k in skip_keywords):
                    if any(k in lname for k in ("flash", "pro", "gemma-3", "gemini-4")):
                        available.add(name)
    except Exception:
        pass

    ordered = [m for m in PRIORITY_MODELS if not available or m in available]
    for name in sorted(available):
        if name not in ordered:
            ordered.append(name)
    return ordered[:10] if ordered else list(PRIORITY_MODELS)


def _extract_json(text):
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1:
        text = text[start : end + 1]
    return json.loads(text)


def _clean_narration(text):
    text = re.sub(r"[*_`#~>|[\]]", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _auto_enrich_beat(beat):
    """
    Respects physical, gaming, and tutorial B-roll while upgrading explicit
    financial market moves to charts and big figures to KPI counters.
    """
    text = beat.get("text", "")
    low = text.lower()
    vtype = str(beat.get("visual_type", "stock_video")).strip().lower()
    if vtype not in VALID_VISUAL_TYPES:
        vtype = "stock_video"

    m_val = str(beat.get("metric_value", "")).strip()
    m_lbl = str(beat.get("metric_label", "")).strip()
    query = str(beat.get("query", "technology")).strip() or "technology"
    alt_query = str(beat.get("alt_query", "")).strip()
    screen_tag = str(beat.get("screen_tag", "")).strip().upper()[:24]

    # Guard physical, gaming, and software workflow scenes from being hijacked by stock charts
    action_words = (
        "manufactur", "factory", "assembly", "shipyard", "wafer", "cleanroom", "robotic",
        "server room", "gameplay", "console", "building", "construction", "cargo", "engine",
        "warehouse", "laboratory", "shipping", "port", "engineer", "coding", "developer",
        "gta", "rockstar", "trailer", "leak", "map", "mission", "player", "gamer", "fps",
        "patch", "update", "workflow", "prompt", "tutorial", "automate", "dashboard", "screen",
    )
    is_physical_or_gaming = any(w in low or w in query.lower() for w in action_words)

    pts_m = re.search(r"\b(\d+(?:,\d+)*(?:\.\d+)?)\s*(?:points?|pts?)\b", low)
    pct_m = re.search(r"(\d+(?:\.\d+)?)\s*(?:%|percent)\b", low)
    dol_m = re.search(r"\$(\d+(?:,\d+)*(?:\.\d+)?)\s*(trillion|billion|million|[tbm])\b", low)

    drop_words = ("fell", "fall", "drop", "dropped", "crash", "crashed", "plunge", "plunged", "lost", "slump", "tumbled", "wiped")
    rise_words = ("rose", "surge", "surged", "jump", "jumped", "rally", "rallied", "soar", "soared", "gained", "climbed", "record high")
    mkt_words = ("market", "stock", "index", "s&p", "nasdaq", "dow", "shares", "wall street", "trading")

    is_drop = any(w in low for w in drop_words)
    is_rise = any(w in low for w in rise_words)
    is_mkt = any(w in low for w in mkt_words)

    if not is_physical_or_gaming:
        if (is_mkt or pts_m) and (is_drop or is_rise):
            vtype = "chart_down" if is_drop else "chart_up"
            sign = "-" if is_drop else "+"
            if not m_val:
                if pts_m:
                    m_val = f"{sign}{pts_m.group(1)} PTS"
                elif pct_m:
                    m_val = f"{sign}{pct_m.group(1)}%"
                elif dol_m:
                    m_val = f"{sign}${dol_m.group(1)}{dol_m.group(2)[0].upper()}"
            if not m_lbl:
                m_lbl = "MARKET SELL-OFF" if is_drop else "MARKET RALLY"
        elif vtype in ("stock_video", "editorial_photo") and (dol_m or pct_m):
            vtype = "kpi_slam"
            if not m_val:
                if dol_m:
                    u = dol_m.group(2)[0].upper()
                    m_val = f"-${dol_m.group(1)}{u}" if is_drop else f"${dol_m.group(1)}{u}"
                elif pct_m:
                    m_val = f"-{pct_m.group(1)}%" if is_drop else f"{pct_m.group(1)}%"
            if not m_lbl:
                m_lbl = "MAJOR IMPACT" if is_drop else "KEY FIGURE"
        elif vtype == "editorial_photo":
            for kw, wiki_title in KNOWN_ENTITIES:
                if kw in low:
                    vtype = "entity_photo"
                    query = wiki_title
                    if not m_lbl:
                        m_lbl = wiki_title.upper()
                    break

    beat["visual_type"] = vtype
    beat["query"] = query
    beat["alt_query"] = alt_query
    beat["screen_tag"] = screen_tag
    beat["metric_value"] = m_val[:16]
    beat["metric_label"] = m_lbl[:34]
    return beat


def _split_narration_to_beats(narration, fallback_query, default_vtype="stock_video"):
    sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", narration) if s.strip()]
    if len(sents) <= 1:
        return [
            _auto_enrich_beat({
                "text": narration,
                "visual_type": default_vtype,
                "query": fallback_query,
                "alt_query": "",
                "screen_tag": "",
                "metric_value": "",
                "metric_label": "",
            })
        ]
    return [
        _auto_enrich_beat({
            "text": s,
            "visual_type": default_vtype,
            "query": fallback_query,
            "alt_query": "",
            "screen_tag": "",
            "metric_value": "",
            "metric_label": "",
        })
        for s in sents
    ]


def _ensure_interactive_and_outro(scenes, is_shorts):
    if not scenes:
        return scenes

    has_countdown = any(s.get("interactive_type") in ("countdown", "pause_and_spot") for s in scenes)
    has_debate = any(s.get("interactive_type") == "debate" for s in scenes)
    has_drop = any(s.get("interactive_type") == "music_drop" for s in scenes)

    n = len(scenes)
    if n >= 5:
        if not has_countdown:
            scenes[min(2, n - 2)]["interactive_type"] = "pause_and_spot" if is_shorts else "countdown"
        if not has_drop:
            scenes[min(3, n - 2)]["interactive_type"] = "music_drop"
        if not has_debate:
            scenes[max(1, n - 2)]["interactive_type"] = "debate"

    # Enable dynamic dual-host cohost banter in both Shorts (1-2 turns) and Long videos (4 turns)
    has_cohost = any(s.get("speaker") == "cohost" for s in scenes)
    if not has_cohost:
        if is_shorts and n >= 5:
            scenes[1]["speaker"] = "cohost"
            scenes[3]["speaker"] = "cohost"
        elif not is_shorts and n >= 10:
            for pos in (5, 11, 17, 21):
                if pos < n - 2:
                    scenes[pos]["speaker"] = "cohost"

    last = scenes[-1]
    last["speaker"] = "main"
    last["interactive_type"] = "none"
    last_beats = last.get("beats") or []
    full_last = " ".join(b.get("text", "") for b in last_beats).lower()
    has_cta = ("subscribe" in full_last and "like" in full_last and "share" in full_last)
    has_thanks = ("thank you for watching" in full_last or "thanks for watching" in full_last)

    if has_cta and has_thanks:
        last["tone"] = "calm"
        return scenes

    outro_line = random.choice(SHORTS_CASUAL_OUTROS if is_shorts else LONG_CASUAL_OUTROS)
    outro_beat = {
        "text": outro_line,
        "visual_type": "editorial_photo",
        "query": "dark modern studio",
        "alt_query": "abstract dark lights",
        "screen_tag": "",
        "metric_value": "",
        "metric_label": "LIKE SHARE SUBSCRIBE",
    }
    if has_cta and not has_thanks and last_beats:
        last_beats[-1]["text"] = last_beats[-1]["text"].rstrip(".!? ") + ". Thank you for watching."
        last["tone"] = "calm"
    else:
        scenes.append({
            "narration": outro_line,
            "visual_query": "dark modern studio",
            "tone": "calm",
            "highlight_text": "Like, Share & Subscribe",
            "speaker": "main",
            "interactive_type": "none",
            "beats": [outro_beat],
        })
    return scenes


def _build_slot_instructions(slot, is_shorts):
    if slot == "gta6_short":
        role_desc = "High-Energy US Gaming & GTA 6 Insider Producer — crisp commentary, leak breakdowns, and fan-reaction analysis."
        structure = """
   - Scene 1 (tone: hook, speaker: main): Immediate 3-second GTA 6 hook (2 punchy beats).
   - Scene 2 (tone: debate, speaker: cohost): Co-host challenges the leak/rumor with a sharp gamer perspective (2 beats).
   - Scene 3 (tone: analytical, speaker: main, interactive_type: pause_and_spot): "Pause right here to spot this detail" breakdown (2 beats).
   - Scene 4 (tone: excited, speaker: cohost, interactive_type: music_drop): Biggest gameplay/map reveal or creator reaction (2 beats).
   - Scene 5 (tone: urgent, speaker: main, interactive_type: debate): Split gamer poll asking viewers to comment 1 or 2 (2 beats).
   - Scene 6 (tone: calm, speaker: main): Casual ask to like, share, subscribe to Quick Shift Creative + end with "Thank you for watching." """
        return role_desc, structure

    if slot == "trending_game_short":
        role_desc = "Viral US Gaming & Esports Spotlight Host — energetic, fast-paced, zero fluff."
        structure = """
   - Scene 1 (tone: hook, speaker: main): Why everyone is suddenly playing or talking about this game (2 beats).
   - Scene 2 (tone: debate, speaker: cohost): Co-host jumps in with what makes the gameplay addictive or controversial (2 beats).
   - Scene 3 (tone: analytical, speaker: main, interactive_type: pause_and_spot): Hidden mechanic or crazy stat viewers need to see (2 beats).
   - Scene 4 (tone: excited, speaker: main, interactive_type: music_drop): The wildest community clip / moment (2 beats).
   - Scene 5 (tone: urgent, speaker: main, interactive_type: debate): "Would you play this? Comment 1 for Yes or 2 for Pass" (2 beats).
   - Scene 6 (tone: calm, speaker: main): Casual like, share, subscribe + end with "Thank you for watching." """
        return role_desc, structure

    if slot == "ai_tutorial_long":
        role_desc = "Practical AI & Automation Educator — showing everyday creators and professionals exact step-by-step AI workflows that save hours."
        structure = """
   24 rich scenes (2-3 beats each = ~60 synced visual cuts, ~1,400 spoken words):
   - Scenes 1-3: Hook — show the exact real-world result viewers can build/automate with AI today.
   - Scenes 4-8: Workflow #1 Step-by-Step (+ Scene 6 cohost asks the practical cost/setup question).
   - Scenes 9-13: Workflow #2 + Scene 10 countdown quiz ("Guess how fast this runs") + Scene 11 music_drop pro trick.
   - Scenes 14-18: Workflow #3 & Hidden Free Tools (+ Scene 16 cohost points out common mistakes to avoid).
   - Scenes 19-22: How to combine them + Scene 22 debate prompt ("Comment 1 if you'll try Workflow 1, or 2 for Workflow 2").
   - Scenes 23-24: Warm Outro — casual like, share, subscribe + "Thank you for watching." """
        return role_desc, structure

    if slot == "news_short":
        role_desc = "Fast-Paced US Viral & Tech News Producer — punchy, conversational, zero filler."
        structure = """
   - Scene 1 (tone: hook, speaker: main): Immediate 3-second breaking hook (2 beats).
   - Scene 2 (tone: debate, speaker: cohost): Co-host adds the surprising context or reaction (2 beats).
   - Scene 3 (tone: analytical, speaker: main, interactive_type: countdown): Quick 2-second viewer guess prompt (2 beats).
   - Scene 4 (tone: serious, speaker: main, interactive_type: music_drop): Big twist / real impact (2 beats).
   - Scene 5 (tone: urgent, speaker: main, interactive_type: debate): Split debate asking viewers to comment 1 or 2 (2 beats).
   - Scene 6 (tone: calm, speaker: main): Casual like, share, subscribe + end with "Thank you for watching." """
        return role_desc, structure

    # Default: "news_long" (Broad US Viral, Tech, Science & Culture News — zero single-company repeat)
    role_desc = "Flagship US Broadcast & Culture Storyteller — covering the biggest viral, tech, science, and gaming stories like Vox/ColdFusion."
    structure = """
   24 rich scenes (2-3 beats each = ~60 synced visual cuts, ~1,400 spoken words):
   - Scenes 1-3: Opening Hook — straight into today's biggest US/global shift.
   - Scenes 4-8: Deep Context & What Triggered It (+ Scene 6 cohost stat/reality check).
   - Scenes 9-13: Real-World Impact + Scene 10 countdown quiz + Scene 11 music_drop hidden twist.
   - Scenes 14-18: Winners, Losers & Industry Reaction (+ Scene 16 cohost counter-argument).
   - Scenes 19-22: What Happens Next + Scene 22 debate prompt (Comment 1 or 2).
   - Scenes 23-24: Warm Sign-Off — casual like, share, subscribe + "Thank you for watching." """
    return role_desc, structure


def _build_emergency_headline_blueprint(combined_topics, custom_topic, is_shorts, seo_keywords, active_slot):
    print(f"[ScriptAI] AI pools overloaded — activating Beat-Synced Backup for slot '{active_slot}'!")
    clean_heads = []
    for raw in combined_topics:
        h = re.sub(r"^\[[^\]]+\]\s*", "", raw).strip()
        h = re.sub(r"\s+-\s+[^-]+$", "", h).strip()
        h = _clean_narration(h)
        if len(h) > 15 and h not in clean_heads:
            clean_heads.append(h)

    if not clean_heads:
        if active_slot == "gta6_short":
            clean_heads = [
                "GTA 6 Vice City map density reveals massive open-world upgrades",
                "Rockstar Games physics and NPC AI details shock fans",
                "Why GTA 6 online economy could completely change open-world gaming",
                "Hidden details players spotted in official GTA 6 footage",
            ]
        elif active_slot == "trending_game_short":
            clean_heads = [
                "A surprise Steam hit just exploded past major AAA releases",
                "Players are praising its fast co-op gameplay and zero pay-to-win mechanics",
                "Twitch and YouTube creators are driving millions of new players",
                "Here is why this game is dominating the charts right now",
            ]
        elif active_slot == "ai_tutorial_long":
            clean_heads = [
                "How to automate repetitive daily computer tasks using free AI agents",
                "Combine Gemini and simple workflow triggers to save hours every week",
                "Turn raw research notes into polished scripts and summaries automatically",
                "Avoid the biggest mistakes beginners make when setting up AI workflows",
            ]
        else:
            clean_heads = [
                custom_topic or "Next-gen robotics and space breakthroughs reshape US tech",
                "Major digital platforms roll out new creator and AI features",
                "Engineers solve key battery and clean-energy bottlenecks",
                "Global gaming and entertainment studios rethink 2026 releases",
            ]

    lead_story = custom_topic.strip() if custom_topic else clean_heads[0]
    s2 = clean_heads[1 % len(clean_heads)]
    s3 = clean_heads[2 % len(clean_heads)]
    s4 = clean_heads[3 % len(clean_heads)]

    is_gaming_slot = active_slot in ("gta6_short", "trending_game_short")
    default_vquery = "video game controller gameplay" if is_gaming_slot else "modern computer workspace"
    cat = "gaming" if is_gaming_slot else ("ai" if active_slot == "ai_tutorial_long" else "tech")

    raw_scenes = [
        {"narration": f"Stop scrolling for a second because this is huge. {lead_story}.", "visual_query": default_vquery, "tone": "hook", "highlight_text": lead_story[:68], "speaker": "main", "interactive_type": "none"},
        {"narration": f"Hold on, look at what this actually means. {s2}. That changes everything for players and creators.", "visual_query": default_vquery, "tone": "debate", "highlight_text": s2[:68], "speaker": "cohost", "interactive_type": "none"},
        {"narration": f"Pause right here to spot the key detail most people missed. {s3}.", "visual_query": default_vquery, "tone": "analytical", "highlight_text": "PAUSE & SPOT THIS", "speaker": "main", "interactive_type": "pause_and_spot"},
        {"narration": f"And here's the wildest part of the whole story. {s4}.", "visual_query": default_vquery, "tone": "excited", "highlight_text": s4[:68], "speaker": "cohost", "interactive_type": "music_drop"},
        {"narration": "So where do you stand right now? Comment 1 if you're hyped for this, or 2 if you're skeptical.", "visual_query": default_vquery, "tone": "urgent", "highlight_text": "Comment 1 or 2 Below", "speaker": "main", "interactive_type": "debate"},
        {"narration": random.choice(SHORTS_CASUAL_OUTROS), "visual_query": "dark modern studio", "tone": "calm", "highlight_text": "Like, Share & Subscribe", "speaker": "main", "interactive_type": "none"},
    ]

    if not is_shorts:
        raw_scenes = []
        for k in range(23):
            h_pick = clean_heads[k % len(clean_heads)]
            raw_scenes.append({
                "narration": f"Here is the next key piece of the puzzle: {h_pick}. Once you see how these pieces connect in practice, the real opportunity becomes crystal clear.",
                "visual_query": default_vquery,
                "tone": "hook" if k == 0 else ("urgent" if k % 3 == 1 else "analytical"),
                "highlight_text": h_pick[:68],
                "speaker": "cohost" if k in (5, 11, 17, 20) else "main",
                "interactive_type": "countdown" if k == 9 else ("music_drop" if k == 10 else ("debate" if k == 21 else "none")),
            })
        raw_scenes.append({
            "narration": random.choice(LONG_CASUAL_OUTROS),
            "visual_query": "dark modern studio",
            "tone": "calm",
            "highlight_text": "Like, Share & Subscribe",
            "speaker": "main",
            "interactive_type": "none",
        })

    for sc in raw_scenes:
        sc["beats"] = _split_narration_to_beats(sc["narration"], sc["visual_query"])

    title = lead_story[:88]
    if is_shorts and "#shorts" not in title.lower():
        title += " #Shorts"

    tags = list(dict.fromkeys((seo_keywords or []) + ["gta 6", "gaming news", "ai automation", "tech news"]))[:16]
    return {
        "chosen_topic": lead_story,
        "slot": active_slot,
        "category": cat,
        "bulletin_badge": "GTA 6 RADAR" if active_slot == "gta6_short" else ("AI WORKFLOW" if active_slot == "ai_tutorial_long" else "DAILY BRIEF"),
        "title": title,
        "description": f"{lead_story}\n\n{CHANNEL_NAME} — US Gaming, GTA 6, AI Automation & Viral Tech Breakdowns.\n\n#QuickShiftCreative #GTA6 #AIAutomation #GamingNews",
        "tags": tags,
        "thumbnail_headline": "GTA 6 LEAK" if active_slot == "gta6_short" else ("AI AUTOMATION" if active_slot == "ai_tutorial_long" else lead_story.upper()[:22]),
        "thumbnail_subtext": "WHAT YOU MISSED",
        "thumbnail_query": default_vquery,
        "thumbnail_scene_prompt": f"Dramatic cinematic photography depicting {lead_story}, sharp central subject, high contrast neon rim lighting, clean dark space at the top, zero text.",
        "pinned_comment": "Quick vote: Comment 1 if you're hyped for this, or 2 if you're skeptical! 👇",
        "debate_card": {"option_a": "100% HYPED", "option_b": "SKEPTICAL", "question": "COMMENT 1 OR 2 BELOW"},
        "gameplay_clip_query": "GTA 6 gameplay trailer 4K" if active_slot == "gta6_short" else ("gaming gameplay montage" if is_gaming_slot else ""),
        "credit_info": {"creator_name": "", "creator_handle": "", "source_url": ""},
        "music_direction": {
            "music_query": "energetic gaming synthwave beat" if is_gaming_slot else "ambient technology electronic loop",
            "track_file": "auto",
            "mood": "gaming" if is_gaming_slot else "news",
            "intensity": "high" if is_shorts else "balanced",
            "volume_scale": 0.085,
            "reason": "High-retention editorial background bed",
        },
        "scenes": raw_scenes,
    }


def generate_video_blueprint(trending_topics, custom_topic=""):
    if not GEMINI_API_KEY:
        raise RuntimeError("GEMINI_API_KEY is missing!")

    active_slot = _get_active_slot()
    is_shorts = _check_is_shorts(active_slot)

    scene_count = "6" if is_shorts else "24"
    beats_per_scene = "2" if is_shorts else "2 to 3"
    words_per_beat = "13-16" if is_shorts else "20-26"
    duration_hint = (
        "55-62 seconds total (~165-185 spoken words across ~12 exact visual beats)"
        if is_shorts
        else "8.5 to 10 minutes total (~1,350-1,500 spoken words across ~55-65 exact visual beats)"
    )

    memory = load_strategy_memory()
    extra_headlines = [] if custom_topic else _fetch_extra_slot_headlines(active_slot)
    combined_topics = []
    for t in (trending_topics or []) + extra_headlines:
        if t and t not in combined_topics:
            combined_topics.append(t)

    blocked_entities = []
    if get_recent_blocked_entities and not custom_topic:
        try:
            blocked_entities = sorted(list(get_recent_blocked_entities()))[:25]
        except Exception:
            blocked_entities = []

    seed_for_seo = custom_topic.strip() if custom_topic else (combined_topics[0] if combined_topics else active_slot)
    seed_clean = re.sub(r"^\[[^\]]+\]\s*", "", seed_for_seo).strip()
    live_seo_keywords = fetch_youtube_autocomplete_keywords(seed_clean, max_results=14)
    print(f"[SEO-Research] Slot: {active_slot} | Live US Autocomplete ({len(live_seo_keywords)} kw): {', '.join(live_seo_keywords[:6])}")

    recent_comments = memory.get("recent_viewer_comments") or []
    comment_hint = (
        f"Real Recent Viewer Comment (react to it naturally in 1 beat if relevant): {recent_comments[0]}"
        if recent_comments
        else "Address the viewer directly as 'you' and spark debate so viewers comment."
    )

    mem_hint = (
        f"Channel Memory -> Winning topics: {', '.join(memory.get('winning_topics', [])[:4])} | "
        f"Best title hook styles: {', '.join(memory.get('winning_title_patterns', ['curiosity_contrast']))} | "
        f"Top tags: {', '.join(memory.get('winning_keywords', [])[:8])}."
    )

    blocked_hint = (
        f"ANTI-REPEAT LOCK (DO NOT pick stories about these recently covered companies/topics unless custom_topic forces it): {', '.join(blocked_entities)}"
        if blocked_entities
        else ""
    )

    if custom_topic:
        topic_block = f"MANDATORY TOPIC: {custom_topic}"
    else:
        topics_list = "\n".join(f"- {t}" for t in combined_topics[:28])
        topic_block = f"RANKED US LIVE HEADLINES & YOUTUBE DEMAND:\n{topics_list}"

    role_desc, structure_guide = _build_slot_instructions(active_slot, is_shorts)
    format_label = "YouTube Shorts (9:16 vertical, ~58s)" if is_shorts else "Long-Form Horizontal YouTube Video (16:9, 8.5-10 min)"

    is_gaming_slot = active_slot in ("gta6_short", "trending_game_short")
    gaming_rules = """
GAMING & CREATOR ATTRIBUTION RULES (ACTIVE FOR THIS SLOT):
- Write energetic, authentic US gamer commentary (talk about mechanics, map details, frame rates, community reactions, and leaks).
- Set `"gameplay_clip_query"` to a specific 3-5 word YouTube/gameplay search query (e.g., `"GTA 6 Vice City gameplay"` or `"Valorant gameplay highlights"`) so the media fetcher can pull real gameplay footage.
- If referencing a whitelisted gaming creator's reaction or gameplay clip (e.g., Asmongold, Ludwig, MoistCr1TiKaL, GTA Series Videos, NoCopyrightGameplays), populate `"credit_info"` with their exact name and `@handle`; otherwise leave `"credit_info"` strings empty `""`.
""" if is_gaming_slot else ""

    ai_tutorial_rules = """
AI & AUTOMATION TUTORIAL RULES (ACTIVE FOR THIS SLOT):
- Teach viewers practical, step-by-step things they can actually do or automate with AI right now (e.g., automating research, content creation, spreadsheets, customer replies, coding, or daily workflows).
- Break down exact tools, prompt logic, and real time-saved numbers so viewers feel they learned a high-value skill.
""" if active_slot == "ai_tutorial_long" else ""

    prompt = f"""You are the {role_desc} and Senior Documentary Video Editor for "{CHANNEL_NAME}" (Target Audience: United States).
{mem_hint}
{comment_hint}
{blocked_hint}

LIVE US YOUTUBE SEARCH KEYWORDS (weave naturally into Title, SEO Description & Tags):
{', '.join(live_seo_keywords) if live_seo_keywords else 'gta 6, gaming news, ai automation, tech news'}

Active Weekly Slot: {active_slot.upper()}
Format: {format_label}
Target Length: {duration_hint}
Structure: EXACTLY {scene_count} scenes, EACH with a `"beats"` array of {beats_per_scene} micro-beats ({words_per_beat} spoken words per beat).

Scene Structure Guide:
{structure_guide}
{gaming_rules}
{ai_tutorial_rules}
{topic_block}

100X LITERAL VISUAL-TO-VOICE MATCHING RULES (CRITICAL — MAKE IT LOOK HUMAN-EDITED!):
Every single beat MUST show the EXACT physical subject, game, or workflow being spoken in that exact sentence:
- Gaming beats: `visual_type: "stock_video"`, concrete 2-4 word `query` (e.g., `"sports car neon city"`, `"video game controller"`, `"gaming setup rgb"`), `alt_query`, and `screen_tag` (e.g., `"GTA 6 LEAK"`, `"GAMEPLAY"`, `"VICE CITY"`).
- AI Tutorial beats: `visual_type: "stock_video"`, concrete `query` (e.g., `"software developer coding screen"`, `"ai dashboard workflow"`, `"laptop automation"`), `screen_tag` (e.g., `"STEP 1"`, `"WORKFLOW"`, `"TIME SAVED"`).
- Real stock/market price moves ONLY: `visual_type: "chart_down"` or `"chart_up"`, `query: "SPY"`, `metric_value: "-100 PTS"`. NEVER use charts for gaming trailers or software updates!
- Huge standalone figures ($40B, 10 HRS SAVED): `visual_type: "kpi_slam"`, `metric_value: "10 HRS"`, `metric_label: "SAVED WEEKLY"`.
- Named person, studio, or game: `visual_type: "entity_photo"`, `query: "Rockstar Games"` (exact Wikipedia title).
- Use `stock_video` for 65-75% of beats with concrete real-world filming keywords in BOTH `query` and `alt_query`.

Interactive & Human Voice Rules:
- Sound 95% human: natural US contractions ("don't", "here's", "that's", "you're"), conversational banter between `"main"` host and `"cohost"` (use `"cohost"` on 2 scenes in Shorts and 4 scenes in Long videos for lively debate/reactions!).
- Zero AI clichés ("delve", "game-changer", "landscape", "buckle up", "revolutionary", "in conclusion", "welcome back").
- Use `interactive_type` values (`"pause_and_spot"`, `"countdown"`, `"music_drop"`, `"debate"`) to keep viewers pausing, guessing, and commenting.
- FINAL SCENE OUTRO: Warm invite to like, share, and subscribe to {CHANNEL_NAME}, ending clearly with "Thank you for watching."
- `thumbnail_headline`: ULTRA-SHORT 2 to 3 bold power words (e.g. "GTA 6 MAP", "FREE AI AGENTS", "SHOCKING SHIFT") — zero clickbait.
- `thumbnail_scene_prompt`: Vivid 20-30 word photographic prompt matching the topic (subject in center/lower-center, vibrant cinematic lighting, clean dark space at the TOP for headline, STRICTLY NO TEXT).

Return ONLY valid JSON:
{{
  "chosen_topic": "string",
  "slot": "{active_slot}",
  "category": "{'gaming' if is_gaming_slot else ('ai' if active_slot == 'ai_tutorial_long' else 'tech')}",
  "bulletin_badge": "GTA 6 RADAR",
  "title": "string",
  "description": "string",
  "tags": ["kw1", "kw2"],
  "thumbnail_headline": "GTA 6 SECRET",
  "thumbnail_subtext": "WHAT WE FOUND",
  "thumbnail_query": "neon sports car night",
  "thumbnail_scene_prompt": "Ultra-sharp photorealistic cinematic shot of a sleek retro sports car speeding down a neon-lit Miami palm boulevard at dusk, dramatic reflections, clean dark sky at the top, no text.",
  "pinned_comment": "string",
  "debate_card": {{
    "option_a": "100% HYPED",
    "option_b": "SKEPTICAL",
    "question": "COMMENT 1 OR 2 BELOW"
  }},
  "gameplay_clip_query": "GTA 6 gameplay trailer",
  "credit_info": {{
    "creator_name": "",
    "creator_handle": "",
    "source_url": ""
  }},
  "music_direction": {{
    "music_query": "energetic synthwave electronic loop",
    "track_file": "auto",
    "mood": "gaming",
    "intensity": "balanced",
    "volume_scale": 0.085,
    "reason": "short explanation"
  }},
  "scenes": [
    {{
      "tone": "hook",
      "speaker": "main",
      "interactive_type": "none",
      "highlight_text": "Short 5-word highlight",
      "beats": [
        {{
          "text": "Rockstar just hid a massive clue inside the latest Vice City footage.",
          "visual_type": "stock_video",
          "query": "neon city night palm trees",
          "alt_query": "video game controller close up",
          "screen_tag": "GTA 6 CLUE",
          "metric_value": "",
          "metric_label": ""
        }}
      ]
    }}
  ]
}}
"""

    max_tokens = 4200 if is_shorts else 8192
    models_to_try = _discover_gemini_models()
    last_error = None
    valid_tones = {"hook", "urgent", "excited", "debate", "serious", "analytical", "calm"}
    valid_inter = {"none", "countdown", "pause_and_spot", "debate", "music_drop"}

    for model in models_to_try:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={GEMINI_API_KEY}"
        gen_cfg = {"temperature": 0.75, "maxOutputTokens": max_tokens}
        if "gemma" not in model.lower():
            gen_cfg["responseMimeType"] = "application/json"

        payload = {"contents": [{"parts": [{"text": prompt}]}], "generationConfig": gen_cfg}

        for attempt in range(2):
            try:
                resp = requests.post(url, json=payload, timeout=120)
                if resp.status_code in (429, 500, 502, 503, 504):
                    last_error = f"{model} HTTP {resp.status_code} (attempt {attempt + 1})"
                    print(f"[ScriptAI] {last_error}, retrying in {5 * (attempt + 1)}s...")
                    time.sleep(5 * (attempt + 1))
                    continue
                if resp.status_code != 200:
                    last_error = f"{model} HTTP {resp.status_code}: {resp.text[:180]}"
                    break

                raw_text = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
                blueprint = _extract_json(raw_text)
                if not blueprint.get("title") or not blueprint.get("scenes"):
                    raise ValueError("Missing title or scenes")

                blueprint["slot"] = active_slot
                cat = str(blueprint.get("category", "gaming" if is_gaming_slot else "tech")).strip().lower()
                if is_gaming_slot:
                    cat = "gaming"
                elif active_slot == "ai_tutorial_long":
                    cat = "ai"
                blueprint["category"] = cat if cat in ("ai", "tech", "gaming") else "tech"

                blueprint["bulletin_badge"] = str(blueprint.get("bulletin_badge", "DAILY BRIEF")).upper().strip()[:18]
                blueprint["title"] = blueprint["title"].strip()[:98]
                if is_shorts and "#shorts" not in blueprint["title"].lower() and len(blueprint["title"]) <= 90:
                    blueprint["title"] += " #Shorts"

                raw_tags = [str(t).strip() for t in (blueprint.get("tags") or []) if str(t).strip()]
                blueprint["tags"] = list(dict.fromkeys(raw_tags + live_seo_keywords))[:16]

                blueprint["pinned_comment"] = str(
                    blueprint.get("pinned_comment", "What's your take — comment 1 or 2 below! 👇")
                ).strip()[:280]

                blueprint["thumbnail_scene_prompt"] = str(
                    blueprint.get("thumbnail_scene_prompt", "")
                ).strip()[:360]

                blueprint["gameplay_clip_query"] = str(
                    blueprint.get("gameplay_clip_query", "GTA 6 gameplay" if active_slot == "gta6_short" else "")
                ).strip()[:80]

                ci = blueprint.get("credit_info") or {}
                blueprint["credit_info"] = {
                    "creator_name": str(ci.get("creator_name", "")).strip(),
                    "creator_handle": str(ci.get("creator_handle", "")).strip(),
                    "source_url": str(ci.get("source_url", "")).strip(),
                }

                dc = blueprint.get("debate_card") or {}
                blueprint["debate_card"] = {
                    "option_a": str(dc.get("option_a", "100% HYPED")).upper().strip()[:22],
                    "option_b": str(dc.get("option_b", "SKEPTICAL")).upper().strip()[:22],
                    "question": str(dc.get("question", "COMMENT 1 OR 2 BELOW")).upper().strip()[:32],
                }

                md = blueprint.get("music_direction") or {}
                try:
                    v_scale = float(md.get("volume_scale", 0.085))
                except Exception:
                    v_scale = 0.085
                blueprint["music_direction"] = {
                    "music_query": str(md.get("music_query", "ambient electronic background loop")).strip(),
                    "track_file": str(md.get("track_file", "auto")).strip(),
                    "mood": str(md.get("mood", "gaming" if is_gaming_slot else "news")).strip().lower(),
                    "intensity": str(md.get("intensity", "balanced")).strip().lower(),
                    "volume_scale": max(0.055, min(0.115, v_scale)),
                    "reason": str(md.get("reason", "Balanced editorial music bed")).strip(),
                }

                cleaned_scenes = []
                total_beats = 0
                for idx_s, sc in enumerate(blueprint["scenes"]):
                    tone = str(sc.get("tone", "hook" if idx_s == 0 else "analytical")).strip().lower()
                    if tone not in valid_tones:
                        tone = "analytical"
                    spk = str(sc.get("speaker", "main")).strip().lower()
                    if spk not in ("main", "cohost"):
                        spk = "main"
                    itype = str(sc.get("interactive_type", "none")).strip().lower()
                    if itype not in valid_inter:
                        itype = "none"

                    raw_beats = sc.get("beats") or []
                    clean_beats = []
                    for b in raw_beats:
                        b_txt = _clean_narration(b.get("text", ""))
                        if not b_txt:
                            continue
                        clean_beats.append(_auto_enrich_beat({
                            "text": b_txt,
                            "visual_type": b.get("visual_type", "stock_video"),
                            "query": b.get("query", sc.get("visual_query", "technology")),
                            "alt_query": b.get("alt_query", ""),
                            "screen_tag": b.get("screen_tag", ""),
                            "metric_value": b.get("metric_value", ""),
                            "metric_label": b.get("metric_label", ""),
                        }))

                    if not clean_beats:
                        fallback_nar = _clean_narration(sc.get("narration", ""))
                        if not fallback_nar:
                            continue
                        clean_beats = _split_narration_to_beats(fallback_nar, sc.get("visual_query", "technology"))

                    total_beats += len(clean_beats)
                    cleaned_scenes.append({
                        "narration": " ".join(b["text"] for b in clean_beats),
                        "visual_query": clean_beats[0]["query"],
                        "tone": tone,
                        "highlight_text": _clean_narration(sc.get("highlight_text", ""))[:72],
                        "speaker": spk,
                        "interactive_type": itype,
                        "beats": clean_beats,
                    })

                cleaned_scenes = _ensure_interactive_and_outro(cleaned_scenes, is_shorts)
                blueprint["scenes"] = cleaned_scenes
                if not blueprint["scenes"]:
                    raise ValueError("Empty scenes")
                print(
                    f"[ScriptAI] Slot '{active_slot}' Blueprint ready with {model} "
                    f"({len(blueprint['scenes'])} scenes -> {total_beats} synced beats)"
                )
                return blueprint
            except Exception as e:
                last_error = f"{model} error: {e}"
                break

    print(f"[ScriptAI] Warning ({last_error})")
    return _build_emergency_headline_blueprint(combined_topics, custom_topic, is_shorts, live_seo_keywords, active_slot)
