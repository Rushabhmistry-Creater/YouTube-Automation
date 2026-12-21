import base64
import io
import json
import math
import os
import re
import requests
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont

LANCZOS = getattr(Image, "Resampling", Image).LANCZOS
BICUBIC = getattr(Image, "Resampling", Image).BICUBIC
FONT_CACHE_DIR = "/tmp/yt_thumb_fonts"

TRENDING_FONTS = {
    "Anton": {
        "google_css": "Anton",
        "github_raw": "https://raw.githubusercontent.com/google/fonts/main/ofl/anton/Anton-Regular.ttf",
    },
    "Lilita One": {
        "google_css": "Lilita+One",
        "github_raw": "https://raw.githubusercontent.com/google/fonts/main/ofl/lilitaone/LilitaOne-Regular.ttf",
    },
    "Poppins Black": {
        "google_css": "Poppins:900",
        "github_raw": "https://raw.githubusercontent.com/google/fonts/main/ofl/poppins/Poppins-Black.ttf",
    },
    "Bebas Neue": {
        "google_css": "Bebas+Neue",
        "github_raw": "https://raw.githubusercontent.com/google/fonts/main/ofl/bebasneue/BebasNeue-Regular.ttf",
    },
    "Oswald": {
        "google_css": "Oswald:700",
        "github_raw": "https://raw.githubusercontent.com/google/fonts/main/ofl/oswald/static/Oswald-Bold.ttf",
    },
    "Bangers": {
        "google_css": "Bangers",
        "github_raw": "https://raw.githubusercontent.com/google/fonts/main/ofl/bangers/Bangers-Regular.ttf",
    },
    "Noto Sans Devanagari": {
        "google_css": "Noto+Sans+Devanagari:900",
        "github_raw": "https://raw.githubusercontent.com/google/fonts/main/ofl/notosansdevanagari/NotoSansDevanagari%5Bwdth%2Cwght%5D.ttf",
    },
}

ACCENT_PALETTES = {
    "gold":  ((255, 230, 0),   (255, 160, 0)),
    "green": ((0, 255, 136),   (0, 180, 90)),
    "red":   ((255, 42, 60),   (190, 15, 35)),
    "cyan":  ((0, 229, 255),   (0, 140, 255)),
}

# Only active, reliable models to avoid silent skips
VISION_MODELS = [
    "gemini-2.5-flash",
    "gemini-2.0-flash",
    "gemini-flash-latest",
]

IMAGE_GEN_MODELS = [
    "gemini-2.5-flash-image",
    "gemini-2.0-flash-exp-image-generation",
]


def _get_slot_art_direction(topic_prompt, bulletin_badge=""):
    """Builds category-specific high-CTR visual styling (Gaming/GTA 6 vs AI Tutorial vs Viral News)."""
    slot = os.getenv("RESOLVED_VIDEO_SLOT", os.getenv("VIDEO_SLOT", "")).strip().lower()
    combined = f"{slot} {topic_prompt} {bulletin_badge}".lower()

    if "gta" in combined or slot == "gta6_short":
        return (
            "gaming",
            "GTA 6",
            "Hyper-detailed next-gen open-world video game key art style inspired by Vice City, "
            "neon sunset reflections, dramatic action framing, expressive character or exotic sports car in sharp focus, "
            "vibrant magenta-cyan-gold rim lighting, clean open sky/negative space in one upper corner for bold title",
        )
    if slot == "trending_game_short" or any(
        w in combined for w in ("game", "gaming", "ps5", "xbox", "steam", "valorant", "minecraft", "esports")
    ):
        return (
            "gaming",
            "GAMING",
            "High-energy Unreal Engine 5 cinematic video game thumbnail art, dramatic hero character or intense action scene, "
            "glowing neon rim light, rich contrast, clean uncluttered upper corner for bold title",
        )
    if slot == "ai_tutorial_long" or any(
        w in combined for w in ("ai", "automate", "automation", "workflow", "chatgpt", "gemini", "claude", "tool")
    ):
        return (
            "ai",
            "AI HACK",
            "High-CTR modern tech creator YouTube thumbnail, glowing futuristic AI interface and automation nodes, "
            "sleek dark studio glass aesthetic, electric cyan and gold rim lighting, clean dark area in upper corner for bold title",
        )
    return (
        "news",
        "BREAKING",
        "MrBeast-style ultra-sharp photorealistic 16:9 YouTube thumbnail photography, "
        "vivid high-contrast studio lighting, dramatic spotlight on the main focal subject, "
        "clean atmospheric space in the upper area for bold title",
    )


def _try_gemini_studio_bg(topic_prompt, gemini_api_key, bulletin_badge="", width=1280, height=720):
    """Generates a clean, text-free, category-tailored backdrop via Gemini with proper error logging."""
    if not topic_prompt or not gemini_api_key:
        return None

    _, _, style_desc = _get_slot_art_direction(topic_prompt, bulletin_badge)
    full_prompt = (
        f"Subject: {topic_prompt}. Style: {style_desc}. "
        f"Composition: Keep the main hero subject off-center (either right-center or lower-center) so the upper-left "
        f"or upper-right area has clean background space for big headline text. "
        f"STRICTLY NO text, NO words, NO letters, NO numbers, NO watermarks."
    )

    for model in IMAGE_GEN_MODELS:
        try:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={gemini_api_key}"
            payload = {
                "contents": [{"parts": [{"text": full_prompt}]}],
                "generationConfig": {"responseModalities": ["IMAGE"]},
            }
            r = requests.post(url, json=payload, timeout=38)
            if r.status_code != 200:
                print(f"[Thumbnail] {model} failed with status {r.status_code}: {r.text[:200]}")
                continue
            parts = r.json().get("candidates", [{}])[0].get("content", {}).get("parts", [])
            for p in parts:
                idata = p.get("inlineData") or p.get("inline_data")
                if idata and idata.get("data"):
                    raw_bytes = base64.b64decode(idata["data"])
                    im = Image.open(io.BytesIO(raw_bytes)).convert("RGB")
                    if im.width >= 512 and im.height >= 288:
                        print(f"[Thumbnail] Generated custom high-CTR backdrop via {model}!")
                        return im
        except Exception as e:
            print(f"[Thumbnail] Error with {model}: {e}")
            continue
    return None


def _gemini_vision_art_director(pil_img, headline, topic_prompt, category_tag, gemini_api_key):
    """
    Uses Gemini Vision to inspect the actual thumbnail image and decide:
    - Best text corner ('top_left', 'top_right', or 'top_center') where no face/subject is blocked
    - Exact (x, y) coordinates of the main focal subject
    - Punchiest 2-3 bold power words & high-contrast accent color
    """
    if not gemini_api_key or pil_img is None:
        return None

    try:
        preview = pil_img.resize((640, 360), LANCZOS)
        buf = io.BytesIO()
        preview.save(buf, format="JPEG", quality=82)
        b64_img = base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception as e:
        print(f"[ThumbVision] Preview encode failed: {e}")
        return None

    prompt = f"""You are a Lead YouTube Thumbnail Designer. Inspect this 16:9 thumbnail background image.
Video Topic: {topic_prompt}
Draft Headline: {headline}
Category Tag: {category_tag}

Analyze where the main subject/face/object is positioned in the image and return ONLY valid JSON:
{{
  "placement": "top_left" | "top_right" | "top_center",
  "headline_words": ["WORD1", "WORD2"],
  "kicker_badge": "SHORT TAG",
  "accent_color": "gold" | "red" | "cyan" | "green",
  "subject_x_pct": 0.68,
  "subject_y_pct": 0.56,
  "use_arrow": false,
  "use_ring": false
}}

Strict Design Rules:
1. "placement": Pick "top_left" if the main subject is on the right/center-right; pick "top_right" if the main subject is on the left; pick "top_center" if the main subject is in the lower middle. NEVER cover a face or main object with text!
2. "headline_words": 2 or 3 ULTRA-PUNCHY uppercase power words (max 15 characters combined) that trigger curiosity for this exact video.
3. "kicker_badge": 1-2 short uppercase words (max 12 chars, e.g. "GTA 6 LEAK", "AI SECRET", "BREAKING", "NEW UPDATE").
4. "accent_color": Pick the color ("gold", "red", "cyan", "green") that contrasts strongest against the background.
5. "subject_x_pct" & "subject_y_pct": Normalized coordinates (0.20 to 0.82) of the main focal detail/face.
6. Set "use_arrow" and "use_ring" to true ONLY if pointing at a specific hidden detail makes the thumbnail significantly clearer; otherwise keep them false for a clean modern look."""

    for model in VISION_MODELS:
        try:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={gemini_api_key}"
            payload = {
                "contents": [
                    {
                        "parts": [
                            {"text": prompt},
                            {"inline_data": {"mime_type": "image/jpeg", "data": b64_img}},
                        ]
                    }
                ],
                "generationConfig": {"temperature": 0.3, "responseMimeType": "application/json"},
            }
            resp = requests.post(url, json=payload, timeout=18)
            if resp.status_code != 200:
                print(f"[ThumbVision] {model} failed with status {resp.status_code}")
                continue
            raw_txt = (
                resp.json()
                .get("candidates", [{}])[0]
                .get("content", {})
                .get("parts", [{}])[0]
                .get("text", "")
                .strip()
            )
            raw_txt = re.sub(r"^```(?:json)?\s*", "", raw_txt, flags=re.IGNORECASE)
            raw_txt = re.sub(r"\s*```$", "", raw_txt)
            data = json.loads(raw_txt)
            if isinstance(data, dict) and data.get("placement") in ("top_left", "top_right", "top_center"):
                print(
                    f"[ThumbVision] Gemini ({model}) placed text at {data['placement'].upper()} "
                    f"-> {' '.join(data.get('headline_words', []))} | Target=({data.get('subject_x_pct')}, {data.get('subject_y_pct')})"
                )
                return data
        except Exception as e:
            print(f"[ThumbVision] Error with {model}: {e}")
            continue
    return None


def _contains_devanagari(text):
    return bool(re.search(r"[\u0900-\u097F]", str(text or "")))


def _download_google_font(font_name):
    os.makedirs(FONT_CACHE_DIR, exist_ok=True)
    safe_file = re.sub(r"[^a-zA-Z0-9]+", "_", font_name).strip("_") + ".ttf"
    dest = os.path.join(FONT_CACHE_DIR, safe_file)

    if os.path.exists(dest) and os.path.getsize(dest) > 10000:
        try:
            ImageFont.truetype(dest, 40)
            return dest
        except Exception:
            pass

    meta = TRENDING_FONTS.get(font_name)
    if not meta:
        return None

    try:
        r = requests.get(
            f"https://fonts.googleapis.com/css?family={meta['google_css']}",
            headers={"User-Agent": "curl/7.81.0"},
            timeout=12,
        )
        if r.status_code == 200:
            m = re.search(r"url\((https://[^)]+\.ttf)\)", r.text)
            if m:
                fr = requests.get(m.group(1), timeout=15)
                if fr.status_code == 200 and len(fr.content) > 10000:
                    with open(dest, "wb") as f:
                        f.write(fr.content)
                    ImageFont.truetype(dest, 40)
                    return dest
    except Exception:
        pass

    try:
        fr = requests.get(meta["github_raw"], timeout=15)
        if fr.status_code == 200 and len(fr.content) > 10000:
            with open(dest, "wb") as f:
                f.write(fr.content)
            ImageFont.truetype(dest, 40)
            return dest
    except Exception:
        pass

    return None


def _load_font(font_name, size):
    ttf_path = _download_google_font(font_name)
    if ttf_path:
        try:
            return ImageFont.truetype(ttf_path, size)
        except Exception:
            pass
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


def _prepare_base_image(pil_or_path, width=1280, height=720, focus_bias=0.50):
    if isinstance(pil_or_path, Image.Image):
        img = pil_or_path.convert("RGB")
    elif pil_or_path and os.path.exists(pil_or_path):
        try:
            img = Image.open(pil_or_path).convert("RGB")
        except Exception:
            img = Image.new("RGB", (width, height), (14, 18, 28))
    else:
        img = Image.new("RGB", (width, height), (14, 18, 28))

    src_ratio = img.width / max(1, img.height)
    tgt_ratio = width / height
    if src_ratio > tgt_ratio:
        new_w = int(img.height * tgt_ratio)
        left = int((img.width - new_w) * focus_bias)
        img = img.crop((left, 0, left + new_w, img.height))
    else:
        new_h = int(img.width / tgt_ratio)
        top = max(0, int((img.height - new_h) * 0.35))
        img = img.crop((0, top, img.width, top + new_h))

    img = img.resize((width, height), LANCZOS)
    # Balanced, natural enhancement so faces and textures don't look crispy/over-processed
    img = ImageEnhance.Color(img).enhance(1.18)
    img = ImageEnhance.Contrast(img).enhance(1.12)
    img = ImageEnhance.Sharpness(img).enhance(1.15)
    img = ImageEnhance.Brightness(img).enhance(1.03)
    return img


def _apply_vignette(rgba, focus_x_frac=0.50, focus_y_frac=0.56):
    width, height = rgba.size
    vignette = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    vd = ImageDraw.Draw(vignette)
    cx = int(width * focus_x_frac)
    cy = int(height * focus_y_frac)
    max_r = int(math.hypot(width, height) * 0.62)
    for step in range(18):
        frac = step / 18.0
        r_out = int(max_r * (1.0 - frac * 0.52))
        alpha = int(95 * ((1.0 - frac) ** 1.8))
        if alpha > 0 and r_out > 40:
            vd.ellipse([cx - r_out, cy - r_out, cx + r_out, cy + r_out], outline=(4, 6, 12, alpha), width=36)
    vignette = vignette.filter(ImageFilter.GaussianBlur(radius=32))
    return Image.alpha_composite(rgba, vignette)


def _add_scrim(rgba, direction="top", strength=210):
    w, h = rgba.size
    ov = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(ov)
    if direction == "top":
        end_y = int(h * 0.45)
        for y in range(0, end_y):
            p = 1.0 - (y / max(1, end_y))
            draw.line([(0, y), (w, y)], fill=(5, 7, 13, int(strength * (p ** 1.35))))
    elif direction == "left":
        end_x = int(w * 0.58)
        for x in range(0, end_x):
            p = 1.0 - (x / max(1, end_x))
            draw.line([(x, 0), (x, h)], fill=(6, 8, 15, int(strength * (p ** 1.25))))
    elif direction == "right":
        start_x = int(w * 0.42)
        span = max(1, w - start_x)
        for x in range(start_x, w):
            p = (x - start_x) / span
            draw.line([(x, 0), (x, h)], fill=(6, 8, 15, int(strength * (p ** 1.25))))
    return Image.alpha_composite(rgba, ov)


def _add_glow_spot(rgba, accent_rgb, cx, cy, rx=300, ry=240, alpha=52):
    w, h = rgba.size
    glow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    r, g, b = accent_rgb
    ImageDraw.Draw(glow).ellipse([cx - rx, cy - ry, cx + rx, cy + ry], fill=(r, g, b, alpha))
    glow = glow.filter(ImageFilter.GaussianBlur(radius=90))
    return Image.alpha_composite(rgba, glow)


def _draw_mrbeast_arrow(rgba, start_pt, end_pt, color_rgb=(255, 42, 60)):
    """Draws a sleek pointing arrow with soft shadow and clean outline."""
    shadow_layer = Image.new("RGBA", rgba.size, (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow_layer)
    x0, y0 = start_pt
    x1, y1 = end_pt
    ang = math.atan2(y1 - y0, x1 - x0)

    head_len = 34
    head_ang = math.radians(28)
    hx1 = x1 - head_len * math.cos(ang - head_ang)
    hy1 = y1 - head_len * math.sin(ang - head_ang)
    hx2 = x1 - head_len * math.cos(ang + head_ang)
    hy2 = y1 - head_len * math.sin(ang + head_ang)

    # Soft shadow
    sd.line([(x0 + 4, y0 + 6), (x1 + 4, y1 + 6)], fill=(0, 0, 0, 140), width=14)
    sd.polygon([(x1 + 4, y1 + 6), (hx1 + 4, hy1 + 6), (hx2 + 4, hy2 + 6)], fill=(0, 0, 0, 140))
    shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(radius=5))
    rgba = Image.alpha_composite(rgba, shadow_layer)

    # Crisp arrow on top
    ov = Image.new("RGBA", rgba.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    d.line([(x0, y0), (x1, y1)], fill=(255, 255, 255, 255), width=16)
    d.polygon([(x1, y1), (hx1, hy1), (hx2, hy2)], fill=(255, 255, 255, 255))
    d.line([(x0, y0), (x1, y1)], fill=(*color_rgb, 255), width=10)
    d.polygon([(x1, y1), (hx1, hy1), (hx2, hy2)], fill=(*color_rgb, 255))
    return Image.alpha_composite(rgba, ov)
