import re

STOPWORDS = {"the", "and", "for", "with", "this", "that", "there", "near", "from",
             "are", "was", "has", "have", "not", "very", "its", "our", "been",
             "into", "also", "here", "some", "any", "too", "but", "you", "all",
             "can", "one", "out", "who", "their", "they", "them", "over", "about"}


def tokens(text):
    """Turn text into a set of useful lowercase words."""
    words = re.findall(r"[a-z0-9]+", (text or "").lower())
    return {w for w in words if len(w) > 2 and w not in STOPWORDS}


def jaccard(a, b):
    """Overlap between two word sets: 0 = nothing shared, 1 = identical."""
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def find_similar(cur, title, description, category, location, limit=3, threshold=0.4):
    """Return up to `limit` unresolved suggestions that look like the new one."""
    cur.execute("""
        SELECT s.suggestion_id, s.title, s.description, s.category, s.location, s.status,
               (SELECT COUNT(*) FROM votes v WHERE v.suggestion_id = s.suggestion_id) AS votes
        FROM suggestions s
        WHERE s.status <> 'Resolved'
    """)
    new_title, new_desc, new_loc = tokens(title), tokens(description), tokens(location)

    matches = []
    for row in cur.fetchall():
        score = (0.5 * jaccard(new_title, tokens(row["title"]))
                 + 0.3 * jaccard(new_desc, tokens(row["description"]))
                 + 0.2 * jaccard(new_loc, tokens(row["location"])))
        if row["category"] == category:
            score += 0.1
        if score >= threshold:
            row["score"] = round(score, 2)
            matches.append(row)

    matches.sort(key=lambda r: r["score"], reverse=True)
    return matches[:limit]