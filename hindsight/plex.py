"""Plex server access: who the users are, what each one can see, and their playlists.

Everything that touches a user's library or playlists is done with *that user's*
server access token, so Plex itself applies their library shares and managed-user
content restrictions, reports their own watched state, and makes the playlists
theirs (private to them).
"""

from __future__ import annotations

import logging
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

import httpx

from . import __version__

log = logging.getLogger(__name__)

PLEX_TV = "https://plex.tv"
CLIENT_ID = "hindsight-recommender"
PAGE = 2000
# How HindSight's playlist descriptions start (current and earlier versions).
OWN_SUMMARY_PREFIXES = ("HindSight is an AI recommender", "Hindsight is an AI recommender",
                        "Picked for you by Hindsight")


def _headers(token: str) -> dict[str, str]:
    return {
        "X-Plex-Token": token,
        "X-Plex-Client-Identifier": CLIENT_ID,
        "X-Plex-Product": "HindSight",
        "X-Plex-Version": __version__,
        "Accept": "application/json",
    }


@dataclass
class PlexUser:
    id: int  # plex.tv account id (same as Tautulli user_id)
    name: str
    token: str  # server access token for this user
    owner: bool = False
    uuid: str = ""  # plex.tv uuid, to match their ratings and reviews on plex.tv


@dataclass
class Item:
    """A recommendable library item, as one user sees it."""

    key: str  # ratingKey
    kind: str  # movie | show | album | book
    title: str
    year: int | None = None
    genres: list[str] = field(default_factory=list)
    people: list[str] = field(default_factory=list)  # directors/cast, or artist/author
    parent: str = ""  # artist / author for albums and books
    parent_key: str = ""
    summary: str = ""
    rating: float = 0.0
    added_at: int = 0
    seen: bool = False  # this user has watched/started/played it
    size: int = 0  # episodes in a show
    guid: str = ""  # plex://movie/... (matches plex.tv ratings and reviews)
    user_rating: float = 0.0  # this user's own rating, 1-10 (2 per star); 0 = not rated
    rated_at: int = 0
    parent_rating: float = 0.0  # their rating of the artist/author
    review: str = ""  # their own review text, if they wrote one
    section: str = ""  # library section key
    library: str = ""  # library section title, e.g. "Music" or "Audiobooks"


class Plex:
    def __init__(self, url: str, admin_token: str):
        self.url = url
        self.admin_token = admin_token
        self.http = httpx.Client(timeout=60.0)
        self._machine_id: str | None = None

    # ---- low level -------------------------------------------------------

    def get(self, path: str, token: str, **params) -> dict:
        r = self.http.get(f"{self.url}{path}", params=params, headers=_headers(token))
        r.raise_for_status()
        return r.json().get("MediaContainer", {})

    def _all(self, path: str, token: str, **params) -> list[dict]:
        out: list[dict] = []
        start = 0
        while True:
            mc = self.get(path, token, **params,
                          **{"X-Plex-Container-Start": start, "X-Plex-Container-Size": PAGE})
            rows = mc.get("Metadata", [])
            out.extend(rows)
            start += len(rows)
            if not rows or start >= int(mc.get("totalSize", start)):
                return out

    @property
    def machine_id(self) -> str:
        if not self._machine_id:
            self._machine_id = self.get("/identity", self.admin_token)["machineIdentifier"]
        return self._machine_id

    # ---- users -------------------------------------------------------------

    def users(self) -> list[PlexUser]:
        """The owner plus every user the server is shared with (friends and
        Plex Home / managed users), each with their own server access token."""
        me = self.http.get(f"{PLEX_TV}/api/v2/user", headers=_headers(self.admin_token))
        me.raise_for_status()
        mj = me.json()
        users = [PlexUser(int(mj["id"]), mj.get("username") or mj.get("title") or "owner",
                          self.admin_token, owner=True, uuid=mj.get("uuid", ""))]
        uuids: dict[int, str] = {}

        # Managed Home users have no username in shared_servers; take their names
        # from the Home user list.
        home_names: dict[int, str] = {}
        try:
            h = self.http.get(f"{PLEX_TV}/api/v2/home/users", headers=_headers(self.admin_token))
            if h.status_code == 200:
                for u in h.json().get("users", []):
                    home_names[int(u["id"])] = u.get("title") or u.get("username") or ""
                    uuids[int(u["id"])] = u.get("uuid", "")
        except httpx.HTTPError as e:
            log.warning("Could not list Plex Home users: %s", e)

        # Friends' uuids aren't listed directly, but their avatar URLs contain them.
        try:
            f = self.http.get(f"{PLEX_TV}/api/users", headers={**_headers(self.admin_token),
                                                             "Accept": "application/xml"})
            if f.status_code == 200:
                for el in ET.fromstring(f.text).iter("User"):
                    m = re.search(r"/users/([0-9a-f]+)/avatar", el.get("thumb", ""))
                    if el.get("id") and m:
                        uuids.setdefault(int(el.get("id")), m.group(1))
        except (httpx.HTTPError, ET.ParseError) as e:
            log.warning("Could not list Plex friends: %s", e)

        r = self.http.get(f"{PLEX_TV}/api/servers/{self.machine_id}/shared_servers",
                          headers={**_headers(self.admin_token), "Accept": "application/xml"})
        r.raise_for_status()
        for el in ET.fromstring(r.text).iter("SharedServer"):
            uid, tok = el.get("userID"), el.get("accessToken")
            if not uid or not tok or int(uid) == users[0].id:
                continue
            name = el.get("username") or home_names.get(int(uid)) or f"user {uid}"
            users.append(PlexUser(int(uid), name, tok, uuid=uuids.get(int(uid), "")))
        return users

    # ---- library, as one user sees it -----------------------------------

    def sections(self, token: str) -> list[dict]:
        return self.get("/library/sections", token).get("Directory", [])

    def catalog(self, token: str, want_video: bool, want_music: bool, want_books: bool,
                skip: set[str] | frozenset[str] = frozenset()) -> list[Item]:
        """Every movie, show, album and audiobook this user can see, except in the
        libraries named in `skip` (lower case).

        Audio libraries whose agent is not the Plex music agent (or whose title says
        "book") are treated as audiobooks."""
        items: list[Item] = []
        for s in self.sections(token):
            if s.get("title", "").strip().lower() in skip:
                continue
            start = len(items)
            self._section(s, token, want_video, want_music, want_books, items)
            for it in items[start:]:
                it.section, it.library = str(s["key"]), s.get("title", "")
        return items

    def _section(self, s: dict, token: str, want_video: bool, want_music: bool, want_books: bool,
                 items: list[Item]) -> None:
        kind = s.get("type")
        key = s["key"]
        if kind == "movie" and want_video:
            for m in self._all(f"/library/sections/{key}/all", token, type=1):
                items.append(_video_item(m, "movie", seen=int(m.get("viewCount", 0)) > 0
                                         or int(m.get("viewOffset", 0)) > 0))
        elif kind == "show" and want_video:
            shows: dict[str, Item] = {}
            for m in self._all(f"/library/sections/{key}/all", token, type=2):
                if int(m.get("leafCount", 0)) == 0:
                    continue
                it = _video_item(m, "show", seen=int(m.get("viewedLeafCount", 0)) > 0)
                it.size = int(m.get("leafCount", 0))
                shows[it.key] = it
                items.append(it)
            # Rated episodes count for their show, unless the show itself is rated.
            _fold_ratings(self._rated(key, token, 4), shows, "grandparentRatingKey")
        elif kind == "artist":
            book = "book" in s.get("title", "").lower() or s.get("agent") != "tv.plex.agents.music"
            if (book and not want_books) or (not book and not want_music):
                return
            chapters: dict[str, int] = {}
            if book:  # chapter counts, to tell a finished book from an abandoned one
                for t in self._all(f"/library/sections/{key}/all", token, type=10):
                    pk = str(t.get("parentRatingKey", ""))
                    chapters[pk] = chapters.get(pk, 0) + 1
            albums: dict[str, Item] = {}
            for m in self._all(f"/library/sections/{key}/all", token, type=9):
                albums[str(m["ratingKey"])] = Item(
                    key=str(m["ratingKey"]), kind="book" if book else "album",
                    title=m.get("title", ""), year=m.get("year"),
                    genres=_tags(m, "Genre") + _tags(m, "Style"),
                    people=[m.get("parentTitle", "")],
                    parent=m.get("parentTitle", ""), parent_key=str(m.get("parentRatingKey", "")),
                    summary=_short(m.get("summary", "")),
                    rating=float(m.get("rating") or m.get("audienceRating") or 0),
                    added_at=int(m.get("addedAt", 0)),
                    seen=int(m.get("viewedLeafCount", 0)) > 0 or int(m.get("viewCount", 0)) > 0,
                    size=chapters.get(str(m["ratingKey"]), 0),
                    guid=m.get("guid", ""),
                    user_rating=float(m.get("userRating") or 0),
                    rated_at=int(m.get("lastRatedAt") or 0),
                )
            items.extend(albums.values())
            # Rated songs count for their album; a rated artist/author colours all their albums.
            _fold_ratings(self._rated(key, token, 10), albums, "parentRatingKey")
            artist = {str(a["ratingKey"]): float(a["userRating"]) for a in self._rated(key, token, 8)}
            for al in albums.values():
                al.parent_rating = artist.get(al.parent_key, 0.0)

    def _rated(self, section: str, token: str, ptype: int) -> list[dict]:
        """Items of one type this user has rated (Plex's userRating, 1-10)."""
        try:
            return self._all(f"/library/sections/{section}/all", token, type=ptype, **{"userRating>": 0})
        except httpx.HTTPError as e:
            log.warning("Could not read ratings (type %s): %s", ptype, e)
            return []

    # ---- turning picks into playable items -------------------------------

    def first_episode(self, show_key: str, token: str) -> str | None:
        eps = self.get(f"/library/metadata/{show_key}/allLeaves", token).get("Metadata", [])
        regular = [e for e in eps if int(e.get("parentIndex", 1)) > 0] or eps
        for e in regular:
            if int(e.get("viewCount", 0)) == 0:
                return str(e["ratingKey"])
        return str(regular[0]["ratingKey"]) if regular else None

    def album_tracks(self, album_key: str, token: str, n: int) -> list[str]:
        """The album's n best-known tracks (Plex popularity), in album order."""
        tracks = self.get(f"/library/metadata/{album_key}/children", token).get("Metadata", [])
        if n <= 0 or len(tracks) <= n:
            return [str(t["ratingKey"]) for t in tracks]
        ranked = sorted(tracks, key=lambda t: -int(t.get("ratingCount", 0) or 0))
        if not any(t.get("ratingCount") for t in tracks):
            ranked = tracks
        keep = {t["ratingKey"] for t in ranked[:n]}
        return [str(t["ratingKey"]) for t in tracks if t["ratingKey"] in keep]

    def book_start(self, book_key: str, token: str) -> list[str]:
        tracks = self.get(f"/library/metadata/{book_key}/children", token).get("Metadata", [])
        return [str(tracks[0]["ratingKey"])] if tracks else []

    # ---- playlists (owned by, and private to, the user) -------------------

    def replace_playlist(self, token: str, title: str, ptype: str, keys: list[str], summary: str,
                         siblings: frozenset[str] | set[str] = frozenset()) -> str:
        """Creates (or recreates) the user's playlist with exactly these items.

        Replaces any earlier HindSight playlist of this type: one with this title, or
        one whose description shows HindSight wrote it (so a rename doesn't leave the
        old playlist behind), except the `siblings` written alongside it in this run
        (one playlist per audio library)."""
        for p in self.get("/playlists", token, playlistType=ptype).get("Metadata", []):
            ours = p.get("title") == title or (
                (p.get("summary") or "").startswith(OWN_SUMMARY_PREFIXES) and p.get("title") not in siblings)
            if ours and not p.get("smart"):
                self.http.delete(f"{self.url}/playlists/{p['ratingKey']}",
                                 headers=_headers(token)).raise_for_status()
        uri = (f"server://{self.machine_id}/com.plexapp.plugins.library/library/metadata/"
               + ",".join(keys))
        r = self.http.post(f"{self.url}/playlists", headers=_headers(token),
                           params={"type": ptype, "title": title, "smart": 0, "uri": uri})
        r.raise_for_status()
        pid = str(r.json()["MediaContainer"]["Metadata"][0]["ratingKey"])
        self.http.put(f"{self.url}/playlists/{pid}", headers=_headers(token),
                      params={"summary": summary}).raise_for_status()
        return pid


def _tags(m: dict, name: str, limit: int = 8) -> list[str]:
    return [t["tag"] for t in m.get(name, [])[:limit] if t.get("tag")]


def _short(text: str, n: int = 160) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    return text if len(text) <= n else text[: n - 1].rsplit(" ", 1)[0] + "…"


def _fold_ratings(rows: list[dict], parents: dict[str, Item], parent_field: str) -> None:
    """Averages ratings of episodes/songs into their show/album when it has none of its own."""
    by_parent: dict[str, list[dict]] = {}
    for r in rows:
        by_parent.setdefault(str(r.get(parent_field, "")), []).append(r)
    for key, rs in by_parent.items():
        it = parents.get(key)
        if it and not it.user_rating:
            it.user_rating = round(sum(float(r["userRating"]) for r in rs) / len(rs), 1)
            it.rated_at = max(int(r.get("lastRatedAt") or 0) for r in rs)


def _video_item(m: dict, kind: str, seen: bool) -> Item:
    return Item(
        key=str(m["ratingKey"]), kind=kind, title=m.get("title", ""), year=m.get("year"),
        genres=_tags(m, "Genre"),
        people=_tags(m, "Director", 2) + _tags(m, "Role", 4),
        summary=_short(m.get("summary", "")),
        rating=float(m.get("audienceRating") or m.get("rating") or 0),
        added_at=int(m.get("addedAt", 0)),
        seen=seen,
        guid=m.get("guid", ""),
        user_rating=float(m.get("userRating") or 0),
        rated_at=int(m.get("lastRatedAt") or 0),
    )
