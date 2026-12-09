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
}

ACCENT_PALETTES = {
    "gold":  ((255, 230, 0),   (255, 160, 0)),
    "green": ((0, 255, 136),   (0, 180, 90)),
    "red":   ((255, 42, 60),   (190, 15, 35)),
    "cyan":  ((0, 229, 255),   (0, 140, 255)),
}

VISION_MODELS = [
    "gemini-2.5-flash",
    "gemini-3.5-flash-lite",
    "gemini-3.6-flash",
    "gemini-2.0-flash",
    "gemini-flash-latest",
]

IMAGE_GEN_MODELS = [
    "gemini-2.5-flash-image",
    "gemini-3.1-flash-image",
    "gemini-3.1-flash-lite-image",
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
    """Generates a clean, text-free, category-tailored MrBeast/high-end YouTuber backdrop via Gemini."""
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
        except Exception:
            continue
    return None


def _gemini_vision_art_director(pil_img, headline, topic_prompt, category_tag, gemini_api_key):
    """
    Uses Gemini Vision to inspect the actual thumbnail image and decide:
    - Best text corner ('top_left', 'top_right', or 'top_center') where no face/subject is blocked
    - Exact (x, y) coordinates of the main focal subject for the pointing arrow & focus ring
    - Punchiest 2-3 bold power words & high-contrast accent color
    """
    if not gemini_api_key or pil_img is None:
        return None

    try:
        preview = pil_img.resize((640, 360), LANCZOS)
        buf = io.BytesIO()
        preview.save(buf, format="JPEG", quality=82)
        b64_img = base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception:
        return None

    prompt = f"""You are MrBeast's Lead YouTube Thumbnail Designer. Inspect this 16:9 thumbnail background image.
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
  "use_arrow": true,
  "use_ring": true
}}

Strict Design Rules:
1. "placement": Pick "top_left" if the main subject is on the right/center-right; pick "top_right" if the main subject is on the left; pick "top_center" if the main subject is in the lower middle. NEVER cover a face or main object with text!
2. "headline_words": 2 or 3 ULTRA-PUNCHY uppercase power words (max 15 characters combined) that trigger curiosity for this exact video.
3. "kicker_badge": 1-2 short uppercase words (max 12 chars, e.g. "GTA 6 LEAK", "AI SECRET", "BREAKING", "NEW UPDATE").
4. "accent_color": Pick the color ("gold", "red", "cyan", "green") that contrasts strongest against the background.
5. "subject_x_pct" & "subject_y_pct": Normalized coordinates (0.20 to 0.82) of the most interesting visual detail/face in the photo so our arrow/ring points right at it."""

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
        except Exception:
            continue
    return None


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
    img = ImageEnhance.Color(img).enhance(1.38)
    img = ImageEnhance.Contrast(img).enhance(1.24)
    img = ImageEnhance.Sharpness(img).enhance(1.52)
    img = ImageEnhance.Brightness(img).enhance(1.05)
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
        alpha = int(112 * ((1.0 - frac) ** 1.8))
        if alpha > 0 and r_out > 40:
            vd.ellipse([cx - r_out, cy - r_out, cx + r_out, cy + r_out], outline=(4, 6, 12, alpha), width=36)
    vignette = vignette.filter(ImageFilter.GaussianBlur(radius=30))
    return Image.alpha_composite(rgba, vignette)


def _add_scrim(rgba, direction="top", strength=220):
    w, h = rgba.size
    ov = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(ov)
    if direction == "top":
        end_y = int(h * 0.48)
        for y in range(0, end_y):
            p = 1.0 - (y / max(1, end_y))
            draw.line([(0, y), (w, y)], fill=(5, 7, 13, int(strength * (p ** 1.35))))
    elif direction == "left":
        end_x = int(w * 0.62)
        for x in range(0, end_x):
            p = 1.0 - (x / max(1, end_x))
            draw.line([(x, 0), (x, h)], fill=(6, 8, 15, int(strength * (p ** 1.2))))
    elif direction == "right":
        start_x = int(w * 0.38)
        span = max(1, w - start_x)
        for x in range(start_x, w):
            p = (x - start_x) / span
            draw.line([(x, 0), (x, h)], fill=(6, 8, 15, int(strength * (p ** 1.2))))
    return Image.alpha_composite(rgba, ov)


def _add_glow_spot(rgba, accent_rgb, cx, cy, rx=300, ry=240, alpha=64):
    w, h = rgba.size
    glow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    r, g, b = accent_rgb
    ImageDraw.Draw(glow).ellipse([cx - rx, cy - ry, cx + rx, cy + ry], fill=(r, g, b, alpha))
    glow = glow.filter(ImageFilter.GaussianBlur(radius=85))
    return Image.alpha_composite(rgba, glow)


def _draw_mrbeast_arrow(rgba, start_pt, end_pt, color_rgb=(255, 42, 60)):
    """Draws a chunky, bold YouTube-creator pointing arrow with black outline."""
    layer = Image.new("RGBA", rgba.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    x0, y0 = start_pt
    x1, y1 = end_pt
    ang = math.atan2(y1 - y0, x1 - x0)

    draw.line([(x0, y0), (x1, y1)], fill=(0, 0, 0, 240), width=26)
    draw.line([(x0, y0), (x1, y1)], fill=(*color_rgb, 255), width=14)

    head_len = 48
    p1 = (x1 + int(math.cos(ang) * 10), y1 + int(math.sin(ang) * 10))
    p2 = (x1 - int(math.cos(ang - 0.55) * head_len), y1 - int(math.sin(ang - 0.55) * head_len))
    p3 = (x1 - int(math.cos(ang + 0.55) * head_len), y1 - int(math.sin(ang + 0.55) * head_len))

    draw.polygon([p1, p2, p3], fill=(*color_rgb, 255), outline=(0, 0, 0, 245))
    draw.line([p1, p2, p3, p1], fill=(0, 0, 0, 245), width=6)
    return Image.alpha_composite(rgba, layer)


def _draw_focus_ring(rgba, cx, cy, radius=112, color_rgb=(255, 42, 60)):
    """Draws a glowing focal target ring around the key subject."""
    glow = Image.new("RGBA", rgba.size, (0, 0, 0, 0))
    ImageDraw.Draw(glow).ellipse(
        [cx - radius, cy - radius, cx + radius, cy + radius],
        outline=(*color_rgb, 185),
        width=18,
    )
    glow = glow.filter(ImageFilter.GaussianBlur(radius=14))
    rgba = Image.alpha_composite(rgba, glow)

    ring = Image.new("RGBA", rgba.size, (0, 0, 0, 0))
    ImageDraw.Draw(ring).ellipse(
        [cx - radius, cy - radius, cx + radius, cy + radius],
        outline=(*color_rgb, 248),
        width=9,
    )
    return Image.alpha_composite(rgba, ring)


def _draw_kicker_pill(rgba, badge_text, accent_rgb, align="left", x_anchor=46, y_top=24):
    """Draws a crisp, bold category tag pill above the main headline (e.g. GTA 6 LEAK, AI HACK)."""
    clean_badge = re.sub(r"[#*|`~\"']", "", str(badge_text or "")).strip().upper()[:16]
    if not clean_badge:
        return rgba

    font = _load_font("Poppins Black", 30)
    tmp = Image.new("RGBA", (600, 80), (0, 0, 0, 0))
    td = ImageDraw.Draw(tmp)
    tw = int(td.textlength(clean_badge, font=font))
    pad_x, pad_y = 22, 8
    pill_w = tw + pad_x * 2
    pill_h = 46

    layer = Image.new("RGBA", rgba.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)

    if align == "center":
        px = (rgba.width - pill_w) // 2
    elif align == "right":
        px = rgba.width - pill_w - x_anchor
    else:
        px = x_anchor

    # Contrasting text color inside bright badge pill
    lum = 0.299 * accent_rgb[0] + 0.587 * accent_rgb[1] + 0.114 * accent_rgb[2]
    txt_col = (10, 12, 18, 255) if lum > 145 else (255, 255, 255, 255)

    draw.rounded_rectangle(
        [px + 4, y_top + 4, px + pill_w + 4, y_top + pill_h + 4],
        radius=12,
        fill=(0, 0, 0, 210),
    )
    draw.rounded_rectangle(
        [px, y_top, px + pill_w, y_top + pill_h],
        radius=12,
        fill=(*accent_rgb, 255),
        outline=(0, 0, 0, 255),
        width=4,
    )
    draw.text((px + pad_x, y_top + pad_y - 2), clean_badge, font=font, fill=txt_col)
    return Image.alpha_composite(rgba, layer)


def _punchy_words(headline, max_words=3):
    clean = re.sub(r"[#*|`~\"']", "", str(headline or "BIG SHIFT")).strip().upper()
    words = [w for w in clean.split() if w]
    if not words:
        return ["BIG", "SHIFT"]
    return words[:max_words]


def _pick_power_word_index(words):
    for i, w in enumerate(words):
        if re.search(r"[\d$%?]", w):
            return i
    return len(words) - 1


def _render_tilted_3d_headline(
    canvas_w,
    lines,
    font_name,
    accent_rgb,
    max_text_w=1120,
    tilt_deg=-2.5,
    start_sz=154,
    align="center",
):
    """Renders massive, crisp 3D-extruded headline text onto a transparent RGBA layer."""
    tmp = Image.new("RGBA", (canvas_w, 460), (0, 0, 0, 0))
    td = ImageDraw.Draw(tmp)

    font, sz = _load_font(font_name, 74), 74
    for try_sz in range(start_sz, 66, -4):
        f = _load_font(font_name, try_sz)
        widest = max(td.textlength(" ".join(ln), font=f) for ln in lines)
        if widest <= max_text_w:
            font, sz = f, try_sz
            break

    all_words = [w for ln in lines for w in ln]
    power_global = _pick_power_word_index(all_words)
    stroke_w = max(10, sz // 10)
    line_h = int(sz * 1.10)
    space_w = int(td.textlength(" ", font=font))

    layer_h = line_h * len(lines) + 84
    text_layer = Image.new("RGBA", (canvas_w, layer_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(text_layer)

    offset = 0
    for idx_l, ln in enumerate(lines):
        full_w = int(draw.textlength(" ".join(ln), font=font))
        if align == "center":
            cur_x = (canvas_w - full_w) // 2
        elif align == "right":
            cur_x = max(24, canvas_w - full_w - 44)
        else:
            cur_x = 44
        cur_y = 24 + idx_l * line_h

        for j, word in enumerate(ln):
            is_power = (offset + j == power_global)
            fill_col = (*accent_rgb, 255) if is_power else (255, 255, 255, 255)

            for depth in (11, 8, 4):
                draw.text(
                    (cur_x + depth, cur_y + depth),
                    word,
                    font=font,
                    fill=(0, 0, 0, 220),
                    stroke_width=stroke_w,
                    stroke_fill=(0, 0, 0, 220),
                )
            draw.text(
                (cur_x, cur_y),
                word,
                font=font,
                fill=fill_col,
                stroke_width=stroke_w,
                stroke_fill=(8, 10, 16, 255),
            )
            cur_x += int(draw.textlength(word, font=font)) + space_w
        offset += len(ln)

    if abs(tilt_deg) > 0.1:
        text_layer = text_layer.rotate(tilt_deg, resample=BICUBIC, expand=True)
    return text_layer


def create_thumbnail(
    bg_image_path,
    headline,
    subtext="",
    output_path="output/thumbnail.jpg",
    bulletin_badge="DAILY BRIEF",
    font_name="Anton",
    layout="mrbeast_top_boom",
    accent="gold",
    topic_prompt="",
    gemini_api_key="",
):
    """
    AI-Directed High-End YouTuber / MrBeast-Style Thumbnail Engine:
    1. Generates category-tailored backdrop (GTA 6 / Gaming, AI Tutorial, or Viral News) or polishes real image.
    2. Uses Gemini Vision to inspect the actual image and auto-place massive bold 3D text in
       top-left, top-right, or top-center so the main subject/character is never covered.
    3. Points glowing arrows & focal rings straight at the detected subject.
    """
    os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
    width, height = 1280, 720
    _, default_kicker, _ = _get_slot_art_direction(topic_prompt or headline, bulletin_badge)

    # 1. Generate custom category-tailored backdrop via Gemini Image API or load/polish real photo
    ai_bg = _try_gemini_studio_bg(
        topic_prompt or headline,
        gemini_api_key,
        bulletin_badge=bulletin_badge,
        width=width,
        height=height,
    )
    bg_source = ai_bg if ai_bg is not None else bg_image_path
    focus_bias = 0.30 if layout == "upper_left_hero" else 0.50
    base_pil = _prepare_base_image(bg_source, width=width, height=height, focus_bias=focus_bias)

    # 2. Ask Gemini Vision to analyze the image and pick optimal corner placement & focal target
    vision_plan = _gemini_vision_art_director(
        base_pil,
        headline=headline,
        topic_prompt=topic_prompt or headline,
        category_tag=default_kicker,
        gemini_api_key=gemini_api_key,
    )

    if vision_plan:
        placement = vision_plan.get("placement", "top_left")
        raw_words = [
            re.sub(r"[#*|`~\"']", "", str(w)).strip().upper()
            for w in (vision_plan.get("headline_words") or [])
            if str(w).strip()
        ]
        words = raw_words[:3] if raw_words else _punchy_words(headline, max_words=3)
        kicker_text = str(vision_plan.get("kicker_badge") or default_kicker).strip().upper()[:16]
        chosen_accent = vision_plan.get("accent_color") if vision_plan.get("accent_color") in ACCENT_PALETTES else accent
        subj_x = int(width * max(0.20, min(0.82, float(vision_plan.get("subject_x_pct", 0.66)))))
        subj_y = int(height * max(0.28, min(0.80, float(vision_plan.get("subject_y_pct", 0.56)))))
        use_arrow = bool(vision_plan.get("use_arrow", True))
        use_ring = bool(vision_plan.get("use_ring", True))
    else:
        placement = "top_left" if layout == "upper_left_hero" else "top_center"
        words = _punchy_words(headline, max_words=3)
        kicker_text = default_kicker
        chosen_accent = accent
        subj_x = int(width * (0.70 if placement == "top_left" else 0.50))
        subj_y = int(height * 0.58)
        use_arrow = layout in ("mrbeast_top_boom", "upper_left_hero")
        use_ring = layout in ("mrbeast_top_boom", "minimal_big_stat")

    accent_rgb, _ = ACCENT_PALETTES.get(chosen_accent, ACCENT_PALETTES["gold"])
    arrow_col = (255, 42, 60) if chosen_accent != "red" else (255, 230, 0)

    rgba = base_pil.convert("RGBA")
    rgba = _apply_vignette(rgba, focus_x_frac=subj_x / width, focus_y_frac=subj_y / height)
    rgba = _add_glow_spot(rgba, accent_rgb, cx=subj_x, cy=subj_y, rx=340, ry=260, alpha=68)

    if layout == "split_vs_drama":
        tint = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        td = ImageDraw.Draw(tint)
        td.rectangle([0, 0, width // 2, height], fill=(0, 140, 255, 42))
        td.rectangle([width // 2, 0, width, height], fill=(255, 45, 65, 46))
        td.line([(width // 2, 0), (width // 2, height)], fill=(255, 230, 0, 220), width=8)
        rgba = Image.alpha_composite(rgba, tint)

    # 3. Render ultra-bold 3D headline in the Gemini-selected clear zone (Top-Left, Top-Right, or Top-Center)
    if placement == "top_left":
        lines = [[w] for w in words[:3]] if len(words) >= 2 else [words]
        rgba = _add_scrim(rgba, direction="left", strength=230)
        rgba = _draw_kicker_pill(rgba, kicker_text, accent_rgb, align="left", x_anchor=44, y_top=22)
        txt_img = _render_tilted_3d_headline(
            680, lines, font_name, accent_rgb, max_text_w=600, tilt_deg=-2.0, start_sz=142, align="left"
        )
        rgba.alpha_composite(txt_img, (16, 74))
        arrow_start = (450, min(460, 110 + txt_img.height))

    elif placement == "top_right":
        lines = [[w] for w in words[:3]] if len(words) >= 2 else [words]
        rgba = _add_scrim(rgba, direction="right", strength=230)
        rgba = _draw_kicker_pill(rgba, kicker_text, accent_rgb, align="right", x_anchor=44, y_top=22)
        txt_img = _render_tilted_3d_headline(
            680, lines, font_name, accent_rgb, max_text_w=600, tilt_deg=2.0, start_sz=142, align="right"
        )
        rgba.alpha_composite(txt_img, (width - txt_img.width - 16, 74))
        arrow_start = (width - 450, min(460, 110 + txt_img.height))

    else:
        lines = [words] if len(words) <= 3 else [words[:2], words[2:]]
        rgba = _add_scrim(rgba, direction="top", strength=225)
        rgba = _draw_kicker_pill(rgba, kicker_text, accent_rgb, align="center", y_top=18)
        txt_img = _render_tilted_3d_headline(
            width, lines, font_name, accent_rgb, max_text_w=1140, tilt_deg=-2.2, start_sz=152, align="center"
        )
        tx = (width - txt_img.width) // 2
        rgba.alpha_composite(txt_img, (tx, 68))
        arrow_start = (max(240, subj_x - 220), min(340, 74 + txt_img.height))

    # 4. Draw MrBeast pointing arrow & glowing focus ring onto the exact subject
    if use_arrow and math.hypot(subj_x - arrow_start[0], subj_y - arrow_start[1]) >= 130:
        end_x = int(subj_x - math.copysign(65, subj_x - arrow_start[0]))
        end_y = int(subj_y - 45)
        rgba = _draw_mrbeast_arrow(rgba, arrow_start, (end_x, end_y), color_rgb=arrow_col)

    if use_ring:
        rgba = _draw_focus_ring(rgba, cx=subj_x, cy=subj_y, radius=114, color_rgb=arrow_col)

    final_rgb = rgba.convert("RGB")
    final_rgb.save(output_path, "JPEG", quality=94, optimize=True)
    print(
        f"[Thumbnail] Saved 1280x720 AI-Directed Thumbnail -> {output_path} | "
        f"Zone: {placement.upper()} | Font: {font_name} | Accent: {chosen_accent}"
    )
    return output_path
