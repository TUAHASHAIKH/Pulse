import sqlite3


def get_db():
    return sqlite3.connect("app.db")


def find_user(email):
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT id, name FROM users WHERE email = ?", (email,))
    return cur.fetchone()
