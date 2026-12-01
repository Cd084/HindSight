import time
import unittest

from hindsight.engine import Pick, _summary
from hindsight.plex import Item
from hindsight.tautulli import Play
from hindsight.taste import AUDIO_KINDS, VIDEO_KINDS, build_profile, shortlist

DAY = 86400
NOW = time.time()


def play(kind, key, item_key, pct, days_ago, artist=""):
    return Play(kind, key, key, item_key, artist, int(NOW - days_ago * DAY), pct, 1)


class TasteTests(unittest.TestCase):
    def setUp(self):
        self.items = {
            "m1": Item("m1", "movie", "Finished Sci-Fi", genres=["Science Fiction"]),
            "m2": Item("m2", "movie", "Abandoned Horror", genres=["Horror"], people=["Dir H"]),
            "m3": Item("m3", "movie", "Paused Comedy", genres=["Comedy"]),
            "s1": Item("s1", "show", "Dropped Show", genres=["Horror"], size=20),
            "s2": Item("s2", "show", "Loved Show", genres=["Science Fiction"], size=10),
            "a1": Item("a1", "album", "Skipped Album", genres=["Metal"], parent="Loud Band", parent_key="ar1"),
            "a2": Item("a2", "album", "Loved Album", genres=["Jazz"], parent="Cool Cat", parent_key="ar2"),
            "b1": Item("b1", "book", "Abandoned Book", genres=["Romance"], parent="Writer", parent_key="au1",
                       size=30),
            "b2": Item("b2", "book", "Finished One-File Book", genres=["Mystery"], parent="Sleuth",
                       parent_key="au2", size=1),
            # unseen candidates
            "c1": Item("c1", "movie", "New Sci-Fi", genres=["Science Fiction"], rating=7),
            "c2": Item("c2", "movie", "New Horror", genres=["Horror"], people=["Dir H"], rating=9),
            "c3": Item("c3", "album", "Another Loud Band", genres=["Metal"], parent="Loud Band", parent_key="ar1"),
            "c4": Item("c4", "album", "More Cool Cat", genres=["Jazz"], parent="Cool Cat", parent_key="ar2"),
        }
        self.plays = [
            play("movie", "m3", "m3", 40, 2),
            play("movie", "m1", "m1", 95, 10),
            play("movie", "m2", "m2", 15, 40),
            play("episode", "s1", "e1", 100, 60),
            *[play("episode", "s2", f"e2{i}", 100, 5 + i) for i in range(8)],
            *[play("track", "a1", f"t1{i}", 5, 3, "ar1") for i in range(6)],
            *[play("track", "a2", f"t2{i}", 100, 3, "ar2") for i in range(6)],
            play("track", "b1", "bc1", 100, 90, "au1"),
            play("track", "b2", "bf1", 97, 90, "au2"),
        ]

    def test_video_verdicts(self):
        prof = build_profile(self.plays, self.items, VIDEO_KINDS)
        gave_up = " ".join(prof.gave_up)
        self.assertIn("Abandoned Horror", gave_up)
        self.assertIn("gave up at 15%", gave_up)
        self.assertIn("Dropped Show", gave_up)
        self.assertNotIn("Paused Comedy", gave_up)  # started 2 days ago: still going
        self.assertLess(prof.genres["Horror"], 0)
        self.assertGreater(prof.genres["Science Fiction"], 0)
        self.assertIn("Loved Show", prof.favourites)

    def test_audio_verdicts(self):
        prof = build_profile(self.plays, self.items, AUDIO_KINDS)
        self.assertIn("Loud Band", prof.skipped_artists)
        self.assertTrue(any("Skipped Album" in g for g in prof.gave_up))
        self.assertTrue(any("Abandoned Book" in g for g in prof.gave_up))
        self.assertFalse(any("One-File" in g for g in prof.gave_up))
        self.assertIn("Sleuth — Finished One-File Book", prof.favourites)
        self.assertLess(prof.parents["ar1"], 0)
        self.assertGreater(prof.parents["ar2"], 0)

    def test_shortlist_prefers_liked(self):
        for k in self.items:
            self.items[k].seen = not k.startswith("c")
        items = list(self.items.values())
        vprof = build_profile(self.plays, self.items, VIDEO_KINDS)
        movies = shortlist(vprof, items, {"movie": 1}, "seed")
        self.assertEqual(movies[0].key, "c1")
        aprof = build_profile(self.plays, self.items, AUDIO_KINDS)
        albums = shortlist(aprof, items, {"album": 1}, "seed")
        self.assertEqual(albums[0].key, "c4")

    def test_summary_explains_hindsight(self):
        text = _summary("1 December 2026", [Pick(self.items["c4"], "Smooth like Cool Cat."),
                                            Pick(self.items["b1"], "A gripping listen.")], "listen")
        self.assertIn("HindSight is an AI recommender", text)
        self.assertIn("private to you", text)
        self.assertIn("first chapter", text)
        self.assertIn("3 of their best-known songs", text)
        self.assertNotIn("episode", text)
        self.assertIn("1. Cool Cat — More Cool Cat: Smooth like Cool Cat.", text)
        self.assertIn("based on your listening history", text)
        self.assertIn("Tip: rate albums, artists and songs", text)
        about = text.split("Tip:")[0].lower()  # the tip may say "liked"; the rest must not
        for word in ("enjoy", "loved", "liked", "favourite"):
            self.assertNotIn(word, about)
            self.assertNotIn(word, text.split("Your picks")[1].lower())

    def test_reasons_never_claim_feelings(self):
        from hindsight.llm import neutral
        self.assertEqual(neutral("Since you loved Arrival, try this.", "watch"),
                         "Since you watched Arrival, try this.")
        self.assertEqual(neutral("You'll enjoy this one.", "listen"), "Picked based on your listening history.")
        self.assertEqual(neutral("Like Shooter, a tense thriller.", "watch"), "Like Shooter, a tense thriller.")


class SelfCitationTests(unittest.TestCase):
    def test_cites_itself(self):
        from hindsight.llm import cites_itself as c
        self.assertTrue(c("Since you watched Logan, this gritty drama matches.", "Logan"))
        self.assertTrue(c("Since you watched Master and Commander, this fits.",
                          "Master and Commander: The Far Side of the World"))
        self.assertFalse(c("Since you loved The Dark Knight, this is the conclusion.", "The Dark Knight Rises"))
        self.assertFalse(c("Since you watched Alien, try this new chapter.", "Alien: Romulus"))
        self.assertFalse(c("Since you watched Top Gun: Maverick, Logan brings grit.", "Logan"))


class RatingTests(unittest.TestCase):
    def setUp(self):
        self.items = {
            "m1": Item("m1", "movie", "Rated Five Stars", genres=["Western"], people=["Dir W"],
                       user_rating=10, rated_at=int(NOW - 30 * DAY)),
            "m2": Item("m2", "movie", "Rated One Star", genres=["Musical"], user_rating=2,
                       rated_at=int(NOW - 30 * DAY)),
            "m3": Item("m3", "movie", "Stopped But Rated High", genres=["Western"], user_rating=9,
                       review="Slow start but a great ending."),
            "a1": Item("a1", "album", "Unplayed Album", genres=["Blues"], parent="Rated Artist",
                       parent_key="ar9", parent_rating=10),
            "c1": Item("c1", "movie", "New Western", genres=["Western"], people=["Dir W"], rating=6),
            "c2": Item("c2", "movie", "New Musical", genres=["Musical"], rating=9),
            "c3": Item("c3", "album", "Another by Rated Artist", genres=["Blues"], parent="Rated Artist",
                       parent_key="ar9"),
            "c4": Item("c4", "album", "Someone Else", genres=["Blues"], parent="Other", parent_key="ar8",
                       rating=9),
        }
        # m3 was abandoned at 10% long ago, but its rating should win.
        self.plays = [play("movie", "m3", "m3", 10, 100)]

    def test_ratings_beat_completion(self):
        prof = build_profile(self.plays, self.items, VIDEO_KINDS)
        self.assertFalse(any("Stopped But Rated High" in g for g in prof.gave_up))
        self.assertTrue(any("Stopped But Rated High [movie, 4.5/5]" in r for r in prof.rated_high))
        self.assertTrue(any("Rated Five Stars [movie, 5/5]" in r for r in prof.rated_high))  # never played
        self.assertTrue(any("Rated One Star [movie, 1/5]" in r for r in prof.rated_low))
        self.assertGreater(prof.genres["Western"], 0)
        self.assertLess(prof.genres["Musical"], 0)
        self.assertIn("rated five stars", prof.liked)
        self.assertTrue(any("Slow start but a great ending." in r for r in prof.reviews))

    def test_shortlist_follows_ratings(self):
        items = list(self.items.values())
        for it in items:
            it.seen = not it.key.startswith("c")
        vprof = build_profile(self.plays, self.items, VIDEO_KINDS)
        self.assertEqual(shortlist(vprof, items, {"movie": 1}, "s")[0].key, "c1")  # beats the 9/10 musical
        aprof = build_profile([], self.items, AUDIO_KINDS)
        self.assertTrue(any("Rated Artist [artist, 5/5]" in r for r in aprof.rated_high))
        self.assertEqual(shortlist(aprof, items, {"album": 1}, "s")[0].key, "c3")

    def test_feelings_allowed_only_for_rated_titles(self):
        from hindsight.llm import neutral
        liked = build_profile(self.plays, self.items, VIDEO_KINDS).liked
        self.assertEqual(neutral("Since you loved Rated Five Stars, try this western.", "watch", liked),
                         "Since you loved Rated Five Stars, try this western.")
        self.assertEqual(neutral("Since you loved Some Other Film, try this.", "watch", liked),
                         "Since you watched Some Other Film, try this.")


if __name__ == "__main__":
    unittest.main()
