"""Asks a local Ollama model to choose and explain the picks."""

from __future__ import annotations

import json
import logging

import httpx

from .plex import Item
from .taste import Profile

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
        mix = ("Mix albums and audiobooks roughly in proportion to their listening "
               f"(their history is {_share(prof, 'album', 'book')}). "
               "Albums can be by artists they already like, but include discoveries too.")
    return f"""You are recommending what a person should {verb} next from their own media library.

What {name} has enjoyed most:
{_bullets(prof.favourites[:20])}

Most recent, newest first, with how it went:
{_bullets(prof.recent[:20])}

Started but gave up on, or kept skipping (they did NOT like these):
{_bullets(prof.gave_up[:15])}
{skipped}
Favourite genres: {", ".join(prof.top(prof.genres, 12)) or "unknown"}

Pick exactly {n} items from the CANDIDATES below that this person is most likely to love next.
Steer away from things that resemble what they gave up on or skipped.
{mix}
Prefer variety over near-duplicates; never pick the same series or the same album twice.
Every candidate is NEW to them: never say or imply they have seen or heard the pick itself, and never
compare a pick to itself.
For each pick write one short, warm sentence (under 20 words) addressed to them saying why,
naming a title they ENJOYED only when it is genuinely similar (same genre, creator, artist, author or
mood), never one they gave up on; otherwise speak to the taste it fits. Do not invent facts about the items.

CANDIDATES (id | type | title | genres | people | summary):
{chr(10).join(_line(cid, it) for cid, it in cands.items())}

Reply with JSON: {{"picks": [{{"id": "c1", "reason": "..."}}, ...]}} in order of how much they'll enjoy them."""


def _share(prof: Profile, a: str, b: str) -> str:
    total = prof.kinds[a] + prof.kinds[b]
    if not total:
        return "unknown"
    pa = round(100 * prof.kinds[a] / total)
    return f"{pa}% {KIND_LABEL[a]}s, {100 - pa}% {KIND_LABEL[b]}s"


def _bullets(lines: list[str]) -> str:
    return "\n".join(f"- {x}" for x in lines) or "- (nothing yet)"


class Ollama:
    def __init__(self, url: str, model: str, timeout: float):
        self.url, self.model = url, model
        self.http = httpx.Client(timeout=timeout)

    def choose(self, prompt: str, valid: set[str], n: int) -> list[tuple[str, str]]:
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
        picks = json.loads(content).get("picks", [])
        out: list[tuple[str, str]] = []
        for p in picks:
            cid = str(p.get("id", "")).strip()
            if cid in valid and cid not in {c for c, _ in out}:
                out.append((cid, str(p.get("reason", "")).strip()))
        if len(out) < len(picks):
            log.info("LLM returned %d picks, %d usable", len(picks), len(out))
        return out[:n]
