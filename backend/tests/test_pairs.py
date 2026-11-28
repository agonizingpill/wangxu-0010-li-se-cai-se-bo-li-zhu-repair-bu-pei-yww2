import pytest
from pydantic import ValidationError

from core.errors import DomainError
from domain import pairs, reservations
from domain.contracts import BeadLockIn, PairLockIn, PairSeatIn
from tests.fakes import (
    CLEAR,
    OPERATOR,
    PAIRING_LINE,
    FakeConn,
    candidate,
    fake_transaction,
    match,
)


@pytest.fixture
def conn(monkeypatch):
    db = FakeConn()
    monkeypatch.setattr(pairs, "transaction", lambda: fake_transaction(db))
    monkeypatch.setattr(reservations, "transaction", lambda: fake_transaction(db))
    return db


def pair_request(socket_a="SEAT-P7", bead_a="BEAD-POND", job_a=101,
                 socket_b="SEAT-P8", bead_b="BEAD-TEAL", job_b=202,
                 key="PAIR-ORDER-0001"):
    return PairLockIn(
        idempotency_key=key,
        seats=(
            PairSeatIn(socket=socket_a, bead_code=bead_a, job_id=job_a),
            PairSeatIn(socket=socket_b, bead_code=bead_b, job_id=job_b),
        ),
    )


def test_pair_reserves_two_locks_with_color_snapshots(conn):
    result = pairs.reserve_pair(pair_request(), OPERATOR)

    assert result["pair_id"] == 1
    assert result["medium"] == CLEAR
    assert result["fell_back_to_other_combination"] is False
    assert result["pair_delta_e76"] <= PAIRING_LINE
    assert result["pairing_line_delta_e76"] == PAIRING_LINE
    assert [seat["socket"] for seat in result["seats"]] == ["SEAT-P7", "SEAT-P8"]
    assert [seat["bead_code"] for seat in result["seats"]] == ["BEAD-POND", "BEAD-TEAL"]
    # Each seat keeps the original single-hole evidence at reservation time.
    for seat in result["seats"]:
        assert len(seat["predicted_lab"]) == 3
        assert seat["individual_delta_e76"] <= 8.0
        assert seat["status"] == "locked"
    assert {lock["pair_id"] for lock in conn.locks} == {result["pair_id"]}
    assert len(conn.locks) == 2


def test_replay_same_key_returns_original_pair_without_new_locks(conn):
    first = pairs.reserve_pair(pair_request(), OPERATOR)
    second = pairs.reserve_pair(pair_request(), OPERATOR)

    assert second["pair_id"] == first["pair_id"]
    assert [s["lock_id"] for s in second["seats"]] == [s["lock_id"] for s in first["seats"]]
    assert second["pair_delta_e76"] == first["pair_delta_e76"]
    assert "fell_back_to_other_combination" not in second
    assert len(conn.locks) == 2  # no bead was reserved twice

    detail = pairs.get_pair_detail(conn, first["pair_id"])
    assert detail["idempotency_key"] == "PAIR-ORDER-0001"
    assert sorted(seat["predicted_lab"] for seat in detail["seats"]) == \
        sorted(seat["predicted_lab"] for seat in first["seats"])


def test_preemption_falls_back_to_another_qualified_combination(conn):
    # A competing single-hole order snatches the requested POND bead for another
    # seat; the pair's own two holes stay free, so another bead pair is sought.
    conn.locks.append({"id": 900, "socket": "SEAT-OTHER", "bead_code": "BEAD-POND",
                       "matching_job_id": 101, "status": "locked", "locked_by": 1,
                       "locked_at": "now", "withdrawn_at": None, "withdrawal_note": None,
                       "pair_id": None})

    result = pairs.reserve_pair(pair_request(), OPERATOR)

    assert result["fell_back_to_other_combination"] is True
    codes = [seat["bead_code"] for seat in result["seats"]]
    assert "BEAD-POND" not in codes
    assert set(codes) == {"BEAD-TEAL", "BEAD-MIST"}
    assert result["pair_delta_e76"] <= PAIRING_LINE
    # The competitor lock plus the two new pair locks.
    assert len(conn.locks) == 3
    assert all(lock["status"] == "locked" for lock in conn.locks)


def test_no_surviving_combination_leaves_nothing_reserved(conn):
    # Every bead that could serve either hole is taken elsewhere; pair sockets free.
    for idx, bead in enumerate(("BEAD-POND", "BEAD-TEAL", "BEAD-MIST"), 1):
        conn.locks.append({"id": 900 + idx, "socket": f"SEAT-OTHER-{idx}", "bead_code": bead,
                           "matching_job_id": 101, "status": "locked", "locked_by": 1,
                           "locked_at": "now", "withdrawn_at": None, "withdrawal_note": None,
                           "pair_id": None})

    with pytest.raises(DomainError) as exc:
        pairs.reserve_pair(pair_request(), OPERATOR)
    assert exc.value.status == 409
    assert "No qualified bead combination" in exc.value.detail
    # The failed pair order must not have created pair locks.
    assert len([lock for lock in conn.locks if lock["pair_id"] is not None]) == 0
    assert len(conn.locks) == 3


def test_taken_pair_socket_is_hard_blocked_not_fallback(conn):
    # A competitor already sits in one of the pair's own holes. A pair cannot
    # relocate to another seat, so this must fail rather than hunt beads.
    conn.locks.append({"id": 900, "socket": "SEAT-P7", "bead_code": "BEAD-MIST",
                       "matching_job_id": 101, "status": "locked", "locked_by": 1,
                       "locked_at": "now", "withdrawn_at": None, "withdrawal_note": None,
                       "pair_id": None})
    with pytest.raises(DomainError) as exc:
        pairs.reserve_pair(pair_request(), OPERATOR)
    assert exc.value.status == 409
    assert "already reserved or witnessed" in exc.value.detail
    assert conn.pairs == {}


def test_pairing_line_rejects_visually_mismatched_beads(conn):
    # ROSE stays within the 8.0 single-hole tolerance but reads far enough from
    # POND across the two holes to cross the master's tighter pairing line.
    rose = candidate("SEAT-P8", "BEAD-ROSE")
    rose["within_color_tolerance"] = True
    conn.matches[("SEAT-P8", 202)]["evidence"]["candidates"] = [
        candidate("SEAT-P8", "BEAD-TEAL"), rose,
    ]
    with pytest.raises(DomainError) as exc:
        pairs.reserve_pair(pair_request(bead_b="BEAD-ROSE"), OPERATOR)
    assert exc.value.status == 409
    assert "pairing line" in exc.value.detail
    assert conn.pairs == {}
    assert len(conn.locks) == 0


def test_combination_must_share_one_medium(conn):
    conn.matches[("SEAT-P8", 202)] = match("SEAT-P8", 202, medium="neutral-bed")
    with pytest.raises(DomainError) as exc:
        pairs.reserve_pair(pair_request(), OPERATOR)
    assert "same mock medium" in exc.value.detail
    assert conn.pairs == {}


def test_holes_must_belong_to_the_same_pendant(conn):
    with pytest.raises(DomainError) as exc:
        pairs.reserve_pair(pair_request(socket_b="SEAT-L2", job_b=303), OPERATOR)
    assert "same pendant" in exc.value.detail


def test_exhibit_only_artifact_rejected_for_pair(conn):
    conn.sockets["SEAT-P7"]["repair_permitted"] = False
    with pytest.raises(DomainError) as exc:
        pairs.reserve_pair(pair_request(), OPERATOR)
    assert exc.value.status == 409
    assert "exhibit-only" in exc.value.detail


def test_repeated_socket_or_bead_rejected():
    with pytest.raises(ValidationError):
        PairLockIn(
            idempotency_key="PAIR-ORDER-DUP1",
            seats=(
                PairSeatIn(socket="SEAT-P7", bead_code="BEAD-POND", job_id=101),
                PairSeatIn(socket="SEAT-P7", bead_code="BEAD-TEAL", job_id=101),
            ),
        )
    with pytest.raises(ValidationError):
        PairLockIn(
            idempotency_key="PAIR-ORDER-DUP2",
            seats=(
                PairSeatIn(socket="SEAT-P7", bead_code="BEAD-POND", job_id=101),
                PairSeatIn(socket="SEAT-P8", bead_code="BEAD-POND", job_id=202),
            ),
        )


def test_single_order_blocked_by_pair_reservation(conn):
    result = pairs.reserve_pair(pair_request(), OPERATOR)
    # The pair already occupies SEAT-P7, so a later single order on that socket
    # is hard-blocked even when it names a different free bead.
    with pytest.raises(DomainError) as exc:
        reservations.reserve("SEAT-P7", BeadLockIn(bead_code="BEAD-MIST", job_id=101), OPERATOR)
    assert exc.value.status == 409
    assert "already reserved" in exc.value.detail

    # And a bead taken by the pair cannot be reserved from a free socket of the
    # same artifact whose match already lists it.
    with pytest.raises(DomainError) as exc:
        reservations.reserve("SEAT-P8", BeadLockIn(bead_code="BEAD-POND", job_id=202), OPERATOR)
    assert "already reserved" in exc.value.detail
    # No extra lock was created by either rejected attempt.
    assert len(conn.locks) == 2
    assert result["pair_id"]


def test_withdrawn_single_lock_frees_bead_for_a_pair(conn):
    # A competitor first holds POND on a different seat, then releases it.
    conn.locks.append({"id": 900, "socket": "SEAT-OTHER", "bead_code": "BEAD-POND",
                       "matching_job_id": 101, "status": "withdrawn", "locked_by": 1,
                       "locked_at": "now", "withdrawn_at": "now",
                       "withdrawal_note": "released", "pair_id": None})

    result = pairs.reserve_pair(pair_request(), OPERATOR)
    assert [seat["bead_code"] for seat in result["seats"]] == ["BEAD-POND", "BEAD-TEAL"]
    assert result["fell_back_to_other_combination"] is False


def test_unique_violation_propagates_when_bead_snatched_at_insert(conn, monkeypatch):
    from psycopg.errors import UniqueViolation

    calls = {"n": 0}
    original = conn.execute

    def racing_execute(sql, params=None):
        if "INSERT INTO bead_locks" in sql and calls["n"] == 0:
            calls["n"] += 1
            raise UniqueViolation("snatched by a concurrent order")
        return original(sql, params)

    monkeypatch.setattr(conn, "execute", racing_execute)
    with pytest.raises(UniqueViolation):
        pairs.reserve_pair(pair_request(), OPERATOR)
    # A pair header inserted before the racing failure is rolled back together
    # with the order, so no half reservation remains.
    assert conn.pairs == {}
    assert conn.locks == []


def test_idempotency_key_format():
    seats = (
        PairSeatIn(socket="SEAT-P7", bead_code="BEAD-POND", job_id=101),
        PairSeatIn(socket="SEAT-P8", bead_code="BEAD-TEAL", job_id=202),
    )
    for bad_key in ("1STARTS-DIGIT", "has space", "x", "bad/key"):
        with pytest.raises(ValidationError):
            PairLockIn(idempotency_key=bad_key, seats=seats)
    accepted = PairLockIn(idempotency_key="PAIR-ORDER-0002", seats=seats)
    assert accepted.idempotency_key == "PAIR-ORDER-0002"


def test_search_ranks_requested_pair_first_then_closest_delta(conn):
    matches = [conn.matches[("SEAT-P7", 101)], conn.matches[("SEAT-P8", 202)]]
    options = pairs.search_combinations(
        [conn.sockets["SEAT-P7"], conn.sockets["SEAT-P8"]],
        matches,
        ["BEAD-POND", "BEAD-TEAL"],
    )
    assert options[0]["requested"] is True
    assert options[0]["bead_codes"] == ["BEAD-POND", "BEAD-TEAL"]
    assert all(option["pair_delta"] <= PAIRING_LINE for option in options)
    # Deterministic ordering by pair delta for the fallback options.
    fallback = [option for option in options if not option["requested"]]
    assert fallback == sorted(fallback, key=lambda o: (o["pair_delta"], o["individual_deltas"],
                                                       o["bead_codes"]))


def test_search_skips_unavailable_beads(conn):
    matches = [conn.matches[("SEAT-P7", 101)], conn.matches[("SEAT-P8", 202)]]
    for row in matches[0]["evidence"]["candidates"]:
        if row["bead_code"] == "BEAD-POND":
            row["available"] = False
    options = pairs.search_combinations(
        [conn.sockets["SEAT-P7"], conn.sockets["SEAT-P8"]],
        matches,
        ["BEAD-POND", "BEAD-TEAL"],
    )
    # POND is gone only from the first hole; it may still serve the second hole.
    assert all(option["bead_codes"][0] != "BEAD-POND" for option in options)
    assert options, "TEAL/MIST combinations for the first hole must remain"


def test_validation_failure_empties_the_fallback_pool(conn):
    conn.matches[("SEAT-P7", 101)]["evidence"]["reference"]["within_validation_threshold"] = False
    options = pairs.search_combinations(
        [conn.sockets["SEAT-P7"], conn.sockets["SEAT-P8"]],
        [conn.matches[("SEAT-P7", 101)], conn.matches[("SEAT-P8", 202)]],
        ["BEAD-POND", "BEAD-TEAL"],
    )
    assert options == []


def test_individual_color_tolerance_still_enforced_inside_pair(conn):
    bad = candidate("SEAT-P8", "BEAD-LIME")
    bad["within_color_tolerance"] = False
    conn.matches[("SEAT-P8", 202)]["evidence"]["candidates"] = [
        candidate("SEAT-P8", "BEAD-TEAL"), bad,
    ]
    with pytest.raises(DomainError) as exc:
        pairs.reserve_pair(pair_request(bead_b="BEAD-LIME"), OPERATOR)
    assert "match tolerance" in exc.value.detail
