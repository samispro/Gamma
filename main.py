import sqlite3

conn = sqlite3.connect("example.db")
conn.row_factory = sqlite3.Row

with conn:
	cursor = conn.cursor()
	cursor.execute("PRAGMA table_info(test)")

conn.close()
