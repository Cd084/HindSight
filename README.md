# HindSight

Private, AI-picked playlists for everyone on your Plex server, based on what each
person has actually watched and listened to, and on what they've rated and reviewed.

On a schedule (nightly by default, or weekly, or chosen days) HindSight reads each user's history from **Tautulli**, works out their
taste, shortlists unseen things from **your library**, and asks a **local LLM**
(Ollama) to choose and explain the picks. Each user then finds these playlists in
their own Plex / Plexamp apps:

| Playlist | Contains |
|---|---|
| **HindSight Recommendations: Watch** | Movies, and TV series (starting at episode 1) |
| **HindSight Recommendations: *Library*** | One per audio library they listen to, e.g. **…: Music** with albums (their best-known tracks) and **…: Audiobooks** with audiobooks (first chapter). Music and audiobooks never share a playlist, and each is picked from that library's history only |

The playlist description lists every pick with a one-line reason
("Since you watched *Arrival*…"). Watching something to the end doesn't mean
someone liked it, so reasons only say what they watched or listened to. The exception
is titles the user **rated** highly themselves ("Since you loved *Arrival*…"). Every
description also tells users that rating things in Plex improves their picks.

## Privacy

- Playlists are created **as each user**, with their own server access token, so
  they belong to that user and nobody else can see them, the server owner included.
- What a user can be recommended is what *they* can see: Plex applies their library
  shares and any managed-user rating restrictions itself.
- The admin page shows only run status and counts, never anyone's picks.
- Nothing new leaves your network. History, library and prompts go only to your own
  Plex, Tautulli and Ollama. Ratings and reviews are *read* from plex.tv, where Plex
  already keeps them, and each user's are used only for their own lists.

## Who gets lists

The owner, every friend the server is shared with, and Plex Home users, including
managed users (kids' profiles), which have no password. Users who haven't played
anything in `ACTIVE_DAYS` are skipped, and any user can be turned off on the admin page
or with `EXCLUDE_USERS`.

## Run it

```yaml
services:
  hindsight:
    image: ghcr.io/cd084/hindsight:latest
    restart: unless-stopped
    environment:
      PLEX_URL: http://192.168.1.10:32400
      PLEX_TOKEN: your-plex-owner-token
      TAUTULLI_URL: http://192.168.1.10:8181
      TAUTULLI_API_KEY: your-tautulli-api-key
      OLLAMA_URL: http://192.168.1.20:11434
      TZ: America/Toronto
    volumes: [hindsight-data:/data]
    ports: ["8484:8484"]
volumes:
  hindsight-data:
```

Open `http://<host>:8484` for the admin page. It shows status and has *Run everyone
now*, per-user Run and on/off. Under **Schedule & model** you can pick the run time,
the days and the Ollama model without redeploying; a saved choice overrides
`RUN_AT`, `RUN_DAYS` and `OLLAMA_MODEL`. The playlist intro follows the schedule
("replaced with fresh picks every Sunday"). A 27B model is a good fit for a weekly run.

### Settings

| Variable | Default | |
|---|---|---|
| `PLEX_URL`, `PLEX_TOKEN` | required | Server URL and the **owner's** token (needed to get each user's access token) |
| `TAUTULLI_URL`, `TAUTULLI_API_KEY` | required | Tautulli → Settings → Web Interface → API |
| `OLLAMA_URL` / `OLLAMA_MODEL` | `http://localhost:11434` / `qwen3.5:9b` | Any instruction-following model with JSON output |
| `RUN_AT` | `03:00` | Run time (container `TZ`); empty = manual only |
| `RUN_DAYS` | `daily` | `daily`, `weekdays`, `weekends`, one day (`sun`) or a list (`mon,thu`) |
| `WATCH_SIZE` / `LISTEN_SIZE` | `20` / `15` | Picks per playlist |
| `TRACKS_PER_ALBUM` | `3` | Tracks added per recommended album |
| `WATCH_PLAYLIST` / `LISTEN_PLAYLIST` | `HindSight Recommendations: Watch` / `HindSight Recommendations: {library}` | Playlist names; `{library}` is the audio library's name. Renaming replaces the old playlists (HindSight finds its own by their description) |
| `ACTIVE_DAYS` | `60` | Skip users with no plays in this many days |
| `HISTORY_LENGTH` | `1000` | Plays read from Tautulli per user |
| `EXCLUDE_LIBRARIES` | | Comma-separated library names to ignore (e.g. an old copy of a library). Plays from them still count for the same album/book in the libraries HindSight uses |
| `EXCLUDE_USERS` | | Comma-separated user names to never touch |
| `ADMIN_PASSWORD` | | Basic-auth password for the admin page (any username) |
| `*_FILE` | | `PLEX_TOKEN_FILE`, `TAUTULLI_API_KEY_FILE`, `ADMIN_PASSWORD_FILE` read secrets from files |

### Command line

```sh
python -m hindsight users                     # who it can make lists for
python -m hindsight run --user alice          # make one user's lists now
python -m hindsight run --user me --dry-run   # print picks instead (test on yourself)
```

## How it picks

1. **History** from Tautulli: up to `HISTORY_LENGTH` movies, episodes *and* songs
   each, so heavy music listening doesn't crowd out video. Weighted by recency
   (120-day half-life).
2. **What they played through, and what they didn't.** This is why HindSight uses Tautulli and
   not Plex's own history: Plex only records things played to the end, while
   Tautulli records how far every play got.
   - Movie: watched to the end counts for it (rewatches count extra). Stopped early and not resumed
     for 2 weeks = **gave up**.
   - TV show: counts in proportion to episodes finished. Only 1–2 episodes and nothing
     for 30 days = **dropped**.
   - Album / artist: songs played through count for it. Mostly skipped (<30%) = **skipped**.
     An artist skipped 5+ times and rarely finished counts against their other albums.
   - Audiobook: progress through the chapters. Under 25% and idle for 30 days = **abandoned**.
   
   Things played through add weight to their genres, people and artists. Things
   given up on count *against* them.
3. **Ratings and reviews beat guesses.** A user's own star rating overrides anything
   inferred from completion. 4–5 stars counts strongly for similar things, and 1–2 stars
   counts against them. A rated title counts even if it was never played here.
   Sources:
   - **Star ratings** come from the server, per user, read with that user's own token.
     This works for everyone, including private ratings, for movies, shows, episodes
     (folded into their show), albums, songs (folded into their album), artists and
     audiobooks.
   - **Reviews** come from plex.tv. The owner's own are read, and so are friends'
     reviews that they share with friends. A friend's *private* review can't be read
     by anyone else. Managed Home users have no plex.tv profile, so they have no
     reviews, but their star ratings still count.
   
   The LLM sees what they rated highly, what they rated low, and their reviews in
   their own words.
4. **Shortlist**: unseen library items scored on that profile (at most 2 albums per
   artist), plus a few highly rated wildcards. About 75 video candidates, and up to 50
   per music library or 20 per audiobook library.
5. **LLM** picks the final list from the shortlist. It's told what they played most, what
   they gave up on and which artists they skip. It keeps the right movie/show mix
   and writes the reasons. Each audio library is a separate LLM call. If the LLM is down, the top of the
   shortlist is used instead, so lists still refresh.

Each playlist's description opens with a short explanation of HindSight for
the user, followed by the picks and their reasons.

## Choosing a model

These results come from one real user's history with the same prompts for every model
(December 2026, 2× Tesla P40). Times are for both lists, so a full run takes
roughly this × the number of active users.

| Model | Time / user | Verdict |
|---|---|---|
| `qwen3.8:27b` | ~3 min | **Best overall.** Specific, natural reasons ("A chaotic family comedy, like your Modern Family and black-ish"); keeps the movie/show mix; almost never breaks the wording rules |
| `qwable3.6:27b` | ~5.5 min | The most grounded (it links picks by actor or franchise), but the slowest, and its reasons are repetitive |
| `gemma4:26b` | ~3 min | Good picks; hedges with "you might like" (HindSight rewrites this) |
| `gemma3:27b` | ~3.3 min | Good reasons, but ignores the requested mix (18 movies, 2 shows) |
| `qwen3.5:9b` | ~1 min | **The default; fine on small GPUs.** Some loose links ("Since you watched Castle, Ladder 49…") |
| `gemma4:e4b` | ~30 s | Fast, but weak music reasons and hedgy wording |
| `qwen3.5:4b`, `gemma3:12b`, `qwen2.5:14b-instruct` | | Often break the wording rules or cite things the user gave up on |
| `muse-glimmer` (thinking) | ~1.7 min | Works, but its reasons are formulaic templates |

Whatever the model, reasons are checked before they are written. Claims about
feelings ("you loved…", "you might like…") are rewritten or replaced, and picks
that aren't in the shortlist are dropped.

## License

GPL-3.0
