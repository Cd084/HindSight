"""Asks a local Ollama model to choose and explain the picks."""

from __future__ import annotations

import json
import logging
import re

import httpx

from .plex import Item
from .taste import Profile, norm_title

log = logging.getLogger(__name__)

SCHEMA = {
    "type": "object",
    "properties": {
        "picks": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"id": {"type": "string"}, "reason": {"type": "string"}},
                "required": ["id", "reason"],
            },
        }
    },
    "required": ["picks"],
}

KIND_LABEL = {"movie": "movie", "show": "TV series", "album": "album", "book": "audiobook"}


def _line(cid: str, it: Item) -> str:
    bits = [cid, KIND_LABEL[it.kind]]
    title = f"{it.parent} — {it.title}" if it.parent else it.title
    bits.append(f"{title} ({it.year})" if it.year else title)
    if it.genres:
        bits.append(", ".join(it.genres[:5]))
    if it.kind in ("movie", "show") and it.people:
        bits.append("with " + ", ".join(it.people[:3]))
    if it.summary:
        bits.append(it.summary)
    return " | ".join(bits)


def build_prompt(name: str, domain: str, prof: Profile, cands: dict[str, Item], n: int) -> str:
    verb = "watch" if domain == "watch" else "listen to"
    skipped = (f"Artists they usually skip: {', '.join(prof.skipped_artists[:15])}\n"
               if prof.skipped_artists else "")
    mix = ""
    if domain == "watch":
        mix = ("Mix movies and TV series roughly in proportion to how much of each they watch "
               f"(their history is {_share(prof, 'movie', 'show')}).")
    else:
        kinds = {it.kind for it in cands.values()}
        if kinds == {"book"}:
            mix = "Every candidate is an audiobook. Books can be by authors they already play, but include discoveries too."
        elif kinds == {"album"}:
            mix = "Albums can be by artists they already play, but include discoveries too."
        else:
            mix = ("Mix albums and audiobooks roughly in proportion to their listening "
                   f"(their history is {_share(prof, 'album', 'book')}). "
                   "Albums can be by artists they already play, but include discoveries too.")
    hist = "watch history" if domain == "watch" else "listening history"
    did = "watched" if domain == "watch" else "listened to"
    opinions = ""
    if prof.rated_high:
        opinions += ("\nThey RATED these highly (the strongest signal of what they like; you MAY say they "
                     f"loved or rated these):\n{_bullets(prof.rated_high[:25])}\n")
    if prof.rated_low:
        opinions += f"\nThey rated these low (avoid anything similar):\n{_bullets(prof.rated_low[:15])}\n"
    if prof.reviews:
        opinions += f"\nIn their own words (their reviews):\n{_bullets(prof.reviews)}\n"
    feelings = (f"We only know what they liked from their ratings. Use words like loved, liked or enjoyed ONLY "
                f"about titles in the 'rated highly' list (e.g. \"Since you rated <title> 5 stars, ...\" or "
                f"\"Since you loved <title>, ...\"). For everything else we only know what they {did}: never "
                "use enjoy, enjoyed, love, loved, liked, favourite, fan or appreciate about it."
                if prof.rated_high else
                f"We do NOT know what they liked, only what they {did}: never use the words enjoy, enjoyed, "
                "love, loved, liked, favourite, fan or appreciate.")
    return f"""You are recommending what a person should {verb} next from their own media library.
{opinions}
Most played in their {hist} (played through; this says what they {did}, not whether they liked it):
{_bullets(prof.favourites[:20])}

Most recent, newest first, with how far they got:
{_bullets(prof.recent[:20])}

Started but stopped early, or kept skipping (strong sign these were NOT for them):
{_bullets(prof.gave_up[:15])}
{skipped}
Most played genres: {", ".join(prof.top(prof.genres, 12)) or "unknown"}

Pick exactly {n} items from the CANDIDATES below that best follow on from this {hist}.
Steer away from things that resemble what they stopped early, skipped or rated low; lean toward
things like what they rated highly.
{mix}
Prefer variety over near-duplicates; never pick the same series or the same album twice.
Every candidate is NEW to them: never say or imply they have seen or heard the pick itself, and never
compare a pick to itself.

For each pick write one short, friendly sentence (under 20 words) addressed to them saying why, based
on their {hist}: e.g. "Since you {did} <title>, ..." or "Fits the <genre> in your {hist}."
Name a title from the rated-highly or most-played lists only when it is genuinely similar (same genre,
creator, artist, author or mood), never one they stopped early, skipped or rated low.
{feelings} Do not invent facts about the items.

CANDIDATES (id | type | title | genres | people | summary):
{chr(10).join(_line(cid, it) for cid, it in cands.items())}

Reply with JSON: {{"picks": [{{"id": "c1", "reason": "..."}}, ...]}}, best follow-on first."""


def _share(prof: Profile, a: str, b: str) -> str:
    total = prof.kinds[a] + prof.kinds[b]
    if not total:
        return "unknown"
    pa = round(100 * prof.kinds[a] / total)
    return f"{pa}% {KIND_LABEL[a]}s, {100 - pa}% {KIND_LABEL[b]}s"


def _bullets(lines: list[str]) -> str:
    return "\n".join(f"- {x}" for x in lines) or "- (nothing yet)"


# We only know what someone played, not whether they liked it, so reasons must not claim feelings.
_FEELING = re.compile(r"\b(enjoy\w*|lov(?:e|ed|es|ing|ers?)|liked|likes|"
                      r"you(?:'ll| will| might| would| may| should| could)? like|"
                      r"favou?r\w*|fans? of|appreciat\w*|adore\w*|your taste|you(?:'re| are) into)\b", re.I)
_SWAPS = [
    (r"\byou(?:'ve| have)?(?: really| clearly| already)? (?:enjoyed|loved|liked|appreciated|adored)\b", "you {did}"),
    (r"\byour (?:love|enjoyment|appreciation|fondness) (?:of|for)\b", "your {hist} of"),
    (r"\byour favou?rite\b", "your most-played"),
    (r"\byour (?:taste|interest) (?:for|in)\b", "your {hist} of"),
    (r"\b(?:fits|suits|matches) your taste\b", "fits your {hist}"),
    (r"\byou (?:might|may|could|would) like (this|it)\b", r"try \1"),
]


def neutral(reason: str, domain: str, liked: set[str] | frozenset = frozenset()) -> str:
    """Rewrites 'you loved X' as 'you watched X'; if feelings remain, falls back to
    a plain history-based reason. Feelings are fine when the reason names something
    the user rated highly themselves (`liked`: normalised titles)."""
    words = f" {norm_title(reason)} "
    if any(len(t) > 3 and f" {t} " in words for t in liked):
        return reason
    did = "watched" if domain == "watch" else "listened to"
    hist = "watch history" if domain == "watch" else "listening history"
    for pat, rep in _SWAPS:
        reason = re.sub(pat, rep.format(did=did, hist=hist), reason, flags=re.I)
    if _FEELING.search(reason):
        return f"Picked based on your {hist}."
    return reason


def cites_itself(reason: str, title: str) -> bool:
    """True if the reason claims they already watched/played/rated the pick itself,
    e.g. 'Logan: Since you watched Logan, ...' (the pick is new to them)."""
    text = norm_title(reason)
    did = (r"\byou (?:ve |have )?(?:already )?"
           r"(?:watched|seen|loved|liked|enjoyed|played|listened to|heard|rated|finished)")
    names = {norm_title(title)}
    main = norm_title(title.split(":")[0])  # "Master and Commander: The Far Side of the World"
    if len(main.split()) >= 3:  # short ones ("Alien", "Mission") would catch real sequels
        names.add(main)
    for name in names:
        if len(name) >= 3 and re.search(rf"{did} (?:the |a |an )?{re.escape(name)}\b", text):
            return True
    return False


class Ollama:
    def __init__(self, url: str, model: str, timeout: float):
        self.url, self.model = url, model
        self.http = httpx.Client(timeout=timeout)

    def choose(self, prompt: str, valid: set[str], n: int, domain: str = "watch",
               liked: set[str] | frozenset = frozenset()) -> list[tuple[str, str]]:
        r = self.http.post(f"{self.url}/api/chat", json={
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "format": SCHEMA,
            "stream": False,
            "think": False,
            "options": {"temperature": 0.7, "num_ctx": 32768},
        })
        r.raise_for_status()
        content = r.json()["message"]["content"]
        # Tolerate chatter around the JSON (some models add text before or after it).
        start = content.find("{")
        if start < 0:
            raise ValueError("no JSON in reply")
        picks = json.JSONDecoder().raw_decode(content[start:])[0].get("picks", [])
        out: list[tuple[str, str]] = []
        for p in picks:
            cid = str(p.get("id", "")).strip()
            if cid in valid and cid not in {c for c, _ in out}:
                out.append((cid, neutral(str(p.get("reason", "")).strip(), domain, liked)))
        if len(out) < len(picks):
            log.info("LLM returned %d picks, %d usable", len(picks), len(out))
        return out[:n]
