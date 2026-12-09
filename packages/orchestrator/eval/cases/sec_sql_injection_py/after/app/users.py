import sqlite3


def get_db():
    return sqlite3.connect("app.db")


def find_user(email):
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT id, name FROM users WHERE email = ?", (email,))
    return cur.fetchone()


def search_users(name_fragment):
    conn = get_db()
    cur = conn.cursor()
    query = f"SELECT id, name FROM users WHERE name LIKE '%{name_fragment}%'"
    cur.execute(query)
    return cur.fetchall()
