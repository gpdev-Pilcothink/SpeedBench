"""Process-shared cache for pinned public sources. No generated prompts or answers."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from . import storage_root, control


BLOCK_SIZE = 64 * 1024
CACHE_VERSION = 1


def cache_root():
    return Path(os.environ.get("SPEEDBENCH_CACHE_DIR") or storage_root() / ".speedbench" / "sources")


def cache_path(name, identity):
    version = json.dumps([CACHE_VERSION, identity], sort_keys=True).encode()
    return cache_root() / (name + "-" + hashlib.sha256(version).hexdigest()[:20] + ".sqlite3")


class Store:
    """One SQLite database per original file. Multiple workloads can share its ranges.

    Writers start a transaction BEFORE checking for a cache hit. A second process
    waits for the first to commit or rollback, then checks again. Readers only see
    complete windows. SQLite releases the lock on process exit, including crashes.
    """

    def __init__(self, path):
        self.path = path
        self.db = None
        self.last = None

    def _connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=.25, isolation_level=None)
        try:
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA cache_size=-512")
            db.execute("PRAGMA temp_store=FILE")
            db.execute("BEGIN IMMEDIATE")
        except BaseException:
            db.close()
            raise
        return db

    @contextmanager
    def update(self, name, notify=None):
        waiting = False
        try:
            while True:
                control.checkpoint()
                try:
                    self.db = self._connect()
                    break
                except sqlite3.OperationalError as exc:
                    if "locked" not in str(exc).lower() and "busy" not in str(exc).lower():
                        raise
                    if not waiting and notify:
                        notify(f"Waiting for shared source · {name}")
                    waiting = True
                    time.sleep(.1)
            with self.db:
                self.db.execute("CREATE TABLE IF NOT EXISTS metadata "
                                "(key TEXT PRIMARY KEY, value BLOB NOT NULL) WITHOUT ROWID")
                yield self
                control.checkpoint()
        except sqlite3.Error as exc:
            raise ValueError(f"Cannot use the {name} source cache ({self.path.name}): {exc}. "
                             "Check free space and permissions. Remove a damaged cache with all runs stopped.") from exc
        finally:
            self.close()

    def close(self):
        if self.db is not None:
            self.db.close()
            self.db = None
        self.last = None

    def get(self, key):
        row = self.db.execute("SELECT value FROM metadata WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def put(self, key, value):
        self.db.execute("INSERT OR REPLACE INTO metadata VALUES (?, ?)", (key, value))

    def create_tables(self):
        self.db.execute("CREATE TABLE IF NOT EXISTS blocks "
                        "(pos INTEGER PRIMARY KEY, body BLOB NOT NULL, digest BLOB NOT NULL)")
        self.db.execute("CREATE TABLE IF NOT EXISTS records "
                        "(name TEXT, seq INTEGER, pos INTEGER, length INTEGER, part INTEGER, "
                        "PRIMARY KEY(name, seq)) WITHOUT ROWID")

    def missing(self, offset, size):
        """Find gaps without reading BLOB contents. Intervals never overlap."""
        end = offset + size
        intervals = self.db.execute(
            "SELECT pos, length(body) FROM blocks WHERE pos < ? AND pos + length(body) > ? ORDER BY pos",
            (end, offset))
        # Compute gaps first. The caller will insert blocks in the same transaction.
        gaps = []
        for pos, length in intervals:
            if pos > offset:
                gaps.append((offset, pos - offset))
            offset = max(offset, pos + length)
        if offset < end:
            gaps.append((offset, end - offset))
        return gaps

    def save_bytes(self, pos, data):
        view = memoryview(data)
        for i in range(0, len(data), BLOCK_SIZE):
            block = view[i:i + BLOCK_SIZE]
            self.db.execute("INSERT INTO blocks VALUES (?, ?, ?)",
                            (pos + i, block, hashlib.sha256(block).digest()))

    def chunks(self, pos, size):
        end = pos + size
        if self.last is not None:
            start, data = self.last
            if start <= pos < start + len(data):
                yield data[pos - start:end - start]
                pos = start + len(data)
        if pos >= end:
            return
        cursor = self.db.execute(
            "SELECT pos, body, digest FROM blocks WHERE pos >= "
            "(SELECT max(pos) FROM blocks WHERE pos <= ?) AND pos < ? ORDER BY pos", (pos, end))
        for start, data, digest in cursor:
            if start > pos or pos >= start + len(data) or hashlib.sha256(data).digest() != digest:
                break
            self.last = start, data
            yield data[pos - start:end - start]
            pos = start + len(data)
        if pos < end:
            raise ValueError(f"Missing or corrupt cached source bytes in {self.path.name}. "
                             "Stop active runs and remove this cache file to download it again.")

    def begin_index(self):
        self.db.execute("CREATE TEMP TABLE seen (digest BLOB PRIMARY KEY) WITHOUT ROWID")

    def add_record(self, name, seq, pos, size, part, encoded):
        fingerprint = hashlib.sha256(encoded).digest()
        if not self.db.execute("INSERT OR IGNORE INTO seen VALUES (?)", (fingerprint,)).rowcount:
            return False
        self.db.execute("INSERT INTO records VALUES (?, ?, ?, ?, ?)", (name, seq, pos, size, part))
        return True

    def record(self, name, index):
        # Open lazily on the consuming thread. Collection may have used another
        # thread. No read transaction or writer lock spans an inference request.
        if self.db is None:
            self.db = sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=30,
                                      isolation_level=None)
            self.db.execute("PRAGMA trusted_schema=OFF")
            self.db.execute("PRAGMA cache_size=-256")
        item = self.db.execute("SELECT pos, length, part FROM records WHERE name=? AND seq=?",
                               (name, index)).fetchone()
        if item is None:
            raise ValueError(f"Incomplete record index in {self.path.name}")
        return item


def cached_page(key, load, validate):
    """Store a small public question page only after checking all rows and labels."""
    with Store(cache_path("questions", key)).update("fixed checks") as store:
        data = store.get("page")
        if data is not None:
            try:
                return validate(data)
            except (IndexError, KeyError, TypeError, ValueError):
                pass
        data = load()
        parsed = validate(data)
        store.put("page", data)
        return parsed
