"""Cartoon reels: flat 2D storybook animation drawn in code (assets/reel/toon.html), one scene per spoken sentence.

The page has a small kit: scene types (landscape, hero, crowd, work, water, night, space, study, year), landmarks
(temple, dome, tower, pyramid, mountain, wall, fort), costumes (king, queen, warrior, scientist, scholar, astronaut,
woman, man, artist, farmer) and palettes (day, dusk, night, desert, snow). A script says which to use for each
sentence, so any subject can be told with moving characters: walking villagers, a hero walking in and raising a
sword, workers raising a building, a brick splashing into water, dancers and drummers, lamps lighting one by one.
Frames are drawn in headless Chrome, joined with ffmpeg over the spoken voice, with the soft music bed under it.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import math
import shutil
import time
from pathlib import Path
from typing import Callable

from . import reel_anim
from .reel import ReelUnavailable, _run, _tool, cover_path

log = logging.getLogger(__name__)

SCENE_KINDS = ("landscape", "hero", "crowd", "work", "water", "night", "space", "study", "year")
LANDMARKS = ("temple", "dome", "tower", "pyramid", "mountain", "wall", "fort", "none")
COSTUMES = ("king", "queen", "warrior", "scientist", "scholar", "astronaut", "woman", "man", "artist", "farmer")
PALETTES = ("day", "dusk", "night", "desert", "snow")
FPS = 24
TAIL = 0.35
MAX_SECONDS = 100.0


def clean_spec(raw: dict, index: int = 0) -> dict:
    """One scene's drawing choices from a script, anything unknown replaced by a sensible default."""
    def pick(key, allowed, default):
        v = str(raw.get(key) or "").strip().lower()
        return v if v in allowed else default

    kind = pick("scene", SCENE_KINDS, SCENE_KINDS[index % 3])
    big = str(raw.get("big") or "").strip()[:8].strip()
    return {"scene": kind, "landmark": pick("landmark", LANDMARKS, "none" if kind in ("hero", "water") else "temple"),
            "costume": pick("costume", COSTUMES, "man"), "palette": pick("palette", PALETTES, "night" if kind == "night" else "day"),
            "big": big if kind == "year" else "", "title": str(raw.get("title") or "").strip()}


def render_toon(scenes: list[dict], out_dir, brand: str, *, tts: Callable, voice: str, rate: str,
                speak: Callable[[str], str] | None = None, run: Callable[[list[str]], str] = _run,
                browser_factory: Callable | None = None, encoder: Callable | None = None) -> Path:
    """The cartoon reel (MP4). `scenes` are dicts with `say` plus the drawing choices; the cover picture (the first
    scene with its title) is written next to the video."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    ffmpeg, ffprobe = _tool("ffmpeg"), _tool("ffprobe")
    browser_factory = browser_factory or (lambda: reel_anim.AnimBrowser(page="toon.html"))
    encoder = encoder or reel_anim.encode_segment
    speak = speak or (lambda text: text)
    slug = hashlib.sha1(json.dumps(scenes, ensure_ascii=False).encode()).hexdigest()[:8]
    segments, total = [], 0.0
    with browser_factory() as browser:
        browser.evaluate("document.fonts.load('900 100px Te').then(() => true)")
        for i, raw in enumerate(scenes):
            spec = {**clean_spec(raw, i), "index": i, "total": len(scenes)}
            mp3 = out / f"voice-{slug}-{i}.mp3"
            tts(speak(str(raw["say"])), voice, rate, mp3)
            try:
                seconds = float(run([ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                                     str(mp3)]).strip())
            except ValueError:
                raise ReelUnavailable("could not read the voice length") from None
            length = seconds + TAIL
            total += length
            if total > MAX_SECONDS:
                raise ReelUnavailable(f"cartoon would be longer than {MAX_SECONDS:.0f} seconds")
            payload = json.dumps(spec, ensure_ascii=False)

            def frame(t: float, payload=payload, length=length) -> bytes:
                browser.evaluate(f"draw({payload},{t:.4f},{length:.4f})")
                return base64.b64decode(browser._cdp("Page.captureScreenshot", format="jpeg", quality=88)["data"])

            if i == 0:  # the cover: the first scene with its title showing
                cover_path(out / f"reel-{slug}.mp4").write_bytes(frame(min(1.6, length * 0.6)))
            seg = out / f"seg-{slug}-{i}.mp4"
            encoder(ffmpeg, mp3, seg, (frame(n / FPS) for n in range(math.ceil(length * FPS))), pad=length - seconds)
            segments.append(seg)
    listing = out / f"segments-{slug}.txt"
    listing.write_text("".join(f"file '{s.resolve()}'\n" for s in segments), encoding="utf-8")
    joined, final = out / f"joined-{slug}.mp4", out / f"reel-{slug}.mp4"
    run([ffmpeg, "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy",
         "-movflags", "+faststart", str(joined)])
    try:
        run(reel_anim.bed_mix_cmd(ffmpeg, joined, final, total))
    except ReelUnavailable as exc:
        log.warning("music bed not mixed (%s); the cartoon keeps the voice only", exc)
        final.write_bytes(joined.read_bytes())
    return final
