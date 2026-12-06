"""Small admin page: run status per user, run now, and per-user on/off.
It never shows anyone's picks."""

from __future__ import annotations

import hmac
import logging
import threading
import time

import httpx
from flask import Flask, Response, jsonify, render_template, request

from . import BUILD, __version__
from .config import Config
from .schedule import DAYS, describe
from .service import Runner

log = logging.getLogger(__name__)


def create_app(cfg: Config) -> Flask:
    app = Flask(__name__)
    runner = Runner(cfg)
    app.config["runner"] = runner

    @app.before_request
    def _auth():
        if not cfg.admin_password or request.path in ("/healthz", "/favicon.ico", "/static/favicon.svg"):
            return None
        a = request.authorization
        if a and hmac.compare_digest((a.password or "").encode(), cfg.admin_password.encode()):
            return None
        return Response("Sign in", 401, {"WWW-Authenticate": 'Basic realm="HindSight"'})

    @app.get("/favicon.ico")  # browsers ask for this even without the <link>
    def favicon():
        return app.send_static_file("favicon.svg")

    @app.get("/healthz")
    def healthz():
        return {"ok": True, "version": __version__, "build": BUILD}

    @app.get("/")
    def index():
        return render_template("index.html", version=__version__ + (f" ({BUILD})" if BUILD else ""), cfg=cfg)

    @app.get("/api/status")
    def status():
        d = runner.state.data
        users = []
        for uid, u in d["users"].items():
            users.append({"id": int(uid), **u, "enabled": runner.enabled(int(uid), u.get("name", ""))})
        order = {"ok": 0, "error": 1, "inactive": 2, "skipped": 3}
        users.sort(key=lambda u: (not u.get("owner"), order.get(u.get("status"), 4), u.get("name", "").lower()))
        return jsonify(running=runner.busy.locked(), current=runner.current, now=int(time.time()),
                       last_run=d.get("last_run"), next_run=d.get("next_run"), users=users,
                       missing=cfg.missing(), model=runner.settings()["model"])

    @app.post("/api/run")
    def run():
        uid = request.json.get("user_id") if request.is_json else None
        started = runner.start(int(uid) if uid is not None else None)
        return jsonify(started=started), (202 if started else 409)

    @app.get("/api/settings")
    def get_settings():
        st = runner.settings()
        models: list[str] = []
        try:  # the models Ollama has, for the dropdown
            r = httpx.get(f"{cfg.ollama_url}/api/tags", timeout=5)
            models = sorted(m["name"] for m in r.json().get("models", []))
        except Exception as e:
            log.info("Could not list Ollama models: %s", e)
        try:
            words = describe(st["run_at"], st["run_days"])
        except ValueError:
            words = ""
        return jsonify(**st, describe=words, models=models, days=DAYS)

    @app.post("/api/settings")
    def post_settings():
        body = request.get_json(silent=True) or {}
        try:
            st = runner.save_settings(str(body.get("run_at", "")), str(body.get("run_days", "")),
                                      str(body.get("model", "")))
        except ValueError as e:
            return jsonify(error=str(e)), 400
        return jsonify(**st, describe=describe(st["run_at"], st["run_days"]))

    @app.post("/api/users/<int:uid>/enabled")
    def enable(uid: int):
        runner.set_enabled(uid, bool(request.json.get("enabled")))
        return jsonify(ok=True)

    if not cfg.missing():
        def first_load():
            try:
                runner.refresh_users()
            except Exception as e:
                log.warning("Could not load users yet: %s", e)
        threading.Thread(target=first_load, daemon=True).start()
        runner.schedule_forever()
    return app
