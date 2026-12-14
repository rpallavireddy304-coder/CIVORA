import mysql.connector
from config import DB_CONFIG

email = input("Enter the email to make admin: ").strip().lower()
db = mysql.connector.connect(**DB_CONFIG)
cur = db.cursor()
cur.execute("UPDATE users SET role='admin' WHERE email=%s", (email,))
db.commit()
print("Done." if cur.rowcount else "No user found with that email.")
db.close()