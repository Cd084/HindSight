"""Ratings and reviews people leave in Plex ("Your rating" / "Your review"),
which plex.tv keeps rather than the server.

What can be read:
- the owner's own (including private ones), plus friends' that are shared with friends,
  from the owner's activity feed;
- each managed Plex Home user's own (including private ones), by switching to them
  with the owner's account, as the Plex apps do.
A friend's *private* reviews can't be read by anyone else, so they aren't used.
Their star ratings still are: the server keeps those per user (see Plex.catalog).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

import httpx

from . import __version__

log = logging.getLogger(__name__)

API = "https://community.plex.tv/api"
PLEX_TV = "https://plex.tv/api/v2"
MAX_PAGES = 30  # x100 entries

FEED = """query($after: String) {
  activityFeed(first: 100, after: $after, types: [WATCH_REVIEW, RATING]) {
    pageInfo { endCursor hasNextPage }
    nodes { __typename date
      ... on ActivityRating { stars: rating userV2 { id } metadataItem { guid title } }
      ... on ActivityWatchReview { reviewStars: rating message userV2 { id } metadataItem { guid title } }
    }
  }
}"""


@dataclass
class Opinion:
    uuid: str  # plex.tv user uuid
    guid: str  # plex://movie/...
    title: str
    stars: int  # 1-10 (2 per star), 0 = none
    review: str
    when: str


def _headers(token: str) -> dict[str, str]:
    return {"X-Plex-Token": token, "X-Plex-Client-Identifier": "hindsight-recommender",
            "X-Plex-Product": "HindSight", "X-Plex-Version": __version__,
            "Accept": "application/json", "Content-Type": "application/json"}


def _feed(http: httpx.Client, token: str) -> list[Opinion]:
    out: list[Opinion] = []
    after = None
    for _ in range(MAX_PAGES):
        r = http.post(API, headers=_headers(token), json={"query": FEED, "variables": {"after": after}})
        r.raise_for_status()
        body = r.json()
        if body.get("errors"):
            raise RuntimeError(body["errors"][0].get("message", "plex.tv error"))
        feed = body["data"]["activityFeed"]
        for n in feed["nodes"]:
            item, user = n.get("metadataItem") or {}, n.get("userV2") or {}
            if not item.get("guid") or not user.get("id"):
                continue
            out.append(Opinion(user["id"], item["guid"], item.get("title", ""),
                               int(n.get("stars") or n.get("reviewStars") or 0),
                               (n.get("message") or "").strip(), n.get("date", "")))
        if not feed["pageInfo"]["hasNextPage"]:
            break
        after = feed["pageInfo"]["endCursor"]
    return out


def opinions(owner_token: str) -> dict[str, dict[str, Opinion]]:
    """{user uuid: {guid: newest Opinion}}, with a rating and a review merged."""
    http = httpx.Client(timeout=30.0)
    found: list[Opinion] = []
    try:
        found += _feed(http, owner_token)
    except Exception as e:
        log.warning("Could not read ratings/reviews from plex.tv: %s", e)
        return {}
    try:  # managed Home users' own (private) ones
        home = http.get(f"{PLEX_TV}/home/users", headers=_headers(owner_token))
        for u in home.json().get("users", []) if home.status_code == 200 else []:
            if u.get("admin") or u.get("protected") or not u.get("restricted"):
                continue  # owner is covered; PIN-protected or non-managed users can't be switched to
            sw = http.post(f"{PLEX_TV}/home/users/{u['uuid']}/switch", headers=_headers(owner_token))
            tok = sw.json().get("authToken") if sw.status_code < 300 else None
            if not tok:
                log.info("Could not switch to Home user %s (HTTP %s)", u.get("title"), sw.status_code)
                continue
            try:
                found += [o for o in _feed(http, tok) if o.uuid == u["uuid"]]
            except Exception as e:  # managed users often have no plex.tv community profile
                log.info("No plex.tv ratings/reviews for Home user %s: %s", u.get("title"), e)
    except Exception as e:
        log.warning("Could not read Plex Home users' ratings/reviews: %s", e)

    merged: dict[str, dict[str, Opinion]] = {}
    for o in sorted(found, key=lambda o: o.when):  # oldest first, so newer wins
        mine = merged.setdefault(o.uuid, {})
        prev = mine.get(o.guid)
        if prev:
            o = Opinion(o.uuid, o.guid, o.title, o.stars or prev.stars, o.review or prev.review, o.when)
        mine[o.guid] = o
    return merged
