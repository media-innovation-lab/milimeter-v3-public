"""Isolated V3 registry. Source documents, edits and history commit atomically."""

import hashlib
import json
import os
from pathlib import Path
import re
from contextlib import contextmanager, closing
from datetime import datetime, timezone
from unicodedata import normalize
from uuid import uuid4

import psycopg
from psycopg.conninfo import conninfo_to_dict
from model import actor_name, prepare, identity
from desktop import actor_key, apply_request

DATABASE_CA = Path(__file__).resolve().with_name("supabase-root-2021.crt")
TBL = ("papers", "documents", "attachments", "chunks", "history", "notices")
EXTS = (
    "pdf",
    "doc",
    "docx",
    "odt",
    "rtf",
    "txt",
    "md",
    "xls",
    "xlsx",
    "xlsm",
    "xlsb",
    "csv",
    "tsv",
    "ods",
    "ppt",
    "pptx",
    "tex",
    "bib",
    "bibtex",
    "ris",
)
BLOCK = 1024 * 1024
ROLE = "milimeter_v3_app"
# Pin the expected Supabase pooler identity without publishing the project reference.
POOLER_IDENTITY_SHA256 = "e99ef651e01668aa6a256de3c2504e006823d07ed6baf17b8d9f652a79d81752"
VISIT_EVENT = "Workspace opened"


class Conflict(ValueError):
    pass


class _AlreadyReserved(Exception):
    """Cancel the entire group if a concurrent worker has claimed any part."""


def stamp():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def new_id():
    return str(uuid4())


def filename_of(filename):
    name = str(filename).replace("\\", "/").split("/")[-1].strip()
    if (
        not name
        or len(name) > 235
        or re.search(r'[\x00-\x1f<>:"|?*\u202a-\u202e]', name)
        or Path(name).suffix.lower().lstrip(".") not in EXTS
    ):
        raise ValueError("Use a shorter document name and a supported file extension.")
    return name


def check_host(host):
    return bool(re.fullmatch(r"[a-z0-9-]+\.pooler\.supabase\.com", host or ""))


def pg_connect(dsn):
    args = conninfo_to_dict(dsn)
    if not (
        hashlib.sha256(args.get("user", "").encode("utf-8")).hexdigest() == POOLER_IDENTITY_SHA256
        and args.get("dbname") == "postgres"
        and check_host(args.get("host"))
        and args.get("port") == "5432"
        and args.get("password")
    ):
        raise ValueError("Check the V3 application role, project and session pooler.")
    conn = psycopg.connect(
        **{k: args[k] for k in ("host", "port", "dbname", "user", "password")},
        sslmode="verify-full",
        sslrootcert=DATABASE_CA.as_posix(),
        connect_timeout=10,
        prepare_threshold=None,
    )
    try:
        if conn.execute("SELECT current_user").fetchone()[0] != ROLE:
            raise RuntimeError("Unexpected database role.")
        return conn
    except Exception:
        conn.close()
        raise


class Registry:
    def __init__(self, dsn):
        if not dsn:
            raise ValueError("Configure the team database before opening the tracker.")
        self.dsn = dsn

    @classmethod
    def from_env(cls):
        return cls(os.environ["MILIMETER_DATABASE_URL"])

    @contextmanager
    def transaction(self, write=False):
        with closing(pg_connect(self.dsn)) as db:
            try:
                def run(sql, args=()):
                    return db.execute(sql.replace("v3.", "milimeter_v3.").replace("?", "%s"), args)

                yield run
                db.commit()
            except psycopg.errors.UniqueViolation as exc:
                db.rollback()
                raise Conflict(
                    "This title, DOI or PMID is already registered, possibly in the archive. No changes saved. Open that paper or deselect the duplicate."
                ) from exc
            except Exception:
                db.rollback()
                raise

    def counts(self):
        with self.transaction() as q:
            return {name: q("SELECT count(*) FROM v3." + name).fetchone()[0] for name in TBL}

    def papers(self):
        with self.transaction() as q:
            return self._papers(q)

    def reminder_rows(self, actor):
        """Read only the records with this name's subscriptions. No files, visits or other writes."""
        key = actor_key(actor)
        fields = ("due", "feedback_due", "feedback_received", "deadline_done", "stage", "title")
        with self.transaction() as q:
            items = q("SELECT id,body FROM v3.papers WHERE body LIKE ?", ('%"' + key + '"%',))
            result = []
            for paper_id, body in items:
                row = json.loads(body)
                settings = row.get("desktop_reminders", {}).get(key)
                if settings:
                    result.append(
                        dict(
                            {k: row.get(k) for k in fields},
                            id=paper_id,
                            desktop_reminders={key: settings},
                        )
                    )
            return result

    @staticmethod
    def _papers(q):
        rows = q("""SELECT id,version,body,created_by,created_at,updated_by,updated_at,
                   (SELECT count(*) FROM v3.attachments a WHERE a.paper_id=p.id)
                   FROM v3.papers p ORDER BY updated_at DESC,id""").fetchall()
        return [
            dict(
                json.loads(b),
                id=i,
                version=v,
                created_by=c,
                created_at=ct,
                updated_by=u,
                updated_at=ut,
                file_count=count,
            )
            for i, v, b, c, ct, u, ut, count in rows
        ]

    def record_visit(self, actor, visit_id):
        """One event per accepted name form. A retry uses the same primary key."""
        actor = actor_name(actor)
        if not visit_id:
            raise ValueError("Missing visit ID.")
        event_id = "visit:" + str(visit_id)
        with self.transaction(True) as q:
            row = q(
                """INSERT INTO v3.history(id,paper_id,document_id,event,actor,at_time,detail)
                   VALUES (?,NULL,NULL,?,?,?,'{}') ON CONFLICT (id) DO NOTHING""",
                (event_id, VISIT_EVENT, actor, stamp()),
            )
            if row.rowcount == 0:
                prior = q("SELECT event,actor FROM v3.history WHERE id=?", (event_id,)).fetchone()
                if prior != (VISIT_EVENT, actor):
                    raise ValueError("This visit could not be confirmed. Reopen the tracker.")

    def visits(self):
        """Name and UTC timestamp only. The full log includes every successful name entry."""
        with self.transaction() as q:
            return [
                {"actor": name, "at": at}
                for name, at in q(
                    """SELECT actor,at_time FROM v3.history
                       WHERE event=? AND paper_id IS NULL AND document_id IS NULL
                       ORDER BY at_time DESC,id DESC""",
                    (VISIT_EVENT,),
                )
            ]

    def dashboard(self):
        """Load both panels with a single database connection."""
        with self.transaction() as q:
            papers = self._papers(q)
            stats = q(
                """SELECT actor,MAX(at_time),COUNT(*) FROM v3.history
                   WHERE event=? AND paper_id IS NULL AND document_id IS NULL
                   GROUP BY actor ORDER BY MAX(at_time) DESC,actor""",
                (VISIT_EVENT,),
            ).fetchall()
        # Collapse whitespace and differences in capitalization for display only.
        # Keep the latest spelling and preserve every submitted name in the log.
        grouped = {}
        for name, at, count in stats:
            key = normalize("NFC", " ".join(name.split())).casefold()
            item = grouped.setdefault(key, {"actor": name, "at": at, "count": 0})
            item["count"] += count
        return papers, list(grouped.values())

    @staticmethod
    def _audit(q, event, actor, pid=None, doc=None, detail=None):
        q(
            "INSERT INTO v3.history VALUES (?,?,?,?,?,?,?)",
            (new_id(), pid, doc, event, actor, stamp(), json.dumps(detail or {}, ensure_ascii=False)),
        )

    @staticmethod
    def _store_file(q, actor, file):
        name, data = file
        name = filename_of(name)
        if not data:
            raise ValueError("The selected file is empty.")
        did = new_id()
        q(
            "INSERT INTO v3.documents VALUES (?,?,?,?,?,?)",
            (did, name, hashlib.sha256(data).hexdigest(), len(data), actor, stamp()),
        )
        for n, start in enumerate(range(0, len(data), BLOCK)):
            q("INSERT INTO v3.chunks VALUES (?,?,?)", (did, n, data[start : start + BLOCK]))
        return did

    def save(self, rows, actor, *, original=None, editing=None):
        """Atomic batch creation or one optimistic edit. Input never supplies audit identity."""
        actor = actor_name(actor)
        clean = []
        for p in rows:
            if editing and "uploader_reminder" not in p and editing.get("uploader_reminder"):
                p = dict(p, uploader_reminder=editing["uploader_reminder"])
            clean.append(prepare(p))
        if not clean or (editing is not None and len(clean) != 1):
            raise ValueError("Select at least one paper or edit a single paper.")
        ids = []
        with self.transaction(True) as q:
            did = self._store_file(q, actor, original) if original else None
            for p in clean:
                pid = editing["id"] if editing else new_id()
                ts = stamp()
                if editing:
                    prev = q(
                        "SELECT body FROM v3.papers WHERE id=? AND version=?", (pid, editing["version"])
                    ).fetchone()
                    if not prev:
                        raise Conflict(
                            "Someone else changed this paper. Refresh and review their update first."
                        )
                    old = json.loads(prev[0])
                    p["source"] = old.get("source", "Manual")
                    desktop_action = apply_request(p, old, actor)
                    updated = q(
                        """UPDATE v3.papers SET title_key=?,doi_key=?,pmid_key=?,body=?,version=version+1,
                            updated_by=?,updated_at=? WHERE id=? AND version=?""",
                        (
                            *identity(p),
                            json.dumps(p, ensure_ascii=False),
                            actor,
                            ts,
                            pid,
                            editing["version"],
                        ),
                    )
                    if updated.rowcount != 1:
                        raise Conflict("Another update was saved first. Refresh and review it.")
                    detail = {
                        k: [old.get(k, ""), v]
                        for k, v in p.items()
                        if k not in ("uploader_reminder", "desktop_reminders") and v != old.get(k, "")
                    }
                    if desktop_action:
                        detail["Computer reminders"] = desktop_action
                    # Keep the actor and time of opt-in, changes and opt-out
                    # without copying an address into the shared history.
                    before, after = old.get("uploader_reminder"), p.get("uploader_reminder")
                    if before != after:
                        detail["Email reminders"] = (
                            "Changed" if before and after else "Requested" if after else "Turned off"
                        )
                    self._audit(q, "Updated", actor, pid, detail=detail)
                else:
                    desktop_action = apply_request(p, {}, actor)
                    q(
                        "INSERT INTO v3.papers VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (pid, *identity(p), 1, json.dumps(p, ensure_ascii=False), actor, ts, actor, ts),
                    )
                    detail = {"stage": p["stage"], "source": p["source"]}
                    if desktop_action:
                        detail["Computer reminders"] = desktop_action
                    if p.get("uploader_reminder"):
                        detail["Email reminders"] = "Requested"
                    self._audit(q, "Created", actor, pid, detail=detail)
                if did:
                    q("INSERT INTO v3.attachments VALUES (?,?)", (pid, did))
                    self._audit(q, "Uploaded", actor, pid, did, {"file": filename_of(original[0])})
                ids.append(pid)
        return ids

    def documents(self, pid=None):
        clause = " WHERE a.paper_id=?" if pid else ""
        with self.transaction() as q:
            rows = q(
                """SELECT d.id,d.filename,d.byte_count,d.digest,d.uploaded_by,d.uploaded_at,a.paper_id
                    FROM v3.documents d JOIN v3.attachments a ON d.id=a.document_id"""
                + clause
                + " ORDER BY d.uploaded_at DESC,d.id",
                (pid,) if pid else (),
            ).fetchall()
        docs = {}
        for i, name, size, digest, actor, ts, k in rows:
            docs.setdefault(
                i, dict(id=i, name=name, size=size, sha256=digest, creator=actor, at=ts, papers=[])
            )["papers"].append(k)
        return list(docs.values())

    def download(self, did, actor):
        actor = actor_name(actor)
        with self.transaction(True) as q:
            meta = q(
                "SELECT filename,byte_count,digest FROM v3.documents WHERE id=?", (did,)
            ).fetchone()
            if not meta:
                raise ValueError("No document found.")
            name, size, digest = meta
            payload = b"".join(
                bytes(r[0])
                for r in q("SELECT payload FROM v3.chunks WHERE document_id=? ORDER BY n", (did,))
            )
            if len(payload) != size or hashlib.sha256(payload).hexdigest() != digest:
                raise ValueError("File integrity check failed. Contact the coordinator.")
            self._audit(q, "Download requested", actor, doc=did, detail={"file": name})
        return name, payload

    def _history_filter(self, pid=None, doc=None, paper_ids=None):
        if pid:
            return " WHERE paper_id=?", (pid,)
        if doc:
            return " WHERE document_id=?", (doc,)
        if paper_ids is not None:
            ids = list(paper_ids)
            # Filter at the database before paging. One bound parameter supports
            # large selections without building SQL from paper IDs.
            return " WHERE paper_id=ANY(?::text[])", (ids,)
        return " WHERE event<>?", (VISIT_EVENT,)

    @staticmethod
    def _read_events(q, clause, params, *, offset=0, size=None):
        sql = (
            "SELECT event,actor,at_time,detail,paper_id,document_id FROM v3.history"
            + clause
            + " ORDER BY at_time DESC,id DESC"
        )
        if size is not None:
            sql += " LIMIT ? OFFSET ?"
            params += (size, offset)
        return [
            dict(event=e, actor=a, at=t, detail=json.loads(d), paper_id=p, document_id=i)
            for e, a, t, d, p, i in q(sql, params)
        ]

    def history(self, pid=None, doc=None):
        """Complete history for a paper or original, without an age or event cap."""
        clause, params = self._history_filter(pid, doc)
        with self.transaction() as q:
            return self._read_events(q, clause, params)

    def history_page(self, page=1, *, size=50, pid=None, doc=None, paper_ids=None):
        """Only fetch the visible events. All older pages remain accessible."""
        if size < 1:
            raise ValueError("Choose a positive page size.")
        clause, params = self._history_filter(pid, doc, paper_ids)
        with self.transaction() as q:
            count = q("SELECT count(*) FROM v3.history" + clause, params).fetchone()[0]
            page = max(1, min(page, (count + size - 1) // size))
            events = self._read_events(q, clause, params, offset=(page - 1) * size, size=size)
            return events, count, page

    def reserve_notice(self, key):
        return self.reserve_group([key])

    def attempted_since(self, day_iso):
        """Skip recent attempts before SMTP login. The unique keys still guard races."""
        with self.transaction() as q:
            return {r[0] for r in q("SELECT key_id FROM v3.notices WHERE at_time>=?", (day_iso,))}

    def reserve_group(self, keys):
        """Claim all overlapping notification slots in one transaction or none."""
        keys = sorted(set(keys))
        if not keys:
            raise ValueError("A notification key is required.")
        try:
            with self.transaction(True) as q:
                for key in keys:
                    cur = q(
                        "INSERT INTO v3.notices VALUES (?,?,?) ON CONFLICT (key_id) DO NOTHING",
                        (key, "reserved", stamp()),
                    )
                    if cur.rowcount != 1:
                        raise _AlreadyReserved
        except _AlreadyReserved:
            return False
        return True

    def finish_notice(self, key, status):
        if status not in ("sent", "failed"):
            raise ValueError("Invalid status")
        with self.transaction(True) as q:
            q(
                "UPDATE v3.notices SET status=?,at_time=? WHERE key_id=? AND status='reserved'",
                (status, stamp(), key),
            )
