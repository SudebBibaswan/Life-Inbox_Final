"""Database inspection utility for Life Inbox.

Usage:
    python scripts/inspect_db.py             # Show all tables, schema summary, and row counts
    python scripts/inspect_db.py <table_name> # Inspect a specific table with schema and recent records
"""

import sqlite3
import sys
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent.parent / "data" / "life_inbox.db"


def inspect_all(conn: sqlite3.Connection):
    cursor = conn.cursor()
    cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")
    tables = [row[0] for row in cursor.fetchall()]

    print("=" * 70)
    print(f"LIFE INBOX DATABASE OVERVIEW")
    print(f"Database File: {DB_PATH}")
    print(f"Total Tables:  {len(tables)}")
    print("=" * 70)

    for table in tables:
        count = cursor.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
        cursor.execute(f'PRAGMA table_info("{table}")')
        cols = cursor.fetchall()
        col_names = [c[1] for c in cols]
        print(f"\n📂 {table} ({count} rows)")
        print(f"   Columns ({len(cols)}): {', '.join(col_names)}")

    print("\n" + "=" * 70)
    print("Tip: Run `python scripts/inspect_db.py <table_name>` to see sample records.")
    print("=" * 70)


def inspect_table(conn: sqlite3.Connection, table_name: str):
    cursor = conn.cursor()
    cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?", (table_name,))
    if not cursor.fetchone():
        print(f"❌ Table '{table_name}' does not exist in the database.")
        return

    print("=" * 70)
    print(f"TABLE: {table_name}")
    print("=" * 70)

    # Schema info
    cursor.execute(f'PRAGMA table_info("{table_name}")')
    cols = cursor.fetchall()
    print("\nColumns:")
    for col in cols:
        cid, name, col_type, notnull, dflt_value, pk = col
        pk_str = " [PRIMARY KEY]" if pk else ""
        nn_str = " [NOT NULL]" if notnull else ""
        dflt_str = f" [DEFAULT: {dflt_value}]" if dflt_value is not None else ""
        print(f"  - {name:24} {col_type:12}{pk_str}{nn_str}{dflt_str}")

    # Foreign keys
    cursor.execute(f'PRAGMA foreign_key_list("{table_name}")')
    fks = cursor.fetchall()
    if fks:
        print("\nForeign Keys:")
        for fk in fks:
            print(f"  - {fk[3]} -> {fk[2]}({fk[4]})")

    # Indices
    cursor.execute(f'PRAGMA index_list("{table_name}")')
    indices = cursor.fetchall()
    if indices:
        print("\nIndices:")
        for idx in indices:
            uniq = "UNIQUE " if idx[2] else ""
            print(f"  - {uniq}{idx[1]}")

    # Row count & sample
    count = cursor.execute(f'SELECT COUNT(*) FROM "{table_name}"').fetchone()[0]
    print(f"\nTotal Records: {count}")

    if count > 0:
        cursor.execute(f'SELECT * FROM "{table_name}" ORDER BY 1 DESC LIMIT 3')
        rows = cursor.fetchall()
        print(f"\nRecent 3 Records:")
        col_names = [c[1] for c in cols]
        for i, row in enumerate(rows, 1):
            print(f"\n--- Record #{i} ---")
            for col_name, val in zip(col_names, row):
                # Truncate very long values for display
                val_str = str(val)
                if len(val_str) > 90:
                    val_str = val_str[:87] + "..."
                print(f"  {col_name:24}: {val_str}")
    print("\n" + "=" * 70)


def main():
    if not DB_PATH.exists():
        print(f"❌ Database not found at: {DB_PATH}")
        sys.exit(1)

    conn = sqlite3.connect(DB_PATH)
    try:
        if len(sys.argv) > 1:
            inspect_table(conn, sys.argv[1].strip())
        else:
            inspect_all(conn)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
