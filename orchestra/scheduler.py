"""Background scheduler: runs invites.tick() every few minutes.

Run it in exactly one process. If you deploy several web workers, set
SCHEDULER_ENABLED=false on them and run `flask --app orchestra tick` from cron
instead (the slot locking keeps even overlapping ticks from over-inviting).
"""
import logging

from .extensions import db

log = logging.getLogger(__name__)


def run_tick(app) -> dict | None:
    from . import invites
    with app.app_context():
        try:
            result = invites.tick()
            if result["expired"] or result["invited"] or result["retried"]["sent"] or result["retried"]["failed"] \
                    or (result.get("inbox") or {}).get("read") or "error" in (result.get("inbox") or {}):
                log.info("scheduler tick: %s", result)
            return result
        except Exception:
            log.exception("scheduler tick failed")
            return None
        finally:
            db.session.remove()


def start_scheduler(app):
    from datetime import datetime

    from apscheduler.schedulers.background import BackgroundScheduler

    sched = BackgroundScheduler(daemon=True)
    sched.add_job(run_tick, "interval", args=[app],
                  seconds=app.config["SCHEDULER_INTERVAL_SECONDS"],
                  max_instances=1, coalesce=True, next_run_time=datetime.now(),
                  id="orchestra-tick")
    from . import player_file      # the live players file: cheap (a stat) unless it changed
    sched.add_job(player_file.poll, "interval", args=[app], seconds=app.config["PLAYERS_FILE_POLL_SECONDS"],
                  max_instances=1, coalesce=True, id="orchestra-players-file")
    from . import routing          # driving miles for mileage pay: looks up new addresses in the background
    sched.add_job(routing.run_job, "interval", args=[app], seconds=60, max_instances=1, coalesce=True,
                  next_run_time=datetime.now(), id="orchestra-routes")
    sched.start()
    log.info("scheduler started (every %ss)", app.config["SCHEDULER_INTERVAL_SECONDS"])
    return sched
