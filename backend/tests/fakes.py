"""In-memory stand-in for the PostgreSQL connection used by the domain routes.

The sandbox has no PostgreSQL server, so tests exercise the full route logic
(locking, eligibility, preemption fallback, idempotent replay) against this
fake. It enforces the same uniqueness rules as the partial indexes in the
migrations and raises the same psycopg exceptions on violation.
"""
from contextlib import contextmanager
from copy import deepcopy

from psycopg.errors import UniqueViolation

from domain.lab import delta_e, to_lab

OPERATOR = {"id": 7, "username": "operator", "role": "operator"}
CLEAR = "clear-film"
PAIRING_LINE = 4.0

# Dry/bead reference colors used for predicted seated colors.
PRED_LAB = {
    "BEAD-POND": [round(v, 4) for v in to_lab((43, 132, 145))],
    "BEAD-TEAL": [round(v, 4) for v in to_lab((46, 131, 143))],
    "BEAD-MIST": [round(v, 4) for v in to_lab((45, 130, 144))],
    "BEAD-ROSE": [round(v, 4) for v in to_lab((88, 110, 150))],
    "BEAD-LIME": [round(v, 4) for v in to_lab((101, 156, 56))],
}

BEADS = {
    "BEAD-POND": {"code": "BEAD-POND", "archive_lot": "ARCHIVE-70",
                  "provenance_note": "1926年账册内注明的同系列备珠",
                  "diameter_mm": 7.81, "thickness_mm": 3.01,
                  "dry_r": 43, "dry_g": 132, "dry_b": 145, "reflection_pct": 32},
    "BEAD-TEAL": {"code": "BEAD-TEAL", "archive_lot": "ARCHIVE-71",
                  "provenance_note": "修复室配件册中的青绿色备珠",
                  "diameter_mm": 7.80, "thickness_mm": 2.94,
                  "dry_r": 46, "dry_g": 131, "dry_b": 143, "reflection_pct": 34},
    "BEAD-MIST": {"code": "BEAD-MIST", "archive_lot": "ARCHIVE-71",
                  "provenance_note": "配件册内与青绿色同批的雾面备珠",
                  "diameter_mm": 7.83, "thickness_mm": 2.99,
                  "dry_r": 45, "dry_g": 130, "dry_b": 144, "reflection_pct": 33},
    "BEAD-ROSE": {"code": "BEAD-ROSE", "archive_lot": "ARCHIVE-80",
                  "provenance_note": "另一批偏蓝紫调的备珠",
                  "diameter_mm": 7.82, "thickness_mm": 2.98,
                  "dry_r": 88, "dry_g": 110, "dry_b": 150, "reflection_pct": 30},
    "BEAD-LIME": {"code": "BEAD-LIME", "archive_lot": "ARCHIVE-23",
                  "provenance_note": "旧橱标签内的黄绿色玻璃珠",
                  "diameter_mm": 7.85, "thickness_mm": 3.01,
                  "dry_r": 101, "dry_g": 156, "dry_b": 56, "reflection_pct": 42},
}

SOCKETS = {
    "SEAT-P7": {"code": "SEAT-P7", "object_code": "CHAIN-17", "object_name": "南桥馆玻璃珠披饰",
                "mount_position": "右侧第七孔", "bore_mm": 8.0, "seat_depth_mm": 3.2,
                "target_r": 40, "target_g": 128, "target_b": 142,
                "repair_permitted": True, "prepared_by": 7},
    "SEAT-P8": {"code": "SEAT-P8", "object_code": "CHAIN-17", "object_name": "南桥馆玻璃珠披饰",
                "mount_position": "左侧第七孔", "bore_mm": 8.0, "seat_depth_mm": 3.2,
                "target_r": 42, "target_g": 130, "target_b": 140,
                "repair_permitted": True, "prepared_by": 7},
    "SEAT-L2": {"code": "SEAT-L2", "object_code": "CHAIN-18", "object_name": "借展的蓝珠臂环",
                "mount_position": "内缘第二孔", "bore_mm": 8.0, "seat_depth_mm": 3.2,
                "target_r": 40, "target_g": 128, "target_b": 142,
                "repair_permitted": False, "prepared_by": 7},
}


def _target(socket_code):
    seat = SOCKETS[socket_code]
    return to_lab((seat["target_r"], seat["target_g"], seat["target_b"]))


def candidate(socket_code, bead_code, *, fits=True, color_ok=True, available=True):
    target = _target(socket_code)
    predicted = PRED_LAB[bead_code]
    color_delta = round(delta_e(predicted, target), 4)
    return {
        "bead_code": bead_code, "archive_lot": BEADS[bead_code]["archive_lot"],
        "available": available,
        "diameter_clearance_mm": round(SOCKETS[socket_code]["bore_mm"]
                                       - BEADS[bead_code]["diameter_mm"], 4),
        "depth_clearance_mm": round(SOCKETS[socket_code]["seat_depth_mm"]
                                    - BEADS[bead_code]["thickness_mm"], 4),
        "fits": fits,
        "predicted_lab": predicted,
        "delta_e76": color_delta,
        "within_color_tolerance": color_ok and color_delta <= 8.0,
    }


def match(socket_code, job_id, medium=CLEAR, bead_codes=("BEAD-POND", "BEAD-TEAL", "BEAD-MIST"),
          color_ok=True, fits=True):
    return {
        "job_id": job_id, "socket": socket_code, "medium": medium,
        "scored_at": "2026-11-28T00:00:00Z",
        "evidence": {
            "target_lab": [round(v, 4) for v in _target(socket_code)],
            "reference": {"model": "distance-weighted KNN", "neighbors": 5,
                          "mean_delta_e76": 4.2, "within_validation_threshold": True},
            "candidates": [candidate(socket_code, code, fits=fits, color_ok=color_ok)
                           for code in bead_codes],
        },
    }


DEFAULT_MATCHES = {
    ("SEAT-P7", 101): match("SEAT-P7", 101, bead_codes=("BEAD-POND", "BEAD-TEAL", "BEAD-MIST")),
    ("SEAT-P8", 202): match("SEAT-P8", 202, bead_codes=("BEAD-POND", "BEAD-TEAL", "BEAD-MIST")),
    ("SEAT-L2", 303): match("SEAT-L2", 303, bead_codes=("BEAD-POND",)),
}


class FakeResult:
    def __init__(self, rows):
        self._rows = rows

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return self._rows


class FakeConn:
    def __init__(self, sockets=None, beads=None, matches=None, occupations=None):
        self.sockets = deepcopy(sockets) if sockets is not None else deepcopy(SOCKETS)
        self.beads = deepcopy(beads) if beads is not None else deepcopy(BEADS)
        # DEFAULT_MATCHES is module level, so deep-copy it to keep tests isolated.
        self.matches = deepcopy(matches) if matches is not None else deepcopy(DEFAULT_MATCHES)
        # Pre-existing active locks: list of dicts with socket, bead_code, status.
        self.locks = deepcopy(occupations) if occupations is not None else []
        self.pairs = {}
        self._lock_seq = 0
        self._pair_seq = 0
        self._snapshot = None

    def __enter__(self):
        # A real PostgreSQL transaction discards every change made before an
        # exception; snapshot the mutable state so the fake rolls back too.
        self._snapshot = (
            [dict(row) for row in self.locks],
            {key: dict(value) for key, value in self.pairs.items()},
            self._lock_seq,
            self._pair_seq,
        )
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is not None:
            locks, pairs, self._lock_seq, self._pair_seq = self._snapshot
            self.locks = locks
            self.pairs = pairs
        self._snapshot = None
        return False

    # -- helpers mirroring the partial unique indexes ---------------------
    def _active_lock(self, socket=None, bead_code=None):
        for row in self.locks:
            if row["status"] not in ("locked", "witnessed"):
                continue
            if (socket is not None and row["socket"] == socket) or \
               (bead_code is not None and row["bead_code"] == bead_code):
                return row
        return None

    def _bead_available(self, code):
        return self._active_lock(bead_code=code) is None

    def _occupation(self, sockets, bead_codes):
        rows = []
        for row in self.locks:
            if row["status"] not in ("locked", "witnessed"):
                continue
            if row["socket"] in sockets or row["bead_code"] in bead_codes:
                rows.append({"socket": row["socket"], "bead_code": row["bead_code"]})
        return rows

    def _candidate(self, job_id, bead_code):
        socket_code = next(s for (s, j) in self.matches if j == job_id)
        found = self.matches[(socket_code, job_id)]
        return next(c for c in found["evidence"]["candidates"] if c["bead_code"] == bead_code)

    def execute(self, sql, params=None):
        params = params or ()

        if "lock_pairs WHERE idempotency_key" in sql:
            (key,) = params
            row = next((p for p in self.pairs.values() if p["idempotency_key"] == key), None)
            return FakeResult([row] if row else [])

        if "lock_pairs WHERE id=%s" in sql:
            (pair_id,) = params
            return FakeResult([self.pairs[pair_id]] if pair_id in self.pairs else [])

        if "INSERT INTO lock_pairs" in sql:
            key, medium, pair_delta = params
            if any(p["idempotency_key"] == key for p in self.pairs.values()):
                raise UniqueViolation("duplicate idempotency key")
            self._pair_seq += 1
            row = {"id": self._pair_seq, "idempotency_key": key, "medium": medium,
                   "pair_delta_e": pair_delta, "created_at": "2026-11-28T01:00:00Z"}
            self.pairs[row["id"]] = row
            return FakeResult([dict(row)])

        if "JOIN repair_matches m" in sql:
            (pair_id,) = params
            rows = []
            for row in self.locks:
                if row.get("pair_id") != pair_id:
                    continue
                match_row = self.matches[(row["socket"], row["matching_job_id"])]
                rows.append({**row, "evidence": match_row["evidence"]})
            rows.sort(key=lambda r: r["id"])
            return FakeResult(rows)

        if "FROM empty_sockets s" in sql:
            (socket_code,) = params
            row = self.sockets.get(socket_code)
            return FakeResult([dict(row)] if row else [])

        if "FROM repair_matches" in sql:
            socket_code, job, _job_again = params
            key = (socket_code, job)
            if key not in self.matches:
                return FakeResult([])
            return FakeResult([dict(self.matches[key])])

        if "FROM bead_inventory" in sql:
            (bead_code,) = params
            row = self.beads.get(bead_code)
            return FakeResult([dict(row)] if row else [])

        if "INSERT INTO bead_locks" in sql:
            if len(params) == 4:  # single-hole reservation
                socket_code, bead_code, job_id, locked_by = params
                pair_id = None
            else:
                socket_code, bead_code, job_id, locked_by, pair_id = params
            if self._active_lock(socket=socket_code) or self._active_lock(bead_code=bead_code):
                raise UniqueViolation("bead_has_one_active_socket / socket_has_one_active_bead")
            self._lock_seq += 1
            row = {"id": self._lock_seq, "socket": socket_code, "bead_code": bead_code,
                   "matching_job_id": job_id, "status": "locked",
                   "locked_at": "2026-11-28T01:00:00Z", "withdrawn_at": None,
                   "withdrawal_note": None, "locked_by": locked_by, "pair_id": pair_id}
            self.locks.append(row)
            return FakeResult([dict(row)])

        if "FROM bead_locks WHERE id=%s" in sql and "empty_sockets" not in sql:
            (lock_id,) = params
            row = next((r for r in self.locks if r["id"] == lock_id), None)
            return FakeResult([dict(row)] if row else [])

        if "UPDATE bead_locks SET status='withdrawn'" in sql:
            note, lock_id = params
            row = next(r for r in self.locks if r["id"] == lock_id)
            row["status"] = "withdrawn"
            row["withdrawn_at"] = "2026-11-28T02:00:00Z"
            row["withdrawal_note"] = note
            return FakeResult([dict(row)])

        if "FROM bead_locks WHERE status<>'withdrawn'" in sql:
            (socket_code,) = params
            row = self._active_lock(socket=socket_code)
            return FakeResult([{"id": row["id"], "bead_code": row["bead_code"],
                                "status": row["status"]}] if row else [])

        if "socket=%s OR bead_code=%s" in sql:
            # Single-hole reservation's pre-insert occupation check.
            socket_code, bead_code = params
            row = self._active_lock(socket=socket_code) or self._active_lock(bead_code=bead_code)
            return FakeResult([(1,)] if row else [])

        if "FROM bead_locks" in sql and "status IN ('locked','witnessed')" in sql:
            sockets, bead_codes = params
            return FakeResult(self._occupation(list(sockets), list(bead_codes)))

        raise AssertionError(f"unhandled SQL in fake: {sql[:80]}")


@contextmanager
def fake_transaction(conn):
    # Drive the fake's own __enter__/__exit__ so exception rollback is exercised.
    with conn as connection:
        yield connection
