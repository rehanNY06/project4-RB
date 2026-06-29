"""
audit.py — Structured audit log backed by SQLite.

Every attribution decision and every appeal is written here.
The GET /log endpoint surfaces these entries for grading and review.
"""

import sqlite3
import json
from datetime import datetime, timezone
from pathlib import Path

DB_PATH = Path(__file__).parent / "provenance_guard.db"


def _get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    """Create tables if they don't exist."""
    with _get_conn() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS submissions (
                content_id   TEXT PRIMARY KEY,
                creator_id   TEXT NOT NULL,
                timestamp    TEXT NOT NULL,
                attribution  TEXT NOT NULL,
                confidence   REAL NOT NULL,
                llm_score    REAL NOT NULL,
                style_score  REAL NOT NULL,
                sub_scores   TEXT NOT NULL,
                llm_reasoning TEXT NOT NULL,
                label_verdict TEXT NOT NULL,
                label_headline TEXT NOT NULL,
                label_body    TEXT NOT NULL,
                status       TEXT NOT NULL DEFAULT 'classified'
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS appeals (
                appeal_id       TEXT PRIMARY KEY,
                content_id      TEXT NOT NULL,
                creator_id      TEXT NOT NULL,
                timestamp       TEXT NOT NULL,
                creator_reasoning TEXT NOT NULL,
                FOREIGN KEY (content_id) REFERENCES submissions (content_id)
            )
        """)


def log_submission(
    content_id: str,
    creator_id: str,
    attribution: str,
    confidence: float,
    llm_score: float,
    style_score: float,
    sub_scores: dict,
    llm_reasoning: str,
    label: dict,
) -> None:
    now = datetime.now(timezone.utc).isoformat()
    with _get_conn() as conn:
        conn.execute(
            """
            INSERT INTO submissions
            (content_id, creator_id, timestamp, attribution, confidence,
             llm_score, style_score, sub_scores, llm_reasoning,
             label_verdict, label_headline, label_body, status)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                content_id,
                creator_id,
                now,
                attribution,
                confidence,
                llm_score,
                style_score,
                json.dumps(sub_scores),
                llm_reasoning,
                label["verdict"],
                label["headline"],
                label["body"],
                "classified",
            ),
        )


def log_appeal(
    appeal_id: str,
    content_id: str,
    creator_id: str,
    creator_reasoning: str,
) -> None:
    now = datetime.now(timezone.utc).isoformat()
    with _get_conn() as conn:
        # Update the submission status
        conn.execute(
            "UPDATE submissions SET status = 'under_review' WHERE content_id = ?",
            (content_id,),
        )
        # Insert the appeal record
        conn.execute(
            """
            INSERT INTO appeals (appeal_id, content_id, creator_id, timestamp, creator_reasoning)
            VALUES (?,?,?,?,?)
            """,
            (appeal_id, content_id, creator_id, now, creator_reasoning),
        )


def get_submission(content_id: str) -> dict | None:
    with _get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM submissions WHERE content_id = ?", (content_id,)
        ).fetchone()
    if row is None:
        return None
    return dict(row)


def get_log(limit: int = 50) -> list[dict]:
    """
    Return the most recent log entries (submissions + appeals) merged and sorted
    by timestamp descending. Appeals are annotated with type='appeal'.
    """
    entries = []
    with _get_conn() as conn:
        subs = conn.execute(
            "SELECT *, 'submission' AS entry_type FROM submissions ORDER BY timestamp DESC LIMIT ?",
            (limit,),
        ).fetchall()
        apps = conn.execute(
            "SELECT *, 'appeal' AS entry_type FROM appeals ORDER BY timestamp DESC LIMIT ?",
            (limit,),
        ).fetchall()

    for row in subs:
        d = dict(row)
        d["sub_scores"] = json.loads(d["sub_scores"])
        entries.append(d)

    for row in apps:
        entries.append(dict(row))

    # Sort by timestamp descending
    entries.sort(key=lambda e: e["timestamp"], reverse=True)
    return entries[:limit]
