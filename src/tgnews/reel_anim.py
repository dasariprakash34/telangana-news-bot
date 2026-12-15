"""Animated news reel: kinetic Telugu captions timed to the voice, over a topic-coloured motion
background with a 3D glass headline card, a drawing Telangana outline and a news ticker.

Each sentence is its own scene with its own voice clip, so the text on screen starts exactly when its
sentence starts and every word lights up as it is spoken (word times come from the voice service).
`assets/reel/anim.html` exposes `setup(spec, meta)` and `draw(t, duration)`; this module stages it
with the Telugu font in a temp directory, drives one headless Chrome over the DevTools protocol, takes
a JPEG per frame and pipes the frames to ffmpeg with the voice. Chrome shapes Telugu itself, so no
Pillow/raqm is needed. Anything that goes wrong raises `ReelUnavailable`; `reel.render_reel` then
falls back to the plain slideshow reel.
"""
from __future__ import annotations

import base64
import json
import logging
import math
import os
import re
import shutil
import socket
import subprocess
import tempfile
import time
import urllib.request
from dataclasses import replace
from pathlib import Path
from typing import Callable, Iterable

from .reel import MAX_REEL_SECONDS, ReelUnavailable, _run, _tool, cover_path, edge_tts_voice
from .render import DEFAULT_THEME, FONT_PATH, PALETTE, TOPIC_LABEL, _map_data, _slug
from .rewrite import RewrittenPost
from .telugu_numbers import speakable

log = logging.getLogger(__name__)
ASSETS = Path(__file__).resolve().parent / "assets" / "reel"
FPS = 24
JPEG_QUALITY = 85
VOICE_PAUSE = 0.6  # seconds between voice requests
SCENE_TAIL = 0.45  # a breath after each sentence: the storyteller reels that travel pause; ours ran on
BED = ASSETS / "bed.m4a"  # the project's own tanpura-style drone (tools/make_bed.py), under the voice
BED_GAIN = 0.05  # bed level before ducking: measured to sit like the reference (quiet moments near -55 dB, voice ~-19)
TARGET_LUFS = -14  # Instagram's playback loudness
# One ask, and the one that spreads a news reel: a send. Shares (DM sends) are the strongest reach
# signal Instagram has; a generic "follow for more" is the weakest ask and the outro everyone skips.
CTA = "ఈ వార్త తెలియాల్సిన వాళ్లకి షేర్ చేయండి"
TICKER_TAG = "తాజా వార్త"
_CHROME_NAMES = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome")
_MAC_CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"


def _hex(rgb) -> str:
    return "#{:02x}{:02x}{:02x}".format(*rgb)


# -- scenes -------------------------------------------------------------------------------------
def caption_size(text: str, headline: bool) -> int:
    n = len(text)
    if headline:
        return 104 if n <= 40 else 90 if n <= 80 else 76
    return 92 if n <= 50 else 80 if n <= 90 else 68  # the page shrinks it further to fit the card


_STAMP = re.compile(r"(?:₹\s*|Rs\.?\s*)?\d[\d,]*(?:\.\d+)?(?:\s*(?:%|కోట్ల|కోట్లు|లక్షల|లక్షలు|వేల|వేలు))?")


def stamp_of(text: str) -> tuple[str, int] | None:
    """The number worth stamping on screen in this sentence (a price, count, share or date number) and the
    index of the spoken word it starts at, so it lands as the voice says it. None when there is none:
    a lone small digit or a year is not worth a stamp."""
    for m in _STAMP.finditer(text):
        label = re.sub(r"^Rs\.?\s*", "₹", m.group(0).strip())
        digits = re.sub(r"\D", "", label)
        plain = label == digits
        if (len(digits) < 2 and plain) or (plain and len(digits) == 4 and digits[:2] in ("19", "20")):
            continue
        if not label.startswith("₹") and text[m.end():].lstrip().startswith("రూపాయ"):
            label = "₹" + label
        return label, len(speakable(text[:m.start()]).split())
    return None


def scenes_for(post: RewrittenPost, brand: str, require_credit: bool = True) -> list[dict]:  # noqa: ARG001
    """One scene per sentence: the headline (on the 3D card), each key point, then the closing line.
    `say` is exactly what the voice reads; `words` is filled in later with the voice's word times."""
    points = [p.strip() for p in post.points_te if p.strip()]
    if not points:
        raise ReelUnavailable("a reel needs at least one key point")
    head = speakable(post.headline_te.strip())  # numbers spelled out, so the voice (and the captions) say them right
    closing = f"{CTA}."  # the reel never reads or shows the source line
    written = [post.headline_te.strip(), *points, ""]
    sayings = [("headline", head), *[("point", speakable(p)) for p in points], ("outro", closing)]
    total = len(sayings)
    scenes = []
    for i, (kind, text) in enumerate(sayings):
        scenes.append({"kind": kind, "say": text, "index": i, "total": total, "first": i == 0,
                       "num": i if kind == "point" else 0,
                       "size": caption_size(text, kind == "headline")})
        hit = stamp_of(written[i])
        if hit:
            scenes[-1]["stamp"], scenes[-1]["stamp_word"] = hit
    return scenes


_RAIN = ("వర్ష", "వాన", "వరద", "తుఫాన", "తుపాన", "జలమయ", "ముంపు", "పిడుగు")
_HEAT = ("ఎండ", "వడగాల్", "వడదెబ్బ", "ఉష్ణోగ్రత", "వేడి")
_COLD = ("చలి", "పొగమంచు", "మంచు")
# Story words that give a category its own illustration (checked after rain/heat/cold). The text is
# compared with zero-width joiners removed, because Telugu uses them inside words like బ్యాట్స్‌మన్.
_SPECIFIC = (
    ("temples", ("ఆలయ", "గుడి", "తిరుమల", "టీటీడీ", "యాదాద్రి", "భద్రాచలం", "వేములవాడ", "బాసర", "మేడారం",
                 "శ్రీశైలం", "బ్రహ్మోత్సవ", "temple", "TTD", "Tirumala")),
    ("cricket", ("క్రికెట్", "వికెట్", "ఓవర్", "టెస్ట్", "ఐపీఎల్", "బౌలర్", "బ్యాటర్", "బ్యాట్స్మన్", "పరుగుల",
                 "సెంచరీ", "ఇన్నింగ్స్", "టీ20", "వన్డే", "డకౌట్", "సిక్స్", "కెప్టెన్", "cricket", "wicket", "IPL")),
    ("space", ("ఇస్రో", "చంద్రయాన్", "అంతరిక్ష", "రాకెట్", "ఉపగ్రహ", "నాసా", "చంద్రుడ", "గ్రహం", "ISRO", "NASA")),
    ("film", ("సినిమా", "చిత్రం", "ఓటీటీ", "హీరో", "హీరోయిన్", "ట్రైలర్", "టాలీవుడ్", "బాలీవుడ్", "నటుడు",
              "నటి", "దర్శకుడు", "OTT", "movie")),
    ("tech", ("ఏఐ", "కృత్రిమ మేధ", "టెక్", "సాఫ్ట్వేర్", "చాట్జీపీటీ", "జెమిని", "గూగుల్", "యాపిల్", "స్మార్ట్ఫోన్",
              "రోబో", "చిప్", "సైబర్", "ఇంటర్నెట్", "AI ", "ChatGPT", "Gemini", "OpenAI")),
)
_TOPIC_EFFECT = {"politics": "politics", "crime": "crime", "weather": "fog", "jobs": "jobs",
                 "farming": "farming", "sports": "sports", "education": "education",
                 "health": "health", "business": "business", "temples": "temples", "cinema": "film", "technology": "tech", "other": "other"}
# Scenes with their own colours (the rest use the topic's palette).
_EFFECT_THEME = {
    "temples": ((84, 30, 8), (52, 17, 4), (255, 170, 50)),
    "cricket": ((10, 52, 34), (6, 32, 22), (140, 230, 130)),
    "space": ((14, 16, 48), (6, 6, 26), (170, 150, 255)),
    "tech": ((8, 28, 52), (4, 14, 32), (80, 220, 255)),
    "film": ((44, 14, 40), (26, 8, 26), (255, 196, 90)),
}


def _plain(text: str) -> str:
    return text.replace("\u200c", "").replace("\u200d", "")


def effect_for(post: RewrittenPost) -> str:
    """The scene that fits the news: rain, heat or cold from the headline words first (a farming story
    about rain still gets rain), then the category's own scene from the story's words (cricket ball and
    stumps, rocket, film strip, neural network), otherwise the topic's scene."""
    if getattr(post, "effect", None):
        return post.effect
    if getattr(post, "design", None) == "topic":  # the learned alternative look: the topic's own scene
        return _TOPIC_EFFECT.get(post.topic, "other")
    head = _plain(post.headline_te)
    for words, name in ((_RAIN, "rain"), (_HEAT, "heat"), (_COLD, "fog")):
        if any(w in head for w in words):
            return name
    text = _plain(head + " " + " ".join(post.points_te))
    if post.topic == "weather":
        for words, name in ((_RAIN, "rain"), (_HEAT, "heat"), (_COLD, "fog")):
            if any(w in text for w in words):
                return name
    for name, words in _SPECIFIC:
        if any(_plain(w) in text for w in words):
            return name
    return _TOPIC_EFFECT.get(post.topic, "other")


def even_words(text: str, seconds: float) -> list[dict]:
    """Fallback word times (spread over the clip by word length) when the voice gave none."""
    tokens = text.split()
    weights = [max(1, len(t)) for t in tokens]
    total, t = sum(weights) or 1, 0.1
    span = max(0.1, seconds - 0.3)
    out = []
    for tok, w in zip(tokens, weights):
        d = span * w / total
        out.append({"t": round(t, 3), "d": round(d, 3), "w": tok})
        t += d
    return out


def timed_words(words, text: str, seconds: float) -> list[dict]:
    if words:
        return [{"t": round(float(s), 3), "d": round(float(d), 3), "w": str(w)} for s, d, w in words]
    return even_words(text, seconds)


def map_shape() -> dict:
    """The Telangana outline as an SVG path in a 1000-wide box, plus the Hyderabad dot."""
    data = _map_data()
    ring = data["ring"]
    lons, lats = [p[0] for p in ring], [p[1] for p in ring]
    kx = math.cos(math.radians(sum(lats) / len(lats)))
    minx, maxx, miny, maxy = min(lons), max(lons), min(lats), max(lats)
    scale = 1000 / ((maxx - minx) * kx)

    def proj(lon, lat):
        return ((lon - minx) * kx * scale, (maxy - lat) * scale)

    pts = [proj(*p) for p in ring]
    d = "M" + " L".join(f"{x:.1f} {y:.1f}" for x, y in pts) + " Z"
    hx, hy = proj(*data["hyderabad"])
    return {"d": d, "w": 1000, "h": round((maxy - miny) * scale), "hx": round(hx, 1), "hy": round(hy, 1)}


def meta_for(post: RewrittenPost, brand: str, require_credit: bool = True) -> dict:
    effect = effect_for(post)
    theme = PALETTE.get(post.topic, DEFAULT_THEME)
    if effect in _EFFECT_THEME:
        top, bottom, accent = _EFFECT_THEME[effect]
        theme = replace(theme, bg_top=top, bg_bottom=bottom, accent=accent)
    return {"label": brand,
            "chip": getattr(post, "badge", None) or TOPIC_LABEL.get(post.topic, TOPIC_LABEL["other"]),
            "tag": getattr(post, "ticker_tag", None) or TICKER_TAG, "ticker": brand, "effect": effect,
            "foot": "AI voice", "map": map_shape(), **_photo_meta(post),
            "theme": {"top": _hex(theme.bg_top), "bottom": _hex(theme.bg_bottom),
                      "accent": _hex(theme.accent)}}


def _photo_meta(post: RewrittenPost) -> dict:
    """The place photo (photo.py) as a file URL for the page, and its licence credit shown on screen
    as well as in the caption."""
    path = getattr(post, "photo_path", None)
    if not path or not Path(path).is_file():
        return {}
    credit = (getattr(post, "photo_credit", None) or "").removeprefix("ఫోటోలు: ").removeprefix("ఫోటో: ")
    paths = [path, *[p for p in (getattr(post, "photo_more", None) or []) if Path(p).is_file()]]
    return {"photo": Path(path).resolve().as_uri(), "photos": [Path(p).resolve().as_uri() for p in paths],
            "foot": _photo_foot(credit)}


def _photo_foot(credit: str) -> str:
    """Short on-screen credit (the full one, every author, is in the caption): one author's name when
    there is one, else the source and licences."""
    licences = sorted(set(re.findall(r"CC BY(?:-SA)? [\d.]+|CC0|Public domain", credit)))
    if ";" not in credit and len(credit) <= 70:
        return f"AI voice · Photo: {credit}"
    return f"AI voice · Photos: Wikimedia Commons, {licences[-1] if licences else 'free licence'} (see caption)"


# -- Chrome over the DevTools protocol ---------------------------------------------------------
def find_chrome() -> str:
    override = os.environ.get("CHROME")
    if override and Path(override).is_file():
        return override
    for name in _CHROME_NAMES:
        found = shutil.which(name)
        if found:
            return found
    if Path(_MAC_CHROME).is_file():
        return _MAC_CHROME
    raise ReelUnavailable("Chrome is not installed")


class AnimBrowser:
    """One headless Chrome showing anim.html (or another page in assets/reel). Use as a context manager."""

    def __init__(self, chrome: str | None = None, page: str = "anim.html"):
        self._chrome_path = chrome
        self._page = page
        self._proc = self._ws = None
        self._tmp: Path | None = None
        self._id = 0

    def __enter__(self) -> "AnimBrowser":
        try:
            import websocket
        except ImportError:
            raise ReelUnavailable("websocket-client is not installed") from None
        chrome = self._chrome_path or find_chrome()
        self._tmp = Path(tempfile.mkdtemp(prefix="tgnews-anim-"))
        for src in (ASSETS / self._page, FONT_PATH):
            shutil.copy(src, self._tmp / src.name)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        args = [chrome, "--headless=new", f"--remote-debugging-port={port}",
                f"--user-data-dir={self._tmp / 'profile'}", "--no-first-run", "--hide-scrollbars",
                "--window-size=1080,1920", "--force-device-scale-factor=1", "about:blank"]
        if os.environ.get("CI"):  # GitHub runners: no sandbox user namespaces, small /dev/shm
            args[1:1] = ["--no-sandbox", "--disable-dev-shm-usage"]
        try:
            self._proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            page = None
            for _ in range(80):
                try:
                    tabs = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=2))
                    page = next(t for t in tabs if t.get("type") == "page")
                    break
                except Exception:
                    time.sleep(0.25)
            if page is None:
                raise ReelUnavailable("Chrome did not start")
            self._ws = websocket.create_connection(page["webSocketDebuggerUrl"], max_size=None)
            self._cdp("Emulation.setDeviceMetricsOverride", width=1080, height=1920,
                      deviceScaleFactor=1, mobile=False)
            self._cdp("Page.navigate", url=(self._tmp / self._page).as_uri())
            for _ in range(120):
                if self.evaluate("document.readyState") == "complete":
                    break
                time.sleep(0.25)
            else:
                raise ReelUnavailable("the animation page did not load")
            self.evaluate("document.fonts.ready.then(() => true)")  # wait for the Telugu font
        except ReelUnavailable:
            self.__exit__()
            raise
        except Exception as exc:
            self.__exit__()
            raise ReelUnavailable(f"Chrome could not be driven ({type(exc).__name__})") from None
        return self

    def __exit__(self, *exc) -> None:
        for closer in (lambda: self._ws and self._ws.close(),
                       lambda: self._proc and self._proc.terminate(),
                       lambda: self._proc and self._proc.wait(timeout=10)):
            try:
                closer()
            except Exception:
                pass
        if self._tmp:
            shutil.rmtree(self._tmp, ignore_errors=True)

    def _cdp(self, method: str, **params):
        self._id += 1
        self._ws.send(json.dumps({"id": self._id, "method": method, "params": params}))
        while True:
            msg = json.loads(self._ws.recv())
            if msg.get("id") == self._id:
                if "error" in msg:
                    raise ReelUnavailable(f"Chrome rejected {method}")
                return msg["result"]

    def evaluate(self, js: str):
        res = self._cdp("Runtime.evaluate", expression=js, returnByValue=True, awaitPromise=True)
        return res["result"].get("value")

    def setup(self, spec: dict, meta: dict) -> None:
        self.evaluate(f"setup({json.dumps(spec, ensure_ascii=False)}, "
                      f"{json.dumps(meta, ensure_ascii=False)})")

    def frame(self, t: float, duration: float) -> bytes:
        self.evaluate(f"draw({t}, {duration})")
        data = self._cdp("Page.captureScreenshot", format="jpeg", quality=JPEG_QUALITY)["data"]
        return base64.b64decode(data)


# -- encoding -----------------------------------------------------------------------------------
def encode_segment(ffmpeg: str, mp3: Path, out: Path, frames: Iterable[bytes], pad: float) -> None:
    cmd = [ffmpeg, "-y", "-v", "error", "-f", "image2pipe", "-framerate", str(FPS), "-c:v", "mjpeg",
           "-i", "-", "-i", str(mp3), "-af", f"apad=pad_dur={pad:.2f}", "-c:v", "libx264",
           "-preset", "veryfast", "-crf", "26", "-pix_fmt", "yuv420p", "-r", str(FPS), "-c:a", "aac",
           "-b:a", "96k", "-ar", "44100", "-shortest", str(out)]
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)
        for jpeg in frames:
            proc.stdin.write(jpeg)
        proc.stdin.close()
        code = proc.wait(timeout=300)
    except (OSError, subprocess.SubprocessError):
        raise ReelUnavailable("ffmpeg could not encode the frames") from None
    if code != 0:
        raise ReelUnavailable(f"ffmpeg failed (exit {code})")


# -- the reel -------------------------------------------------------------------------------------
def render_animated(post: RewrittenPost, out_dir, brand: str, *, voice: str, rate: str,
                    require_credit: bool = True,
                    tts: Callable = edge_tts_voice,
                    run: Callable[[list[str]], str] = _run,
                    browser_factory: Callable[[], AnimBrowser] = AnimBrowser,
                    encoder: Callable[..., None] = encode_segment,
                    sleep: Callable[[float], None] | None = None) -> list[Path]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    ffmpeg, ffprobe = _tool("ffmpeg"), _tool("ffprobe")
    scenes, meta, slug = scenes_for(post, brand, require_credit), meta_for(post, brand, require_credit), _slug(post)
    segments: list[Path] = []
    total = 0.0
    with browser_factory() as browser:
        for i, scene in enumerate(scenes, start=1):
            mp3 = out / f"voice-{slug}-{i}.mp3"
            if i > 1:
                (sleep or time.sleep)(VOICE_PAUSE)  # be gentle with the free voice service
            try:
                words = tts(scene["say"], voice, rate, mp3)
            except ReelUnavailable as exc:  # say WHICH sentence failed, for the log and Telegram
                text = scene["say"]
                raise ReelUnavailable(f"scene {i} of {len(scenes)} ({len(text)} characters, "
                                      f"starting {text[:24]!r}): {exc}") from None
            try:
                seconds = float(run([ffprobe, "-v", "error", "-show_entries", "format=duration",
                                     "-of", "csv=p=0", str(mp3)]).strip())
            except ValueError:
                raise ReelUnavailable("could not read the voice length") from None
            length = seconds + SCENE_TAIL
            total += length
            if total > MAX_REEL_SECONDS:
                raise ReelUnavailable(f"reel would be longer than {MAX_REEL_SECONDS:.0f} seconds")
            scene["words"] = timed_words(words, scene["say"], seconds)
            if scene.get("stamp"):
                scene["stamp_at"] = scene["words"][min(scene["stamp_word"], len(scene["words"]) - 1)]["t"]
            browser.setup(scene, meta)
            if i == 1:  # the cover: the whole headline lit up, so the grid shows words, not a blank scene
                cover_path(out / f"reel-{slug}.mp4").write_bytes(browser.frame(max(0.0, length - 0.1), length))
            n = math.ceil(length * FPS)
            seg = out / f"seg-{slug}-{i}.mp4"
            encoder(ffmpeg, mp3, seg, (browser.frame(f / FPS, length) for f in range(n)),
                    pad=length - seconds)
            segments.append(seg)
    listing = out / f"segments-{slug}.txt"
    listing.write_text("".join(f"file '{s.resolve()}'\n" for s in segments), encoding="utf-8")
    joined, final = out / f"joined-{slug}.mp4", out / f"reel-{slug}.mp4"
    run([ffmpeg, "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(listing),
         "-c", "copy", "-movflags", "+faststart", str(joined)])
    try:
        run(bed_mix_cmd(ffmpeg, joined, final, total))
    except ReelUnavailable as exc:  # the music is a nice-to-have: never lose the reel over it
        log.warning("music bed not mixed (%s); the reel keeps the voice only", exc)
        shutil.copyfile(joined, final)
    return [final]


def bed_mix_cmd(ffmpeg: str, video: Path, out: Path, seconds: float, bed: Path = BED) -> list[str]:
    """ffmpeg command: the voice track over the looped music bed, the bed ducked while the voice
    speaks (sidechain), faded in and out, and the whole mix normalised to TARGET_LUFS."""
    if not Path(bed).is_file():
        raise ReelUnavailable("music bed asset is missing")
    fade_at = max(0.0, seconds - 1.5)
    graph = ("[0:a]aformat=sample_rates=44100:channel_layouts=stereo,asplit=2[voice][key];"
             f"[1:a]aformat=sample_rates=44100:channel_layouts=stereo,volume={BED_GAIN},"
             f"afade=t=in:d=1.2,afade=t=out:st={fade_at:.2f}:d=1.5[bed];"
             "[bed][key]sidechaincompress=threshold=0.02:ratio=6:attack=30:release=450[ducked];"
             "[voice][ducked]amix=inputs=2:duration=first:normalize=0,"
             f"loudnorm=I={TARGET_LUFS}:TP=-1.5:LRA=7[a]")
    return [ffmpeg, "-y", "-v", "error", "-i", str(video), "-stream_loop", "-1", "-i", str(bed),
            "-filter_complex", graph, "-map", "0:v", "-map", "[a]", "-c:v", "copy", "-c:a", "aac",
            "-b:a", "128k", "-ar", "44100", "-t", f"{seconds:.2f}", "-movflags", "+faststart", str(out)]
