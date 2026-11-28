"""Reserve two spare beads for a pendant's symmetrical holes in one pair order.

Each seat still passes the original single-hole checks (mechanical fit, mock
medium validation, individual post-set color tolerance). On top of that the two
predicted post-set colors must stay within the master's pairing line, and both
matches have to be produced by the same mock medium.
"""
from fastapi import APIRouter, Depends

from core.access import allow
from core.db import transaction
from core.errors import DomainError
from domain.contracts import PairLockIn
from domain.intake import get_socket
from domain.lab import delta_e
from domain.matches import load_match
from domain.reservations import FIELDS as LOCK_FIELDS, eligible
from domain.stock import get_bead

router = APIRouter(tags=["Symmetrical pair reserve"])

# Master's pairing line: the two seated beads must read closer to each other
# than the individual 8.0 candidate tolerance, so a matched pair shows no
# visible color difference when the two holes sit side by side.
PAIR_MATCH_DELTA = 4.0


def find_candidate(match, bead_code):
    return next(
        (row for row in match["evidence"]["candidates"] if row["bead_code"] == bead_code),
        None,
    )


def pair_color_delta(first, second):
    return round(delta_e(first["predicted_lab"], second["predicted_lab"]), 4)


def evaluate_combination(seats, beads, matches):
    """Run every original single-hole check, then the pair-only checks.

    Returns (candidate_rows, pair_delta) for an eligible combination or raises
    DomainError describing the first failed rule. Pure function over already
    locked rows, so it is safe to re-run after a preemption.
    """
    candidates = []
    for seat, bead, match in zip(seats, beads, matches):
        eligible(seat, bead, match)
        candidate = find_candidate(match, bead["code"])
        candidates.append(candidate)
    if matches[0]["medium"] != matches[1]["medium"]:
        raise DomainError(409, "The two holes must be fitted from the same mock medium")
    pair_delta = pair_color_delta(candidates[0], candidates[1])
    if pair_delta > PAIR_MATCH_DELTA:
        raise DomainError(409, "Predicted seated colors exceed the master's pairing line")
    return candidates, pair_delta


def search_combinations(seats, matches, requested_codes):
    """List every eligible bead combination for the two holes, best first.

    The operator's original pair stays on top when it is still free; otherwise
    combinations are ranked by pairing delta, then individual color deltas,
    then bead codes, so preemption deterministically lands on the closest
    surviving match.
    """
    pools = []
    for match in matches:
        pools.append([
            row for row in match["evidence"]["candidates"]
            if row["available"] and row["fits"] and row["within_color_tolerance"]
        ])
    if not matches[0]["evidence"]["reference"]["within_validation_threshold"] or \
            not matches[1]["evidence"]["reference"]["within_validation_threshold"]:
        return []
    combinations = []
    for left in pools[0]:
        for right in pools[1]:
            if left["bead_code"] == right["bead_code"]:
                continue
            pair_delta = pair_color_delta(left, right)
            if pair_delta > PAIR_MATCH_DELTA:
                continue
            is_requested = [left["bead_code"], right["bead_code"]] == requested_codes
            combinations.append({
                "bead_codes": [left["bead_code"], right["bead_code"]],
                "pair_delta": pair_delta,
                "requested": is_requested,
                "individual_deltas": [left["delta_e76"], right["delta_e76"]],
                "candidates": [left, right],
            })
    combinations.sort(key=lambda item: (
        not item["requested"],
        item["pair_delta"],
        item["individual_deltas"],
        item["bead_codes"],
    ))
    return combinations


def active_occupation(conn, sockets, bead_codes):
    return conn.execute("""
        SELECT socket, bead_code FROM bead_locks
        WHERE status IN ('locked','witnessed')
          AND (socket = ANY(%s) OR bead_code = ANY(%s))
        """, (sockets, bead_codes)).fetchall()


def build_pair_payload(pair, locks, seats, candidates, pair_delta, medium, fell_back=None):
    seat_rows = []
    for lock, seat, candidate in zip(locks, seats, candidates):
        seat_rows.append({
            "socket": seat["code"],
            "bead_code": lock["bead_code"],
            "lock_id": lock["id"],
            "status": lock["status"],
            "predicted_lab": candidate["predicted_lab"],
            "individual_delta_e76": candidate["delta_e76"],
        })
    payload = {
        "pair_id": pair["id"],
        "idempotency_key": pair["idempotency_key"],
        "medium": medium,
        "pair_delta_e76": pair_delta,
        "pairing_line_delta_e76": PAIR_MATCH_DELTA,
        "seats": seat_rows,
        "created_at": pair["created_at"],
    }
    if fell_back is not None:
        payload["fell_back_to_other_combination"] = fell_back
    return payload


@router.post("/bead-lock-pairs", status_code=201)
def reserve_pair(body: PairLockIn, actor=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        replay = conn.execute(
            "SELECT * FROM lock_pairs WHERE idempotency_key=%s FOR UPDATE",
            (body.idempotency_key,),
        ).fetchone()
        if replay is not None:
            return get_pair_detail(conn, replay["id"])

        # Copy into plain objects first; sorting the Pydantic tuple field in
        # place would coerce its models back to dictionaries.
        requested = [body.seats[0], body.seats[1]]
        # Deterministic lock order across pair and single orders prevents deadlocks.
        requested = sorted(requested, key=lambda seat: seat.socket)
        seats = [get_socket(conn, seat.socket, lock=True) for seat in requested]

        if seats[0]["object_code"] != seats[1]["object_code"]:
            raise DomainError(409, "Paired holes must belong to the same pendant")
        for seat in seats:
            if not seat["repair_permitted"]:
                raise DomainError(409, "Owner ledger records exhibit-only permission")

        matches = [load_match(conn, seat["code"], seat_request.job_id)
                   for seat, seat_request in zip(seats, requested)]
        if matches[0]["medium"] != matches[1]["medium"]:
            raise DomainError(409, "The two holes must be fitted from the same mock medium")
        medium = matches[0]["medium"]

        socket_codes = [seat["code"] for seat in seats]
        requested_codes = [seat.bead_code for seat in requested]
        occupied = active_occupation(conn, socket_codes, requested_codes)

        # A pair order cannot move to another hole, so a taken seat is a hard
        # stop; only a bead-level preemption can be solved by switching beads.
        taken_sockets = {row["socket"] for row in occupied}
        if taken_sockets.intersection(socket_codes):
            raise DomainError(409, "One of the paired holes is already reserved or witnessed")

        chosen = None
        fell_back = bool(occupied)
        if not occupied:
            beads = [get_bead(conn, code, lock=True)
                     for code in sorted(requested_codes)]
            beads_by_code = {bead["code"]: bead for bead in beads}
            ordered_beads = [beads_by_code[code] for code in requested_codes]
            candidates, pair_delta = evaluate_combination(seats, ordered_beads, matches)
            chosen = {"bead_codes": requested_codes, "candidates": candidates, "pair_delta": pair_delta}
        else:
            # Preemption: the requested bead or socket was taken by an earlier
            # order, so look for another still-free qualified combination.
            combinations = search_combinations(seats, matches, requested_codes)
            for option in combinations:
                beads = [get_bead(conn, code, lock=True)
                         for code in sorted(option["bead_codes"])]
                beads_by_code = {bead["code"]: bead for bead in beads}
                ordered_beads = [beads_by_code[code] for code in option["bead_codes"]]
                if active_occupation(conn, socket_codes, option["bead_codes"]):
                    continue
                try:
                    candidates, pair_delta = evaluate_combination(seats, ordered_beads, matches)
                except DomainError:
                    continue
                chosen = {"bead_codes": option["bead_codes"],
                          "candidates": candidates, "pair_delta": pair_delta}
                break
            if chosen is None:
                raise DomainError(409, "No qualified bead combination remains for the paired holes")

        pair = conn.execute("""
            INSERT INTO lock_pairs(idempotency_key,medium,pair_delta_e)
            VALUES (%s,%s,%s) RETURNING *
            """, (body.idempotency_key, medium, chosen["pair_delta"])).fetchone()
        locks = []
        for seat, bead_code, candidate in zip(seats, chosen["bead_codes"], chosen["candidates"]):
            job_id = next(seat_request.job_id for seat_request in requested
                          if seat_request.socket == seat["code"])
            lock = conn.execute(f"""
                INSERT INTO bead_locks(socket,bead_code,matching_job_id,locked_by,pair_id)
                VALUES (%s,%s,%s,%s,%s) RETURNING {LOCK_FIELDS},pair_id
                """, (seat["code"], bead_code, job_id, actor["id"], pair["id"])).fetchone()
            locks.append(lock)
        return build_pair_payload(pair, locks, seats, chosen["candidates"],
                                  chosen["pair_delta"], medium, fell_back)


def get_pair_detail(conn, pair_id):
    pair = conn.execute("SELECT * FROM lock_pairs WHERE id=%s", (pair_id,)).fetchone()
    if pair is None:
        raise DomainError(404, "Pair reservation not found")
    rows = conn.execute("""
        SELECT l.*, m.evidence
        FROM bead_locks l JOIN repair_matches m ON m.job_id = l.matching_job_id
        WHERE l.pair_id=%s ORDER BY l.id
        """, (pair_id,)).fetchall()
    seat_rows = []
    for row in rows:
        candidate = find_candidate(
            {"evidence": row["evidence"]}, row["bead_code"])
        seat_rows.append({
            "socket": row["socket"],
            "bead_code": row["bead_code"],
            "lock_id": row["id"],
            "status": row["status"],
            "predicted_lab": candidate["predicted_lab"],
            "individual_delta_e76": candidate["delta_e76"],
        })
    return {
        "pair_id": pair["id"],
        "idempotency_key": pair["idempotency_key"],
        "medium": pair["medium"],
        "pair_delta_e76": pair["pair_delta_e"],
        "pairing_line_delta_e76": PAIR_MATCH_DELTA,
        "seats": seat_rows,
        "created_at": pair["created_at"],
    }


@router.get("/bead-lock-pairs/{pair_id}")
def pair_detail(pair_id: int, _actor=Depends(allow())):
    with transaction() as conn:
        return get_pair_detail(conn, pair_id)
