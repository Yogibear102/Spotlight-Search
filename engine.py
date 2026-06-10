"""
engine.py – Merged backend: indexer, search engine, and helpers

This file consolidates `core/indexer.py`, `core/search.py`, and `utils/helpers.py`.
"""

import os
import sqlite3
import threading
import time
import json
import csv
import xml.etree.ElementTree as ET
import zipfile
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional, List, Dict, Any
import re
import subprocess
import platform
import shutil
try:
    import pytesseract
except ImportError:
    pytesseract = None

try:
    from pdf2image import convert_from_path
except ImportError:
    convert_from_path = None

try:
    from pypdf import PdfReader
except ImportError:
    try:
        from PyPDF2 import PdfReader
    except ImportError:
        PdfReader = None

try:
    import pdfplumber
except ImportError:
    pdfplumber = None

# ── Config ───────────────────────────────────────────────────────────────────
DB_PATH = os.path.join(os.path.expanduser("~"), ".filesearch_pro", "index.db")

# ── Indexer (from core/indexer.py) ───────────────────────────────────────────
TEXT_EXTENSIONS = {".txt", ".csv", ".log", ".json", ".xml", ".md",
                   ".html", ".htm", ".py", ".js", ".ts", ".css",
                   ".yaml", ".yml", ".ini", ".cfg", ".toml", ".sh",
                   ".bat", ".ps1", ".sql", ".r", ".rb",
                   ".pdf", ".pptx", ".ppt"}

SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;

CREATE TABLE IF NOT EXISTS files (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT NOT NULL,
    extension       TEXT,
    full_path       TEXT NOT NULL UNIQUE,
    size_bytes      INTEGER,
    created_ts      REAL,
    modified_ts     REAL,
    parent_folder   TEXT,
    last_indexed_ts REAL,
    is_folder       INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS content (
    file_id  INTEGER PRIMARY KEY REFERENCES files(id) ON DELETE CASCADE,
    body     TEXT
);

CREATE VIRTUAL TABLE IF NOT EXISTS files_fts USING fts5(
    name, extension, full_path, parent_folder,
    content=files,
    content_rowid=id
);

CREATE VIRTUAL TABLE IF NOT EXISTS content_fts USING fts5(
    body,
    content=content,
    content_rowid=file_id
);

CREATE TABLE IF NOT EXISTS index_stats (
    key   TEXT PRIMARY KEY,
    value TEXT
);
"""


class Indexer:
    def __init__(self, db_path: str = DB_PATH):
        self.db_path = db_path
        self._cancel_flag = threading.Event()
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
        self._init_db()

    def _init_db(self):
        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, check_same_thread=False, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def rebuild(self,
                root: str,
                on_progress: Optional[Callable] = None,
                on_done: Optional[Callable] = None,
                on_error: Optional[Callable] = None):
        self._cancel_flag.clear()
        t = threading.Thread(
            target=self._rebuild_worker,
            args=(root, on_progress, on_done, on_error),
            daemon=True
        )
        t.start()
        return t

    def incremental_update(self,
                           root: str,
                           on_progress: Optional[Callable] = None,
                           on_done: Optional[Callable] = None):
        self._cancel_flag.clear()
        t = threading.Thread(
            target=self._incremental_worker,
            args=(root, on_progress, on_done),
            daemon=True
        )
        t.start()
        return t

    def cancel(self):
        self._cancel_flag.set()

    def check_folder_accessible(self, folder_path: str) -> tuple:
        """
        Check if folder is accessible and readable.
        Returns (is_accessible: bool, error_message: str)
        """
        try:
            # Check if path exists
            if not os.path.exists(folder_path):
                return False, f"FOLDER NOT FOUND: {folder_path}"
            
            # Check if it's a directory
            if not os.path.isdir(folder_path):
                return False, f"NOT A DIRECTORY: {folder_path}"
            
            # Check read permissions
            if not os.access(folder_path, os.R_OK):
                return False, f"PERMISSION DENIED - Cannot read folder: {folder_path}"
            
            # Try to list contents
            try:
                os.listdir(folder_path)
            except PermissionError:
                return False, f"PERMISSION DENIED - Cannot access folder contents: {folder_path}"
            except OSError as e:
                if "Stale NFS file handle" in str(e) or "Network is unreachable" in str(e):
                    return False, f"NETWORK DRIVE DISCONNECTED OR UNMOUNTED: {folder_path}"
                return False, f"SYSTEM ERROR: {str(e)}"
            
            return True, ""
        except Exception as e:
            return False, f"ERROR ACCESSING FOLDER: {str(e)}"

    def get_stats(self) -> dict:
        with self._connect() as conn:
            files   = conn.execute("SELECT COUNT(*) FROM files WHERE is_folder=0").fetchone()[0]
            folders = conn.execute("SELECT COUNT(*) FROM files WHERE is_folder=1").fetchone()[0]
            size    = conn.execute("SELECT COALESCE(SUM(size_bytes),0) FROM files WHERE is_folder=0").fetchone()[0]
            rows    = conn.execute("SELECT key,value FROM index_stats").fetchall()
            stats   = {r["key"]: r["value"] for r in rows}
        return {
            "files":   files,
            "folders": folders,
            "size":    size,
            "last_scan_time": stats.get("last_scan_time", "—"),
            "root":    stats.get("root", ""),
        }

    def _rebuild_worker(self, root, on_progress, on_done, on_error):
        start = time.time()
        try:
            with self._connect() as conn:
                self._wipe(conn)
                # Recreate schema after wiping so tables/FTS exist for the scan
                conn.executescript(SCHEMA_SQL)

            self._scan(root, on_progress)

            elapsed = time.time() - start
            m, s = divmod(int(elapsed), 60)
            scan_str = f"{m}m {s}s" if m else f"{s}s"

            with self._connect() as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO index_stats VALUES ('last_scan_time',?)", (scan_str,))
                conn.execute(
                    "INSERT OR REPLACE INTO index_stats VALUES ('root',?)", (root,))

            stats = self.get_stats()
            if on_done:
                on_done(stats)

        except sqlite3.OperationalError as e:
            if "locked" in str(e).lower():
                if on_error:
                    on_error("DATABASE LOCKED - Close other applications accessing the index, or wait a moment and try again")
            elif on_error:
                on_error(f"Database error: {str(e)}")
        except PermissionError as e:
            if on_error:
                on_error(f"PERMISSION DENIED - Check folder access: {str(e)}")
        except Exception as exc:
            if on_error:
                on_error(str(exc))
            elif on_progress:
                on_progress(f"Error: {exc}", 0)

    def _incremental_worker(self, root, on_progress, on_done):
        start = time.time()
        added = removed = updated = 0

        try:
            with self._connect() as conn:
                paths_in_db = {r[0] for r in conn.execute(
                    "SELECT full_path FROM files WHERE full_path LIKE ?",
                    (root + "%",)
                )}
                existing = set()
                for dirpath, dirs, fnames in os.walk(root):
                    if self._cancel_flag.is_set():
                        break
                    existing.add(dirpath)
                    for fn in fnames:
                        existing.add(os.path.join(dirpath, fn))

                for dead in paths_in_db - existing:
                    conn.execute("DELETE FROM files WHERE full_path=?", (dead,))
                    removed += 1

            with self._connect() as conn:
                for dirpath, dirs, fnames in os.walk(root):
                    if self._cancel_flag.is_set():
                        break
                    dirs[:] = self._filter_dirs(dirs, dirpath)

                    mtime = os.path.getmtime(dirpath)
                    row = conn.execute(
                        "SELECT last_indexed_ts FROM files WHERE full_path=?", (dirpath,)).fetchone()
                    if not row:
                        self._insert_path(conn, dirpath, is_folder=True)
                        added += 1

                    for fname in fnames:
                        fpath = os.path.join(dirpath, fname)
                        try:
                            fmtime = os.path.getmtime(fpath)
                            row = conn.execute(
                                "SELECT last_indexed_ts,modified_ts FROM files WHERE full_path=?",
                                (fpath,)).fetchone()
                            if not row:
                                self._insert_path(conn, fpath, is_folder=False)
                                added += 1
                            elif fmtime > (row["modified_ts"] or 0):
                                conn.execute("DELETE FROM files WHERE full_path=?", (fpath,))
                                self._insert_path(conn, fpath, is_folder=False)
                                updated += 1
                        except (PermissionError, OSError):
                            pass

            elapsed = time.time() - start
            m, s = divmod(int(elapsed), 60)
            with self._connect() as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO index_stats VALUES ('last_scan_time',?)",
                    (f"{m}m {s}s" if m else f"{s}s",))

            if on_done:
                on_done({**self.get_stats(), "added": added, "removed": removed, "updated": updated})
        except sqlite3.OperationalError as e:
            if "locked" in str(e).lower():
                # Silently retry or let on_done handle it gracefully
                on_done({**self.get_stats(), "added": added, "removed": removed, "updated": updated, "warning": "Some updates may have been skipped due to database lock"})
        except Exception as e:
            on_done({**self.get_stats(), "added": added, "removed": removed, "updated": updated, "warning": f"Error: {str(e)}"})

    def _scan(self, root, on_progress):
        total = 0
        for _, dirs, files in os.walk(root):
            if self._cancel_flag.is_set():
                return
            dirs[:] = self._filter_dirs(dirs, _)
            total += 1 + len(files)

        done = 0
        batch = []
        BATCH_SIZE = 200

        with self._connect() as conn:
            for dirpath, dirs, fnames in os.walk(root):
                if self._cancel_flag.is_set():
                    break
                dirs[:] = self._filter_dirs(dirs, dirpath)

                batch.append(self._build_row(dirpath, is_folder=True))
                done += 1

                for fname in fnames:
                    if self._cancel_flag.is_set():
                        break
                    fpath = os.path.join(dirpath, fname)
                    try:
                        batch.append(self._build_row(fpath, is_folder=False))
                    except (PermissionError, OSError):
                        pass
                    done += 1

                if len(batch) >= BATCH_SIZE:
                    self._flush_batch(conn, batch)
                    batch.clear()
                    if on_progress:
                        pct = min(99, int(done * 100 / max(total, 1)))
                        on_progress(f"Indexed {done:,} items…", pct)

            if batch:
                self._flush_batch(conn, batch)

    @staticmethod
    def _filter_dirs(dirs, parent):
        return [d for d in dirs if not d.startswith(".")
                and d not in {"node_modules", "__pycache__", "$RECYCLE.BIN", "System Volume Information"}]

    @staticmethod
    def _build_row(path: str, is_folder: bool) -> dict:
        stat = os.stat(path)
        p    = Path(path)
        body = None
        if not is_folder:
            ext = p.suffix.lower()
            if ext in TEXT_EXTENSIONS:
                body = Indexer._extract_text(path, ext)

        return {
            "name":          p.name,
            "extension":     p.suffix.lower() if not is_folder else "",
            "full_path":     str(path),
            "size_bytes":    stat.st_size if not is_folder else 0,
            "created_ts":    stat.st_ctime,
            "modified_ts":   stat.st_mtime,
            "parent_folder": p.parent.name,
            "last_indexed_ts": time.time(),
            "is_folder":     1 if is_folder else 0,
            "body":          body,
        }

    def _insert_path(self, conn, path, is_folder):
        row = self._build_row(path, is_folder)
        self._flush_batch(conn, [row])

    @staticmethod
    def _flush_batch(conn, rows):
        file_rows    = []
        content_rows = []

        for r in rows:
            file_rows.append((
                r["name"], r["extension"], r["full_path"],
                r["size_bytes"], r["created_ts"], r["modified_ts"],
                r["parent_folder"], r["last_indexed_ts"], r["is_folder"]
            ))
            if r.get("body") is not None:
                content_rows.append((r["full_path"], r["body"]))

        conn.executemany("""
            INSERT OR IGNORE INTO files
            (name,extension,full_path,size_bytes,created_ts,modified_ts,
             parent_folder,last_indexed_ts,is_folder)
            VALUES (?,?,?,?,?,?,?,?,?)
        """, file_rows)

        for r in rows:
            path = r["full_path"]
            conn.execute("""
                INSERT OR IGNORE INTO files_fts(rowid,name,extension,full_path,parent_folder)
                SELECT id,name,extension,full_path,parent_folder FROM files WHERE full_path=?
            """, (path,))

        if content_rows:
            for fpath, body in content_rows:
                row = conn.execute(
                    "SELECT id FROM files WHERE full_path=?", (fpath,)).fetchone()
                if row:
                    fid = row["id"]
                    conn.execute("""
                        INSERT OR IGNORE INTO content(file_id,body) VALUES (?,?)
                    """, (fid, body))
                    conn.execute("""
                        INSERT OR IGNORE INTO content_fts(rowid,body) VALUES (?,?)
                    """, (fid, body))

        if r.get("body"):
            print("\n====================")
            print("FILE:", r["name"])
            print("CHARS:", len(r["body"]))
            print(r["body"][:500])
            print("====================\n")


    @staticmethod
    def _is_good_text(text: str) -> bool:

        if not text:
            return False

        if "/gid" in text:
            return False

        words = re.findall(r"[A-Za-z]{3,}", text)

        if len(words) < 20:
            return False

        common = {
            "the","and","for","with","from",
            "this","that","your","have","are",
            "solution","language","services"
        }

        matches = sum(
            1 for w in words
            if w.lower() in common
        )

        return matches >= 3

    @staticmethod
    def _ocr_pdf(path: str) -> Optional[str]:
        """
        OCR fallback for scanned or badly encoded PDFs.
        Requires:
            pip install pytesseract pdf2image
            tesseract installed on system
            poppler installed on system
        """

        if pytesseract is None or convert_from_path is None:
            return None

        try:
            pages = convert_from_path(path, first_page=1, last_page=50)

            text_parts = []

            for page in pages:
                try:
                    text = pytesseract.image_to_string(page)
                    if text and text.strip():
                        text_parts.append(text.strip())
                except Exception:
                    continue

            result = "\n".join(text_parts).strip()

            return result[:50_000] if result else None

        except Exception:
            return None
    
    @staticmethod
    def _extract_text(path: str, ext: str) -> Optional[str]:
        try:
            if ext == ".pdf":
                return Indexer._extract_pdf_text(path)

            if ext == ".pptx":
                return Indexer._extract_pptx_text(path)

            if ext == ".ppt":
                return Indexer._extract_ppt_text(path)

            if ext == ".json":
                with open(path, encoding="utf-8", errors="ignore") as f:
                    obj = json.load(f)
                result = json.dumps(obj)
                # Normalize Unicode for JSON
                return result.encode('utf-8', errors='ignore').decode('utf-8', errors='ignore')

            if ext == ".csv":
                lines = []
                with open(path, encoding="utf-8", errors="ignore", newline="") as f:
                    reader = csv.reader(f)
                    for i, row in enumerate(reader):
                        if i > 500:
                            break
                        lines.append(" ".join(row))
                result = "\n".join(lines)
                # Normalize Unicode for CSV
                return result.encode('utf-8', errors='ignore').decode('utf-8', errors='ignore')

            if ext == ".xml":
                try:
                    tree = ET.parse(path)
                    texts = [t for t in tree.getroot().itertext() if t.strip()]
                    result = " ".join(texts)
                    return result.encode('utf-8', errors='ignore').decode('utf-8', errors='ignore')
                except ET.ParseError:
                    pass

            with open(path, encoding="utf-8", errors="ignore") as f:
                text = f.read(50_000)
                # Normalize Unicode for generic text
                return text.encode('utf-8', errors='ignore').decode('utf-8', errors='ignore')

        except (PermissionError, OSError, UnicodeDecodeError, MemoryError):
            return None
    @staticmethod
    def _extract_pdf_text(path: str) -> Optional[str]:

        print(f"\n[PDF] Processing: {path}")

        if pdfplumber:
            try:
                print("[PDF] Trying pdfplumber...")

                with pdfplumber.open(path) as pdf:
                    text = "\n".join(
                        page.extract_text() or ""
                        for page in pdf.pages[:5]
                    )

                print("[PDF] pdfplumber length:", len(text))
                print("[PDF] sample:", repr(text[:300]))

                if Indexer._is_good_text(text):
                    print("[PDF] pdfplumber SUCCESS")
                    return text

            except Exception as e:
                print("[PDF] pdfplumber ERROR:", e)

        if PdfReader:
            try:
                print("[PDF] Trying pypdf...")

                with open(path, "rb") as f:
                    reader = PdfReader(f)

                    text = "\n".join(
                        page.extract_text() or ""
                        for page in reader.pages[:5]
                    )

                print("[PDF] pypdf length:", len(text))
                print("[PDF] sample:", repr(text[:300]))

                if Indexer._is_good_text(text):
                    print("[PDF] pypdf SUCCESS")
                    return text

            except Exception as e:
                print("[PDF] pypdf ERROR:", e)

        print("[PDF] Trying OCR...")

        result = Indexer._ocr_pdf(path)

        if result:
            print("[PDF] OCR SUCCESS")
            print("[PDF] OCR sample:", repr(result[:300]))
            return result

        print("[PDF] ALL METHODS FAILED")

        return None
    @staticmethod
    def _extract_pptx_text(path: str) -> Optional[str]:
        try:
            slide_texts = []
            slide_re = re.compile(r"slide(\d+)\.xml$", re.I)

            with zipfile.ZipFile(path) as archive:
                slide_names = [name for name in archive.namelist()
                               if name.startswith("ppt/slides/slide") and name.endswith(".xml")]
                slide_names.sort(key=lambda name: int(slide_re.search(name).group(1)) if slide_re.search(name) else 0)

                for name in slide_names[:200]:
                    try:
                        root = ET.fromstring(archive.read(name))
                    except ET.ParseError:
                        continue

                    text = " ".join(piece.strip() for piece in root.itertext() if piece and piece.strip())
                    if text:
                        text = text.encode('utf-8', errors='ignore').decode('utf-8', errors='ignore')
                        slide_texts.append(text)

            extracted = "\n".join(slide_texts).strip()
            return extracted[:50_000] or None
        except (PermissionError, OSError, zipfile.BadZipFile, KeyError):
            return None

    @staticmethod
    def _extract_ppt_text(path: str) -> Optional[str]:
        converter = shutil.which("soffice") or shutil.which("libreoffice")
        if not converter:
            return None

        try:
            with tempfile.TemporaryDirectory() as temp_dir:
                result = subprocess.run(
                    [converter, "--headless", "--convert-to", "txt:Text", "--outdir", temp_dir, path],
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
                if result.returncode != 0:
                    return None

                txt_files = sorted(Path(temp_dir).glob("*.txt"), key=lambda file: file.stat().st_mtime, reverse=True)
                if not txt_files:
                    return None

                extracted = txt_files[0].read_text(encoding="utf-8", errors="ignore").strip()
                # Normalize Unicode for PPT text
                extracted = extracted.encode('utf-8', errors='ignore').decode('utf-8', errors='ignore')
                return extracted[:50_000] or None
        except Exception:
            return None

    def _wipe(self, conn):
        for tbl in ("content_fts", "files_fts", "content", "files", "index_stats"):
            conn.execute(f"DROP TABLE IF EXISTS {tbl}")


# ── Search (from core/search.py) ────────────────────────────────────────────
SIZE_RE = re.compile(r"^(size)([<>]=?|=)(\d+\.?\d*)(kb|mb|gb|b)?$", re.I)
DATE_RE = re.compile(r"^(created|modified)([<>]=?|=)(\d{4}-\d{2}-\d{2})$", re.I)
FIELD_RE = re.compile(r"^(name|content|type|folder|path):(.*)$", re.I)


def _size_bytes(value: float, unit: str) -> int:
    unit = (unit or "b").lower()
    mult = {"b": 1, "kb": 1024, "mb": 1024**2, "gb": 1024**3}
    return int(value * mult.get(unit, 1))


def _date_ts(date_str: str) -> float:
    return datetime.strptime(date_str, "%Y-%m-%d").timestamp()


def _sanitize_fts(q: str) -> str:
    q = q.replace('"', '""')
    q_stripped = q.strip()
    special_chars = '():-*,@#$&'
    has_special = any(c in q_stripped for c in special_chars) or " " in q_stripped or "." in q_stripped
    
    if has_special:
        return f'"{q_stripped}"*'
    return q_stripped + "*"


class Token:
    def __init__(self, kind: str, field: str, op: str, value: Any):
        self.kind = kind
        self.field = field
        self.op = op
        self.value = value

    def __repr__(self):
        return f"Token({self.kind},{self.field},{self.op},{self.value!r})"


def parse(query: str) -> List[Token]:
    tokens = []
    parts = re.split(r"\s+(?:AND|OR)\s+", query, flags=re.I)
    for part in parts:
        part = part.strip()
        if not part:
            continue

        m = SIZE_RE.match(part)
        if m:
            tokens.append(Token("size", "size_bytes", m.group(2), _size_bytes(float(m.group(3)), m.group(4))))
            continue

        m = DATE_RE.match(part)
        if m:
            tokens.append(Token("date", m.group(1) + "_ts", m.group(2), _date_ts(m.group(3))))
            continue

        m = FIELD_RE.match(part)
        if m:
            tokens.append(Token("field", m.group(1).lower(), "=", m.group(2)))
            continue

        tokens.append(Token("text", "", "", part))

    return tokens


def _op_to_sql(op: str) -> str:
    return {"=": "=", "<": "<", ">": ">", "<=": "<=", ">=": ">="}.get(op, "=")


class SearchEngine:
    def __init__(self, db_path: str = DB_PATH):
        self.db_path = db_path

    def _connect(self):
        conn = sqlite3.connect(self.db_path, check_same_thread=False, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def search(self,
               query: str,
               limit: int = 500,
               include_folders: bool = True) -> List[Dict]:
        if not query.strip():
            return []

        tokens = parse(query)
        if not tokens:
            return []

        try:
            with self._connect() as conn:
                return self._execute(conn, tokens, limit, include_folders)
        except sqlite3.OperationalError:
            return []

    def _execute(self, conn, tokens, limit, include_folders):
        meta_tokens  = [t for t in tokens if t.kind in ("field", "size", "date")]
        text_tokens  = [t for t in tokens if t.kind == "text"]
        content_toks = [t for t in tokens if t.kind == "field" and t.field == "content"]
        meta_tokens  = [t for t in meta_tokens if t.field != "content"]
        folder_tokens = [t for t in tokens if t.kind == "field" and t.field == "folder"]

        where_clauses = []
        params        = []

        for t in meta_tokens:
            if t.field == "name":
                where_clauses.append("f.name LIKE ?")
                params.append(f"%{t.value}%")
            elif t.field == "type":
                ext = t.value if t.value.startswith(".") else f".{t.value}"
                where_clauses.append("f.extension = ?")
                params.append(ext.lower())
            elif t.field == "folder":
                where_clauses.append("f.is_folder = 1")
                folder_value = t.value.strip()
                if folder_value:
                    where_clauses.append("(f.full_path LIKE ? OR f.name LIKE ? OR f.parent_folder LIKE ?)")
                    params.extend([f"%{folder_value}%", f"%{folder_value}%", f"%{folder_value}%"])
            elif t.field == "path":
                where_clauses.append("f.full_path LIKE ?")
                params.append(f"%{t.value}%")
            elif t.kind == "size":
                where_clauses.append(f"f.size_bytes {_op_to_sql(t.op)} ?")
                params.append(t.value)
            elif t.kind == "date":
                where_clauses.append(f"f.{t.field} {_op_to_sql(t.op)} ?")
                params.append(t.value)

        if not include_folders and not folder_tokens:
            where_clauses.append("f.is_folder = 0")

        content_ids = set()
        for t in content_toks:
            fts_q = _sanitize_fts(t.value)
            try:
                rows = conn.execute("""
                    SELECT rowid FROM content_fts WHERE content_fts MATCH ?
                """, (fts_q,)).fetchall()
                for r in rows:
                    content_ids.add(r[0])
            except sqlite3.OperationalError:
                pass

        name_ids = set()
        for t in text_tokens:
            fts_q = _sanitize_fts(t.value)
            try:
                rows = conn.execute("""
                    SELECT rowid FROM files_fts WHERE files_fts MATCH ?
                """, (fts_q,)).fetchall()
                for r in rows:
                    name_ids.add(r[0])
            except sqlite3.OperationalError:
                pass

            try:
                rows = conn.execute("""
                    SELECT rowid FROM content_fts WHERE content_fts MATCH ?
                """, (fts_q,)).fetchall()
                for r in rows:
                    content_ids.add(r[0])
            except sqlite3.OperationalError:
                pass

        has_fts = bool(text_tokens or content_toks)
        if has_fts:
            combined_ids = name_ids | content_ids
            if not combined_ids:
                return []
            placeholders = ",".join("?" * len(combined_ids))
            where_clauses.append(f"f.id IN ({placeholders})")
            params.extend(combined_ids)

        where_sql = "WHERE " + " AND ".join(where_clauses) if where_clauses else ""

        sql = f"""
            SELECT f.id,
                   f.name,
                   f.extension,
                   f.full_path,
                   f.size_bytes,
                   f.created_ts,
                   f.modified_ts,
                   f.parent_folder,
                   f.is_folder,
                   CASE WHEN f.id IN ({','.join('?' * len(content_ids)) if content_ids else 'SELECT NULL'})
                        THEN 1 ELSE 0 END AS has_content_match
            FROM files f
            {where_sql}
            ORDER BY has_content_match DESC, f.modified_ts DESC
            LIMIT ?
        """

        final_params = list(content_ids) + params + [limit]

        rows = conn.execute(sql, final_params).fetchall()
        return [dict(r) for r in rows]

    def get_suggestions(self, partial: str, limit: int = 8) -> List[str]:
        if len(partial) < 2:
            return []
        try:
            with self._connect() as conn:
                rows = conn.execute("""
                    SELECT DISTINCT name FROM files
                    WHERE name LIKE ? AND is_folder=0
                    ORDER BY modified_ts DESC
                    LIMIT ?
                """, (f"%{partial}%", limit)).fetchall()
                return [r["name"] for r in rows]
        except sqlite3.OperationalError:
            return []


# ── Helpers (from utils/helpers.py) ─────────────────────────────────────────
def fmt_size(n: int) -> str:
    if n is None:
        return "—"
    for unit, thresh in (("GB", 1 << 30), ("MB", 1 << 20), ("KB", 1 << 10)):
        if n >= thresh:
            return f"{n/thresh:.1f} {unit}"
    return f"{n} B"


def fmt_date(ts) -> str:
    if ts is None:
        return "-"
    try:
        return datetime.fromtimestamp(float(ts)).strftime("%d %b %Y").upper()
    except (ValueError, OSError):
        return "-"


def fmt_datetime(ts) -> str:
    if ts is None:
        return "-"
    try:
        return datetime.fromtimestamp(float(ts)).strftime("%d %b %Y  %H:%M").upper()
    except (ValueError, OSError):
        return "-"

EXT_ICONS = {
    ".pdf":  "PDF",  ".doc":  "DOC",  ".docx": "DOC",
    ".xls":  "XLS",  ".xlsx": "XLS",  ".csv":  "CSV",
    ".ppt":  "PPT",  ".pptx": "PPT",
    ".txt":  "TXT",  ".md":   "MD",   ".rtf":  "RTF",
    ".png":  "IMG",  ".jpg":  "IMG",  ".jpeg": "IMG",
    ".gif":  "IMG",  ".svg":  "IMG",  ".webp": "IMG",
    ".mp3":  "AUDIO",  ".wav":  "AUDIO",  ".flac": "AUDIO",
    ".mp4":  "VIDEO",  ".mov":  "VIDEO",  ".avi":  "VIDEO",
    ".py":   "PY",   ".js":   "JS",   ".ts":   "TS",
    ".html": "HTML",  ".css":  "CSS",  ".json": "JSON",
    ".xml":  "XML",  ".sql":  "SQL",  ".sh":   "SH",
    ".zip":  "ZIP",  ".tar":  "ZIP",  ".gz":   "ZIP",
    ".rar":  "ZIP",  ".7z":   "ZIP",
    ".log":  "LOG",  ".yaml": "YML",  ".yml":  "YML",
    ".toml": "TOML",  ".ini":  "INI",  ".cfg":  "CFG",
}

FOLDER_ICON = "DIR"
UNKNOWN_ICON = "FILE"


def file_icon(row: dict) -> str:
    if row.get("is_folder"):
        return FOLDER_ICON
    ext = (row.get("extension") or "").lower()
    return EXT_ICONS.get(ext, UNKNOWN_ICON)


def open_file(path: str):
    try:
        if platform.system() == "Darwin":
            subprocess.Popen(["open", path])
        elif platform.system() == "Windows":
            os.startfile(path)
        else:
            subprocess.Popen(["xdg-open", path])
    except Exception:
        pass


def open_folder(path: str):
    folder = path if os.path.isdir(path) else os.path.dirname(path)
    try:
        if platform.system() == "Darwin":
            subprocess.Popen(["open", folder])
        elif platform.system() == "Windows":
            subprocess.Popen(["explorer", folder])
        else:
            subprocess.Popen(["xdg-open", folder])
    except Exception:
        pass
