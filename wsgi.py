"""Production entry point, e.g. `gunicorn -w 1 --threads 8 wsgi:app`.

The scheduler runs inside this process. With more than one worker, set
SCHEDULER_ENABLED=false and run `flask --app orchestra tick` from cron instead.
"""
import logging

from orchestra import create_app
from orchestra.scheduler import start_scheduler

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

app = create_app()
if app.config["SCHEDULER_ENABLED"]:
    start_scheduler(app)
