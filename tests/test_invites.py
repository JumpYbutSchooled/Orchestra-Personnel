import random
import threading
from datetime import timedelta

import pytest

from orchestra import invites
from orchestra.emails import EmailError
from orchestra.models import ConcertSlot, Invitation, InvitationStatus as S, Player

from .conftest import T0, add_players


def invs(db, concert, status=None, instrument=None):
    q = db.select(Invitation).where(Invitation.concert_id == concert.id)
    if status:
        q = q.where(Invitation.status == status)
    rows = db.session.scalars(q.order_by(Invitation.id)).all()
    if instrument:
        rows = [i for i in rows if i.slot.instrument == instrument]
    return rows


def ranks(rows):
    return sorted(i.player.priority_rank for i in rows)


def assert_invariant(db):
    for slot in db.session.scalars(db.select(ConcertSlot)).all():
        c = {s: 0 for s in S}
        for inv in db.session.scalars(db.select(Invitation).where(Invitation.slot_id == slot.id)):
            c[inv.status] += 1
        assert c[S.ACCEPTED] + c[S.PENDING] <= slot.needed_count, (slot.instrument, c, slot.needed_count)
    # and nobody is ever invited twice to the same concert
    pairs = db.session.execute(db.select(Invitation.concert_id, Invitation.player_id)).all()
    assert len(pairs) == len(set(pairs))


def token_of(db, concert, rank, instrument):
    for i in invs(db, concert, instrument=instrument):
        if i.player.priority_rank == rank:
            return i.token
    raise AssertionError(f"no invitation for {instrument} #{rank}")


# --------------------------------------------------------------------------- creation

def test_create_invites_top_n_per_instrument(db, make_concert, mailer):
    add_players("Violin", 6)
    add_players("Cello", 3)
    c = make_concert({"Violin": 4, "Cello": 2})

    assert ranks(invs(db, c, instrument="Violin")) == [1, 2, 3, 4]
    assert ranks(invs(db, c, instrument="Cello")) == [1, 2]
    assert all(i.status == S.PENDING for i in invs(db, c))
    assert len(mailer.outbox) == 6
    # deadline starts when the email is sent
    for i in invs(db, c):
        assert i.sent_at == T0
        assert i.expires_at == T0 + timedelta(days=3)
    assert_invariant(db)


def test_rank_order_not_insert_order(db, make_concert):
    for rank, name in [(3, "C"), (1, "A"), (2, "B")]:
        db.session.add(Player(name=name, instrument="Oboe", email=f"{name}@x.org", priority_rank=rank))
    db.session.commit()
    c = make_concert({"Oboe": 2})
    assert sorted(i.player.name for i in invs(db, c)) == ["A", "B"]


def test_instrument_matching_ignores_case_and_spacing(db, make_concert):
    add_players("French  Horn", 2)
    c = make_concert({"french horn": 2})
    assert len(invs(db, c)) == 2


def test_inactive_players_are_skipped(db, make_concert):
    vs = add_players("Viola", 4)
    vs[0].active = False
    db.session.commit()
    c = make_concert({"Viola": 2})
    assert ranks(invs(db, c)) == [2, 3]


def test_not_enough_players_invites_everyone_available(db, make_concert):
    add_players("Harp", 1)
    c = make_concert({"Harp": 3, "Tuba": 1})
    assert len(invs(db, c, instrument="Harp")) == 1
    assert invs(db, c, instrument="Tuba") == []
    assert_invariant(db)


def test_create_concert_validates(db, make_concert):
    with pytest.raises(ValueError):
        make_concert({})
    with pytest.raises(ValueError):
        make_concert({"Violin": -1})
    with pytest.raises(ValueError):
        make_concert({"Violin": 1}, response_deadline_days=0)


def test_tokens_are_unique_and_long(db, make_concert):
    add_players("Violin", 30)
    c = make_concert({"Violin": 30})
    tokens = [i.token for i in invs(db, c)]
    assert len(set(tokens)) == 30
    assert all(len(t) >= 40 for t in tokens)


# --------------------------------------------------------------------------- responses

def test_accept_adds_to_roster_without_cascade(db, make_concert, mailer):
    add_players("Violin", 5)
    c = make_concert({"Violin": 2})
    mailer.outbox.clear()

    r = invites.respond(token_of(db, c, 1, "Violin"), accept=True, now=T0 + timedelta(hours=2))
    assert r.outcome == "accepted"
    assert ranks(invs(db, c, S.ACCEPTED)) == [1]
    assert ranks(invs(db, c, S.PENDING)) == [2]
    assert len(invs(db, c)) == 2               # nobody new invited
    # the player gets a confirmation email
    assert [m.subject.startswith("Confirmed") for m in mailer.outbox] == [True]
    assert mailer.outbox[0].to == "violin1@example.com"


def test_decline_invites_next_ranked(db, make_concert, mailer):
    add_players("Violin", 5)
    c = make_concert({"Violin": 2})
    mailer.outbox.clear()
    later = T0 + timedelta(hours=5)

    assert invites.respond(token_of(db, c, 2, "Violin"), accept=False, now=later).outcome == "declined"
    assert ranks(invs(db, c, S.PENDING)) == [1, 3]
    assert [m.to for m in mailer.outbox] == ["violin3@example.com"]
    new = [i for i in invs(db, c) if i.player.priority_rank == 3][0]
    assert new.sent_at == later and new.expires_at == later + timedelta(days=3)

    invites.respond(token_of(db, c, 3, "Violin"), accept=False, now=later)
    assert ranks(invs(db, c, S.PENDING)) == [1, 4]
    assert_invariant(db)


def test_decline_cascade_only_affects_that_instrument(db, make_concert):
    add_players("Violin", 3)
    add_players("Cello", 3)
    c = make_concert({"Violin": 1, "Cello": 1})
    invites.respond(token_of(db, c, 1, "Violin"), accept=False, now=T0)
    assert ranks(invs(db, c, instrument="Violin")) == [1, 2]
    assert ranks(invs(db, c, instrument="Cello")) == [1]


def test_second_click_does_not_change_answer(db, make_concert):
    add_players("Violin", 3)
    c = make_concert({"Violin": 1})
    tok = token_of(db, c, 1, "Violin")
    assert invites.respond(tok, accept=True, now=T0).outcome == "accepted"
    assert invites.respond(tok, accept=True, now=T0).outcome == "already_accepted"
    assert invites.respond(tok, accept=False, now=T0).outcome == "already_accepted"
    assert ranks(invs(db, c, S.ACCEPTED)) == [1]
    assert len(invs(db, c)) == 1


def test_unknown_token(db, make_concert):
    assert invites.respond("nope", accept=True).outcome == "not_found"


def test_list_exhausted_leaves_seat_open(db, make_concert):
    add_players("Bassoon", 2)
    c = make_concert({"Bassoon": 1})
    invites.respond(token_of(db, c, 1, "Bassoon"), accept=False, now=T0)
    invites.respond(token_of(db, c, 2, "Bassoon"), accept=False, now=T0)
    assert invs(db, c, S.PENDING) == []
    slot = c.slots[0]
    assert invites.open_seats(slot) == 1
    assert invites.next_in_line(slot) == []
    # a new player added later is picked up by the scheduler
    add_players("Bassoon", 1, start_rank=3)
    invites.tick(now=T0 + timedelta(minutes=5))
    assert ranks(invs(db, c, S.PENDING)) == [3]


# --------------------------------------------------------------------------- expiry

def test_expiry_invites_next(db, make_concert, mailer):
    add_players("Flute", 4)
    c = make_concert({"Flute": 2})
    invites.respond(token_of(db, c, 1, "Flute"), accept=True, now=T0 + timedelta(days=1))
    mailer.outbox.clear()

    # just before the deadline: nothing happens
    res = invites.tick(now=T0 + timedelta(days=3) - timedelta(seconds=1))
    assert res["expired"] == 0
    assert ranks(invs(db, c, S.PENDING)) == [2]

    after = T0 + timedelta(days=3, minutes=1)
    res = invites.tick(now=after)
    assert res["expired"] == 1
    assert ranks(invs(db, c, S.EXPIRED)) == [2]
    assert ranks(invs(db, c, S.PENDING)) == [3]
    assert [m.to for m in mailer.outbox] == ["flute3@example.com"]
    # accepted invitations never expire
    assert ranks(invs(db, c, S.ACCEPTED)) == [1]
    assert_invariant(db)


def test_late_click_after_deadline_counts_as_expired(db, make_concert):
    """The scheduler hasn't run yet, but the deadline has passed: the click
    must not accept, and the seat moves on."""
    add_players("Oboe", 3)
    c = make_concert({"Oboe": 1})
    r = invites.respond(token_of(db, c, 1, "Oboe"), accept=True, now=T0 + timedelta(days=4))
    assert r.outcome == "expired"
    assert ranks(invs(db, c, S.PENDING)) == [2]
    assert invites.respond(token_of(db, c, 1, "Oboe"), accept=True).outcome == "already_expired"


def test_expired_player_is_not_reinvited(db, make_concert):
    add_players("Oboe", 2)
    c = make_concert({"Oboe": 1})
    invites.tick(now=T0 + timedelta(days=4))
    invites.tick(now=T0 + timedelta(days=8))
    assert [(i.player.priority_rank, i.status) for i in invs(db, c)] == [(1, S.EXPIRED), (2, S.EXPIRED)]
    assert invites.open_seats(c.slots[0]) == 1


def test_no_invites_for_past_concerts(db, make_concert):
    add_players("Violin", 3)
    c = make_concert({"Violin": 1})
    after_concert = T0.replace(year=2031)
    invites.tick(now=after_concert)
    # rank 1 expired, but the concert is over, so nobody else is asked
    assert ranks(invs(db, c, S.EXPIRED)) == [1]
    assert invs(db, c, S.PENDING) == []


# --------------------------------------------------------------------------- email failures

def test_failed_send_holds_seat_and_retries_with_backoff(db, make_concert, mailer):
    add_players("Viola", 3)
    mailer.fail_next = [EmailError("timeout")]
    c = make_concert({"Viola": 1})
    inv = invs(db, c)[0]
    assert inv.status == S.PENDING and inv.sent_at is None and inv.send_attempts == 1
    assert inv.expires_at is None            # the clock hasn't started
    assert mailer.outbox == []

    # not due yet (backoff 1 minute after the first failure)... uses real clock for last_attempt_at,
    # so drive retry with a 'now' far enough ahead
    inv.last_attempt_at = T0
    db.session.commit()
    assert invites.retry_unsent(now=T0 + timedelta(seconds=30))["sent"] == 0
    assert invites.retry_unsent(now=T0 + timedelta(minutes=2))["sent"] == 1
    db.session.refresh(inv)
    assert inv.sent_at == T0 + timedelta(minutes=2)
    assert inv.expires_at == inv.sent_at + timedelta(days=3)
    assert len(mailer.outbox) == 1
    assert ranks(invs(db, c)) == [1]         # no extra invitation while it was failing


def test_permanent_send_failure_moves_to_next_player(db, make_concert, mailer):
    add_players("Viola", 3)
    mailer.fail_next = [EmailError("invalid address", permanent=True)]
    c = make_concert({"Viola": 1})
    assert ranks(invs(db, c, S.EXPIRED)) == [1]
    assert ranks(invs(db, c, S.PENDING)) == [2]
    assert [m.to for m in mailer.outbox] == ["viola2@example.com"]
    assert "invalid address" in invs(db, c, S.EXPIRED)[0].last_error


def test_gives_up_after_max_attempts(db, make_concert, mailer):
    add_players("Viola", 2)
    mailer.fail_next = [EmailError("down")] * invites.MAX_SEND_ATTEMPTS
    c = make_concert({"Viola": 1})
    inv = invs(db, c)[0]
    t = T0
    for _ in range(invites.MAX_SEND_ATTEMPTS - 1):
        t += timedelta(hours=3)
        inv.last_attempt_at = t - timedelta(hours=3)
        db.session.commit()
        invites.retry_unsent(now=t)
        db.session.refresh(inv)
    assert inv.status == S.EXPIRED
    assert ranks(invs(db, c, S.PENDING)) == [2]


# --------------------------------------------------------------------------- emails

def test_invite_email_contents(db, make_concert, mailer):
    add_players("Horn", 1, zip_code="30100")      # 100 miles away
    c = make_concert({"Horn": 1})
    msg = mailer.outbox[0]
    inv = invs(db, c)[0]
    assert msg.to == "horn1@example.com"
    assert "Winter Gala" in msg.subject and "Horn" in msg.subject
    assert f"https://orch.example.org/r/{inv.token}/accept" in msg.text
    assert f"https://orch.example.org/r/{inv.token}/decline" in msg.text
    assert f"/r/{inv.token}/accept" in msg.html
    # 200 + 0.50 * (100 - 30) = 235.00
    assert "$235.00" in msg.text and "$235.00" in msg.html
    assert "Beethoven 7" in msg.text
    assert msg.idempotency_key and inv.token[:20] in msg.idempotency_key


# --------------------------------------------------------------------------- the invariant

def test_raising_needed_count_invites_more(db, make_concert):
    add_players("Violin", 6)
    c = make_concert({"Violin": 2})
    slot = c.slots[0]
    slot.needed_count = 4
    db.session.commit()
    invites.fill_slots([slot.id], now=T0)
    assert ranks(invs(db, c, S.PENDING)) == [1, 2, 3, 4]


@pytest.mark.parametrize("seed", range(12))
def test_never_over_invites_under_random_activity(db, make_concert, seed):
    rng = random.Random(seed)
    add_players("Violin", 15)
    add_players("Cello", 6)
    add_players("Bass", 2)
    c = make_concert({"Violin": 6, "Cello": 3, "Bass": 2}, date=(T0 + timedelta(days=400)).date())
    now = T0
    for step in range(60):
        now += timedelta(hours=rng.choice([1, 6, 20, 40]))
        pending = invs(db, c, S.PENDING)
        action = rng.random()
        if pending and action < 0.35:
            invites.respond(rng.choice(pending).token, accept=True, now=now)
        elif pending and action < 0.65:
            invites.respond(rng.choice(pending).token, accept=False, now=now)
        elif action < 0.75:
            inst = rng.choice(["Violin", "Cello", "Bass"])
            n = db.session.scalar(db.select(db.func.count()).where(Player.instrument_key == inst.lower()))
            add_players(inst, 1, start_rank=n + 1)
        elif action < 0.8:
            slot = rng.choice(c.slots)
            slot.needed_count += 1
            db.session.commit()
            invites.fill_slots([slot.id], now=now)
        else:
            invites.tick(now=now)
        assert_invariant(db)
    # after a scheduler pass, every seat is filled, being asked, or the list is exhausted
    invites.tick(now=now)
    assert_invariant(db)
    for slot in c.slots:
        if invites.open_seats(slot) > 0:
            assert invites.next_in_line(slot) == []


def test_concurrent_fills_never_over_invite(app, db, make_concert):
    """Many threads filling the same slot at once (web requests + scheduler)."""
    add_players("Violin", 60)
    c = make_concert({"Violin": 1})
    slot_id = c.slots[0].id
    errors = []

    def worker(barrier):
        with app.app_context():
            try:
                barrier.wait()
                invites.fill_slots([slot_id], now=T0)
            except Exception as e:  # pragma: no cover - reported below
                errors.append(e)
            finally:
                db.session.remove()

    for target in range(2, 25, 3):
        slot = db.session.get(ConcertSlot, slot_id)
        slot.needed_count = target
        db.session.commit()
        barrier = threading.Barrier(6)
        threads = [threading.Thread(target=worker, args=(barrier,)) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert not errors, errors
        db.session.expire_all()
        assert len(invs(db, c, S.PENDING)) == target
        assert_invariant(db)
