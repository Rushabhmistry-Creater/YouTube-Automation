import os

try:
    from dotenv import load_dotenv
    if os.path.exists("config.env"):
        load_dotenv("config.env")
    elif os.path.exists(".env"):
        load_dotenv(".env")
except ImportError:
    pass

PROJECT_NAME = "My automation YT"
CHANNEL_NAME = "RM Spotlight 360"
TARGET_REGION = "US"

# 1. API KEYS & CREDENTIALS
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
PIXABAY_API_KEY = os.getenv("PIXABAY_API_KEY", "").strip()
YOUTUBE_TOKEN_JSON = os.getenv("YOUTUBE_TOKEN_JSON", "").strip()
YOUTUBE_API_KEY = os.getenv("YOUTUBE_API_KEY", "").strip()
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()

# 2. FINAL DAILY 6 VIDEOS MIX: 2 LONG + 4 SHORTS EVERY DAY (42 Videos/Week)
VIDEO_SLOT = os.getenv("VIDEO_SLOT", "auto").strip().lower()
NEWS_CATEGORY = os.getenv("NEWS_CATEGORY", "auto").strip().lower()
VIDEO_FORMAT = os.getenv("VIDEO_FORMAT", "horizontal").strip().lower()
VOICE_STYLE = os.getenv("VOICE_STYLE", "male_us").strip().lower()
PRIVACY_STATUS = os.getenv("PRIVACY_STATUS", "public").strip().lower()
CUSTOM_TOPIC = os.getenv("CUSTOM_TOPIC", "").strip()

WEEKLY_SLOT_TARGETS = {
    "gaming_clip_short": 21,  # 3 Shorts/day -> YouTube Gameplay/Stream Clips (No AI voiceover + Creator Shoutout)
    "news_short": 7,          # 1 Short/day  -> Breaking News Feed Short
    "news_long": 7,           # 1 Long/day   -> Daily & Latest Viral News Deep Dive
    "ai_tutorial_long": 7,    # 1 Long/day   -> Practical AI Tutorial (What you can build/automate with AI)
}

# 3. DIRECTORIES & STATE FILES
WORK_DIR = "temp_work"
OUTPUT_DIR = "output"
HISTORY_FILE = "history.json"
STRATEGY_FILE = "strategy_memory.json"
TOKEN_FILE = "token.json"

# 4. US NEURAL VOICES & ANTI-CRASH TTS SETTINGS (For Longs, News Short & Clip End Outro)
VOICE_MAP = {
    "male_us": "en-US-AndrewNeural",
    "deep_us": "en-US-ChristopherNeural",
    "female_us": "en-US-AvaNeural",
    "cohost_us": "en-US-EmmaNeural",
}

FALLBACK_VOICES = [
    "en-US-GuyNeural",
    "en-US-AriaNeural",
    "en-US-BrianNeural",
    "en-US-JennyNeural",
]

TTS_CONCURRENCY_LIMIT = 2
TTS_BEAT_DELAY_SEC = 0.65
TTS_MAX_RETRIES = 3

# 5. SEMANTIC ANTI-REPEAT LOCK
ANTI_REPEAT_LOOKBACK = int(os.getenv("ANTI_REPEAT_LOOKBACK", "24"))
TOPIC_COOLDOWN_HOURS = int(os.getenv("TOPIC_COOLDOWN_HOURS", "120"))

# 6. CREATOR CLIP ENGINE & SCORING SETTINGS (1.0 to 1.5 Min Clips + Mention/Shoutout)
CLIP_MIN_SEC = 60.0    # 1 minute minimum
CLIP_MAX_SEC = 84.0    # ~1.4 minutes (+ ~3.8s Like/Share/Subscribe outro = ~88s total Short)

# Whitelisted Creators who permit fan clips / reactions (Add any @handle here)
CLIP_CREATORS_WHITELIST = [
    {"name": "IShowSpeed", "handle": "@IShowSpeed"},
    {"name": "KaiCenatLive", "handle": "@KaiCenatLive"},
    {"name": "MrBeastGaming", "handle": "@MrBeastGaming"},
    {"name": "CaseOh", "handle": "@CaseOh_"},
    {"name": "xQcOW", "handle": "@xQcOW"},
    {"name": "SypherPK", "handle": "@SypherPK"},
    {"name": "TypicalGamer", "handle": "@TypicalGamer"},
    {"name": "NickEh30", "handle": "@NickEh30"},
    {"name": "Shroud", "handle": "@Shroud"},
    {"name": "TimTheTatman", "handle": "@TimTheTatman"},
    {"name": "Jynxzi", "handle": "@Jynxzi"},
    {"name": "LazarBeam", "handle": "@LazarBeam"},
    {"name": "Dream", "handle": "@Dream"},
    {"name": "DanTDM", "handle": "@DanTDM"},
    {"name": "CourageJD", "handle": "@CourageJD"},
    {"name": "Clix", "handle": "@Clix"},
    {"name": "Ninja", "handle": "@Ninja"},
    {"name": "Valkyrae", "handle": "@Valkyrae"},
    {"name": "DrLupo", "handle": "@DrLupo"},
    {"name": "Fresh", "handle": "@Fresh"},
    {"name": "Markiplier", "handle": "@Markiplier"},
    {"name": "Jacksepticeye", "handle": "@Jacksepticeye"},
    {"name": "CoryxKenshin", "handle": "@CoryxKenshin"},
    {"name": "Berleezy", "handle": "@Berleezy"},
    {"name": "Agent00", "handle": "@Agent00"},
]

APPROVED_GAMING_CREATORS = CLIP_CREATORS_WHITELIST

TRENDING_GAME_KEYWORDS = (
    "gta 6", "gta vi", "grand theft auto", "vice city", "rockstar",
    "valorant", "minecraft", "fortnite", "elden ring", "cyberpunk",
    "warzone", "call of duty", "marvel rivals", "black myth", "roblox",
    "ps5", "xbox", "steam", "gameplay", "trailer", "reacts", "reaction",
    "boss fight", "speedrun", "horror game", "new game", "esports",
)

GAMING_SUBREDDITS = ["GTA6", "GTA", "gaming", "pcgaming", "PS5", "Games"]

AI_TUTORIAL_TOPICS_SEED = [
    "Real things you can automate with AI right now to save 10 hours a week",
    "Free AI tools that replace expensive software step by step",
    "How to build automated AI agents for daily work with zero coding",
    "Hidden Gemini, ChatGPT, and Claude workflows anyone can use today",
    "How creators and businesses automate video, research, and emails with AI",
]

AUTO_CREDIT_FOOTER = (
    "\n----------------------------------------\n"
    "🔥 Huge Shoutout & Full Credit to {creator_name} ({creator_handle})!\n"
    "📺 Original Channel: {creator_handle}\n"
    "🔗 Watch Full Original Video: {source_url}\n"
    "Go subscribe and support {creator_handle}! Edited & curated by {channel_name}.\n"
    "----------------------------------------\n"
)

# 7. 48-HOUR SMART SELF-HEALING SEO BRAIN (Quota-Safe for 6 Daily Uploads)
ENABLE_48H_SEO_AUDIT = os.getenv("ENABLE_48H_SEO_AUDIT", "true").strip().lower() == "true"
SEO_LOOKBACK_HOURS = 48
SEO_MIN_AGE_HOURS = 6
SEO_LOW_VIEW_THRESHOLD = 350
SEO_MAX_UPDATES_PER_VIDEO = 2
SEO_MAX_UPDATES_PER_RUN = 1     # Keeps 6 daily uploads safely inside YouTube's 10,000 daily API quota

# 8. VIEWER & TELEGRAM INTERACTIVE CONTROLS
ENABLE_DUAL_HOST_DEBATE = True
ENABLE_AUTO_PINNED_COMMENT = True
ENABLE_PAUSE_AND_SPOT = True
TELEGRAM_APPROVAL_TIMEOUT = int(os.getenv("TELEGRAM_APPROVAL_TIMEOUT", "180"))

YOUTUBE_CATEGORIES = {
    "tech": "28",
    "ai": "28",
    "ai_tutorial": "28",
    "gaming": "20",
    "gta6": "20",
    "news": "25",
    "entertainment": "24",
}


def is_short_slot():
    return VIDEO_FORMAT == "shorts" or VIDEO_SLOT.endswith("_short")


def get_resolution():
    if is_short_slot():
        return (1080, 1920)
    return (1920, 1080)
