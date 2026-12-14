    """Exercise meetings_store against a throwaway database. No server, no Google."""

    import sqlite3
    import tempfile
    from pathlib import Path

    from wealth_mcp import meetings_store

    path = Path(tempfile.mkdtemp()) / "store.db"
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE clients (
            id INTEGER PRIMARY KEY, client_code TEXT, rm_id TEXT, name TEXT, email TEXT
        );
        INSERT INTO clients VALUES (1, 'AB345678', '1001', 'Arjun Mehta', 'a@demo.com');

        CREATE TABLE relationship_manager (
            id INTEGER PRIMARY KEY, rm_code TEXT, name TEXT, email TEXT
        );
        INSERT INTO relationship_manager VALUES (1001, 'RM001', 'John Smith', 'j@demo.com');

        CREATE TABLE meetings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            rm_id INTEGER, client_id TEXT, title TEXT, location TEXT, platform TEXT,
            date TEXT, time TEXT, duration_minutes INTEGER, status TEXT,
            provider TEXT, provider_status TEXT, external_meeting_id TEXT,
            join_url TEXT, provider_error TEXT, notes TEXT,
            cancelled_at TEXT, cancelled_by TEXT, cancellation_reason TEXT,
            created_at TEXT, updated_at TEXT
        );
        """
    )

    client = meetings_store.find_client(conn, "AB345678")
    print("client       :", client)
    print("rm           :", meetings_store.find_rm(conn, 1001))

    meeting_id = meetings_store.insert_meeting(
        conn,
        rm_id=1001,
        client_id=client.id,
        title="Client meeting",
        location="Zoom Meet",
        platform="Video Call",
        meeting_date="2026-12-10",
        meeting_time="10:00",
        duration_minutes=30,
        notes=None,
    )
    print("inserted id  :", meeting_id)
    print("clash same   :", meetings_store.client_has_meeting(conn, 1, "2026-12-10", "10:00"))
    print("clash other  :", meetings_store.client_has_meeting(conn, 1, "2026-12-10", "11:00"))

    meetings_store.mark_confirmed(
        conn, meeting_id, external_meeting_id="evt-1", join_url="https://meet.google.com/x"
    )
    row = conn.execute("SELECT * FROM meetings WHERE id = ?", (meeting_id,)).fetchone()
    print("confirmed    :", row["provider"], row["provider_status"], row["join_url"])

    conn.close()
