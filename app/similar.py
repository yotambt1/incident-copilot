"""'Have we seen this before?': find past incidents like the current alert."""

from collections import Counter

from .runbooks import tokenize

IGNORED_LABELS = {"severity", "prometheus", "alertname", "instance", "pod"}
# A different alert has to share most of its words to count; sharing a namespace is not enough.
MIN_SCORE_OTHER_ALERT = 0.5


def _text(alertname: str, labels: dict, summary: str) -> Counter:
    words = tokenize(alertname) + tokenize(summary)
    words += [f"{k}={v}" for k, v in labels.items() if k not in IGNORED_LABELS]
    return Counter(words)


def find_similar(alertname: str, labels: dict, summary: str, past: list[dict], k: int = 3) -> list[dict]:
    query = _text(alertname, labels, summary)
    scored = []
    for inc in past:
        brief = inc.get("brief") or {}
        doc = _text(inc["alertname"], inc.get("labels") or {}, brief.get("summary", ""))
        overlap = sum((query & doc).values())
        if not overlap:
            continue
        score = overlap / (sum(query.values()) or 1)
        if inc["alertname"] == alertname:
            score += 1.0
        elif score < MIN_SCORE_OTHER_ALERT:
            continue
        if inc.get("helpful"):
            score += 0.2  # briefs engineers marked as useful are better hints
        scored.append((score, inc))
    scored.sort(key=lambda x: x[0], reverse=True)
    out = []
    for score, inc in scored[:k]:
        brief = inc.get("brief") or {}
        duration = None
        if inc.get("resolved_at"):
            duration = round((inc["resolved_at"] - inc["opened_at"]) / 60, 1)
        out.append({
            "id": inc["id"],
            "alertname": inc["alertname"],
            "opened_at": inc["opened_at"],
            "summary": brief.get("summary"),
            "likely_cause": brief.get("likely_cause"),
            "resolved_after_minutes": duration,
            "helpful": inc.get("helpful"),
            "score": round(score, 3),
        })
    return out
