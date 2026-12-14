
from datetime import datetime, timedelta

OVERDUE_DAYS = 7


def priority_score(votes, danger_level, overdue=False):
    score = (votes or 0) + (5 * (danger_level or 0))

    if overdue:
        score += 5

    return score


def priority_label(score):
    if score >= 20:
        return "Urgent"
    if score >= 12:
        return "High"
    if score >= 7:
        return "Medium"
    return "Low"


def is_overdue(status, updated_at):
    if not updated_at:
        return False

    if str(status).lower() in ("resolved", "closed"):
        return False

    return datetime.now() - updated_at >= timedelta(days=OVERDUE_DAYS)
