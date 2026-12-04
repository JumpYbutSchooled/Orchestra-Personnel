import json
from datetime import date, timedelta
from pathlib import Path

import click


def register(app):
    @app.cli.command("tick")
    def tick_cmd():
        """Run one scheduler pass (for cron, if the built-in scheduler is off)."""
        from . import invites
        click.echo(json.dumps(invites.tick()))

    @app.cli.command("import-players")
    @click.argument("csv_path", type=click.Path(exists=True, dir_okay=False))
    def import_cmd(csv_path):
        """Import or update players from a CSV file."""
        from .csv_import import import_players
        r = import_players(Path(csv_path).read_text(encoding="utf-8-sig"))
        click.echo(f"created {r.created}, updated {r.updated}")
        for e in r.errors:
            click.echo(f"  ! {e}")

    @app.cli.command("send-test-email")
    @click.argument("to")
    def test_email_cmd(to):
        """Send one test email through the configured backend (check Resend setup)."""
        from flask import current_app

        from .emails import EmailMessage
        mailer = current_app.extensions["orchestra"].mailer
        result = mailer.send(EmailMessage(
            to=to, subject=f"{current_app.config['ORG_NAME']}: test email",
            text="If you can read this, email sending works."))
        click.echo(f"sent via {type(mailer).__name__}: {result}")

    @app.cli.command("seed-demo")
    def seed_cmd():
        """Load sample players and one concert (development only)."""
        from .csv_import import import_players
        from . import invites
        sample = Path(__file__).resolve().parent.parent / "sample_players.csv"
        r = import_players(sample.read_text(encoding="utf-8-sig"))
        click.echo(f"players: created {r.created}, updated {r.updated}")
        c = invites.create_concert(
            name="Spring Masterworks", date=date.today() + timedelta(days=45), venue_zip="30309",
            repertoire="Brahms - Symphony No. 4\nMozart - Overture to The Magic Flute",
            base_pay=250, mileage_rate="0.67", mileage_threshold=30, response_deadline_days=3,
            slots={"Violin": 4, "Viola": 2, "Cello": 2, "Bass": 1, "Flute": 2},
        )
        click.echo(f"concert {c.id} created; invitations are in the console output above")
