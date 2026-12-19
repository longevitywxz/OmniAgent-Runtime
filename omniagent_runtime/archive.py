"""Explicit, scope-local notes and read-only document observations for missions."""
import argparse
import io
import json
from pathlib import Path
import re
import time
from uuid import uuid4
import zipfile

from .store import LocalStore, _key


def _tokens(text):
    text = text.casefold()
    return set(re.findall(r"[a-z0-9_]+|[\u3400-\u9fff](?=[\u3400-\u9fff])|[\u3400-\u9fff]", text))


class Archive(LocalStore):
    """Explicit writes only. Preferences require an explicit revision to change."""

    def __init__(self, store, scope):
        super().__init__(store, scope=scope)
        with self._db() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS archive05(
                scope TEXT, id TEXT, kind TEXT, topic TEXT, text TEXT,
                created INTEGER, expires INTEGER, PRIMARY KEY(scope,id))""")
            db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS archive_pref05
                ON archive05(scope,topic) WHERE kind='preference'""")

    def remember(self, text, *, kind="episode", topic="", ttl=None, replace_id=None):
        if not isinstance(text, str) or not text.strip() or len(text.encode()) > 4096:
            raise ValueError("Supply a nonempty note up to 4096 bytes")
        if kind not in ("preference", "episode") or (replace_id is not None and kind != "preference"):
            raise ValueError("Invalid note type or replacement")
        if kind == "preference" or topic:
            topic = _key(topic).casefold()
        if not isinstance(topic, str) or (ttl is not None and (type(ttl) is not int or not 1 <= ttl <= 31536000)):
            raise ValueError("Use a valid topic and TTL in seconds (1–31536000)")
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            self._purge(db)
            if kind == "preference":
                old = db.execute("SELECT id,text FROM archive05 WHERE scope=? AND kind=? AND topic=?",
                                 (self.scope, kind, topic)).fetchone()
                if old and old["text"] == text and replace_id is None:
                    return old["id"]
                if (old and old["id"] != replace_id) or (not old and replace_id is not None):
                    raise ValueError("PREFERENCE_CONFLICT: pass the current note ID to replace it")
                if old:
                    db.execute("DELETE FROM archive05 WHERE scope=? AND id=?", (self.scope, replace_id))
            if db.execute("SELECT COUNT(*) FROM archive05 WHERE scope=?", (self.scope,)).fetchone()[0] >= 2000:
                raise ValueError("Archive full, forget old notes first")
            ident = uuid4().hex
            db.execute("INSERT INTO archive05 VALUES(?,?,?,?,?,?,?)",
                       (self.scope, ident, kind, topic, text, time.time_ns(),
                        None if ttl is None else int(time.time()) + ttl))
            return ident

    def _purge(self, db):
        db.execute("DELETE FROM archive05 WHERE scope=? AND expires<=?", (self.scope, int(time.time())))

    def forget(self, ident):
        with self._db() as db:
            return db.execute("DELETE FROM archive05 WHERE scope=? AND id=?",
                              (self.scope, _key(ident))).rowcount == 1

    def recall(self, query, limit=5):
        if type(limit) is not int or not 1 <= limit <= 50 or not isinstance(query, str) or len(query) > 4096:
            raise ValueError("Use a text query and 1–50 results")
        with self._db() as db:
            self._purge(db)
            notes = db.execute("""SELECT id,kind,topic,text,created,expires FROM archive05
                WHERE scope=? ORDER BY created DESC""", (self.scope,)).fetchall()
        words = _tokens(query)
        ranked = []
        for row in notes:
            body = row["topic"] + " " + row["text"]
            hits = len(words & _tokens(body))
            exact = bool(query.strip()) and query.casefold() in body.casefold()
            if hits or exact or not query.strip():
                ranked.append(((exact, hits, row["kind"] == "preference"), dict(row)))
        return [note for _, note in sorted(ranked, key=lambda item: item[0], reverse=True)[:limit]]

    def digest(self, query="", limit=5):
        return [{"id": row["id"], "topic": row["topic"], "kind": row["kind"],
                 "excerpt": row["text"][:120], "truncated": len(row["text"]) > 120}
                for row in self.recall(query, limit)]


def read_document(path):
    """Return bounded observations, never execute formulas or evaluate assertions."""
    p = Path(path)
    with p.open("rb") as stream:
        data = stream.read(2**20 + 1)
    if not data or len(data) > 2**20:
        raise ValueError("File must contain 1 byte to 1 MiB")
    ext = p.suffix.lower()
    try:
        if ext in (".docx", ".xlsx"):
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                if len(z.infolist()) > 512 or sum(f.file_size for f in z.infolist()) > 8 * 2**20:
                    raise ValueError("Office document exceeds extraction limits")
        text = "\n".join(_lines(ext, data))
        if not text.strip() or "\x00" in text or len(text.encode()) > 131072:
            raise ValueError("No readable text or extracted text exceeds 128 KiB")
        return text
    except ImportError as exc:
        raise ValueError("Install the documents extra to read PDF or Office files") from exc
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("Cannot extract this document") from exc


def _lines(ext, data):
    if ext in (".md", ".txt", ".csv", ".tsv", ".json"):
        text = data.decode("utf-8-sig")
        if ext == ".json":
            json.loads(text)
        yield text
    elif ext == ".docx":
        from docx import Document
        from docx.text.paragraph import Paragraph
        for block in Document(io.BytesIO(data)).iter_inner_content():
            if isinstance(block, Paragraph):
                yield block.text
            else:
                for row in block.rows:
                    yield "\t".join(c.text for c in row.cells)
    elif ext == ".xlsx":
        from openpyxl import load_workbook
        book = load_workbook(io.BytesIO(data), read_only=True, keep_links=False)
        try:
            if len(book.worksheets) > 12:
                raise ValueError("Too many sheets")
            for sheet in book.worksheets:
                if sheet.sheet_state != "visible" or not sheet.max_row or not sheet.max_column or (
                        sheet.max_row > 2000 or sheet.max_column > 32):
                    raise ValueError("Use visible sheets up to 2000 x 32 with dimensions")
                yield "[" + sheet.title + "]"
                for cells in sheet.iter_rows():
                    if any(c.data_type in ("f", "e") for c in cells):
                        raise ValueError("Export formulas and errors as confirmed values first")
                    yield "\t".join("" if c.value is None else str(c.value) for c in cells)
        finally:
            book.close()
    elif ext == ".pdf":
        import pdfplumber
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            if len(pdf.pages) > 20:
                raise ValueError("Use PDFs up to 20 pages")
            for i, page in enumerate(pdf.pages, 1):
                content = page.extract_text()
                if not content or not content.strip():
                    raise ValueError("PDF page lacks a text layer")
                yield f"[Page {i}]\n{content}"
    else:
        raise ValueError("Unsupported document type")


def main():
    parser = argparse.ArgumentParser(description="Local mission archive")
    parser.add_argument("--store", required=True)
    parser.add_argument("--scope", required=True)
    sub = parser.add_subparsers(dest="cmd", required=True)
    add = sub.add_parser("remember")
    add.add_argument("text")
    add.add_argument("--kind", default="episode")
    add.add_argument("--topic", default="")
    add.add_argument("--ttl", type=int)
    add.add_argument("--replace-id")
    for name in ("recall", "digest"):
        sub.add_parser(name).add_argument("query", nargs="?", default="")
    sub.add_parser("forget").add_argument("ident")
    params = vars(parser.parse_args())
    archive = Archive(params.pop("store"), params.pop("scope"))
    try:
        print(json.dumps(getattr(archive, params.pop("cmd"))(**params), ensure_ascii=False))
    except ValueError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
