def find_by_status(cur, status):
    cur.execute("SELECT id FROM jobs WHERE status = '" + status + "'")
    return cur.fetchall()
