import functools
import logging
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import List

from faster_whisper import WhisperModel

logger = logging.getLogger("pipeline.captions")

# Load model globally to avoid reloading on every scene
# We use 'base' for speed — it supplies word TIMINGS only; the displayed words
# come from the known scene_text, so transcription typos can't reach the screen.
_model = None

# Latin power words that get the accent color + larger size
_POWER_WORDS_EN = {
    "erased", "buried", "classified", "vanished", "suppressed", "deleted",
    "rewritten", "sealed", "redacted", "exposed", "banned", "forbidden",
    "secret", "secrets", "hidden", "never", "impossible", "lie", "lies",
    "killed", "death", "dead", "cursed", "haunted", "destroyed", "stolen",
    "silenced", "censored", "untouched", "lost", "warning",
}

# Arabic power words (matched without diacritics)
_POWER_WORDS_AR = {
    "سري", "سرية", "أسرار", "سر", "ممنوع", "ممنوعة", "مخفية", "مخفي", "مخفي", "اختفى",
    "اختفوا", "اندثر", "اندثرت", "قتل", "قتلوا", "موت", "مات", "ماتوا", "انتهى",
    "انتهت", "دمر", "دمروا", "حقيقة", "الحقيقة", "كذب", "كذبة", "خطر", "تحذير",
    "ملعون", "ملعونة", "لعنة", "مسروق", "مسروقة", "ضاع", "ضاعت", "مفقود", "مفقودة",
    "محرقة", "احترقت", "غرق", "غرقت", "ثورة", "انهيار", "انهارت", "سقط", "سقطت",
    "مذبحة", "حرب", "مجاعة", "طرد", "طردوا", "هجر", "هجروا", "قيد", "اعتقل",
}

POWER_WORDS = _POWER_WORDS_EN | _POWER_WORDS_AR

_DEFAULT_ACCENT = "&H0000D7FF"  # gold

# Arabic diacritics (harakat), tatweel and Quranic marks — stripped before
# matching/display so "سِرّ" and "سر" compare equal.
_ARABIC_DIACRITICS = re.compile(r"[\u0610-\u061A\u064B-\u065F\u0670\u0640]")
_ARABIC_RANGE = re.compile(r"[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF\uFB50-\uFDFF\uFE70-\uFEFF]")


def has_arabic(text: str) -> bool:
    return bool(_ARABIC_RANGE.search(text or ""))


def _bare_word(word: str) -> str:
    """Normalise a word for POWER_WORDS / emphasis matching (Latin + Arabic)."""
    w = _ARABIC_DIACRITICS.sub("", word or "")
    return re.sub(r"[^\w']", "", w, flags=re.UNICODE).lower()


def get_whisper_model():
    global _model
    if _model is None:
        logger.info("Loading Whisper model for word-level captions...")
        # device="cuda" if available, else "cpu"
        _model = WhisperModel("base", device="cpu", compute_type="int8")
    return _model


def format_ass_time(seconds: float) -> str:
    """Format seconds into ASS time format: H:MM:SS.cs"""
    seconds = max(0.0, seconds)
    h = int(seconds // 3600)
    s = int(seconds % 60)
    cs = int(round((seconds - int(seconds)) * 100))
    if cs == 100:
        s += 1
        cs = 0
    m = int((seconds % 3600) // 60) + s // 60
    s = s % 60
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _ass_color_tag(color: str) -> str:
    """'&H0000FFFF' / '&HFFFF00' → override-tag form '&H0000FFFF&' (BBGGRR)."""
    hexpart = re.sub(r"[^0-9A-Fa-f]", "", color or "")
    if len(hexpart) >= 6:
        hexpart = hexpart[-6:]
    else:
        hexpart = "00D7FF"
    return f"&H00{hexpart}&"


def _ass_color_style(color: str) -> str:
    """Same, but full 8-digit AABBGGRR form for the [V4+ Styles] section."""
    hexpart = re.sub(r"[^0-9A-Fa-f]", "", color or "")
    if len(hexpart) >= 6:
        hexpart = hexpart[-6:]
    else:
        hexpart = "00D7FF"
    return f"&H00{hexpart}"


def _shape_visual(text: str) -> str:
    """Shape Arabic + reorder to visual (LTR) order with arabic_reshaper/python-bidi.
    Used only for renderers whose libass has no bidi (photos/text are drawn LTR)."""
    try:
        import arabic_reshaper
        from bidi.algorithm import get_display
    except Exception as e:
        logger.warning(f"arabic_reshaper/python-bidi missing ({e}) — Arabic order may be wrong")
        return text
    if not has_arabic(text):
        return text
    return get_display(arabic_reshaper.reshape(text))


@functools.lru_cache(maxsize=8)
def ass_bidi_supported(fonts_dir: str = "", font_name: str = "Tajawal") -> bool:
    """Detect whether this ffmpeg's libass applies Unicode bidi (RTL order).

    Renders 'ا MMM' (logical) and checks which side holds the heavier 'MMM'
    cluster. With bidi the cluster sits LEFT of the alif (centroid < center);
    without bidi libass draws logical order left-to-right (centroid > center).
    On any error we assume bidi works (standard libass build on GitHub Actions).
    """
    ass = (
        "[Script Info]\nScriptType: v4.00+\nPlayResX: 240\nPlayResY: 120\n"
        "ScaledBorderAndShadow: yes\nWrapStyle: 2\n\n[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Cap,{font_name},52,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,-1,0,0,0,100,100,0,0,1,0,0,5,0,0,0,1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        "Dialogue: 0,0:00:00.00,0:00:01.00,Cap,,0,0,0,,{\\an5\\pos(120,60)}ا MMM\n"
    )
    try:
        with tempfile.TemporaryDirectory() as td:
            ass_path = os.path.join(td, "probe.ass")
            png_path = os.path.join(td, "probe.png")
            with open(ass_path, "w", encoding="utf-8") as f:
                f.write(ass)
            vf = f"ass='{ass_path}'"
            if fonts_dir and os.path.isdir(fonts_dir):
                vf += f":fontsdir='{fonts_dir}'"
            subprocess.run(
                ["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                 "color=c=black:s=240x120:r=10:d=0.2", "-vf", vf,
                 "-frames:v", "1", png_path, "-y"],
                check=True, capture_output=True, timeout=30,
            )
            from PIL import Image
            im = Image.open(png_path).convert("L")
            w, h = im.size
            px = im.load()
            total = 0.0
            weighted = 0.0
            for y in range(h):
                for x in range(w):
                    v = px[x, y]
                    if v > 100:
                        total += v
                        weighted += v * x
            if total <= 0:
                return True
            centroid = weighted / total
            has_bidi = centroid < (w / 2)
            logger.info(f"libass bidi probe: centroid={centroid:.1f} → bidi={has_bidi}")
            return has_bidi
    except Exception as e:
        logger.warning(f"libass bidi probe failed ({e}) — assuming bidi supported")
        return True


def _display_word(word: str) -> str:
    """Strip diacritics + noisy punctuation; UPPERCASE Latin, keep Arabic as-is."""
    w = _ARABIC_DIACRITICS.sub("", word or "")
    w = w.strip().strip(".,;:!?،؛؟\"'«»")
    return w.upper() if not has_arabic(w) else w


def _fmt_word(word: str, accent_tag: str, highlight: bool, emphasis: set = None) -> str:
    """Render one word with optional accent highlight / power-word pop.
    Director-Mode `emphasis` words (model-chosen) always get the accent pop."""
    bare = _bare_word(word)
    shown = _display_word(word)
    if not shown:
        return ""
    if bare in POWER_WORDS or (emphasis and bare in emphasis):
        return f"{{\\c{accent_tag}\\fs126}}{shown}{{\\fs112\\c&H00FFFFFF&}}"
    if highlight:
        return f"{{\\c{accent_tag}}}{shown}{{\\c&H00FFFFFF&}}"
    return shown


def _phrase_text(phrase_words: list, active_idx: int, accent_tag: str, emphasis: set,
                 pre_shape: bool = False) -> str:
    """Render a whole on-screen phrase with the currently-spoken word highlighted
    (karaoke). Active word = accent + quick scale-pop (returns to 100% so the line
    doesn't permanently reflow). POWER/emphasis words stay accent throughout.
    With pre_shape=True (libass without bidi) the words are shaped and placed in
    visual order manually; otherwise libass/fribidi handles the RTL order."""
    items = list(enumerate(phrase_words))
    if pre_shape:
        items = list(reversed(items))
    parts = []
    for k, w in items:
        # libass shapes each Arabic word correctly with HarfBuzz; only the word
        # ORDER needs fixing when the build has no bidi — so words stay in their
        # normal logical letters and are simply emitted right-to-left visually.
        shown = _display_word(w)
        if not shown.strip():
            continue
        bare = _bare_word(w)
        is_emph = bare in POWER_WORDS or (emphasis and bare in emphasis)
        if k == active_idx:
            parts.append(
                f"{{\\c{accent_tag}\\fscx118\\fscy118\\t(0,90,\\fscx100\\fscy100)}}"
                f"{shown}{{\\c&H00FFFFFF&\\fscx100\\fscy100}}"
            )
        elif is_emph:
            parts.append(f"{{\\c{accent_tag}}}{shown}{{\\c&H00FFFFFF&}}")
        else:
            parts.append(shown)
    return " ".join(parts)


def generate_hormozi_ass(
    audio_path: str,
    output_ass_path: str,
    scene_text: str = "",
    accent_color: str = _DEFAULT_ACCENT,
    hook_text: str = "",
    font_name: str = "Anton",
    emphasis_words: list = None,
    hook_font_name: str = "",
    font_size: int = 112,
    hook_font_size: int = 116,
    language: str = "",
    fonts_dir: str = "",
):
    """
    Word-level pop-up ASS subtitles (Hormozi style) from TTS audio.

    Whisper supplies word TIMINGS; the displayed words come from scene_text
    when the word counts line up (fixes mis-transcribed names). Captions sit
    lower-center (~66% height) so they never cover the subject's focal point.
    hook_text (scene 1 only) renders as a top-center stamp for ~1.8s.

    language: e.g. "ar" forces the Whisper language (empty = auto-detect).
    font_name / sizes: use an Arabic-capable font + smaller size for Arabic.
    """
    model = get_whisper_model()
    try:
        segments, info = model.transcribe(
            audio_path,
            word_timestamps=True,
            language=(language or None),
        )
    except Exception as e:
        # Extremely defensive: older faster-whisper builds may reject None
        logger.warning(f"transcribe with language='{language}' failed ({e}) — retrying auto")
        segments, info = model.transcribe(audio_path, word_timestamps=True)

    accent_tag = _ass_color_tag(accent_color)
    accent_style = _ass_color_style(accent_color)
    hook_font = hook_font_name or font_name

    # Build the emphasis lookup, splitting multi-word phrases (e.g. a spelled-out
    # year "fifteen eighteen") into individual words so each one matches on screen.
    emphasis_set = set()
    for w in (emphasis_words or []):
        for part in str(w).split():
            bare = _bare_word(part)
            if bare:
                emphasis_set.add(bare)

    ass_content = [
        "[Script Info]",
        "ScriptType: v4.00+",
        "PlayResX: 1080",
        "PlayResY: 1920",
        "ScaledBorderAndShadow: yes",
        "WrapStyle: 0",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Cap,{font_name},{int(font_size)},&H00FFFFFF,&H000000FF,&H00000000,&H96000000,-1,0,0,0,100,100,0.5,0,1,7,2,2,60,60,640,1",
        f"Style: Hook,{hook_font},{int(hook_font_size)},{accent_style},&H000000FF,&H00000000,&HA0000000,-1,0,0,0,100,100,1,0,1,8,3,8,50,50,210,1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]

    timed_words = []
    for segment in segments:
        for word in segment.words:
            timed_words.append(word)

    # Swap in the KNOWN script words. If counts mismatch, distribute script words
    # proportionally across the whisper timings to strictly enforce Roman script.
    display_words: List[str] = [w.word for w in timed_words]
    script_words = (scene_text or "").split()

    if script_words and timed_words:
        if len(script_words) == len(timed_words):
            display_words = script_words
        else:
            logger.debug(
                f"caption word count mismatch (whisper={len(timed_words)} "
                f"script={len(script_words)}) — mapping to enforce script"
            )
            display_words = []
            for i in range(len(timed_words)):
                start_s = int(round(i * len(script_words) / len(timed_words)))
                end_s = int(round((i + 1) * len(script_words) / len(timed_words)))
                display_words.append(" ".join(script_words[start_s:end_s]))

    # Arabic handling: some ffmpeg/libass builds do not apply bidi and draw the
    # logical string left-to-right (reversed words). Detect it once and, when
    # missing, pre-shape + reorder the Arabic captions ourselves.
    is_arabic = has_arabic(scene_text or "") or has_arabic(hook_text or "")
    pre_shape = is_arabic and not ass_bidi_supported(fonts_dir or "", font_name)

    # ── Word-by-word karaoke ──────────────────────────────────────────────────
    # Show ~3 words per screen (a "phrase"); within each phrase emit one event
    # per word so the currently-spoken word highlights and moves across the line.
    # Arabic phrases stay short (2 words) so the wide script never clips the frame.
    CHUNK = 2 if is_arabic else 3
    n = len(timed_words)
    i = 0
    while i < n:
        chunk = list(range(i, min(i + CHUNK, n)))
        phrase_words = [display_words[k] for k in chunk]
        for pos, k in enumerate(chunk):
            start = timed_words[k].start
            end = timed_words[k + 1].start if (k + 1) < n else timed_words[k].end
            if end <= start:
                end = start + 0.18
            text = _phrase_text(phrase_words, pos, accent_tag, emphasis_set, pre_shape=pre_shape)
            if not text.strip():
                continue
            # soft fade-in only on the first word of the phrase
            lead = "{\\fad(70,0)}" if pos == 0 else ""
            ass_content.append(
                f"Dialogue: 0,{format_ass_time(start)},{format_ass_time(end)},Cap,,0,0,0,,{lead}{text}"
            )
        i += CHUNK

    # Scene-1 hook stamp: big top-center headline, bounce-in, ~first 2.2s
    if hook_text.strip():
        stamp = _display_word(hook_text.strip()) if has_arabic(hook_text) and len(hook_text.split()) == 1 else hook_text.strip()
        if has_arabic(stamp):
            if pre_shape:
                # visual word order for a bidi-less libass (letters stay logical)
                stamp = " ".join(reversed(stamp.split()))
        else:
            stamp = stamp.upper()
        hook_anim = (
            "{\\fad(150,300)\\fscx70\\fscy70"
            "\\t(0,220,\\fscx106\\fscy106)\\t(220,360,\\fscx100\\fscy100)}"
        )
        ass_content.append(
            f"Dialogue: 1,{format_ass_time(0.05)},{format_ass_time(2.2)},Hook,,0,0,0,,{hook_anim}{stamp}"
        )

    with open(output_ass_path, "w", encoding="utf-8") as f:
        f.write("\n".join(ass_content))

    logger.info(f"Generated Hormozi captions -> {output_ass_path}")


# ── Arabic caption overlays (Pillow PNGs, deterministic RTL) ────────────────
# Arabic depends on a working bidi+shaping stack in libass; some ffmpeg builds
# render it reversed or with tofu. For Arabic we render each caption event with
# Pillow + arabic_reshaper + python-bidi and composite it with FFmpeg instead.

def _arabic_font_path(fonts_dir: str = "", font_name: str = "") -> str:
    names = []
    if font_name:
        names += [f"{font_name}.ttf", f"{font_name}-Bold.ttf", f"{font_name}-Regular.ttf"]
    names += ["Amiri-Bold.ttf", "Amiri-Regular.ttf", "NotoSansArabic-Bold.ttf", "Tajawal-Bold.ttf"]
    dirs = []
    if fonts_dir:
        dirs.append(fonts_dir)
    dirs.append(str(Path(__file__).resolve().parent.parent / "assets" / "fonts"))
    for d in dirs:
        for n in names:
            p = Path(d) / n
            if p.is_file():
                return str(p)
    return ""


def _rgb_from_ass(ass_color: str) -> tuple:
    hexpart = re.sub(r"[^0-9A-Fa-f]", "", ass_color or "")
    hexpart = hexpart[-6:] if len(hexpart) >= 6 else "00D7FF"
    bb, gg, rr = hexpart[0:2], hexpart[2:4], hexpart[4:6]
    try:
        return int(rr, 16), int(gg, 16), int(bb, 16)
    except ValueError:
        return 255, 215, 0


def _pillow_has_raqm() -> bool:
    """True when Pillow's FreeType has libraqm (does bidi + shaping itself).

    GitHub's ubuntu runners ship Pillow wheels WITH raqm; local/Windows builds
    often do not. Pre-shaping a string for raqm reorders it a second time and
    the captions come out reversed, so the two paths must stay separate.
    """
    try:
        from PIL import features
        return bool(features.check("raqm"))
    except Exception:
        return False


def _visual_word(word: str) -> str:
    """Normalise + shape one Arabic word into visual-order presentation forms
    (only for Pillow builds WITHOUT libraqm; raqm takes logical text + rtl)."""
    shown = _display_word(word)
    if not shown.strip():
        return ""
    if not has_arabic(shown) or _pillow_has_raqm():
        return shown
    try:
        import arabic_reshaper
        from bidi.algorithm import get_display
        return get_display(arabic_reshaper.reshape(shown))
    except Exception as e:
        logger.warning(f"arabic shaping unavailable ({e})")
        return shown


def _transcribe_words(audio_path: str, scene_text: str, language: str):
    """Whisper word timings + script words mapped onto them."""
    model = get_whisper_model()
    try:
        segments, _info = model.transcribe(
            audio_path, word_timestamps=True, language=(language or None)
        )
    except Exception as e:
        logger.warning(f"transcribe with language='{language}' failed ({e}) — retrying auto")
        segments, _info = model.transcribe(audio_path, word_timestamps=True)
    timed_words = []
    for segment in segments:
        for word in segment.words:
            timed_words.append(word)
    display_words: List[str] = [w.word for w in timed_words]
    script_words = (scene_text or "").split()
    if script_words and timed_words:
        if len(script_words) == len(timed_words):
            display_words = script_words
        else:
            display_words = []
            for i in range(len(timed_words)):
                start_s = int(round(i * len(script_words) / len(timed_words)))
                end_s = int(round((i + 1) * len(script_words) / len(timed_words)))
                display_words.append(" ".join(script_words[start_s:end_s]))
    return timed_words, display_words


def _draw_phrase_png(path: str, visual_words: list, colors: list, font, stroke: int,
                     center_y: int, width: int = 1080, height: int = 1920,
                     rtl: bool = False):
    from PIL import Image, ImageDraw
    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    kw = {"direction": "rtl", "language": "ar"} if rtl else {}
    space = font.getlength(" ", **kw) or font.size * 0.25
    widths = [font.getlength(w, **kw) if w else 0 for w in visual_words]
    total = sum(widths) + space * max(len(visual_words) - 1, 0)
    # shrink font if the line is too wide for the safe area
    while total > width - 90 and font.size > 40:
        font = font.font_variant(size=int(font.size * 0.92))
        space = font.getlength(" ", **kw) or font.size * 0.25
        widths = [font.getlength(w, **kw) if w else 0 for w in visual_words]
        total = sum(widths) + space * max(len(visual_words) - 1, 0)
    x = (width - total) / 2.0
    for w, wd, col in zip(visual_words, widths, colors):
        if w:
            d.text((x, center_y), w, font=font, fill=tuple(col) + (255,),
                   anchor="ls", stroke_width=stroke, stroke_fill=(0, 0, 0, 255),
                   **kw)
        x += wd + space
    img.save(path, optimize=True)


def generate_arabic_caption_events(
    audio_path: str,
    out_dir: str,
    prefix: str = "cap",
    scene_text: str = "",
    accent_color: str = _DEFAULT_ACCENT,
    hook_text: str = "",
    font_name: str = "Amiri",
    hook_font_name: str = "Amiri",
    font_size: int = 88,
    hook_font_size: int = 92,
    language: str = "ar",
    fonts_dir: str = "",
) -> list:
    """Render every Arabic caption event (and the scene-1 hook) as a transparent
    1080x1920 PNG. Returns [{png, start, end}] for FFmpeg overlay."""
    from PIL import ImageFont

    font_path = _arabic_font_path(fonts_dir, font_name)
    hook_font_path = _arabic_font_path(fonts_dir, hook_font_name) or font_path
    if not font_path:
        raise RuntimeError("No Arabic font found in assets/fonts (expected Amiri-Bold.ttf)")
    cap_font = ImageFont.truetype(font_path, int(font_size))
    hook_font = ImageFont.truetype(hook_font_path, int(hook_font_size))
    accent = _rgb_from_ass(accent_color)
    white = (255, 255, 255)
    # raqm (GitHub runner): words are logical text + direction="rtl".
    # no raqm (local builds): words are pre-shaped into visual order (LTR draw).
    rtl = _pillow_has_raqm()

    timed_words, display_words = _transcribe_words(audio_path, scene_text, language)

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    events = []

    # Hook stamp (scene 1): top-center, accent colour, first ~2.2s
    if hook_text.strip():
        vis = _visual_word(hook_text.strip())
        if not vis:
            vis = hook_text.strip()
        png = str(out / f"{prefix}_hook.png")
        _draw_phrase_png(png, [vis], [accent], hook_font, stroke=8, center_y=250, rtl=rtl)
        events.append({"png": png, "start": 0.05, "end": 2.2})

    # Karaoke: 2 Arabic words per screen, active word in the accent colour
    CHUNK = 2
    n = len(timed_words)
    i = 0
    ev_idx = 0
    while i < n:
        chunk = list(range(i, min(i + CHUNK, n)))
        # visual order = reversed logical words
        words_visual = [_visual_word(display_words[k]) for k in reversed(chunk)]
        for pos, k in enumerate(chunk):
            start = timed_words[k].start
            end = timed_words[k + 1].start if (k + 1) < n else timed_words[k].end
            if end <= start:
                end = start + 0.18
            # position of the active logical word inside the reversed visual list
            vis_pos = len(chunk) - 1 - chunk.index(k)
            colors = [accent if j == vis_pos else white for j in range(len(words_visual))]
            png = str(out / f"{prefix}_cap_{ev_idx:03d}.png")
            _draw_phrase_png(png, words_visual, colors, cap_font, stroke=6, center_y=1270, rtl=rtl)
            events.append({"png": png, "start": round(start, 3), "end": round(end, 3)})
            ev_idx += 1
        i += CHUNK

    logger.info(f"Generated {len(events)} Arabic caption overlay PNGs in {out}")
    return events
