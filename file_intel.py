"""
file_intel.py - search your own files by what is INSIDE them (offline).

"find my notes about electronic configuration"   "which file mentions MSI counters"
"open the file about dussehra"                   "rebuild file index"

How it works: a background thread reads Word / PowerPoint / Excel / PDF(optional) / text / code files in your
Documents, Desktop, Downloads and OneDrive folders and stores the text in a local SQLite full-text index
(file_index.db). Search is ranked by relevance (BM25). Re-indexing only touches changed files.
Cloud-only OneDrive files are NOT downloaded - they are indexed by file name only.
Optional PDF support:  pip install pypdf
"""
import os
import re
import sqlite3
import threading
import time
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent / "file_index.db"
TEXT_EXT = {".txt", ".md", ".py", ".js", ".html", ".css", ".csv", ".json", ".sql", ".java", ".c", ".cpp", ".vhd", ".v"}
DOC_EXT = {".docx", ".pptx", ".xlsx", ".pdf"}
SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", "appdata", "$recycle.bin", "site-packages", ".idea", ".vscode"}
MAX_BYTES = 15 * 1024 * 1024
MAX_CHARS = 60_000
CLOUD_ONLY = 0x1000 | 0x40000 | 0x400000   # OFFLINE | RECALL_ON_OPEN | RECALL_ON_DATA_ACCESS

_state = {"indexing": False, "count": 0, "last_done": 0.0}
_stop_flag = threading.Event()


def _roots():
    home = Path.home()
    cands = [home / "Documents", home / "Desktop", home / "Downloads", home / "OneDrive" / "Documents",
             home / "OneDrive" / "Desktop", home / "OneDrive"]
    seen, out = set(), []
    for c in cands:
        try:
            rc = c.resolve()
        except Exception:
            continue
        if c.exists() and rc not in seen:
            seen.add(rc)
            out.append(c)
    # skip a root that lives inside another root (OneDrive/Documents inside OneDrive)
    return [r for r in out if not any(o != r and o in r.parents for o in out)]


def _connect():
    con = sqlite3.connect(str(DB_PATH), timeout=30)
    con.execute("CREATE TABLE IF NOT EXISTS meta(path TEXT PRIMARY KEY, mtime REAL)")
    con.execute("CREATE VIRTUAL TABLE IF NOT EXISTS docs USING fts5(path UNINDEXED, name, content, tokenize='porter unicode61')")
    return con


def _extract(path: Path) -> str:
    ext = path.suffix.lower()
    try:
        if ext in TEXT_EXT:
            return path.read_text(encoding="utf-8", errors="ignore")[:MAX_CHARS]
        if ext == ".docx":
            from docx import Document
            d = Document(str(path))
            parts = [p.text for p in d.paragraphs if p.text.strip()]
            for t in d.tables:
                for row in t.rows:
                    parts.append(" ".join(c.text for c in row.cells))
            return "\n".join(parts)[:MAX_CHARS]
        if ext == ".pptx":
            from pptx import Presentation
            parts = []
            for slide in Presentation(str(path)).slides:
                for sh in slide.shapes:
                    if sh.has_text_frame and sh.text_frame.text.strip():
                        parts.append(sh.text_frame.text)
            return "\n".join(parts)[:MAX_CHARS]
        if ext == ".xlsx":
            import openpyxl
            wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
            parts, n = [], 0
            for ws in wb.worksheets[:5]:
                for row in ws.iter_rows(values_only=True):
                    parts.append(" ".join(str(c) for c in row if c is not None))
                    n += 1
                    if n > 3000:
                        break
            return "\n".join(parts)[:MAX_CHARS]
        if ext == ".pdf":
            from pypdf import PdfReader
            r = PdfReader(str(path))
            return "\n".join((pg.extract_text() or "") for pg in r.pages[:40])[:MAX_CHARS]
    except Exception:
        return ""
    return ""


def _is_cloud_only(path: Path) -> bool:
    try:
        return bool(getattr(os.stat(path), "st_file_attributes", 0) & CLOUD_ONLY)
    except Exception:
        return False


def index_files(roots=None, throttle=0.01):
    """One indexing pass (incremental). Safe to call repeatedly."""
    if _state["indexing"]:
        return
    _state["indexing"] = True
    try:
        con = _connect()
        known = dict(con.execute("SELECT path, mtime FROM meta"))
        seen, count = set(), 0
        for root in (roots or _roots()):
            for dirpath, dirnames, filenames in os.walk(root):
                if _stop_flag.is_set():
                    return
                dirnames[:] = [d for d in dirnames if d.lower() not in SKIP_DIRS and not d.startswith(".")]
                for fname in filenames:
                    p = Path(dirpath) / fname
                    ext = p.suffix.lower()
                    if ext not in TEXT_EXT and ext not in DOC_EXT:
                        continue
                    sp = str(p)
                    seen.add(sp)
                    try:
                        st = p.stat()
                    except OSError:
                        continue
                    if st.st_size > MAX_BYTES or known.get(sp) == st.st_mtime:
                        continue
                    content = "" if _is_cloud_only(p) else _extract(p)
                    con.execute("DELETE FROM docs WHERE path=?", (sp,))
                    con.execute("INSERT INTO docs(path, name, content) VALUES(?,?,?)", (sp, p.stem.replace("_", " "), content))
                    con.execute("INSERT OR REPLACE INTO meta(path, mtime) VALUES(?,?)", (sp, st.st_mtime))
                    count += 1
                    if count % 40 == 0:
                        con.commit()
                    time.sleep(throttle)
        for gone in set(known) - seen:
            con.execute("DELETE FROM docs WHERE path=?", (gone,))
            con.execute("DELETE FROM meta WHERE path=?", (gone,))
        con.commit()
        _state["count"] = con.execute("SELECT COUNT(*) FROM meta").fetchone()[0]
        _state["last_done"] = time.time()
        con.close()
    except Exception as e:
        print(f"[FILE INDEX ERROR] {e}")
    finally:
        _state["indexing"] = False


def start_background_index(interval_hours=6):
    def loop():
        time.sleep(40)
        while not _stop_flag.is_set():
            index_files()
            time.sleep(interval_hours * 3600)
    threading.Thread(target=loop, daemon=True).start()


def _fts_query(q: str, joiner: str) -> str:
    stop = {"the", "a", "an", "of", "in", "on", "about", "for", "to", "my", "file", "files", "notes", "note", "document",
            "documents", "docs", "doc", "with", "and", "that", "about", "mentions", "mention", "containing"}
    words = [w for w in re.findall(r"[A-Za-z0-9_]+", q.lower()) if w not in stop and len(w) > 1]
    return f" {joiner} ".join(f'"{w}"' for w in words[:8])


def _search(query: str, limit=5):
    if not DB_PATH.exists():
        return []
    con = _connect()
    try:
        for joiner in ("AND", "OR"):
            fq = _fts_query(query, joiner)
            if not fq:
                return []
            rows = con.execute(
                "SELECT path, name FROM docs WHERE docs MATCH ? ORDER BY bm25(docs, 0.0, 6.0, 1.0) LIMIT ?", (fq, limit)).fetchall()
            if rows:
                return rows
        return []
    finally:
        con.close()


def search_my_files(query: str, open_first: bool = False) -> str:
    """Searches the contents and names of the user's documents (Word, PowerPoint, Excel, PDF, text, code) and returns the best matches. Set open_first=True to also open the top match."""
    if not DB_PATH.exists() or _state["count"] == 0 and _state["indexing"]:
        return "I'm still building my file index for the first time. Try again in a few minutes."
    rows = _search(query)
    if not rows:
        return f"I couldn't find any file about {query}." + (" (The index is still being built.)" if _state["indexing"] else "")
    if open_first:
        try:
            os.startfile(rows[0][0])
        except Exception as e:
            return f"Found {Path(rows[0][0]).name} but couldn't open it: {e}"
        return f"Opened {Path(rows[0][0]).name}."
    lines = [f"{Path(p).name} (in {Path(p).parent.name})" for p, _ in rows]
    return f"Best matches for {query}: " + "; ".join(lines) + f". Say 'open the file about {query}' to open the first one."


def rebuild_file_index() -> str:
    """Re-scans the user's folders so new or changed files become searchable."""
    if _state["indexing"]:
        return "I'm already indexing your files."
    threading.Thread(target=index_files, daemon=True).start()
    return "Updating my file index in the background."


def try_fast_path(prompt: str):
    p = re.sub(r"\s+", " ", prompt.lower().strip().rstrip(".!?,"))
    if re.match(r"^(?:rebuild|update|refresh|re-?index|index)\s+(?:my\s+|the\s+)?(?:file\s+)?(?:index|files)$", p):
        return rebuild_file_index()
    m = re.match(r"^open\s+(?:the\s+|my\s+)?(?:file|document|doc|ppt|presentation|notes?|spreadsheet|pdf)\s+"
                 r"(?:about|on|with|containing|mentioning)\s+(.+)$", p)
    if m:
        return search_my_files(m.group(1), open_first=True)
    m = re.match(r"^(?:search|find|look for|look up)\s+(?:in\s+)?(?:my\s+|all\s+)?(?:files?|notes?|documents?|docs?|presentations?|ppts?)\s+"
                 r"(?:for|about|on|containing|mentioning|with)\s+(.+)$", p) \
        or re.match(r"^find\s+(?:my\s+)?(?:notes?|files?|documents?|docs?|ppts?)\s+(?:about|on|for|containing|mentioning)\s+(.+)$", p) \
        or re.match(r"^which\s+(?:file|document|doc|ppt|notes?)\s+(?:mentions?|has|contains?|talks? about|is about)\s+(.+)$", p)
    if m:
        return search_my_files(m.group(1))
    return None
