import json
import random
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

from tgnews import db, documentary
from tgnews.documentary import DocRejected, DocScene, DocScript, Topic
from tgnews.models import PostState
from tgnews.pipeline import Deps

NOW = datetime(2026, 12, 16, 3, 5, tzinfo=timezone.utc)
FACTS = ("The Taj Mahal is an ivory-white marble mausoleum in Agra. It was commissioned in 1631 by Shah Jahan. "
         "Construction took about 22 years and employed about 20,000 workers. ") * 12
WORDS = "one two three four five six seven eight nine ten".split()
SCENES = [{"say": f"Part {WORDS[i]} tells a clear piece of the story in about sixteen plain words anyone can follow.",
           "title": "Agra" if i == 1 else "", "photo_query": "Taj Mahal"} for i in range(10)]
REPLY = json.dumps({"cover": "A marble love story", "scenes": SCENES, "caption": "A story in marble. Tell us in the comments.",
                    "hashtags": ["#TajMahal", "#India"]})


class LLM:
    def __init__(self, *replies):
        self.replies, self.calls = list(replies), 0
        self.messages = self

    def create(self, **kw):
        self.calls += 1
        text = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        return SimpleNamespace(content=[SimpleNamespace(text=text)], stop_reason="end_turn")


def test_the_shipped_topic_list_is_unique_and_mixes_kinds_and_scopes():
    topics = documentary.load_topics("config/documentaries.yaml")
    assert len(topics) >= 60 and len({t.slug for t in topics}) == len(topics)
    assert {t.kind for t in topics} == {"place", "person", "event", "history", "culture", "language"}
    assert {t.scope for t in topics} == {"national", "international"}
    assert len({t.kind for t in topics[:6]}) == 6  # the kinds take turns day by day


def good_script():
    return documentary._parse(REPLY)


def test_a_good_script_passes_and_numbers_must_come_from_the_source():
    assert documentary.validate(good_script(), FACTS) == []
    s = good_script()
    s.scenes[0].say = s.scenes[0].say + " It has 99 domes and 1600 stones in total."
    assert any("99" in p for p in documentary.validate(s, FACTS))


@pytest.mark.parametrize("change, expect", [
    (lambda s: s.scenes.__delitem__(slice(3, None)), "scenes"),
    (lambda s: setattr(s.scenes[0], "say", "ఇది తెలుగు వాక్యం మాత్రమే"), "English"),
    (lambda s: setattr(s.scenes[1], "photo_query", ""), "photo_query"),
    (lambda s: setattr(s, "cover", "one two three four five six seven eight"), "cover"),
])
def test_validation_catches_what_would_mislead_or_lose_viewers(change, expect):
    s = good_script()
    change(s)
    assert any(expect in p for p in documentary.validate(s, FACTS))


def test_a_rejected_script_is_retried_with_the_problems_then_gives_up():
    short = json.dumps({"cover": "x", "scenes": SCENES[:2], "caption": "c", "hashtags": []})
    llm = LLM(short, REPLY)
    script = documentary.write_script(llm, "m", Topic("t", "Taj Mahal", "place"), FACTS, pause=lambda s: None)
    assert llm.calls == 2 and len(script.scenes) == 10
    with pytest.raises(DocRejected):
        documentary.write_script(LLM(short), "m", Topic("t", "Taj Mahal", "place"), FACTS, pause=lambda s: None)


JPEG = b"\xff\xd8\xff" + b"0" * 64


def commons(titles):
    pages = {str(i): {"title": f"File:{t}", "index": i, "imageinfo": [{"mime": "image/jpeg", "width": 2000,
             "thumburl": f"https://u/{t}.jpg", "extmetadata": {"LicenseShortName": {"value": "CC BY-SA 4.0"},
             "Artist": {"value": f"Author {i}"}}}]} for i, t in enumerate(titles)}
    return {"query": {"pages": pages}}


def test_pictures_are_real_free_photos_squared_and_never_the_same_twice_in_a_row(tmp_path, monkeypatch):
    from PIL import Image
    import io
    buf = io.BytesIO(); Image.new("RGB", (300, 200), "red").save(buf, "JPEG")
    monkeypatch.setattr(documentary.photo, "search_url", lambda q: q)
    results = {"Taj Mahal": ["Taj Mahal 1", "Taj Mahal 2", "Taj Mahal 3", "Taj Mahal 4", "Taj Mahal 5"]}
    paths, used = documentary.fetch_pictures(Topic("t", "Taj Mahal", "place"), good_script(), tmp_path,
                                             get_json=lambda q: commons(results.get(q, [])),
                                             get_bytes=lambda u: buf.getvalue())
    assert len(paths) == 10 and all(Image.open(p).size == (1080, 1080) for p in paths)
    assert all(a != b for a, b in zip(paths, paths[1:])) and len(used) >= 4
    assert "Wikimedia Commons" in documentary.credit_line(used) and "CC BY-SA 4.0" in documentary.credit_line(used)


def test_too_few_free_photos_skips_the_topic(tmp_path, monkeypatch):
    monkeypatch.setattr(documentary.photo, "search_url", lambda q: q)
    with pytest.raises(DocRejected, match="free photos"):
        documentary.fetch_pictures(Topic("t", "Taj Mahal", "place"), good_script(), tmp_path,
                                   get_json=lambda q: commons(["Taj Mahal 1"]), get_bytes=lambda u: JPEG)


class TG:
    chat_id = "1"

    def __init__(self):
        self.calls = []

    def call(self, method, **payload):
        self.calls.append((method, payload))
        return {"message_id": len(self.calls)}

    def upload(self, method, field, path, **payload):
        self.calls.append((method, payload))
        return {"message_id": len(self.calls)}


def make_deps(tmp_path, llm, tg=None):
    e = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    db.init(e)
    return Deps(fetch=lambda: [], llm=llm, llm_model="m", engine=e, telegram=tg or TG(), now=lambda: NOW,
                upload_video=lambda path, prefix: f"https://cdn/{prefix}.mp4", rng_factory=lambda: random.Random(1),
                out_dir=tmp_path, check_shaping=lambda: None)


def fake_render(script, images, out, brand, **kw):
    assert kw["speak"]("25,000 ok") == "25,000 ok" and kw["voice"] == documentary.DEFAULT_VOICE
    assert script.scenes and len(images) == len(script.scenes)
    f = Path(out) / "reel.mp4"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(b"mp4")
    return f


def pics(topic, script, out):
    return [Path(out) / f"p{i}.jpg" for i in range(len(script.scenes))], [
        {"artist": "A", "licence": "CC BY-SA 4.0", "url": "u"}]


class Http:
    def get(self, *a, **k):
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"query": {"pages": {"1": {"extract": FACTS}}}})

    def close(self):
        pass


def test_the_run_makes_one_english_draft_with_credits_and_never_publishes(tmp_path):
    deps = make_deps(tmp_path, LLM(REPLY))
    topics = [Topic("taj", "Taj Mahal", "place"), Topic("curie", "Marie Curie", "person")]
    out = documentary.run_documentary(None_settings(), deps, topics=topics, http=Http(), tts=lambda *a: [],
                                      pictures=pics, render=fake_render)
    assert out.status == "created" and out.topic == "taj"
    [post] = db.list_posts_by_state(deps.engine, PostState.draft)
    assert post.format == "reel" and "Wikipedia (Taj Mahal)" in post.caption and "Photos: A (CC BY-SA 4.0)" in post.caption
    # tomorrow: the next topic, and a topic is never made twice
    again = documentary.run_documentary(None_settings(), deps, topics=topics, http=Http(), tts=lambda *a: [],
                                        pictures=pics, render=fake_render)
    assert again.topic == "curie" and again.status == "created"
    last = documentary.run_documentary(None_settings(), deps, topics=topics, http=Http(), tts=lambda *a: [],
                                       pictures=pics, render=fake_render)
    assert last.status == "no_topic"


def test_a_topic_that_fails_is_released_and_reported(tmp_path):
    deps = make_deps(tmp_path, LLM(REPLY))

    def no_photos(topic, script, out):
        raise DocRejected("only 1 free photos for Taj Mahal; need 4")

    out = documentary.run_documentary(None_settings(), deps, topics=[Topic("taj", "Taj Mahal", "place")], http=Http(),
                                      tts=lambda *a: [], pictures=no_photos, render=fake_render)
    assert out.status == "failed" and not db.story_seen(deps.engine, "documentary:taj")
    assert any("not made" in c[1].get("text", "") for c in deps.telegram.calls)


def None_settings():
    return SimpleNamespace(brand_name="Telangana News")
