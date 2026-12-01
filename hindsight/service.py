"""The runner (all users, one at a time), its saved state, and the nightly schedule.

State holds only run status and counts. Never the picks themselves: each user's
recommendations stay in their own private playlists.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import logging
import os
import threading
import time

from .config import Config
from .engine import Engine
from .schedule import describe, next_run, parse_days, parse_time

log = logging.getLogger(__name__)


class State:
    def __init__(self, path: str):
        self.path = path
        self.lock = threading.Lock()
        try:
            with open(path, encoding="utf-8") as f:
                self.data = json.load(f)
        except (OSError, ValueError):
            self.data = {}
        self.data.setdefault("users", {})
        self.data.setdefault("disabled", [])

    def save(self) -> None:
        with self.lock:
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.data, f, indent=1)
            os.replace(tmp, self.path)


class Runner:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        os.makedirs(cfg.data_dir, exist_ok=True)
        self.state = State(os.path.join(cfg.data_dir, "state.json"))
        self.busy = threading.Lock()
        self.current = ""  # name of the user being processed
        self.settings_changed = threading.Event()

    # ---- settings: saved from the admin page, env vars are the defaults ----

    def settings(self) -> dict:
        saved = self.state.data.get("settings", {})
        return {
            "run_at": saved.get("run_at", self.cfg.run_at),
            "run_days": saved.get("run_days", self.cfg.run_days),
            "model": saved.get("model", self.cfg.ollama_model),
        }

    def save_settings(self, run_at: str, run_days: str, model: str) -> dict:
        parse_time(run_at)  # raise ValueError if invalid
        parse_days(run_days)
        if not model.strip():
            raise ValueError("Choose a model")
        self.state.data["settings"] = {"run_at": run_at.strip(), "run_days": run_days.strip(),
                                       "model": model.strip()}
        self.state.save()
        self.settings_changed.set()
        return self.settings()

    def run_config(self) -> Config:
        """The env config with the admin page's model and schedule wording applied."""
        st = self.settings()
        return dataclasses.replace(self.cfg, ollama_model=st["model"],
                                   refresh_text=describe(st["run_at"], st["run_days"]))

    def enabled(self, uid: int, name: str) -> bool:
        return str(uid) not in self.state.data["disabled"] and name.lower() not in self.cfg.exclude_users

    def set_enabled(self, uid: int, on: bool) -> None:
        dis = set(self.state.data["disabled"])
        (dis.discard if on else dis.add)(str(uid))
        self.state.data["disabled"] = sorted(dis)
        self.state.save()

    def refresh_users(self, engine: Engine | None = None) -> list:
        engine = engine or Engine(self.cfg)
        users = engine.users()
        known = self.state.data["users"]
        for u in users:
            known.setdefault(str(u.id), {})
            known[str(u.id)].update(name=u.name, owner=u.owner)
        self.state.save()
        return users

    def start(self, only: int | None = None) -> bool:
        """Runs in the background; False if a run is already going."""
        if not self.busy.acquire(blocking=False):
            return False
        threading.Thread(target=self._run, args=(only,), daemon=True).start()
        return True

    def _run(self, only: int | None) -> None:
        t0 = time.time()
        try:
            engine = Engine(self.run_config())
            log.info("Run started with model %s", engine.cfg.ollama_model)
            users = self.refresh_users(engine)
            counts = {"ok": 0, "inactive": 0, "error": 0, "skipped": 0}
            for u in users:
                if only is not None and u.id != only:
                    continue
                rec = self.state.data["users"][str(u.id)]
                if not self.enabled(u.id, u.name):
                    rec.update(status="skipped", message="Turned off")
                    counts["skipped"] += 1
                    continue
                self.current = u.name
                log.info("Recommending for %s", u.name)
                try:
                    res = engine.run_user(u)
                    rec.update(status=res.status, message=res.message, seconds=round(res.seconds),
                               watch=len(res.watch), listen=len(res.listen))
                    counts[res.status] = counts.get(res.status, 0) + 1
                except Exception as e:
                    log.exception("Failed for %s", u.name)
                    rec.update(status="error", message=str(e)[:300])
                    counts["error"] += 1
                rec["last_run"] = int(time.time())
                self.state.save()
            self.state.data["last_run"] = {"at": int(t0), "seconds": round(time.time() - t0),
                                           "counts": counts, "only": only}
        except Exception as e:
            log.exception("Run failed")
            self.state.data["last_run"] = {"at": int(t0), "error": str(e)[:300]}
        finally:
            self.current = ""
            self.state.save()
            self.busy.release()

    def schedule_forever(self) -> None:
        """Starts runs on the saved schedule; picks up changes within 30 seconds."""

        def loop():
            while True:
                st = self.settings()
                try:
                    nxt = next_run(dt.datetime.now(), st["run_at"], st["run_days"])
                except ValueError as e:
                    log.error("Bad schedule %s: %s", st, e)
                    nxt = None
                self.state.data["next_run"] = int(nxt.timestamp()) if nxt else None
                self.settings_changed.clear()
                while True:
                    wait = 30 if nxt is None else min(30, (nxt - dt.datetime.now()).total_seconds())
                    if nxt is not None and wait <= 0:
                        if not self.start():
                            log.info("Scheduled run skipped: a run is already going")
                        time.sleep(61)  # don't fire twice in the same minute
                        break
                    if self.settings_changed.wait(wait):
                        break

        threading.Thread(target=loop, daemon=True).start()
