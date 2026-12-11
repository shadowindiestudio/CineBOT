"""Supported movie and TV resource categories for CINEBOT Web Finder."""

from __future__ import annotations

from enum import Enum
from typing import Iterable


class ResourceCategory(str, Enum):
    """Canonical resource categories for indexed movie and TV web pages."""

    TRAILERS_AND_TEASERS = "trailers_and_teasers"
    REVIEWS = "reviews"
    EXPLANATIONS_AND_ANALYSIS = "explanations_and_analysis"
    CAST_AND_CREW = "cast_and_crew"
    BEHIND_THE_SCENES = "behind_the_scenes"
    INTERVIEWS_AND_MAKING_OF = "interviews_and_making_of"
    NEWS = "news"
    STREAMING_AVAILABILITY = "streaming_availability"
    OFFICIAL_WEBSITES = "official_websites"
    SOUNDTRACKS_AND_MUSIC = "soundtracks_and_music"
    RELATED_MOVIES = "related_movies"

    @property
    def label(self) -> str:
        return CATEGORY_LABELS[self]


CATEGORY_LABELS: dict[ResourceCategory, str] = {
    ResourceCategory.TRAILERS_AND_TEASERS: "Trailers and teasers",
    ResourceCategory.REVIEWS: "Reviews",
    ResourceCategory.EXPLANATIONS_AND_ANALYSIS: "Explanations and analysis",
    ResourceCategory.CAST_AND_CREW: "Cast and crew",
    ResourceCategory.BEHIND_THE_SCENES: "Behind-the-scenes",
    ResourceCategory.INTERVIEWS_AND_MAKING_OF: "Interviews and making-of",
    ResourceCategory.NEWS: "News",
    ResourceCategory.STREAMING_AVAILABILITY: "Streaming availability",
    ResourceCategory.OFFICIAL_WEBSITES: "Official websites",
    ResourceCategory.SOUNDTRACKS_AND_MUSIC: "Soundtracks and music",
    ResourceCategory.RELATED_MOVIES: "Related movies",
}

_CATEGORY_ALIASES: dict[str, ResourceCategory] = {
    cat.value: cat for cat in ResourceCategory
}
_CATEGORY_ALIASES.update({label.lower(): cat for cat, label in CATEGORY_LABELS.items()})
_CATEGORY_ALIASES.update(
    {
        "trailers": ResourceCategory.TRAILERS_AND_TEASERS,
        "trailer": ResourceCategory.TRAILERS_AND_TEASERS,
        "review": ResourceCategory.REVIEWS,
        "analysis": ResourceCategory.EXPLANATIONS_AND_ANALYSIS,
        "explanations": ResourceCategory.EXPLANATIONS_AND_ANALYSIS,
        "ending explained": ResourceCategory.EXPLANATIONS_AND_ANALYSIS,
        "cast": ResourceCategory.CAST_AND_CREW,
        "crew": ResourceCategory.CAST_AND_CREW,
        "behind the scenes": ResourceCategory.BEHIND_THE_SCENES,
        "interviews": ResourceCategory.INTERVIEWS_AND_MAKING_OF,
        "making of": ResourceCategory.INTERVIEWS_AND_MAKING_OF,
        "making-of": ResourceCategory.INTERVIEWS_AND_MAKING_OF,
        "streaming": ResourceCategory.STREAMING_AVAILABILITY,
        "where to watch": ResourceCategory.STREAMING_AVAILABILITY,
        "official": ResourceCategory.OFFICIAL_WEBSITES,
        "soundtrack": ResourceCategory.SOUNDTRACKS_AND_MUSIC,
        "soundtracks": ResourceCategory.SOUNDTRACKS_AND_MUSIC,
        "music": ResourceCategory.SOUNDTRACKS_AND_MUSIC,
        "score": ResourceCategory.SOUNDTRACKS_AND_MUSIC,
        "related": ResourceCategory.RELATED_MOVIES,
        "similar": ResourceCategory.RELATED_MOVIES,
    }
)

_KEYWORD_HINTS: tuple[tuple[ResourceCategory, tuple[str, ...]], ...] = (
    (ResourceCategory.TRAILERS_AND_TEASERS, ("trailer", "teaser", "promo", "sneak peek")),
    (ResourceCategory.REVIEWS, ("review", "verdict", "critique", "rating")),
    (
        ResourceCategory.EXPLANATIONS_AND_ANALYSIS,
        ("explained", "analysis", "breakdown", "meaning", "deep dive", "ending"),
    ),
    (ResourceCategory.CAST_AND_CREW, ("cast", "crew", "director", "starring", "credits")),
    (ResourceCategory.BEHIND_THE_SCENES, ("behind the scenes", "behind-the-scenes", "set visit", "vfx")),
    (ResourceCategory.INTERVIEWS_AND_MAKING_OF, ("interview", "making of", "making-of", "q&a")),
    (ResourceCategory.STREAMING_AVAILABILITY, ("where to watch", "streaming", "netflix", "prime video", "hulu", "disney+")),
    (ResourceCategory.SOUNDTRACKS_AND_MUSIC, ("soundtrack", "score", "composer", "tracklist", "ost")),
    (ResourceCategory.RELATED_MOVIES, ("similar movies", "movies like", "related", "recommendations")),
    (ResourceCategory.OFFICIAL_WEBSITES, ("official site", "official website")),
    (ResourceCategory.NEWS, ("news", "announced", "release date", "casting", "box office")),
)


def normalize_category(value: ResourceCategory | str | None) -> ResourceCategory | None:
    """Convert a string label or enum value into a canonical ResourceCategory."""
    if value is None:
        return None
    if isinstance(value, ResourceCategory):
        return value
    cleaned = " ".join(value.strip().lower().replace("_", " ").split())
    underscored = cleaned.replace(" ", "_")
    return _CATEGORY_ALIASES.get(underscored) or _CATEGORY_ALIASES.get(cleaned)


def infer_categories_from_metadata(
    *,
    supported_categories: Iterable[ResourceCategory],
    title: str = "",
    url: str = "",
    description: str = "",
    tags: Iterable[str] = (),
) -> tuple[ResourceCategory, ...]:
    """Infer matching categories strictly from actual source & page metadata.

    Only categories supported by the source (or explicitly matched in page tags/text)
    are returned. If a source only supports one category, that category applies.
    """
    supported = tuple(dict.fromkeys(supported_categories))
    if not supported:
        return ()

    matched: list[ResourceCategory] = []
    for tag in tags:
        cat = normalize_category(tag)
        if cat is not None and cat in supported and cat not in matched:
            matched.append(cat)

    combined = f"{title} {url} {description}".lower()
    for category, hints in _KEYWORD_HINTS:
        if category in supported and category not in matched:
            if any(hint in combined for hint in hints):
                matched.append(category)

    if not matched and len(supported) == 1:
        return supported

    return tuple(matched)
