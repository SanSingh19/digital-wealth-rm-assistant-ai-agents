"""Confirm the shared database matches what db.py assumes. Read-only."""

import os
import sqlite3

DB = os.environ["WEALTH_MCP_SQLITE_PATH"]
conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)

for table in ("clients", "client_preferences"):
    cols = [row[1] for row in conn.execute(f"PRAGMA table_info({table})")]
    print(f"{table} -> {cols}")

print("\nrows in client_preferences:")
for row in conn.execute(
    "SELECT client_id, typeof(client_id), security_type, bandwidth_min, bandwidth_max "
    "FROM client_preferences ORDER BY client_id, security_type"
):
    print(row)

conn.close()
