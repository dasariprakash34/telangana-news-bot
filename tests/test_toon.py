import json
from pathlib import Path

from tgnews import toon


def test_unknown_choices_fall_back_and_only_year_scenes_keep_a_big_number():
    spec = toon.clean_spec({"scene": "teleport", "landmark": "castle", "costume": "pirate", "palette": "neon", "big": "1631"}, 0)
    assert spec == {"scene": "landscape", "landmark": "temple", "costume": "man", "palette": "day", "big": "", "title": ""}
    spec = toon.clean_spec({"scene": "YEAR", "landmark": "Dome", "big": "1631 AD extra long", "title": " Agra "}, 1)
    assert spec["scene"] == "year" and spec["landmark"] == "dome" and spec["big"] == "1631 AD" and spec["title"] == "Agra"
    assert toon.clean_spec({"scene": "hero"})["landmark"] == "none" and toon.clean_spec({"scene": "night"})["palette"] == "night"


def test_every_scene_kind_landmark_costume_and_palette_exists_in_the_page():
    page = (Path(toon.__file__).parent / "assets" / "reel" / "toon.html").read_text()
    for kind in toon.SCENE_KINDS:
        assert f"  {kind}(t,d" in page, kind
    for name in toon.LANDMARKS:
        assert f"{name}:" in page or name == "none", name
    for name in toon.COSTUMES:
        assert f"{name}:{{" in page, name
    for name in toon.PALETTES:
        assert f"  {name}:{{a:" in page, name


class Browser:
    def __init__(self):
        self.calls = []
        self.shots = 0

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def evaluate(self, js):
        self.calls.append(js)

    def _cdp(self, method, **kw):
        self.shots += 1
        return {"data": "QUJD"}


def test_render_draws_each_scene_with_its_choices_and_writes_a_cover(tmp_path, monkeypatch):
    monkeypatch.setattr(toon, "_tool", lambda name: name)
    browser, made, encoded = Browser(), [], []

    def tts(text, voice, rate, path):
        made.append(text)
        path.write_bytes(b"mp3")

    def run(cmd):
        if cmd[0] == "ffprobe":
            return "1.0\n"
        if "-filter_complex" in cmd and Path(cmd[-1]).name.startswith("reel-"):
            Path(cmd[-1]).write_bytes(b"final")
        elif cmd[0] == "ffmpeg" and "concat" in cmd:
            Path(cmd[-1]).write_bytes(b"joined")
        return ""

    out = toon.render_toon([{"say": "One.", "title": "T", "scene": "hero", "costume": "king"},
                            {"say": "Two 1631.", "scene": "year", "big": "1631"}], tmp_path, "B", tts=tts, voice="v",
                           rate="+0%", run=run, browser_factory=lambda: browser,
                           encoder=lambda ff, mp3, seg, frames, pad: [encoded.append(len(list(frames)))])
    assert made == ["One.", "Two 1631."] and encoded == [33, 33]  # 1.0 s voice + 0.35 s tail at 24 fps
    drawn = [c for c in browser.calls if c.startswith("draw(")]
    assert json.loads(drawn[0][5:drawn[0].index("},") + 1])["scene"] == "hero" and '"big": "1631"' in drawn[-1]
    assert (tmp_path / [p for p in tmp_path.iterdir() if p.name.startswith("cover-")][0].name).read_bytes() == b"ABC"
    assert out.read_bytes() == b"final"
