"""Turns a user's history into a taste profile and a shortlist of unseen library
items for the LLM to choose from (the whole library is far too big for a prompt)."""

from __future__ import annotations

import math
import re
import random
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from .plex import Item
from .tautulli import Play

HALF_LIFE_DAYS = 120
VIDEO_KINDS = ("movie", "show")
AUDIO_KINDS = ("album", "book")


# What counts as finishing, giving up, and skipping (Tautulli percent_complete).
DONE_PCT = 80  # movie / episode / chapter finished
TRACK_DONE_PCT = 70  # song listened through
SKIP_PCT = 30  # song skipped, or a movie/episode barely started
STILL_GOING_DAYS = 14  # a movie started this recently may just be paused
DROPPED_SHOW_DAYS = 30  # no episodes for this long after only a couple = dropped
NEGATIVE = 0.7  # how hard giving up on something counts against similar things
RATING_HALF_LIFE_DAYS = 365  # a rating is deliberate, so it fades slower than a play


@dataclass
class Profile:
    genres: Counter = field(default_factory=Counter)  # signed: likes positive, dislikes negative
    people: Counter = field(default_factory=Counter)
    parents: Counter = field(default_factory=Counter)  # artist/author ratingKeys
    kinds: Counter = field(default_factory=Counter)  # weight of enjoyed history per kind
    recent: list[str] = field(default_factory=list)  # recent titles with outcome, newest first
    favourites: list[str] = field(default_factory=list)  # most enjoyed titles
    gave_up: list[str] = field(default_factory=list)  # abandoned movies/shows/books, skipped albums
    skipped_artists: list[str] = field(default_factory=list)
    played: set[str] = field(default_factory=set)  # normalised titles already played
    rated_high: list[str] = field(default_factory=list)  # 4-5 stars: they told us they liked these
    rated_low: list[str] = field(default_factory=list)  # 1-2 stars
    reviews: list[str] = field(default_factory=list)  # their own words
    liked: set[str] = field(default_factory=set)  # normalised titles/names rated 4+ stars

    def top(self, counter: Counter, n: int) -> list[str]:
        return [k for k, v in counter.most_common() if v > 0][:n]


@dataclass
class _Title:
    """Everything one user did with one movie, show, album or book."""
    kind: str
    title: str
    item: Item | None
    plays: list[Play] = field(default_factory=list)

    @property
    def last(self) -> int:
        when = [p.when for p in self.plays]
        if self.item and self.item.rated_at:
            when.append(self.item.rated_at)
        return max(when or [0])


def stars(rating: float) -> str:
    """Plex's 1-10 as stars, e.g. 9 -> '4.5/5'."""
    s = rating / 2
    return f"{s:g}/5"


def _rating_weight(rating: float) -> float:
    """1-10 (2 per star) -> signed weight; 5-star picks count most, 1-star strongly against."""
    if rating >= 9:
        return 2.5
    if rating >= 8:
        return 2.0
    if rating >= 7:
        return 1.2
    if rating >= 6:
        return 0.6
    if rating >= 5:
        return 0.1  # 2.5 stars: lukewarm
    if rating >= 4:
        return -0.6
    return -1.2


def _decay(when: float, now: float) -> float:
    return 0.5 ** (max(0.0, (now - when) / 86400) / HALF_LIFE_DAYS)


def _verdict(t: _Title, now: float) -> tuple[float, str]:
    """Signed weight for this title (+ enjoyed, - gave up) and a short note for the LLM.
    Their own rating, when there is one, beats anything guessed from how far they got."""
    if t.item and t.item.user_rating:
        r = t.item.user_rating
        when = t.last or now  # undated ratings count as current
        d = 0.5 ** (max(0.0, (now - when) / 86400) / RATING_HALF_LIFE_DAYS)
        note = f"rated {stars(r)}" + (", played" if t.plays else "")
        return _rating_weight(r) * d, note
    d = _decay(t.last, now)
    idle_days = (now - t.last) / 86400
    if t.kind == "movie":
        best = max(p.percent for p in t.plays)
        if best >= DONE_PCT:
            rewatches = sum(p.percent >= DONE_PCT for p in t.plays) - 1
            return d * (1 + 0.5 * rewatches), "finished" + (" more than once" if rewatches else "")
        if idle_days < STILL_GOING_DAYS:
            return 0.3 * d, f"in progress ({best}%)"
        return -NEGATIVE * d, f"gave up at {best}%"
    if t.kind == "show":
        done = {p.item_key for p in t.plays if p.percent >= DONE_PCT}
        size = t.item.size if t.item and t.item.size else 999
        if len(done) <= 2 and idle_days > DROPPED_SHOW_DAYS and size > len(done) + 2:
            if not done:
                return -NEGATIVE * d, "dropped part-way through the first episode"
            return -NEGATIVE * d, f"dropped after {len(done)} episode{'s' if len(done) > 1 else ''}"
        note = f"{len(done)} episodes" if len(done) < size else "watched it all"
        return min(3.0, 0.35 * max(1, len(done))) * d, note
    if t.kind == "book":
        done = {p.item_key for p in t.plays if p.percent >= DONE_PCT}
        size = t.item.size if t.item and t.item.size else 0
        if size == 1:  # one-file book: its percent is the progress through the book
            progress = max(p.percent for p in t.plays) / 100
        else:  # chapter files (unknown size: assume a typical ~20-chapter book)
            progress = len(done) / (size or 20)
        if progress >= 0.85:
            return 1.5 * d, "finished"
        if idle_days <= DROPPED_SHOW_DAYS:
            return 0.5 * d, f"in progress ({round(progress * 100)}%)"
        if progress < 0.25:
            return -NEGATIVE * d, f"abandoned at {round(progress * 100)}%"
        return 0.5 * d, f"got {round(progress * 100)}% through"
    # album: songs listened through count for it, skips against it
    listened = sum(p.percent >= TRACK_DONE_PCT for p in t.plays)
    skipped = sum(p.percent < SKIP_PCT for p in t.plays)
    if skipped >= 3 and skipped >= 2 * listened:  # one stray skip isn't a verdict
        return -min(1.0, 0.15 * skipped) * d, f"skipped {skipped} of its songs"
    w = max(0.0, min(2.0, 0.35 * listened) - 0.1 * skipped)
    return w * d, f"{listened} songs played" + (f", {skipped} skipped" if skipped else "")


def build_profile(plays: list[Play], catalog: dict[str, Item], domain: tuple[str, ...]) -> Profile:
    now = time.time()
    prof = Profile()
    titles: dict[str, _Title] = {}
    for p in plays:  # newest first
        item = catalog.get(p.key)
        kind = item.kind if item else {"movie": "movie", "episode": "show", "track": "album"}[p.kind]
        if kind not in domain:
            continue
        if item and item.kind in AUDIO_KINDS:
            title = f"{item.parent} — {item.title}"
        else:
            title = item.title if item else p.title
        t = titles.setdefault(p.key or title, _Title(kind, title, item))
        t.plays.append(p)
    # Rated but never played here (watched elsewhere, or rated from memory) still counts.
    for key, item in catalog.items():
        if item.user_rating and item.kind in domain and key not in titles:
            title = f"{item.parent} — {item.title}" if item.kind in AUDIO_KINDS else item.title
            titles[key] = _Title(item.kind, title, item)

    enjoyed: Counter = Counter()
    artist_listen: Counter = Counter()
    artist_skip: Counter = Counter()
    artist_name: dict[str, str] = {}
    for t in titles.values():  # dict keeps first-seen (newest) order
        w, note = _verdict(t, now)
        prof.played.add(norm_title(t.item.title if t.item else t.title))
        if t.plays and len(prof.recent) < 30:
            prof.recent.append(f"{t.title} [{t.kind}: {note}]")
        if t.item and t.item.user_rating:
            r = t.item.user_rating
            if r >= 8:
                prof.rated_high.append(f"{t.title} [{t.kind}, {stars(r)}]")
                prof.liked.add(norm_title(t.item.title))
            elif r <= 4:
                prof.rated_low.append(f"{t.title} [{t.kind}, {stars(r)}]")
        if t.item and t.item.review and len(prof.reviews) < 12:
            rated = f", {stars(t.item.user_rating)}" if t.item.user_rating else ""
            prof.reviews.append(f'{t.title} [{t.kind}{rated}]: "{t.item.review[:300]}"')
        if w > 0:
            enjoyed[t.title] += w
        elif w < 0 and len(prof.gave_up) < 20 and not (t.item and t.item.user_rating):
            prof.gave_up.append(f"{t.title} [{t.kind}: {note}]")
        if t.kind == "album":
            for p in t.plays:
                if p.artist_key:
                    artist_listen[p.artist_key] += p.percent >= TRACK_DONE_PCT
                    artist_skip[p.artist_key] += p.percent < SKIP_PCT
                    if t.item:
                        artist_name[p.artist_key] = t.item.parent
        if not t.item:
            continue
        if w > 0:
            prof.kinds[t.item.kind] += w
        for g in t.item.genres:
            prof.genres[g] += w
        for person in t.item.people:
            if person:
                prof.people[person] += w
        if t.item.parent_key:
            prof.parents[t.item.parent_key] += w

    # Artists/authors they rated themselves, whether or not they've played them here.
    rated_parents: dict[str, Item] = {}
    for item in catalog.values():
        if item.parent_rating and item.kind in domain and item.parent_key:
            rated_parents.setdefault(item.parent_key, item)
    for key, item in rated_parents.items():
        prof.parents[key] = _rating_weight(item.parent_rating) * 2
        label = "author" if item.kind == "book" else "artist"
        if item.parent_rating >= 8:
            prof.rated_high.append(f"{item.parent} [{label}, {stars(item.parent_rating)}]")
            prof.liked.add(norm_title(item.parent))
        elif item.parent_rating <= 4:
            prof.rated_low.append(f"{item.parent} [{label}, {stars(item.parent_rating)}]")

    for a, skips in artist_skip.items():  # artists they keep skipping, across albums
        if skips >= 5 and artist_listen[a] < 0.3 * (skips + artist_listen[a]):
            prof.parents[a] = min(prof.parents[a], -1.0)
            if a in artist_name:
                prof.skipped_artists.append(artist_name[a])
    prof.favourites = [t for t, _ in enjoyed.most_common(25)]
    return prof


def norm_title(t: str) -> str:
    """'The Office (US) (2005)' -> 'office us': matches duplicates across libraries."""
    t = re.sub(r"\((19|20)\d\d\)", "", t.lower())
    t = re.sub(r"^(the|a|an) ", "", t.strip())
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


def _norm(c: Counter) -> dict[str, float]:
    """Scaled so the strongest like is 1; dislikes stay negative."""
    top = max((v for v in c.values() if v > 0), default=0)
    return {k: v / top for k, v in c.items()} if top else {k: max(-1.0, v) for k, v in c.items()}


def shortlist(prof: Profile, items: list[Item], limits: dict[str, int], seed: str) -> list[Item]:
    """Best-matching unseen items per kind, plus a few highly rated wildcards so
    the list isn't only more of the same."""
    rng = random.Random(seed)
    g, p, a = _norm(prof.genres), _norm(prof.people), _norm(prof.parents)
    by_kind: dict[str, list[tuple[float, Item]]] = defaultdict(list)
    for it in items:
        if it.seen or it.kind not in limits:
            continue
        if it.kind in VIDEO_KINDS and norm_title(it.title) in prof.played:
            continue  # same title in another library (e.g. a kids or PVR copy)
        gs = sum(g.get(x, 0.0) for x in it.genres) / math.sqrt(max(1, len(it.genres)))
        ps = max(-1.5, min(1.5, sum(p.get(x, 0.0) for x in it.people)))
        known_parent = a.get(it.parent_key, 0.0)
        score = gs + 0.6 * ps + 0.8 * known_parent + 0.03 * it.rating + rng.uniform(0, 0.35)
        by_kind[it.kind].append((score, it))

    picked: list[Item] = []
    for kind, limit in limits.items():
        ranked = sorted(by_kind.get(kind, []), key=lambda s: -s[0])
        per_parent: Counter = Counter()
        chosen: list[Item] = []
        for _, it in ranked:
            if it.parent_key and per_parent[it.parent_key] >= 2:
                continue
            per_parent[it.parent_key] += 1
            chosen.append(it)
            if len(chosen) >= limit:
                break
        rest = [it for s, it in ranked if it not in chosen and it.rating >= 7 and s > 0.3]
        chosen += rng.sample(rest, min(len(rest), max(2, limit // 8)))
        picked += chosen
    return picked
