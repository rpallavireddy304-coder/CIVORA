import mysql.connector
from config import DB_CONFIG

# Connect to the MySQL server WITHOUT choosing a database yet
cfg = {k: v for k, v in DB_CONFIG.items() if k != "database"}
db = mysql.connector.connect(**cfg)
cur = db.cursor()

statements = [
    "CREATE DATABASE civora_db",
    "USE civora_db",

    """CREATE TABLE users (
        user_id INT AUTO_INCREMENT PRIMARY KEY,
        name VARCHAR(100) NOT NULL,
        email VARCHAR(120) NOT NULL UNIQUE,
        password_hash VARCHAR(255) NOT NULL,
        role ENUM('resident','admin') NOT NULL DEFAULT 'resident'
    )""",

    """CREATE TABLE suggestions (
        suggestion_id INT AUTO_INCREMENT PRIMARY KEY,
        user_id INT NOT NULL,
        title VARCHAR(150) NOT NULL,
        description TEXT NOT NULL,
        category VARCHAR(50) NOT NULL,
        danger_level TINYINT NOT NULL DEFAULT 1,
        status ENUM('Open','In Progress','Resolved','Reopened') NOT NULL DEFAULT 'Open',
        location VARCHAR(200) NOT NULL,
        photo VARCHAR(255),
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
        updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
        FOREIGN KEY (user_id) REFERENCES users(user_id)
    )""",

    """CREATE TABLE votes (
        vote_id INT AUTO_INCREMENT PRIMARY KEY,
        user_id INT NOT NULL,
        suggestion_id INT NOT NULL,
        UNIQUE (user_id, suggestion_id),
        FOREIGN KEY (user_id) REFERENCES users(user_id),
        FOREIGN KEY (suggestion_id) REFERENCES suggestions(suggestion_id)
    )""",

    """CREATE TABLE resolution_feedback (
        feedback_id INT AUTO_INCREMENT PRIMARY KEY,
        suggestion_id INT NOT NULL,
        user_id INT NOT NULL,
        response ENUM('Fixed','Still not fixed') NOT NULL,
        comment VARCHAR(300),
        UNIQUE (user_id, suggestion_id),
        FOREIGN KEY (suggestion_id) REFERENCES suggestions(suggestion_id),
        FOREIGN KEY (user_id) REFERENCES users(user_id)
    )""",

    """CREATE TABLE status_updates (
        update_id INT AUTO_INCREMENT PRIMARY KEY,
        suggestion_id INT NOT NULL,
        admin_id INT NOT NULL,
        old_status VARCHAR(20) NOT NULL,
        new_status VARCHAR(20) NOT NULL,
        updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (suggestion_id) REFERENCES suggestions(suggestion_id),
        FOREIGN KEY (admin_id) REFERENCES users(user_id)
    )""",

    """CREATE TABLE notifications (
        notification_id INT AUTO_INCREMENT PRIMARY KEY,
        user_id INT NOT NULL,
        suggestion_id INT NOT NULL,
        message VARCHAR(255) NOT NULL,
        is_read BOOLEAN NOT NULL DEFAULT FALSE,
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (user_id) REFERENCES users(user_id),
        FOREIGN KEY (suggestion_id) REFERENCES suggestions(suggestion_id)
    )""",
]

for s in statements:
    cur.execute(s)
    print("OK:", s.strip().split("\n")[0][:50])

cur.execute("SHOW TABLES")
print("\nTables created:", [t[0] for t in cur.fetchall()])
db.commit()
db.close()