import sqlite3

AUDIT_TABLE = "audit_log"


def recent_events(conn: sqlite3.Connection, user_id: int, limit: int = 50):
    query = f"SELECT id, action, created_at FROM {AUDIT_TABLE} WHERE user_id = ? ORDER BY created_at DESC LIMIT ?"
    return conn.execute(query, (user_id, limit)).fetchall()
