from pathlib import Path
import sqlite3

root = Path(__file__).resolve().parents[1]
with sqlite3.connect(root / 'database' / 'agents.db') as db:
    db.executescript((root / 'database' / 'schema.sql').read_text())
    print('SQLite:', db.execute('PRAGMA integrity_check').fetchone()[0])
