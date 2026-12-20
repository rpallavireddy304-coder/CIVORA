import os
import uuid
import hmac
import re
import secrets
import smtplib
import time
from email.message import EmailMessage
from functools import wraps

from flask import (
    Flask, render_template, request, redirect,
    url_for, session, flash, abort
)
from werkzeug.security import generate_password_hash, check_password_hash
import mysql.connector
import cloudinary
import cloudinary.uploader

try:
    from config import (
        DB_CONFIG, SECRET_KEY, ADMIN_INVITE_CODE,
        EMAIL_ADDRESS, EMAIL_APP_PASSWORD
    )

except ModuleNotFoundError as e:
    if e.name != "config":
        raise

    DB_CONFIG = {
        "host": os.environ["DB_HOST"],
        "user": os.environ["DB_USER"],
        "password": os.environ["DB_PASSWORD"],
        "database": os.environ["DB_NAME"],
        "port": int(os.environ.get("DB_PORT", "4000")),
        "ssl_ca": os.path.join(os.path.dirname(__file__), "tidb-ca.pem"),
        "ssl_verify_cert": True,
        "ssl_verify_identity": True
    }

    SECRET_KEY = os.environ["SECRET_KEY"]
    ADMIN_INVITE_CODE = os.environ.get("ADMIN_INVITE_CODE", "")
    EMAIL_ADDRESS = os.environ.get("EMAIL_ADDRESS", "")
    EMAIL_APP_PASSWORD = os.environ.get("EMAIL_APP_PASSWORD", "")

from services.duplicate_detection import find_similar
from services.priority_ranking import (
    priority_score, priority_label, is_overdue, OVERDUE_DAYS
)
from services.ui import (
    icon, timeago, fmt_minutes, CATEGORY_META, STATUS_LABEL
)


app = Flask(__name__)
app.secret_key = SECRET_KEY

# ---------- Cloudinary Configuration ----------

cloudinary.config(
    cloudinary_url=os.environ.get("CLOUDINARY_URL"),
    secure=True
)


# ---------- Settings ----------

app.config["UPLOAD_FOLDER"] = os.path.join(
    app.root_path, "static", "uploads"
)
app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 * 1024

os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)

ALLOWED_EXT = {"png", "jpg", "jpeg", "gif"}

CATEGORIES = list(CATEGORY_META)
DEPARTMENT_MAP = {
    "Roads & Transport":
        "BBMP – Engineering Department",

    "Sanitation & Cleanliness":
        "BBMP – Solid Waste Management Department",

    "Street Lights":
        "BBMP – Electrical Department",

    "Water Supply":
        "BWSSB – Water Supply Department",

    "Public Safety":
        "Manual Review – Relevant Safety Authority",

    "Construction & Buildings":
        "BBMP – Town Planning Department",

    "BBMP / Civic Services":
        "Manual Review – Relevant BBMP Department",

    "Others":
        "Manual Review – Relevant Authority",
}

TILES = [
    "Roads & Transport",
    "Sanitation & Cleanliness",
    "Street Lights",
    "Water Supply",
    "Public Safety",
    "Construction & Buildings",
    "BBMP / Civic Services",
    "Others"
]

STATUSES = ["Open", "In Progress", "Resolved", "Reopened"]

app.jinja_env.globals.update(
    DANGER={1: "Low", 2: "Medium", 3: "High"},
    icon=icon,
    CATEGORY_META=CATEGORY_META,
    STATUS_LABEL=STATUS_LABEL,
    TILES=TILES,
    STATUSES=STATUSES,
)

app.jinja_env.filters["timeago"] = timeago

PENDING = {}


# ---------- Helpers ----------

def get_db():
    """Open a new connection to MySQL."""
    return mysql.connector.connect(**DB_CONFIG)


def login_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if "user_id" not in session:
            flash("Please log in first.")
            return redirect(url_for("login"))

        return f(*args, **kwargs)

    return wrapper


def admin_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if "user_id" not in session:
            flash("Please log in first.")
            return redirect(url_for("login"))

        if session.get("role") != "admin":
            abort(403)

        return f(*args, **kwargs)

    return wrapper


def resident_required(f):
    """Allow only resident accounts to perform citizen actions."""
    @wraps(f)
    def wrapper(*args, **kwargs):
        if "user_id" not in session:
            flash("Please log in first.")
            return redirect(url_for("login"))

        if session.get("role") != "resident":
            flash("This feature is available only to resident accounts.")

            if session.get("role") == "admin":
                return redirect(url_for("admin_dashboard"))

            return redirect(url_for("home"))

        return f(*args, **kwargs)

    return wrapper


@app.context_processor
def inject_unread():
    """Number shown on the notification bell."""
    unread = 0

    if "user_id" in session:
        db = None
        cur = None

        try:
            db = get_db()
            cur = db.cursor()

            cur.execute(
                """SELECT COUNT(*) FROM notifications
                   WHERE user_id = %s AND is_read = FALSE""",
                (session["user_id"],)
            )

            unread = cur.fetchone()[0]

        except Exception:
            unread = 0

        finally:
            if cur:
                cur.close()
            if db:
                db.close()

    return {"unread": unread}


def password_problems(pw):
    problems = []

    if len(pw) < 8:
        problems.append("at least 8 characters")

    if not re.search(r"[A-Z]", pw):
        problems.append("an uppercase letter")

    if not re.search(r"[a-z]", pw):
        problems.append("a lowercase letter")

    if not re.search(r"[0-9]", pw):
        problems.append("a number")

    if not re.search(r"[^A-Za-z0-9]", pw):
        problems.append("a special character")

    return problems


def send_otp_email(to_email, otp):
    if not EMAIL_ADDRESS or not EMAIL_APP_PASSWORD:
        print(f"[DEV MODE] OTP for {to_email}: {otp}")
        return True

    try:
        msg = EmailMessage()
        msg["Subject"] = "Your CIVORA verification code"
        msg["From"] = EMAIL_ADDRESS
        msg["To"] = to_email

        msg.set_content(
            f"Your CIVORA verification code is {otp}. "
            "It expires in 10 minutes."
        )

        with smtplib.SMTP("smtp.gmail.com", 587, timeout=15) as server:
            server.starttls()
            server.login(EMAIL_ADDRESS, EMAIL_APP_PASSWORD)
            server.send_message(msg)

        return True

    except Exception as e:
        print("Email error:", e)
        return False


# ---------- Suggestion Query ----------

SUGGESTION_QUERY = """
    SELECT s.*, u.name AS author,

           (SELECT COUNT(*) FROM votes v
            WHERE v.suggestion_id = s.suggestion_id) AS votes,

           (SELECT COUNT(*) FROM votes v
            WHERE v.suggestion_id = s.suggestion_id
            AND v.user_id = %s) AS voted,

           (SELECT COUNT(*) FROM resolution_feedback f
            WHERE f.suggestion_id = s.suggestion_id
            AND f.response = 'Fixed') AS fixed_n,

           (SELECT COUNT(*) FROM resolution_feedback f
            WHERE f.suggestion_id = s.suggestion_id
            AND f.response = 'Still not fixed') AS notfixed_n,

           (SELECT f.response FROM resolution_feedback f
            WHERE f.suggestion_id = s.suggestion_id
            AND f.user_id = %s LIMIT 1) AS my_feedback

    FROM suggestions s
    JOIN users u ON u.user_id = s.user_id
"""


def add_priority(row):
    row["overdue"] = is_overdue(
        row["status"],
        row["updated_at"]
    )

    row["priority"] = priority_score(
        row["votes"],
        row["danger_level"],
        row["overdue"]
    )

    row["priority_label"] = priority_label(row["priority"])

    return row


def fetch_suggestions(
    cur,
    uid,
    where="",
    params=(),
    order="s.created_at DESC",
    limit=None
):
    sql = SUGGESTION_QUERY

    if where:
        sql += " WHERE " + where

    sql += " ORDER BY " + order

    if limit:
        sql += f" LIMIT {int(limit)}"

    cur.execute(sql, (uid, uid) + tuple(params))

    return [add_priority(r) for r in cur.fetchall()]


def rank(rows):
    """Unresolved first, then highest priority first."""
    return sorted(
        rows,
        key=lambda r: (
            r["status"] == "Resolved",
            -r["priority"]
        )
    )


# ---------- Errors ----------

@app.errorhandler(400)
@app.errorhandler(403)
@app.errorhandler(404)
@app.errorhandler(413)
def error_page(e):
    messages = {
        400: "That request was not valid.",
        403: "You do not have permission to open this page.",
        404: "We could not find that page.",
        413: "That photo is too large. The limit is 2 MB."
    }

    return render_template(
        "error.html",
        code=e.code,
        message=messages.get(e.code, "Something went wrong.")
    ), e.code


# ---------- Authentication ----------

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form["email"].strip().lower()
        password = request.form["password"]

        login_as = request.form.get("login_as", "resident")

        db = get_db()
        cur = db.cursor(dictionary=True)

        try:
            cur.execute(
                "SELECT * FROM users WHERE email = %s",
                (email,)
            )
            user = cur.fetchone()
        finally:
            cur.close()
            db.close()

        if user and check_password_hash(user["password_hash"], password):
            if login_as == "admin" and user["role"] != "admin":
                flash(
                    "This account does not have admin access. "
                    "Log in as a resident instead."
                )
                return render_template("login.html")

            if login_as == "resident" and user["role"] != "resident":
                flash("Please log in using the admin option.")
                return render_template("login.html")

            session.clear()
            session["user_id"] = user["user_id"]
            session["name"] = user["name"]
            session["role"] = user["role"]

            if login_as == "admin":
                return redirect(url_for("admin_dashboard"))

            return redirect(url_for("home"))

        flash("Wrong email or password.")

    return render_template("login.html")


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        name = request.form["name"].strip()
        email = request.form["email"].strip().lower()
        password = request.form["password"]

        account_type = request.form.get("account_type", "resident")

        if not name or not email:
            flash("Please fill in your name and email.")
            return render_template("register.html")

        problems = password_problems(password)

        if problems:
            flash("Password needs " + ", ".join(problems) + ".")
            return render_template("register.html")

        role = "resident"

        if account_type == "admin":
            code = request.form.get("admin_code", "")

            if not hmac.compare_digest(
                code.encode(),
                ADMIN_INVITE_CODE.encode()
            ):
                flash("Wrong admin invite code.")
                return render_template("register.html")

            role = "admin"

        db = get_db()
        cur = db.cursor()

        try:
            cur.execute(
                "SELECT user_id FROM users WHERE email = %s",
                (email,)
            )
            exists = cur.fetchone()
        finally:
            cur.close()
            db.close()

        if exists:
            flash("That email is already registered.")
            return render_template("register.html")

        # Generate a six-digit demo OTP
        otp = f"{secrets.randbelow(1000000):06d}"
        token = secrets.token_hex(16)

        PENDING[token] = {
            "name": name,
            "email": email,
            "role": role,
            "pw_hash": generate_password_hash(password),
            "otp": otp,
            "expires": time.time() + 600,
            "tries": 0,
        }

        session["pending_token"] = token

        return redirect(url_for("verify_otp"))

    return render_template("register.html")


@app.route("/verify-otp", methods=["GET", "POST"])
def verify_otp():
    token = session.get("pending_token")
    p = PENDING.get(token)

    if not p:
        flash("Please register first.")
        return redirect(url_for("register"))

    if time.time() > p["expires"]:
        PENDING.pop(token, None)
        session.pop("pending_token", None)

        flash("That code expired. Please register again.")
        return redirect(url_for("register"))

    if request.method == "POST":
        code = request.form.get("otp", "").strip()

        if hmac.compare_digest(code.encode(), p["otp"].encode()):
            db = get_db()
            cur = db.cursor()

            try:
                cur.execute(
                    """INSERT INTO users
                       (name, email, password_hash, role)
                       VALUES (%s, %s, %s, %s)""",
                    (
                        p["name"],
                        p["email"],
                        p["pw_hash"],
                        p["role"]
                    )
                )

                db.commit()

            except mysql.connector.IntegrityError:
                db.rollback()
                flash("That email is already registered.")
                return redirect(url_for("login"))

            finally:
                cur.close()
                db.close()

            PENDING.pop(token, None)
            session.pop("pending_token", None)

            flash("Demo verification successful! Please log in.")
            return redirect(url_for("login"))

        p["tries"] += 1

        if p["tries"] >= 5:
            PENDING.pop(token, None)
            session.pop("pending_token", None)

            flash("Too many wrong codes. Please register again.")
            return redirect(url_for("register"))

        flash("Wrong code. Try again.")

    # Display the demo OTP on the verification page
    return render_template(
        "verify_otp.html",
        email=p["email"],
        dev_otp=p["otp"]
    )


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


# ---------- Public Pages ----------

@app.route("/")
@app.route("/home")
def home():
    uid = session.get("user_id", 0)

    db = get_db()
    cur = db.cursor(dictionary=True)

    cur.execute("""
        SELECT COUNT(*) AS total,
               SUM(status IN ('Open','Reopened')) AS pending,
               SUM(status = 'In Progress') AS in_progress,
               SUM(status = 'Resolved') AS resolved
        FROM suggestions
    """)

    stats = {
        k: int(v or 0)
        for k, v in cur.fetchone().items()
    }

    recent = fetch_suggestions(cur, uid, limit=3)

    cur.close()
    db.close()

    return render_template(
        "home.html",
        stats=stats,
        recent=recent
    )


@app.route("/suggestions")
def suggestions():
    uid = session.get("user_id", 0)
    category = request.args.get("category", "")

    where, params = (
        ("s.category = %s", (category,))
        if category in CATEGORIES
        else ("", ())
    )

    db = get_db()
    cur = db.cursor(dictionary=True)

    rows = rank(fetch_suggestions(cur, uid, where, params))

    cur.close()
    db.close()

    return render_template(
        "suggestions.html",
        suggestions=rows,
        category=category,
        title="Community Feed"
    )


@app.route("/my-posts")
@login_required
def my_posts():
    uid = session["user_id"]

    db = get_db()
    cur = db.cursor(dictionary=True)

    rows = rank(
        fetch_suggestions(
            cur,
            uid,
            "s.user_id = %s",
            (uid,)
        )
    )

    cur.close()
    db.close()

    return render_template(
        "suggestions.html",
        suggestions=rows,
        category="",
        title="My Posts",
        show_delete=True
    )


@app.route("/suggestion/<int:sid>/delete", methods=["POST"])
@login_required
def delete_suggestion(sid):
    uid = session["user_id"]

    db = get_db()
    cur = db.cursor(dictionary=True)

    photo_name = None

    try:
        cur.execute("""
            SELECT photo
            FROM suggestions
            WHERE suggestion_id = %s AND user_id = %s
            FOR UPDATE
        """, (sid, uid))

        post = cur.fetchone()

        if not post:
            abort(404)

        photo_name = post["photo"]

        cur.execute(
            "DELETE FROM votes WHERE suggestion_id = %s",
            (sid,)
        )

        cur.execute(
            "DELETE FROM resolution_feedback WHERE suggestion_id = %s",
            (sid,)
        )

        cur.execute(
            "DELETE FROM notifications WHERE suggestion_id = %s",
            (sid,)
        )

        cur.execute(
            "DELETE FROM status_updates WHERE suggestion_id = %s",
            (sid,)
        )

        cur.execute("""
            DELETE FROM suggestions
            WHERE suggestion_id = %s AND user_id = %s
        """, (sid, uid))

        if cur.rowcount != 1:
            raise RuntimeError("Suggestion deletion failed.")

        db.commit()

    except Exception:
        db.rollback()
        raise

    finally:
        cur.close()
        db.close()

    if photo_name:
        safe_name = os.path.basename(photo_name)

        if safe_name == photo_name:
            photo_path = os.path.join(
                app.config["UPLOAD_FOLDER"],
                safe_name
            )

            try:
                if os.path.isfile(photo_path):
                    os.remove(photo_path)

            except OSError:
                app.logger.exception(
                    "Could not remove suggestion photo."
                )

    flash("Your post has been deleted successfully.")

    return redirect(url_for("my_posts"))


@app.route("/suggestion/<int:sid>")
def suggestion_details(sid):
    uid = session.get("user_id", 0)

    db = get_db()
    cur = db.cursor(dictionary=True)

    rows = fetch_suggestions(
        cur,
        uid,
        "s.suggestion_id = %s",
        (sid,)
    )

    if not rows:
        cur.close()
        db.close()
        abort(404)

    cur.execute("""
        SELECT su.old_status, su.new_status,
               su.updated_at, u.name AS admin
        FROM status_updates su
        JOIN users u ON u.user_id = su.admin_id
        WHERE su.suggestion_id = %s
        ORDER BY su.updated_at
    """, (sid,))

    history = cur.fetchall()

    cur.close()
    db.close()

    return render_template(
        "suggestion_details.html",
        s=rows[0],
        history=history
    )


@app.route("/about")
def about():
    return render_template("about.html")


@app.route("/accountability")
def accountability():
    db = get_db()
    cur = db.cursor(dictionary=True)

    cur.execute("""
        SELECT COUNT(*) AS total,
               SUM(status = 'Resolved') AS resolved
        FROM suggestions
    """)

    t = cur.fetchone()

    total = int(t["total"] or 0)
    resolved = int(t["resolved"] or 0)

    cur.execute("""
        SELECT AVG(
            TIMESTAMPDIFF(
                MINUTE,
                s.created_at,
                f.first_change
            )
        ) AS avg_min
        FROM suggestions s
        JOIN (
            SELECT suggestion_id,
                   MIN(updated_at) AS first_change
            FROM status_updates
            GROUP BY suggestion_id
        ) f ON f.suggestion_id = s.suggestion_id
    """)

    avg_min = cur.fetchone()["avg_min"]

    cur.execute("""
        SELECT COUNT(*) AS n
        FROM suggestions
        WHERE status IN ('Open','Reopened')
        AND updated_at <= NOW() - INTERVAL %s DAY
    """, (OVERDUE_DAYS,))

    overdue = int(cur.fetchone()["n"])

    cur.execute("""
        SELECT COUNT(*) AS n
        FROM suggestions s
        WHERE s.status = 'Resolved'
        AND (
            SELECT COUNT(*)
            FROM resolution_feedback f
            WHERE f.suggestion_id = s.suggestion_id
            AND f.response = 'Still not fixed'
        ) > (
            SELECT COUNT(*)
            FROM resolution_feedback f
            WHERE f.suggestion_id = s.suggestion_id
            AND f.response = 'Fixed'
        )
    """)

    disputed = int(cur.fetchone()["n"])

    cur.execute("""
        SELECT category,
               COUNT(*) AS total,
               SUM(status = 'Resolved') AS resolved,
               SUM(status IN ('Open','Reopened')) AS pending
        FROM suggestions
        GROUP BY category
        ORDER BY total DESC
    """)

    cats = [
        {
            "category": r["category"],
            "total": int(r["total"]),
            "resolved": int(r["resolved"] or 0),
            "pending": int(r["pending"] or 0)
        }
        for r in cur.fetchall()
    ]

    cur.close()
    db.close()

    pct = round(100 * resolved / total) if total else 0

    return render_template(
        "accountability.html",
        total=total,
        resolved=resolved,
        pct=pct,
        avg_reply=fmt_minutes(avg_min),
        overdue=overdue,
        disputed=disputed,
        cats=cats,
        overdue_days=OVERDUE_DAYS
    )


# ---------- Resident Pages ----------

@app.route("/track")
@login_required
def track():
    uid = session["user_id"]

    db = get_db()
    cur = db.cursor(dictionary=True)

    rows = fetch_suggestions(
        cur,
        uid,
        "s.user_id = %s",
        (uid,)
    )

    cur.close()
    db.close()

    return render_template(
        "suggestions.html",
        suggestions=rows,
        category="",
        title="Track Issues"
    )


@app.route("/notifications")
@login_required
def notifications():
    db = get_db()
    cur = db.cursor(dictionary=True)

    cur.execute("""
        SELECT n.*, s.title
        FROM notifications n
        JOIN suggestions s ON s.suggestion_id = n.suggestion_id
        WHERE n.user_id = %s
        ORDER BY n.created_at DESC
        LIMIT 50
    """, (session["user_id"],))

    notes = cur.fetchall()

    cur.execute(
        "UPDATE notifications SET is_read = TRUE WHERE user_id = %s",
        (session["user_id"],)
    )

    db.commit()
    cur.close()
    db.close()

    return render_template(
        "notifications.html",
        notes=notes
    )


# ---------- Submit Suggestion ----------

@app.route("/submit", methods=["GET", "POST"])
@resident_required
def submit():
    if request.method == "POST":
        title = request.form["title"].strip()
        description = request.form["description"].strip()
        category = request.form["category"]
        department = DEPARTMENT_MAP.get(
              category,
               "General Civic Services Department"
        )
        danger = request.form["danger_level"]
        location = request.form["location"].strip()

        # ---------- Read map coordinates ----------

        latitude_raw = request.form.get("latitude", "").strip()
        longitude_raw = request.form.get("longitude", "").strip()

        latitude = None
        longitude = None

        # Both coordinates must be supplied together.
        if bool(latitude_raw) != bool(longitude_raw):
            flash("Please select a complete map location.")

            return render_template(
                "submit_suggestion.html",
                categories=CATEGORIES,
                form=request.form
            )

        # Validate coordinates before saving.
        if latitude_raw and longitude_raw:
            try:
                latitude = float(latitude_raw)
                longitude = float(longitude_raw)

                if not (-90 <= latitude <= 90):
                    raise ValueError

                if not (-180 <= longitude <= 180):
                    raise ValueError

            except (ValueError, TypeError):
                flash("The selected map coordinates are invalid.")

                return render_template(
                    "submit_suggestion.html",
                    categories=CATEGORIES,
                    form=request.form
                )

        # ---------- Form validation ----------

        if (
            not title
            or not description
            or not location
            or category not in CATEGORIES
            or danger not in ("1", "2", "3")
        ):
            flash("Please fill all fields correctly.")

            return render_template(
                "submit_suggestion.html",
                categories=CATEGORIES,
                form=request.form
            )

        # ---------- Duplicate check ----------

        if request.form.get("confirm") != "1":
            db = get_db()
            cur = db.cursor(dictionary=True)

            similar = find_similar(
                cur,
                title,
                description,
                category,
                location
            )

            cur.close()
            db.close()

            if similar:
                return render_template(
                    "submit_suggestion.html",
                    categories=CATEGORIES,
                    form=request.form,
                    similar=similar
                )

        # ---------- Cloudinary Photo Upload ----------

        photo_name = None
        file = request.files.get("photo")

        if file and file.filename:
            ext = (
                file.filename.rsplit(".", 1)[-1].lower()
                if "." in file.filename
                else ""
            )

            if ext not in ALLOWED_EXT:
                flash("Only png, jpg, jpeg or gif images are allowed.")

                return render_template(
                    "submit_suggestion.html",
                    categories=CATEGORIES,
                    form=request.form
                )

            try:
                result = cloudinary.uploader.upload(
                    file,
                    folder="civora",
                    resource_type="image"
                )

                photo_name = result["secure_url"]

            except Exception:
                app.logger.exception("Cloudinary photo upload failed.")

                flash("Photo upload failed. Please try again.")

                return render_template(
                    "submit_suggestion.html",
                    categories=CATEGORIES,
                    form=request.form
                )

        # ---------- Save the suggestion in MySQL ----------

        db = get_db()
        cur = db.cursor()

        try:
            cur.execute(
                """INSERT INTO suggestions
                   (user_id, title, description, category,department,
                    danger_level, location, photo, latitude, longitude)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s,%s)""",
                (
                    session["user_id"],
                    title,
                    description,
                    category,
                    department,
                    int(danger),
                    location,
                    photo_name,
                    latitude,
                    longitude
                )
            )

            db.commit()

        except Exception:
            db.rollback()

            if photo_name:
                photo_path = os.path.join(
                    app.config["UPLOAD_FOLDER"],
                    photo_name
                )

                if os.path.isfile(photo_path):
                    os.remove(photo_path)

            raise

        finally:
            cur.close()
            db.close()

        flash(
            f"Issue submitted successfully! "
            f"Your complaint has been forwarded to the {department}."
        )

        return redirect(url_for("suggestions"))

    return render_template(
        "submit_suggestion.html",
        categories=CATEGORIES
    )


# ---------- Voting ----------

@app.route("/vote/<int:sid>", methods=["POST"])
@login_required
def vote(sid):

    # Admin accounts cannot vote.
    if session.get("role") != "resident":
        flash(
            "Admins cannot vote on community issues. "
            "Only residents can vote."
        )

        return redirect(
            request.referrer or url_for("suggestions")
        )

    db = get_db()
    cur = db.cursor()

    try:
        cur.execute(
            "SELECT suggestion_id FROM suggestions WHERE suggestion_id = %s",
            (sid,)
        )

        if not cur.fetchone():
            abort(404)

        cur.execute(
            """INSERT INTO votes (user_id, suggestion_id)
               VALUES (%s, %s)""",
            (session["user_id"], sid)
        )

        db.commit()
        flash("Vote added!")

    except mysql.connector.IntegrityError:
        db.rollback()
        flash("You have already voted on this issue.")

    finally:
        cur.close()
        db.close()

    if request.form.get("go") == "list":
        return redirect(url_for("suggestions"))

    return redirect(
        request.referrer or url_for("suggestions")
    )


# ---------- Resolution Feedback ----------

@app.route("/feedback/<int:sid>", methods=["POST"])
@resident_required
def feedback(sid):
    response = request.form.get("response")
    comment = request.form.get("comment", "").strip()[:300]

    if response not in ("Fixed", "Still not fixed"):
        abort(400)

    db = get_db()
    cur = db.cursor()

    try:
        cur.execute(
            "SELECT status FROM suggestions WHERE suggestion_id = %s",
            (sid,)
        )

        row = cur.fetchone()

        if not row:
            abort(404)

        if row[0] != "Resolved":
            flash("Feedback opens once an issue is marked resolved.")

            return redirect(
                url_for("suggestion_details", sid=sid)
            )

        cur.execute(
            """INSERT INTO resolution_feedback
               (suggestion_id, user_id, response, comment)
               VALUES (%s, %s, %s, %s)""",
            (
                sid,
                session["user_id"],
                response,
                comment or None
            )
        )

        db.commit()
        flash("Thanks for your feedback!")

    except mysql.connector.IntegrityError:
        db.rollback()
        flash("You have already answered for this issue.")

    finally:
        cur.close()
        db.close()

    return redirect(
        url_for("suggestion_details", sid=sid)
    )


# ---------- Admin ----------

@app.route("/admin")
@admin_required
def admin_dashboard():
    status = request.args.get("status", "")

    db = get_db()
    cur = db.cursor(dictionary=True)

    rows = fetch_suggestions(
        cur,
        session["user_id"]
    )

    cur.close()
    db.close()

    counts = {
        "total": len(rows),
        "pending": sum(
            r["status"] in ("Open", "Reopened")
            for r in rows
        ),
        "overdue": sum(
            r["overdue"] for r in rows
        ),
        "disputed": sum(
            r["status"] == "Resolved"
            and r["notfixed_n"] > r["fixed_n"]
            for r in rows
        ),
    }

    if status in STATUSES:
        rows = [
            r for r in rows
            if r["status"] == status
        ]

    return render_template(
        "admin_dashboard.html",
        rows=rank(rows),
        counts=counts,
        status=status
    )


@app.route("/admin/status/<int:sid>", methods=["POST"])
@admin_required
def admin_status(sid):
    new_status = request.form.get("status")

    if new_status not in STATUSES:
        abort(400)

    db = get_db()
    cur = db.cursor()

    try:
        cur.execute(
            "SELECT status FROM suggestions WHERE suggestion_id = %s",
            (sid,)
        )

        row = cur.fetchone()

        if not row:
            abort(404)

        old_status = row[0]

        if old_status == new_status:
            flash("That is already the current status.")

            return redirect(url_for("admin_dashboard"))

        cur.execute(
            """UPDATE suggestions
               SET status = %s
               WHERE suggestion_id = %s""",
            (new_status, sid)
        )

        cur.execute(
            """INSERT INTO status_updates
               (suggestion_id, admin_id, old_status, new_status)
               VALUES (%s, %s, %s, %s)""",
            (
                sid,
                session["user_id"],
                old_status,
                new_status
            )
        )

        message = (
            f"Status changed from {STATUS_LABEL[old_status]} "
            f"to {STATUS_LABEL[new_status]}."
        )

        if new_status == "Resolved":
            message += " Is it really fixed? Tell us."

        # Notify reporter and voters, excluding the admin.
        cur.execute(
            """INSERT INTO notifications
               (user_id, suggestion_id, message)
               SELECT DISTINCT t.uid, %s, %s
               FROM (
                   SELECT user_id AS uid
                   FROM votes
                   WHERE suggestion_id = %s

                   UNION

                   SELECT user_id
                   FROM suggestions
                   WHERE suggestion_id = %s
               ) t
               WHERE t.uid <> %s""",
            (
                sid,
                message,
                sid,
                sid,
                session["user_id"]
            )
        )

        db.commit()

    except Exception:
        db.rollback()
        raise

    finally:
        cur.close()
        db.close()

    flash(
        f"Status updated to {STATUS_LABEL[new_status]}."
    )

    return redirect(
        request.referrer or url_for("admin_dashboard")
    )


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False)