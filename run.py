"""Start the app: web server + background scheduler.

    python run.py              # http://127.0.0.1:5000
    python run.py --port 8080
"""
import argparse
import logging

from orchestra import create_app
from orchestra.scheduler import start_scheduler

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("apscheduler").setLevel(logging.WARNING)

app = create_app()

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=5000)
    args = ap.parse_args()
    if app.config["SCHEDULER_ENABLED"]:
        start_scheduler(app)
    from waitress import serve
    print(f"Orchestra personnel running at http://{args.host}:{args.port}  "
          f"(emails: {app.config['EMAIL_BACKEND']})", flush=True)
    serve(app, host=args.host, port=args.port, threads=8)
