"""Persistent local machine-capability and tooling database (SQLite, works offline).

What the shop actually owns and has qualified: machines with their work center, class, rate, setup, limits
and *demonstrated* capability; tools in inventory with their geometry; approved cutting parameters; stocked
raw material; and outcome history that BEAN and EZ CAM learn from.

Nothing here is manufacturer data. Every row carries ``source`` and ``qualified``. The bundled seed
(``data/synthetic_shop.json``) is synthetic: it lets the planner run and be tested, and every decision made
from it says "synthetic, not qualified". A site replaces it with its own records (``import_json``) or edits
rows in place; approved rows record who approved them.
"""
from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

SEED = Path(__file__).with_name("data") / "synthetic_shop.json"

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS machines (
  id TEXT PRIMARY KEY, name TEXT NOT NULL, class TEXT NOT NULL, work_center TEXT NOT NULL,
  rate_hr REAL NOT NULL, setup_min REAL NOT NULL, limits TEXT NOT NULL DEFAULT '{}',
  capability TEXT NOT NULL DEFAULT '{}', status TEXT NOT NULL DEFAULT 'available',
  source TEXT NOT NULL, qualified INTEGER NOT NULL DEFAULT 0, approved_by TEXT);
CREATE TABLE IF NOT EXISTS tools (
  id TEXT PRIMARY KEY, kind TEXT NOT NULL, description TEXT NOT NULL, size_in REAL,
  attrs TEXT NOT NULL DEFAULT '{}', machine_classes TEXT NOT NULL DEFAULT '[]', on_hand INTEGER NOT NULL DEFAULT 1,
  source TEXT NOT NULL, qualified INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS gages (
  id TEXT PRIMARY KEY, kind TEXT NOT NULL, description TEXT NOT NULL, attrs TEXT NOT NULL DEFAULT '{}',
  source TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS cutting_params (
  tool_kind TEXT NOT NULL, material_family TEXT NOT NULL, machine_class TEXT NOT NULL DEFAULT '*',
  surface_ft_min REAL NOT NULL, feed_in_rev REAL, source TEXT NOT NULL, qualified INTEGER NOT NULL DEFAULT 0,
  approved_by TEXT, PRIMARY KEY (tool_kind, material_family, machine_class));
CREATE TABLE IF NOT EXISTS stock (
  id TEXT PRIMARY KEY, material_family TEXT NOT NULL, spec TEXT NOT NULL, form TEXT NOT NULL,
  thickness_in REAL, width_in REAL, length_in REAL, price_lb REAL NOT NULL, density_lb_in3 REAL NOT NULL,
  source TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS allowances (
  method TEXT NOT NULL, material_family TEXT NOT NULL, dia_min_in REAL NOT NULL, dia_max_in REAL NOT NULL,
  stock_on_dia_in REAL NOT NULL, source TEXT NOT NULL, qualified INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (method, material_family, dia_min_in));
CREATE TABLE IF NOT EXISTS outcomes (
  id INTEGER PRIMARY KEY AUTOINCREMENT, recorded_at TEXT NOT NULL, part_number TEXT, revision TEXT,
  decision TEXT NOT NULL, machine_id TEXT, tool_id TEXT, planned_min REAL, actual_min REAL,
  accepted INTEGER, rejected INTEGER, note TEXT, source TEXT NOT NULL);
"""

JSON_COLS = {"machines": ("limits", "capability"), "tools": ("attrs", "machine_classes"), "gages": ("attrs",)}


def default_path() -> Path:
    """EZCAM_HOME, else %LOCALAPPDATA%\\EZCAM on Windows, else ~/.ezcam."""
    if os.environ.get("EZCAM_HOME"):
        return Path(os.environ["EZCAM_HOME"]) / "capability.db"
    if os.environ.get("LOCALAPPDATA"):
        return Path(os.environ["LOCALAPPDATA"]) / "EZCAM" / "capability.db"
    return Path.home() / ".ezcam" / "capability.db"


class CapabilityDB:
    """Thin, explicit access to the shop's capability records."""

    def __init__(self, path: str | Path | None = None, *, seed: bool = True):
        self.path = Path(path) if path else default_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._con() as con:
            con.executescript(SCHEMA)
            empty = con.execute("SELECT COUNT(*) FROM machines").fetchone()[0] == 0
        if seed and empty:
            self.import_json(SEED)

    @contextmanager
    def _con(self):
        con = sqlite3.connect(self.path)
        con.row_factory = sqlite3.Row
        try:
            yield con
            con.commit()
        finally:
            con.close()

    # ---------- import / export ----------
    def import_json(self, path: str | Path) -> dict:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        counts = {}
        with self._con() as con:
            con.execute("INSERT OR REPLACE INTO meta VALUES ('dataset', ?)", (data.get("dataset", str(path)),))
            con.execute("INSERT OR REPLACE INTO meta VALUES ('synthetic', ?)", (str(bool(data.get("synthetic"))),))
            for table in ("machines", "tools", "gages", "cutting_params", "stock", "allowances"):
                rows = data.get(table) or []
                for r in rows:
                    r = dict(r)
                    for c in JSON_COLS.get(table, ()):
                        r[c] = json.dumps(r.get(c, {} if c != "machine_classes" else []))
                    cols = ",".join(r)
                    con.execute(f"INSERT OR REPLACE INTO {table} ({cols}) VALUES ({','.join('?' * len(r))})",
                                tuple(r.values()))
                counts[table] = len(rows)
        return counts

    def meta(self) -> dict:
        with self._con() as con:
            return {r["key"]: r["value"] for r in con.execute("SELECT key, value FROM meta")}

    @property
    def synthetic(self) -> bool:
        return self.meta().get("synthetic") == "True"

    def _rows(self, sql, args=()):
        with self._con() as con:
            out = []
            for r in con.execute(sql, args):
                d = dict(r)
                for c in ("limits", "capability", "attrs", "machine_classes"):
                    if c in d and isinstance(d[c], str):
                        d[c] = json.loads(d[c])
                out.append(d)
            return out

    # ---------- queries ----------
    def machines(self, cls: str | None = None) -> list[dict]:
        if cls:
            return self._rows("SELECT * FROM machines WHERE class=? ORDER BY rate_hr, id", (cls,))
        return self._rows("SELECT * FROM machines ORDER BY class, id")

    def available_machines(self, cls: str) -> list[dict]:
        """Availability from explicit status only. PM lateness is never a reason a machine is unavailable."""
        return [m for m in self.machines(cls) if m["status"] == "available"]

    def tools(self, kind: str) -> list[dict]:
        return self._rows("SELECT * FROM tools WHERE kind=? AND on_hand>0 ORDER BY size_in, id", (kind,))

    def gage(self, kind: str, **match) -> dict | None:
        for g in self._rows("SELECT * FROM gages WHERE kind=? ORDER BY id", (kind,)):
            if all(g["attrs"].get(k) == v for k, v in match.items()):
                return g
        return None

    def cutting(self, tool_kind: str, family: str, machine_class: str = "*") -> dict | None:
        rows = self._rows("SELECT * FROM cutting_params WHERE tool_kind=? AND material_family=? AND "
                          "machine_class IN (?, '*') ORDER BY machine_class='*'", (tool_kind, family, machine_class))
        return rows[0] if rows else None

    def stock(self, family: str, form: str | None = None) -> list[dict]:
        if form:
            return self._rows("SELECT * FROM stock WHERE material_family=? AND form=? ORDER BY thickness_in, id",
                              (family, form))
        return self._rows("SELECT * FROM stock WHERE material_family=? ORDER BY thickness_in, id", (family,))

    def allowance(self, method: str, family: str, dia: float) -> dict | None:
        rows = self._rows("SELECT * FROM allowances WHERE method=? AND material_family=? AND dia_min_in<=? AND "
                          "dia_max_in>? ORDER BY dia_min_in DESC", (method, family, dia, dia))
        return rows[0] if rows else None

    # ---------- learning ----------
    def record_outcome(self, *, decision: str, recorded_at: str, part_number=None, revision=None, machine_id=None,
                       tool_id=None, planned_min=None, actual_min=None, accepted=None, rejected=None, note=None,
                       source: str) -> int:
        with self._con() as con:
            cur = con.execute("INSERT INTO outcomes (recorded_at, part_number, revision, decision, machine_id, tool_id, "
                              "planned_min, actual_min, accepted, rejected, note, source) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                              (recorded_at, part_number, revision, decision, machine_id, tool_id, planned_min,
                               actual_min, accepted, rejected, note, source))
            return cur.lastrowid

    def outcomes(self, decision: str | None = None) -> list[dict]:
        if decision:
            return self._rows("SELECT * FROM outcomes WHERE decision=? ORDER BY id", (decision,))
        return self._rows("SELECT * FROM outcomes ORDER BY id")
