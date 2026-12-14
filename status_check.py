"""CIVORA status report. Run from the project folder:   python status_check.py
It prints NO passwords or secrets. Paste the whole output into the chat."""
import glob
import os
import re

ROOT = os.path.dirname(os.path.abspath(__file__))
os.chdir(ROOT)


def head(t):
    print("\n=== " + t)


# ---------- 1. files ----------
head("FILES")
need_templates = ["base", "home", "_issue_row", "suggestions", "suggestion_details",
                  "submit_suggestion", "login", "register", "verify_otp", "notifications",
                  "about", "accountability", "admin_dashboard", "error"]
missing = [t for t in need_templates if not os.path.exists(f"templates/{t}.html")]
print("templates missing:", missing or "none")
for f in ["app.py", "config.py", "services/ui.py", "services/priority_ranking.py",
          "services/duplicate_detection.py", "static/css/style.css"]:
    print(f"{'ok     ' if os.path.exists(f) else 'MISSING'} {f}")
nested = [d for d in ("services/services", "CIVORA", "templates/templates") if os.path.isdir(d)]
print("nested duplicate folders:", nested or "none")

# ---------- 2. template/CSS/icon consistency ----------
head("TEMPLATE CHECKS")
try:
    from services.ui import _P
    used_icons, used_cls = set(), set()
    for f in glob.glob("templates/*.html"):
        t = open(f, encoding="utf-8", errors="ignore").read()
        used_icons |= set(re.findall(r"icon\('([a-z0-9-]+)'", t))
        for c in re.findall(r'class="([^"{]*)"', t):
            used_cls |= set(c.split())
    css = open("static/css/style.css", encoding="utf-8", errors="ignore").read()
    defined = set(re.findall(r"\.([a-zA-Z][\w-]*)", css))
    print("icons used but not defined:", sorted(used_icons - set(_P)) or "none")
    print("CSS classes used but not defined:", sorted(used_cls - defined) or "none")
except Exception as e:
    print("could not run template checks:", e)

# ---------- 3. app + routes ----------
head("APP")
app = None
try:
    import app as A
    app = A.app
    routes = sorted(r.endpoint for r in app.url_map.iter_rules() if r.endpoint != "static")
    print("routes:", ", ".join(routes))
    want = ["home", "suggestions", "suggestion_details", "submit", "vote", "feedback",
            "admin_dashboard", "admin_status", "accountability", "notifications",
            "my_posts", "track", "verify_otp"]
    print("expected routes missing:", [r for r in want if r not in routes] or "none")
except Exception as e:
    print("APP FAILED TO IMPORT:", type(e).__name__, e)

# ---------- 4. config (yes/no only) ----------
head("CONFIG (values hidden)")
try:
    import config as C
    print("email OTP configured:", bool(getattr(C, "EMAIL_ADDRESS", "") and getattr(C, "EMAIL_APP_PASSWORD", "")),
          "(False = dev mode, code shown on the page)")
    print("admin invite code changed from example:",
          getattr(C, "ADMIN_INVITE_CODE", "") not in ("", "change-this-admin-code", "CIVORA-ADMIN-2026"))
    print("secret key set:", bool(getattr(C, "SECRET_KEY", "")))
except Exception as e:
    print("config problem:", e)

# ---------- 5. database ----------
head("DATABASE")
try:
    import mysql.connector
    from config import DB_CONFIG
    db = mysql.connector.connect(**DB_CONFIG)
    cur = db.cursor()

    def q(sql, args=()):
        cur.execute(sql, args)
        return cur.fetchall()

    tables = [r[0] for r in q("SHOW TABLES")]
    print("tables:", tables)
    for t in ["users", "suggestions", "votes", "resolution_feedback", "status_updates", "notifications"]:
        if t in tables:
            print(f"  {t}: {q(f'SELECT COUNT(*) FROM {t}')[0][0]} rows")
    print("users by role:", dict(q("SELECT role, COUNT(*) FROM users GROUP BY role")))
    print("issues by status:", dict(q("SELECT status, COUNT(*) FROM suggestions GROUP BY status")))
    print("issues by category:", dict(q("SELECT category, COUNT(*) FROM suggestions GROUP BY category")))
    print("feedback:", dict(q("SELECT response, COUNT(*) FROM resolution_feedback GROUP BY response")))
    print("unread notifications:", q("SELECT COUNT(*) FROM notifications WHERE is_read = FALSE")[0][0])

    cats = set(getattr(A, "CATEGORIES", [])) if app else set()
    old = [r[0] for r in q("SELECT DISTINCT category FROM suggestions") if cats and r[0] not in cats]
    print("categories in data that are not in the current list:", old or "none")

    photos = [r[0] for r in q("SELECT photo FROM suggestions WHERE photo IS NOT NULL")]
    gone = [p for p in photos if not os.path.exists(os.path.join("static", "uploads", p))]
    print(f"photos: {len(photos)} referenced, missing files: {gone or 'none'}")
    db.close()
except Exception as e:
    print("DATABASE CHECK FAILED:", type(e).__name__, e)

# ---------- 6. render every page with the real app (logged-out pages only) ----------
head("PAGE RENDER (logged out)")
if app:
    try:
        import logging
        app.logger.disabled = True
        logging.getLogger("werkzeug").disabled = True
        client = app.test_client()
        for path in ["/", "/suggestions", "/about", "/accountability", "/login", "/register"]:
            r = client.get(path)
            note = "  (500 = server error, check the Flask terminal)" if r.status_code >= 500 else ""
            print(f"  {path:18} -> {r.status_code}{note}")
    except Exception as e:
        print("page render failed:", type(e).__name__, e)

print("\nDone. Paste everything above into the chat.")