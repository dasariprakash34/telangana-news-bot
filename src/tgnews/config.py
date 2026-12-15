from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Mapping

VALID_MODES = ("review", "auto")
DEFAULT_DAILY_CAP = 5
DEFAULT_TIME_SLOTS = (
    # Every 30 minutes, 06:00-23:30 IST (00:30-18:00 UTC): 36 slots
    "00:30", "01:00", "01:30", "02:00", "02:30", "03:00", "03:30", "04:00", "04:30", "05:00", "05:30", "06:00", "06:30", "07:00", "07:30", "08:00", "08:30", "09:00", "09:30", "10:00", "10:30", "11:00", "11:30", "12:00", "12:30", "13:00", "13:30", "14:00", "14:30", "15:00", "15:30", "16:00", "16:30", "17:00", "17:30", "18:00",
)  # UTC HH:MM
DEFAULT_ACTIVE_SLOT_COUNT = 36
DEFAULT_REEL_SHARE = 0.2  # share of new posts made as reels when REELS_ENABLED
DEFAULT_REEL_DAILY_CAP = 5  # most reels per 24 h (each is a few MB in the images repo)
DEFAULT_REEL_VOICE = "te-IN-MohanNeural"
DEFAULT_REEL_RATE = "+5%"
DEFAULT_REEL_STYLE = "animated"


class ConfigError(ValueError):
    """Invalid configuration. Messages name the setting only and NEVER contain env values."""


def _default_weights() -> dict[str, float]:
    # Reach first: a post's score is its views plus these multiples of what its viewers did.
    return {"shares": 30.0, "saves": 30.0, "likes": 3.0, "comments": 10.0}


def _parse_bool(raw: str | None, default: bool, name: str = "REQUIRE_SOURCE_CREDIT") -> bool:
    if raw is None or not raw.strip():
        return default
    value = raw.strip().lower()
    if value in ("1", "true", "yes", "on"):
        return True
    if value in ("0", "false", "no", "off"):
        return False
    raise ConfigError(f"{name} must be true or false")


def _parse_share(raw: str | None) -> float:
    if raw is None or not raw.strip():
        return DEFAULT_REEL_SHARE
    try:
        share = float(raw.strip())
    except ValueError:
        raise ConfigError("REEL_SHARE must be a number from 0 to 1") from None
    if not 0.0 <= share <= 1.0:
        raise ConfigError("REEL_SHARE must be a number from 0 to 1")
    return share


def _parse_reel_cap(raw: str | None) -> int:
    if raw is None or not raw.strip():
        return DEFAULT_REEL_DAILY_CAP
    try:
        n = int(raw.strip())
    except ValueError:
        raise ConfigError("REEL_DAILY_CAP must be a whole number, 0 or more") from None
    if n < 0:
        raise ConfigError("REEL_DAILY_CAP must be a whole number, 0 or more")
    return n


_VOICE_RE = re.compile(r"^[A-Za-z]{2,3}-[A-Za-z]{2,4}-[A-Za-z0-9]+$")
_RATE_RE = re.compile(r"^[+-]\d{1,3}%$")


def _parse_voice(raw: str | None) -> str:
    value = (raw or "").strip() or DEFAULT_REEL_VOICE
    if not _VOICE_RE.fullmatch(value):
        raise ConfigError("REEL_VOICE must look like te-IN-MohanNeural")
    return value


def _parse_style(raw: str | None) -> str:
    value = (raw or "").strip().lower() or DEFAULT_REEL_STYLE
    if value not in ("animated", "slides"):
        raise ConfigError("REEL_STYLE must be one of ('animated', 'slides')")
    return value


def _parse_rate(raw: str | None) -> str:
    value = (raw or "").strip() or DEFAULT_REEL_RATE
    if not _RATE_RE.fullmatch(value):
        raise ConfigError("REEL_RATE must look like +15% or -10%")
    return value


def _parse_count(raw: str | None, name: str, default: int) -> int:
    if raw is None or not raw.strip():
        return default
    try:
        n = int(raw.strip())
    except ValueError:
        raise ConfigError(f"{name} must be a whole number, 0 or more") from None
    if n < 0:
        raise ConfigError(f"{name} must be a whole number, 0 or more")
    return n


def _parse_cap(raw: str | None) -> int:
    if raw is None or not raw.strip():
        return DEFAULT_DAILY_CAP
    try:
        cap = int(raw.strip())
    except ValueError:
        raise ConfigError("DAILY_CAP must be a positive integer") from None
    if cap <= 0:
        raise ConfigError("DAILY_CAP must be a positive integer")
    return cap


def _parse_slots(raw: str | None) -> tuple[str, ...]:
    if raw is None or not raw.strip():
        return DEFAULT_TIME_SLOTS
    from .learn import validate_options  # one slot grammar, owned by the learning loop
    slots = tuple(s.strip() for s in raw.split(",") if s.strip())
    try:
        return tuple(validate_options("time_slot", slots))
    except ValueError:
        raise ConfigError("TIME_SLOTS must be comma-separated UTC HH:MM") from None


def _parse_active_count(raw: str | None) -> int:
    if raw is None or not raw.strip():
        return DEFAULT_ACTIVE_SLOT_COUNT
    try:
        n = int(raw.strip())
    except ValueError:
        raise ConfigError("ACTIVE_SLOT_COUNT must be a positive integer") from None
    if n <= 0:
        raise ConfigError("ACTIVE_SLOT_COUNT must be a positive integer")
    return n


def _parse_per_run_cap(raw: str | None) -> int | None:
    if raw is None or not raw.strip():
        return None  # derived: ceil(daily_cap / active_slot_count)
    try:
        n = int(raw.strip())
    except ValueError:
        raise ConfigError("PER_RUN_CAP must be a positive integer") from None
    if n <= 0:
        raise ConfigError("PER_RUN_CAP must be a positive integer")
    return n


def _parse_provider(raw: str | None) -> str:
    value = (raw or "").strip().lower() or "gemini"
    if value not in ("gemini", "anthropic"):
        raise ConfigError("LLM_PROVIDER must be one of ('gemini', 'anthropic')")
    return value


def normalize_database_url(url: str) -> str:
    """Hosting dashboards hand out `postgres://` or `postgresql://`; SQLAlchemy would then pick the
    psycopg2 driver, which is not installed. Map both to psycopg 3. Other schemes are untouched."""
    url = url.strip()
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix):]
    return url


@dataclass(frozen=True)
class Settings:
    mode: str = "review"
    daily_cap: int = DEFAULT_DAILY_CAP
    database_url: str = "sqlite:///tgnews.db"
    score_weights: dict[str, float] = field(default_factory=_default_weights)
    explore_rate: float = 0.2
    min_scored_posts: int = 30
    brand_name: str = "Telangana News"
    time_slots: tuple[str, ...] = DEFAULT_TIME_SLOTS
    active_slot_count: int = DEFAULT_ACTIVE_SLOT_COUNT
    per_run_cap: int | None = None
    llm_provider: str = "gemini"
    require_source_credit: bool = True  # REQUIRE_SOURCE_CREDIT=false: no source line in captions
    llm_model: str = ""  # empty: build_llm picks the provider default (gemini has none; required)
    reels_enabled: bool = False  # REELS_ENABLED=true: some posts become Telugu-voice Reels
    reel_share: float = DEFAULT_REEL_SHARE
    reel_daily_cap: int = DEFAULT_REEL_DAILY_CAP
    reel_voice: str = DEFAULT_REEL_VOICE
    reel_rate: str = DEFAULT_REEL_RATE
    reel_style: str = DEFAULT_REEL_STYLE  # "animated" (Chrome) or "slides" (ffmpeg only)
    reels_only: bool = False  # REELS_ONLY=true: never post images; a story that cannot be a reel is skipped
    article_daily: int = 4  # fixed news-article reels a day (posting run, when reels_only)
    flex_daily: int = 2  # extra reels a day that go to whichever kind is reaching more people
    temple_daily: int = 2  # temple stories a day that are always made when there is temple news
    skip_topics: tuple[str, ...] = ()  # news topics never made into reels
    topic_daily_max: int = 2  # most article reels of one topic in 24 h when reels_only (0 = no limit)

    @property
    def effective_per_run_cap(self) -> int:
        """Most posts/drafts one run may create: PER_RUN_CAP, else ceil(daily_cap / active slots)."""
        if self.per_run_cap is not None:
            return self.per_run_cap
        return max(1, math.ceil(self.daily_cap / max(1, self.active_slot_count)))

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "Settings":
        mode = env.get("MODE", "review").strip().lower() or "review"
        if mode not in VALID_MODES:
            raise ConfigError(f"MODE must be one of {VALID_MODES}")
        return cls(
            mode=mode,
            daily_cap=_parse_cap(env.get("DAILY_CAP")),
            database_url=normalize_database_url(env.get("DATABASE_URL") or "sqlite:///tgnews.db"),
            brand_name=(env.get("BRAND_NAME") or "").strip() or "Telangana News",
            time_slots=_parse_slots(env.get("TIME_SLOTS")),
            active_slot_count=_parse_active_count(env.get("ACTIVE_SLOT_COUNT")),
            per_run_cap=_parse_per_run_cap(env.get("PER_RUN_CAP")),
            llm_provider=_parse_provider(env.get("LLM_PROVIDER")),
            llm_model=(env.get("LLM_MODEL") or "").strip(),
            require_source_credit=_parse_bool(env.get("REQUIRE_SOURCE_CREDIT"), True),
            reels_enabled=_parse_bool(env.get("REELS_ENABLED"), False, "REELS_ENABLED"),
            reel_share=_parse_share(env.get("REEL_SHARE")),
            reel_daily_cap=_parse_reel_cap(env.get("REEL_DAILY_CAP")),
            reel_voice=_parse_voice(env.get("REEL_VOICE")),
            reel_rate=_parse_rate(env.get("REEL_RATE")),
            reel_style=_parse_style(env.get("REEL_STYLE")),
            reels_only=_parse_bool(env.get("REELS_ONLY"), False, "REELS_ONLY"),
            article_daily=_parse_count(env.get("ARTICLE_DAILY"), "ARTICLE_DAILY", 4),
            flex_daily=_parse_count(env.get("FLEX_DAILY"), "FLEX_DAILY", 2),
            temple_daily=_parse_count(env.get("TEMPLE_DAILY"), "TEMPLE_DAILY", 2),
            topic_daily_max=_parse_count(env.get("TOPIC_DAILY_MAX"), "TOPIC_DAILY_MAX", 2),
            skip_topics=tuple(t.strip().lower() for t in (env.get("SKIP_TOPICS") or "cinema").split(",")
                              if t.strip() and t.strip().lower() != "none"),
        )
