"""入口终端的本地存储（SQLite）。

断网期间终端完全依赖这里的数据有界放行：
- package / package_ticket：签发端签名下发的票包与可验票集合（终端只存验证公钥）；
- local_record：单调本地序号的检入/封存记录，先原子落盘再显示通过，恢复后按序号上传；
- exception：异常队列（票包过期、签名不符、非票包票码/付款截图、重复扫等）；
- transfer_state：票权移交在终端侧的状态；
- kv：断网开关、本地时钟偏移等。

每次操作开短事务、立即提交，保证“写本地已用记录”与“标记票已用”原子完成。
"""
import json
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

from ..config import OFFLINE_DATA_DIR
from . import crypto

_TERMINAL_DIR = os.path.join(OFFLINE_DATA_DIR, "terminals")


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def _parse(dt_str: str | None) -> datetime | None:
    if not dt_str:
        return None
    return datetime.fromisoformat(dt_str)


class TerminalError(Exception):
    pass


class TerminalStore:
    def __init__(self, terminal_code: str):
        self.terminal_code = terminal_code
        os.makedirs(_TERMINAL_DIR, exist_ok=True)
        self.db_path = os.path.join(_TERMINAL_DIR, f"{terminal_code}.db")
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._init_schema()
        self._conn.execute(
            "INSERT OR IGNORE INTO kv(key,value) VALUES(?,?)",
            ("terminal_code", terminal_code),
        )
        self._conn.commit()

    # ---------- 基础 ----------
    def _init_schema(self) -> None:
        c = self._conn
        c.executescript(
            """
            CREATE TABLE IF NOT EXISTS kv(
                key TEXT PRIMARY KEY, value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS package(
                package_no TEXT PRIMARY KEY,
                payload_json TEXT NOT NULL,
                signature TEXT NOT NULL,
                generation INTEGER NOT NULL,
                performance_id INTEGER NOT NULL,
                status TEXT NOT NULL,
                valid_from TEXT NOT NULL,
                valid_until TEXT NOT NULL,
                downloaded_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS package_ticket(
                package_no TEXT NOT NULL,
                ticket_code TEXT NOT NULL,
                seat_label TEXT,
                used INTEGER NOT NULL DEFAULT 0,
                used_seq INTEGER,
                PRIMARY KEY(package_no, ticket_code)
            );
            CREATE TABLE IF NOT EXISTS local_record(
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                kind TEXT NOT NULL,
                ticket_code TEXT,
                package_no TEXT,
                gate TEXT,
                event_time TEXT NOT NULL,
                payload_json TEXT NOT NULL DEFAULT '{}',
                synced INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS exception(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                kind TEXT NOT NULL,
                ticket_code TEXT,
                reason TEXT NOT NULL,
                event_time TEXT NOT NULL,
                resolved INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS transfer_state(
                transfer_no TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                detail_json TEXT NOT NULL DEFAULT '{}',
                updated_at TEXT NOT NULL
            );
            """
        )
        c.commit()

    def close(self) -> None:
        self._conn.close()

    def reset(self) -> None:
        """清空终端本地数据（测试/重新领用）。"""
        self._conn.executescript(
            """
            DELETE FROM package; DELETE FROM package_ticket;
            DELETE FROM local_record; DELETE FROM exception;
            DELETE FROM transfer_state;
            DELETE FROM kv;
            """
        )
        self._conn.execute(
            "INSERT OR IGNORE INTO kv(key,value) VALUES(?,?)",
            ("terminal_code", self.terminal_code),
        )
        self._conn.commit()

    # ---------- 本地时钟（可推进，用于过期演练） ----------
    def local_now(self) -> datetime:
        row = self._conn.execute(
            "SELECT value FROM kv WHERE key='clock_offset_minutes'"
        ).fetchone()
        offset = int(row["value"]) if row else 0
        return datetime.now(timezone.utc) + timedelta(minutes=offset)

    def set_clock_offset(self, minutes: int) -> str:
        self._conn.execute(
            "INSERT INTO kv(key,value) VALUES('clock_offset_minutes',?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (str(minutes),),
        )
        self._conn.commit()
        return _iso(self.local_now())

    # ---------- 断网开关 ----------
    def set_offline(self, offline: bool) -> bool:
        self._conn.execute(
            "INSERT INTO kv(key,value) VALUES('offline',?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            ("1" if offline else "0",),
        )
        self._conn.commit()
        return offline

    def is_offline(self) -> bool:
        row = self._conn.execute(
            "SELECT value FROM kv WHERE key='offline'"
        ).fetchone()
        return bool(row and row["value"] == "1")

    # ---------- 票包 ----------
    def save_package(self, package_view: dict) -> None:
        """下载并落盘票包。载荷与签名原样保存，检票时用内置公钥重新验签。"""
        payload = package_view["payload"]
        if payload.get("terminal_code") != self.terminal_code:
            raise TerminalError("票包终端身份与本机不符，拒绝写入")
        now = _iso(self.local_now())
        self._conn.execute(
            "INSERT INTO package(package_no,payload_json,signature,generation,"
            "performance_id,status,valid_from,valid_until,downloaded_at) "
            "VALUES(?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(package_no) DO UPDATE SET status=excluded.status,"
            " payload_json=excluded.payload_json, signature=excluded.signature",
            (
                package_view["package_no"],
                json.dumps(payload, ensure_ascii=False, sort_keys=True),
                package_view["signature"],
                payload["generation"],
                payload["performance_id"],
                package_view.get("status", "active"),
                payload["valid_from"],
                payload["valid_until"],
                now,
            ),
        )
        self._conn.execute(
            "DELETE FROM package_ticket WHERE package_no=?",
            (package_view["package_no"],),
        )
        self._conn.executemany(
            "INSERT INTO package_ticket(package_no,ticket_code,seat_label,used) "
            "VALUES(?,?,?,0)",
            [
                (
                    package_view["package_no"],
                    t["ticket_code"],
                    t.get("seat_label"),
                )
                for t in payload["tickets"]
            ],
        )
        self._conn.commit()

    def list_packages(self) -> list[dict]:
        rows = self._conn.execute(
            "SELECT * FROM package ORDER BY generation DESC"
        ).fetchall()
        out = []
        for r in rows:
            cnt = self._conn.execute(
                "SELECT COUNT(*) n, SUM(used) u FROM package_ticket WHERE package_no=?",
                (r["package_no"],),
            ).fetchone()
            out.append(
                {
                    "package_no": r["package_no"],
                    "generation": r["generation"],
                    "performance_id": r["performance_id"],
                    "status": r["status"],
                    "valid_from": r["valid_from"],
                    "valid_until": r["valid_until"],
                    "downloaded_at": r["downloaded_at"],
                    "ticket_count": cnt["n"],
                    "used_count": cnt["u"] or 0,
                    "signature_ok": crypto.verify_payload(
                        json.loads(r["payload_json"]), r["signature"]
                    ),
                    "expired_locally": self.local_now() > _parse(r["valid_until"]),
                }
            )
        return out

    def set_package_status(self, package_no: str, status: str) -> None:
        self._conn.execute(
            "UPDATE package SET status=? WHERE package_no=?", (status, package_no)
        )
        self._conn.commit()

    def supersede_older(self, performance_id: int, keep_package_no: str) -> int:
        """同场次新代次下载后，本机旧代次票包一律标记取代（重启后也不放行旧包）。"""
        cur = self._conn.execute(
            "UPDATE package SET status='superseded' WHERE performance_id=? "
            "AND package_no<>? AND status='active'",
            (performance_id, keep_package_no),
        )
        self._conn.commit()
        return cur.rowcount

    def _log_exception(self, kind: str, ticket_code: str | None, reason: str) -> None:
        self._conn.execute(
            "INSERT INTO exception(kind,ticket_code,reason,event_time) VALUES(?,?,?,?)",
            (kind, ticket_code, reason, _iso(self.local_now())),
        )
        self._conn.commit()

    def list_exceptions(self, include_resolved: bool = False) -> list[dict]:
        sql = "SELECT * FROM exception"
        if not include_resolved:
            sql += " WHERE resolved=0"
        sql += " ORDER BY id DESC"
        return [dict(r) for r in self._conn.execute(sql).fetchall()]

    def resolve_exception(self, exc_id: int) -> None:
        self._conn.execute("UPDATE exception SET resolved=1 WHERE id=?", (exc_id,))
        self._conn.commit()

    # ---------- 离线扫码（核心） ----------
    def offline_scan(
        self, ticket_code: str, performance_id: int, gate: str
    ) -> dict[str, Any]:
        """断网检票：验票包签名/有效期/归属，原子写本地已用记录后才放行。"""
        base = {
            "ticket_code": ticket_code,
            "performance_id": performance_id,
            "gate": gate,
            "mode": "offline",
            "terminal_code": self.terminal_code,
        }
        pkg_rows = self._conn.execute(
            "SELECT * FROM package WHERE performance_id=? AND status='active' "
            "ORDER BY generation DESC",
            (performance_id,),
        ).fetchall()

        chosen = None
        chosen_payload = None
        for r in pkg_rows:
            payload = json.loads(r["payload_json"])
            codes = {t["ticket_code"] for t in payload["tickets"]}
            if ticket_code in codes:
                chosen, chosen_payload = r, payload
                break

        if chosen is None:
            # 不在任何有效票包内：付款截图、伪造码、非本场票一律拒绝
            reason = "票码不在本机有效离线票包内（付款截图或非本门票权不得通行）"
            self._log_exception("not_in_package", ticket_code, reason)
            return {**base, "allowed": False, "already_checked": False, "reason": reason}

        # 1) 终端只认内置公钥的验签结果
        if not crypto.verify_payload(chosen_payload, chosen["signature"]):
            reason = "票包签名验证不通过，禁止离线放行"
            self._log_exception("bad_signature", ticket_code, reason)
            return {**base, "allowed": False, "already_checked": False, "reason": reason}

        # 2) 固定终端身份与场次
        if chosen_payload.get("terminal_code") != self.terminal_code:
            reason = "票包终端身份与本机不符"
            self._log_exception("terminal_mismatch", ticket_code, reason)
            return {**base, "allowed": False, "already_checked": False, "reason": reason}

        # 3) 有效期（用终端本地时钟判定）
        now = self.local_now()
        if now < _parse(chosen_payload["valid_from"]):
            reason = "票包尚未到生效时间"
            self._log_exception("not_valid_yet", ticket_code, reason)
            return {**base, "allowed": False, "already_checked": False, "reason": reason}
        if now > _parse(chosen_payload["valid_until"]):
            reason = "离线票包已过期，不可离线放行，请联网核验"
            self._log_exception("package_expired", ticket_code, reason)
            return {**base, "allowed": False, "already_checked": False, "reason": reason}

        seat_label = next(
            (
                t.get("seat_label")
                for t in chosen_payload["tickets"]
                if t["ticket_code"] == ticket_code
            ),
            None,
        )
        pt = self._conn.execute(
            "SELECT * FROM package_ticket WHERE package_no=? AND ticket_code=?",
            (chosen["package_no"], ticket_code),
        ).fetchone()

        # 4) 重复扫：返回本地原检入事实，不产生第二条记录
        if pt is not None and pt["used"]:
            original = self._conn.execute(
                "SELECT * FROM local_record WHERE seq=?", (pt["used_seq"],)
            ).fetchone()
            return {
                **base,
                "allowed": True,
                "already_checked": True,
                "reason": "重复扫码，返回本地原检入事实，不重复计数",
                "package_no": chosen["package_no"],
                "generation": chosen["generation"],
                "seat": seat_label,
                "checked_at": original["event_time"] if original else None,
                "local_seq": pt["used_seq"],
            }

        # 5) 首次放行：原子写本地已用记录 + 标记票已用，提交后才显示通过
        event_time = _iso(now)
        try:
            self._conn.execute("BEGIN IMMEDIATE")
            cur = self._conn.execute(
                "INSERT INTO local_record(kind,ticket_code,package_no,gate,"
                "event_time,payload_json) VALUES(?,?,?,?,?,?)",
                (
                    "checkin",
                    ticket_code,
                    chosen["package_no"],
                    gate,
                    event_time,
                    json.dumps(
                        {
                            "ticket_code": ticket_code,
                            "performance_id": performance_id,
                            "gate": gate,
                            "package_no": chosen["package_no"],
                            "generation": chosen["generation"],
                            "terminal_code": self.terminal_code,
                        },
                        ensure_ascii=False,
                    ),
                ),
            )
            seq = cur.lastrowid
            self._conn.execute(
                "UPDATE package_ticket SET used=1, used_seq=? "
                "WHERE package_no=? AND ticket_code=?",
                (seq, chosen["package_no"], ticket_code),
            )
            self._conn.commit()
        except sqlite3.Error as e:
            self._conn.rollback()
            raise TerminalError(f"本地已用记录写入失败：{e}") from e

        return {
            **base,
            "allowed": True,
            "already_checked": False,
            "reason": "离线票包验签通过，本地已用记录已落盘，放行",
            "package_no": chosen["package_no"],
            "generation": chosen["generation"],
            "seat": seat_label,
            "checked_at": event_time,
            "local_seq": seq,
        }

    # ---------- 封存 ----------
    def seal_package(self, package_no: str) -> dict:
        """封存票包：封存后该包在本机不再放行，未使用票等待移交/回收。"""
        r = self._conn.execute(
            "SELECT * FROM package WHERE package_no=?", (package_no,)
        ).fetchone()
        if r is None:
            raise TerminalError("本地无此票包")
        if r["status"] != "active":
            raise TerminalError(f"票包状态为 {r['status']}，不可封存")
        now = _iso(self.local_now())
        self._conn.execute("BEGIN IMMEDIATE")
        cur = self._conn.execute(
            "INSERT INTO local_record(kind,package_no,event_time,payload_json) "
            "VALUES(?,?,?,?)",
            (
                "seal",
                package_no,
                now,
                json.dumps(
                    {
                        "package_no": package_no,
                        "generation": r["generation"],
                        "terminal_code": self.terminal_code,
                    },
                    ensure_ascii=False,
                ),
            ),
        )
        seq = cur.lastrowid
        self._conn.execute(
            "UPDATE package SET status='sealed' WHERE package_no=?", (package_no,)
        )
        self._conn.commit()
        unused = self._conn.execute(
            "SELECT ticket_code, seat_label FROM package_ticket "
            "WHERE package_no=? AND used=0",
            (package_no,),
        ).fetchall()
        return {
            "package_no": package_no,
            "generation": r["generation"],
            "local_seq": seq,
            "sealed_at": now,
            "unused_tickets": [dict(x) for x in unused],
        }

    # ---------- 同步 ----------
    def pending_records(self) -> list[dict]:
        rows = self._conn.execute(
            "SELECT * FROM local_record ORDER BY seq ASC"
        ).fetchall()
        return [dict(r) for r in rows]

    def mark_uploaded(self, seqs: list[int]) -> None:
        if seqs:
            self._conn.executemany(
                "UPDATE local_record SET synced=1 WHERE seq=?", [(s,) for s in seqs]
            )
            self._conn.commit()

    def clear_acknowledged(self, up_to_seq: int) -> int:
        """收到签发端回执后，才清理已确认连续序号的本地记录。"""
        cur = self._conn.execute(
            "DELETE FROM local_record WHERE seq<=? AND synced=1", (up_to_seq,)
        )
        self._conn.commit()
        return cur.rowcount

    def max_local_seq(self) -> int:
        r = self._conn.execute("SELECT COALESCE(MAX(seq),0) m FROM local_record").fetchone()
        return r["m"]

    # ---------- 移交状态 ----------
    def upsert_transfer(self, transfer_no: str, status: str, detail: dict) -> None:
        self._conn.execute(
            "INSERT INTO transfer_state(transfer_no,status,detail_json,updated_at) "
            "VALUES(?,?,?,?) ON CONFLICT(transfer_no) DO UPDATE SET "
            "status=excluded.status, detail_json=excluded.detail_json, "
            "updated_at=excluded.updated_at",
            (transfer_no, status, json.dumps(detail, ensure_ascii=False), _iso(self.local_now())),
        )
        self._conn.commit()

    def list_transfers(self) -> list[dict]:
        rows = self._conn.execute(
            "SELECT * FROM transfer_state ORDER BY updated_at DESC"
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["detail"] = json.loads(d.pop("detail_json"))
            out.append(d)
        return out


_STORES: dict[str, "TerminalStore"] = {}


def get_store(terminal_code: str) -> TerminalStore:
    if terminal_code not in _STORES:
        _STORES[terminal_code] = TerminalStore(terminal_code)
    return _STORES[terminal_code]


def reset_all_stores() -> None:
    for s in list(_STORES.values()):
        s.close()
    _STORES.clear()
