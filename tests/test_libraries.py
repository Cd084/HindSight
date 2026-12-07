"""Audio picks are split into one playlist per audio library."""

import time
import unittest

from hindsight.config import Config
from hindsight.engine import Engine, _bare, listen_title
from hindsight.plex import Item, PlexUser
from hindsight.tautulli import Play

NOW = int(time.time())


class FakeTautulli:
    def __init__(self, plays):
        self.plays = plays

    def history(self, user_id, length):
        return self.plays


class FakePlex:
    def __init__(self, items):
        self.items = items
        self.written = []

    def catalog(self, token, video, music, books, skip=frozenset()):
        return [Item(**vars(i)) for i in self.items if i.library.lower() not in skip]

    def album_tracks(self, key, token, n):
        return [f"{key}-t{i}" for i in range(n)]

    def book_start(self, key, token):
        return [f"{key}-ch1"]

    def replace_playlist(self, token, title, ptype, keys, summary, siblings=frozenset()):
        self.written.append((title, ptype, keys, summary, set(siblings)))


class DownLLM:
    def choose(self, *a, **k):
        raise RuntimeError("down")


def item(key, kind, section, library, genre, parent="P", pk="p"):
    return Item(key, kind, key.upper(), genres=[genre], parent=parent, parent_key=pk, section=section,
                library=library, rating=8)


class LibrarySplitTests(unittest.TestCase):
    def engine(self, items, plays):
        e = Engine.__new__(Engine)
        e.cfg = Config(listen_title="HindSight Recommendations: {library}")
        e.plex, e.tautulli, e.llm = FakePlex(items), FakeTautulli(plays), DownLLM()
        e._opinions = {}
        return e

    def test_music_and_books_get_separate_playlists(self):
        items = [
            item("a1", "album", "5", "Music", "Jazz", "Cat", "ar1"),
            item("a2", "album", "5", "Music", "Jazz", "Cat", "ar1"),
            item("a3", "album", "5", "Music", "Jazz", "Dog", "ar2"),
            item("b1", "book", "9", "Audiobooks", "Mystery", "Sleuth", "au1"),
            item("b2", "book", "9", "Audiobooks", "Mystery", "Sleuth", "au1"),
            item("x1", "album", "7", "Kids Music", "Pop", "Kid", "ar9"),  # never played
        ]
        plays = [*[Play("track", "t", "a1", f"t{i}", "ar1", NOW - 100, 100, 5) for i in range(5)],
                 Play("track", "t", "b1", "c1", "au1", NOW - 100, 100, 9)]
        e = self.engine(items, plays)
        res = e.run_user(PlexUser(1, "u", "tok"))
        self.assertEqual([a.library for a in res.audio], ["Music", "Audiobooks"])
        self.assertEqual({p.item.kind for p in res.audio[0].picks}, {"album"})
        self.assertEqual({p.item.kind for p in res.audio[1].picks}, {"book"})
        titles = [w[0] for w in e.plex.written]
        self.assertEqual(titles, ["HindSight Recommendations: Music", "HindSight Recommendations: Audiobooks"])
        for w in e.plex.written:  # writing one doesn't delete the other
            self.assertEqual(w[4], set(titles))
        books = e.plex.written[1][3]
        self.assertIn("audiobooks from this server's Audiobooks library", books)
        self.assertNotIn("music", books.split("Tip:")[0].lower())
        self.assertIn("from Music", res.message)

    def test_old_library_history_moves_to_new_library(self):
        items = [
            item("old1", "book", "3", "Audio Books", "Thriller", "Lee Child", "au0"),
            item("n1", "book", "9", "Audiobooks", "Thriller", "Lee Child", "au1"),
            item("n2", "book", "9", "Audiobooks", "Thriller", "Lee Child", "au1"),
        ]
        items[1].title = items[0].title = "Killing Floor"
        plays = [Play("track", "Lee Child — Killing Floor", "old1", "c1", "au0", NOW - 100, 100, 3)]
        e = self.engine(items, plays)
        e.cfg.exclude_libraries = {"audio books"}
        res = e.run_user(PlexUser(1, "u", "tok"))
        self.assertEqual([a.library for a in res.audio], ["Audiobooks"])
        self.assertEqual([p.item.key for p in res.audio[0].picks], ["n2"])  # n1 already finished

    def test_bare_titles(self):
        self.assertEqual(_bare("Dirk Pitt 02 - The Mediterranean Caper"), "mediterranean caper")
        self.assertEqual(_bare("Harry Bosch, 18: The Crossing (Unabridged)"), "crossing")
        self.assertEqual(_bare("Vixen 03"), "vixen 03")
        self.assertEqual(_bare("Catch-22"), "catch 22")

    def test_title_template(self):
        self.assertEqual(listen_title("HindSight: {library}", "Music"), "HindSight: Music")
        self.assertEqual(listen_title("For You", "Audiobooks"), "For You: Audiobooks")


if __name__ == "__main__":
    unittest.main()
