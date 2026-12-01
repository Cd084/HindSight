"""Watch/listen history from Tautulli."""

from __future__ import annotations

from dataclasses import dataclass

import httpx


@dataclass
class Play:
    kind: str  # movie | episode | track
    title: str  # what to show the LLM, e.g. "Arrival (2016)" or "Show — S1E2"
    key: str  # catalog key it belongs to: movie, show, or album ratingKey
    item_key: str  # the episode/track/movie actually played
    artist_key: str  # artist/author ratingKey for tracks, else ""
    when: int  # unix time
    percent: int
    section_id: int


class TautulliError(Exception):
    pass


class Tautulli:
    def __init__(self, url: str, api_key: str):
        self.url = f"{url}/api/v2"
        # Key in a header, not the URL, so it never shows up in errors or logs.
        self.http = httpx.Client(timeout=60.0, headers={"X-Api-Key": api_key})

    def _call(self, cmd: str, **params):
        try:
            r = self.http.get(self.url, params={"cmd": cmd, **params})
        except httpx.HTTPError as e:
            raise TautulliError(f"Can't reach Tautulli ({type(e).__name__})") from None
        if r.status_code == 401:
            raise TautulliError("Tautulli rejected the API key (TAUTULLI_API_KEY)")
        if r.status_code >= 400:
            raise TautulliError(f"Tautulli {cmd} returned HTTP {r.status_code}")
        body = r.json()["response"]
        if body.get("result") != "success":
            raise TautulliError(f"Tautulli {cmd}: {body.get('message')}")
        return body["data"]

    def friendly_names(self) -> dict[int, str]:
        return {int(u["user_id"]): u.get("friendly_name") or u.get("username") or ""
                for u in self._call("get_users") if u.get("user_id")}

    def history(self, user_id: int, length: int) -> list[Play]:
        """Up to `length` plays of EACH kind (movies, episodes, songs), newest first,
        so a heavy music listener's songs don't crowd out their movies and shows."""
        rows: list[dict] = []
        for mt in ("movie", "episode", "track"):
            rows += self._call("get_history", user_id=user_id, length=length, grouping=1,
                               media_type=mt, order_column="date", order_dir="desc").get("data", [])
        rows.sort(key=lambda h: -int(h.get("date") or 0))
        plays: list[Play] = []
        for h in rows:
            mt = h.get("media_type")
            if mt == "movie":
                title, key, artist = f"{h.get('title')} ({h.get('year') or '?'})", h.get("rating_key"), ""
            elif mt == "episode":
                title, key, artist = h.get("grandparent_title") or h.get("full_title"), \
                    h.get("grandparent_rating_key"), ""
            elif mt == "track":
                title = f"{h.get('grandparent_title')} — {h.get('parent_title')}"
                key, artist = h.get("parent_rating_key"), str(h.get("grandparent_rating_key") or "")
            else:
                continue
            plays.append(Play(mt, title or "?", str(key or ""), str(h.get("rating_key") or ""), artist,
                              int(h.get("date") or 0),
                              int(h.get("percent_complete") or 0), int(h.get("section_id") or 0)))
        return plays
