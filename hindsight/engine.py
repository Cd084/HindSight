"""One recommendation run: history -> profile -> shortlist -> LLM -> private playlists."""

from __future__ import annotations

import datetime as dt
import logging
import re
import time
from dataclasses import dataclass, field

from . import community
from .config import Config
from .llm import Ollama, build_prompt, cites_itself
from .plex import Item, Plex, PlexUser
from .taste import AUDIO_KINDS, VIDEO_KINDS, Profile, build_profile, norm_title, shortlist
from .tautulli import Play, Tautulli

log = logging.getLogger(__name__)

WATCH_LIMITS = {"movie": 45, "show": 30}
LISTEN_LIMITS = {"album": 50, "book": 20}


@dataclass
class Pick:
    item: Item
    reason: str
    by_ai: bool = True


@dataclass
class AudioList:
    """Picks from one audio library (each gets its own playlist)."""
    library: str
    picks: list[Pick] = field(default_factory=list)


@dataclass
class UserResult:
    status: str  # ok | inactive | skipped | error
    watch: list[Pick] = field(default_factory=list)
    audio: list[AudioList] = field(default_factory=list)
    message: str = ""
    seconds: float = 0.0

    @property
    def listen(self) -> list[Pick]:
        return [p for a in self.audio for p in a.picks]


class Engine:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.plex = Plex(cfg.plex_url, cfg.plex_token)
        self.tautulli = Tautulli(cfg.tautulli_url, cfg.tautulli_api_key)
        self.llm = Ollama(cfg.ollama_url, cfg.ollama_model, cfg.llm_timeout)
        self._opinions: dict | None = None

    def opinions(self) -> dict:
        """Ratings/reviews kept on plex.tv, read once per run: {uuid: {guid: Opinion}}."""
        if self._opinions is None:
            self._opinions = community.opinions(self.cfg.plex_token)
        return self._opinions

    def users(self) -> list[PlexUser]:
        users = self.plex.users()
        try:
            names = self.tautulli.friendly_names()
        except Exception as e:  # names are cosmetic
            log.warning("Tautulli user names unavailable: %s", e)
            names = {}
        for u in users:
            u.name = names.get(u.id) or u.name  # Tautulli friendly names, as admins know them
        return users

    def run_user(self, user: PlexUser, write: bool = True) -> UserResult:
        t0 = time.time()
        plays = self.tautulli.history(user.id, self.cfg.history_length)
        cutoff = time.time() - self.cfg.active_days * 86400
        if not plays or max(p.when for p in plays) < cutoff:
            return UserResult("inactive", message=f"Nothing played in the last {self.cfg.active_days} days",
                              seconds=time.time() - t0)

        want_video = any(p.kind in ("movie", "episode") for p in plays)
        want_audio = any(p.kind == "track" for p in plays)
        items = self.plex.catalog(user.token, want_video, want_audio, want_audio, self.cfg.exclude_libraries)
        catalog = {it.key: it for it in items}
        _rehome(plays, items, catalog)
        for p in plays:  # Plex's own album/book play counts are unreliable; history isn't
            if p.key in catalog:
                catalog[p.key].seen = True
        # Reviews (and any ratings only plex.tv has) for this user, matched by guid.
        mine = self.opinions().get(user.uuid, {}) if user.uuid else {}
        if mine:
            for it in items:
                o = mine.get(it.guid) if it.guid else None
                if o:
                    it.user_rating = it.user_rating or float(o.stars)
                    it.review = o.review
        for it in items:  # anything they've rated, they already know
            if it.user_rating:
                it.seen = True
        seed = f"{user.id}-{dt.date.today().isoformat()}"
        res = UserResult("ok")

        if want_video:
            prof = build_profile(plays, catalog, VIDEO_KINDS)
            limits = {k: v for k, v in WATCH_LIMITS.items()}
            res.watch = self._choose(user, "watch", prof, items, limits, self.cfg.watch_size, seed)
        if want_audio:  # one list per audio library, so music and audiobooks don't mix
            libraries = {it.section: it.library for it in items if it.kind in AUDIO_KINDS}
            for section, library in libraries.items():
                lib_items = [it for it in items if it.section == section]
                lib_catalog = {it.key: it for it in lib_items}
                lib_plays = [p for p in plays if p.kind == "track" and (
                    catalog[p.key].section == section if p.key in catalog else str(p.section_id) == section)]
                prof = build_profile(lib_plays, lib_catalog, AUDIO_KINDS)
                if not prof.kinds and not prof.rated_high:
                    continue  # nothing played or rated from this library
                kinds = {it.kind for it in lib_items}
                limits = {k: v for k, v in LISTEN_LIMITS.items() if k in kinds}
                picks = self._choose(user, "listen", prof, lib_items, limits, self.cfg.listen_size, seed)
                if picks:
                    res.audio.append(AudioList(library, picks))

        if write:
            self._write(user, res)
        notes = []
        if res.watch:
            notes.append(f"{len(res.watch)} to watch")
        for a in res.audio:
            notes.append(f"{len(a.picks)} from {a.library}")
        fallback = sum(not p.by_ai for p in res.watch + res.listen)
        if fallback:
            notes.append(f"{fallback} picked without AI")
        res.message = ", ".join(notes) or "No picks (nothing unseen matched)"
        res.seconds = time.time() - t0
        return res

    def _choose(self, user: PlexUser, domain: str, prof: Profile, items: list[Item],
                limits: dict[str, int], n: int, seed: str) -> list[Pick]:
        cands = shortlist(prof, items, limits, seed)
        if not cands:
            return []
        ids = {f"c{i + 1}": it for i, it in enumerate(cands)}
        picks: list[Pick] = []
        try:
            prompt = build_prompt(user.name, domain, prof, ids, min(n, len(ids)))
            for cid, reason in self.llm.choose(prompt, set(ids), n, domain, prof.liked):
                it = ids[cid]
                if cites_itself(reason, it.title):
                    reason = _plain_reason(it, prof, domain)
                picks.append(Pick(it, reason))
        except Exception as e:
            log.warning("%s: LLM failed for %s list, using taste scores only: %s", user.name, domain, e)
        # Top up if the LLM fell short (or is down): take each kind's best-ranked
        # items, sharing the slots in proportion to how much of each kind they play.
        have = {p.item.key for p in picks}
        queues = {k: [it for it in cands if it.kind == k and it.key not in have] for k in limits}
        total = sum(prof.kinds[k] for k in limits) or 1
        credit = {k: 0.0 for k in limits}
        while len(picks) < n and any(queues.values()):
            for k in credit:
                credit[k] += (prof.kinds[k] / total) if queues[k] else 0
            k = max((k for k in queues if queues[k]), key=lambda k: credit[k])
            credit[k] -= 1
            it = queues[k].pop(0)
            picks.append(Pick(it, _plain_reason(it, prof, domain), by_ai=False))
        return picks

    def _write(self, user: PlexUser, res: UserResult) -> None:
        d = dt.date.today()
        today = f"{d.day} {d:%B %Y}"
        if res.watch:
            keys: list[str] = []
            for p in res.watch:
                if p.item.kind == "show":
                    ep = self.plex.first_episode(p.item.key, user.token)
                    if ep:
                        keys.append(ep)
                else:
                    keys.append(p.item.key)
            if keys:
                self.plex.replace_playlist(user.token, self.cfg.watch_title, "video", keys,
                                           _summary(today, res.watch, "watch",
                                                    refresh=self.cfg.refresh_text))
        titles = {a.library: listen_title(self.cfg.listen_title, a.library) for a in res.audio}
        for a in res.audio:
            keys = []
            for p in a.picks:
                if p.item.kind == "book":
                    keys += self.plex.book_start(p.item.key, user.token)
                else:
                    keys += self.plex.album_tracks(p.item.key, user.token, self.cfg.tracks_per_album)
            if keys:
                self.plex.replace_playlist(user.token, titles[a.library], "audio", keys,
                                           _summary(today, a.picks, "listen",
                                                    self.cfg.tracks_per_album, self.cfg.refresh_text),
                                           siblings=set(titles.values()))


def _rehome(plays: list[Play], items: list[Item], catalog: dict[str, Item]) -> None:
    """Songs and chapters played from a library that is excluded or gone count for the
    same album or book in a library HindSight does use, matched by artist/author and
    title. So history from an old audiobook library carries over to its replacement,
    and what they finished there isn't recommended again."""
    by_parent: dict[str, list[tuple[str, Item]]] = {}
    by_title: dict[str, list[Item]] = {}
    for it in items:
        if it.kind in AUDIO_KINDS:
            by_parent.setdefault(norm_title(it.parent), []).append((_bare(it.title), it))
            by_title.setdefault(_bare(it.title), []).append(it)
    for p in plays:
        if p.kind != "track" or p.key in catalog:
            continue
        parent, _, title = p.title.partition(" — ")
        want = _bare(title)
        if not want:
            continue
        cands = by_parent.get(norm_title(parent), [])
        it = next((it for t, it in cands if t == want), None)
        if not it:  # "Dune: House Atreides" vs "House Atreides"
            loose = [it for t, it in cands if t.endswith(" " + want) or want.endswith(" " + t)]
            it = loose[0] if len(loose) == 1 else None
        if not it and len(by_title.get(want, [])) == 1:  # author credited differently
            it = by_title[want][0]
        if it:
            p.key, p.section_id = it.key, int(it.section or 0)


def _bare(title: str) -> str:
    """A book/album title without series numbering or edition notes:
    'Dirk Pitt 02 - The Mediterranean Caper' and 'Harry Bosch, 4: The Last Coyote
    (Unabridged)' become 'mediterranean caper' and 'last coyote'."""
    t = re.sub(r"\([^)]*\)|\[[^]]*\]", " ", title)
    t = re.sub(r"^.{0,40}?\b\d{1,3}\s*[-:]\s+", "", t)
    return norm_title(t)


def listen_title(template: str, library: str) -> str:
    """The Listen playlist's name for one audio library: LISTEN_PLAYLIST with {library}
    filled in, or the library's name added after it."""
    return template.replace("{library}", library) if "{library}" in template else f"{template}: {library}"


ABOUT = {
    "watch": (
        "HindSight is an AI recommender run on this Plex server. It picks titles from this "
        "server's library that you haven't watched yet, based on your watch history here (what you "
        "watched to the end, what you stopped early and what you skipped) and on any ratings and "
        "reviews you've given in Plex. This playlist is private to you and is replaced with fresh "
        "picks {refresh}."
    ),
    "listen": (
        "HindSight is an AI recommender run on this Plex server. It picks {what} "
        "from this server's {library} that you haven't heard yet, based on your listening history here "
        "(what you played through and what you skipped) and on any ratings you've given in Plex or "
        "Plexamp. This playlist is private to you and is replaced with fresh picks {refresh}."
    ),
}

TIP = {
    "watch": ("Tip: rate the movies and shows you watch (the stars on any title in Plex, and a review "
              "if you like). Ratings are the best way to improve these picks: HindSight then knows what "
              "you actually liked, not just what you watched."),
    "listen": ("Tip: rate albums, artists and songs (the stars in Plex or Plexamp), and audiobooks too. "
               "Ratings are the best way to improve these picks: HindSight then knows what you actually "
               "liked, not just what you played."),
}


def _plain_reason(it: Item, prof: Profile, domain: str) -> str:
    """A reason built from the genres it shares with their history (no AI)."""
    shared = [g for g in it.genres if g in prof.top(prof.genres, 3)]
    hist = "watch history" if domain == "watch" else "listening history"
    return f"Fits the {' and '.join(shared[:2])} in your {hist}." if shared else f"Picked based on your {hist}."


def _summary(today: str, picks: list[Pick], domain: str, tracks_per_album: int = 3,
             refresh: str = "every night") -> str:
    # Deliberately not the user's name: the admin's Tautulli alias for someone isn't for their eyes.
    kinds = {p.item.kind for p in picks}
    how = []
    if "show" in kinds:
        how.append("TV series are added as their first episode, so open the show to keep watching.")
    if "album" in kinds:
        how.append(f"Albums are a taster of {tracks_per_album} of their best-known songs; "
                   "open the album to hear the rest.")
    if "book" in kinds:
        how.append("Audiobooks are added as their first chapter; open the book to keep listening.")
    what = {"album": "music", "book": "audiobooks"}
    library = picks[0].item.library if picks else ""
    about = ABOUT[domain].format(refresh=refresh, library=f"{library} library" if library else "library",
                                 what=" and ".join(what[k] for k in ("album", "book") if k in kinds))
    if domain == "listen" and "book" in kinds and "album" not in kinds:
        about = about.replace("your listening history here (what you played through and what you skipped)",
                              "your listening history here (what you finished and what you gave up on)")
    lines = [about, *how, TIP[domain], "", f"Your picks, updated {today}:"]
    for i, p in enumerate(picks, 1):
        title = f"{p.item.parent} — {p.item.title}" if p.item.parent else p.item.title
        lines.append(f"{i}. {title}: {p.reason}")
    return "\n".join(lines)
