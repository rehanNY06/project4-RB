"""
app.py — Provenance Guard API
Flask backend for AI content attribution on creative writing platforms.

Endpoints:
    POST /submit   — Submit content for attribution analysis
    POST /appeal   — Contest a classification
    GET  /log      — View structured audit log
    GET  /health   — Health check
"""

import os
import uuid
from dotenv import load_dotenv
from flask import Flask, jsonify, request
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address

load_dotenv()

import audit
import detection

app = Flask(__name__)

# ---------------------------------------------------------------------------
# Rate limiting
# 10 requests per minute, 100 per day per IP — see planning.md for reasoning.
# ---------------------------------------------------------------------------
limiter = Limiter(
    get_remote_address,
    app=app,
    default_limits=[],
    storage_uri="memory://",
)

# Initialise the database on startup
audit.init_db()


# ---------------------------------------------------------------------------
# POST /submit
# ---------------------------------------------------------------------------

@app.route("/submit", methods=["POST"])
@limiter.limit("10 per minute;100 per day")
def submit():
    data = request.get_json(silent=True)
    if not data:
        return jsonify({"error": "Request body must be JSON"}), 400

    text = data.get("text", "").strip()
    creator_id = data.get("creator_id", "").strip()

    if not text:
        return jsonify({"error": "Field 'text' is required and must not be empty"}), 400
    if not creator_id:
        return jsonify({"error": "Field 'creator_id' is required and must not be empty"}), 400
    if len(text) < 10:
        return jsonify({"error": "Text must be at least 10 characters"}), 400

    # Run both detection signals
    llm_score, llm_reasoning = detection.get_llm_score(text)
    style_score, sub_scores = detection.get_style_score(text)

    # Compute combined confidence and classify
    confidence = detection.compute_confidence(llm_score, style_score)
    attribution = detection.classify(confidence)

    # Generate transparency label
    label = detection.generate_label(attribution, confidence)

    # Assign a unique content ID
    content_id = str(uuid.uuid4())

    # Write to audit log
    audit.log_submission(
        content_id=content_id,
        creator_id=creator_id,
        attribution=attribution,
        confidence=confidence,
        llm_score=llm_score,
        style_score=style_score,
        sub_scores=sub_scores,
        llm_reasoning=llm_reasoning,
        label=label,
    )

    return jsonify({
        "content_id": content_id,
        "creator_id": creator_id,
        "attribution": attribution,
        "confidence": confidence,
        "llm_score": llm_score,
        "llm_reasoning": llm_reasoning,
        "style_score": style_score,
        "style_sub_scores": sub_scores,
        "label": label,
        "status": "classified",
    })


# ---------------------------------------------------------------------------
# POST /appeal
# ---------------------------------------------------------------------------

@app.route("/appeal", methods=["POST"])
def appeal():
    data = request.get_json(silent=True)
    if not data:
        return jsonify({"error": "Request body must be JSON"}), 400

    content_id = data.get("content_id", "").strip()
    creator_reasoning = data.get("creator_reasoning", "").strip()

    if not content_id:
        return jsonify({"error": "Field 'content_id' is required"}), 400
    if not creator_reasoning or len(creator_reasoning) < 10:
        return jsonify({
            "error": "Field 'creator_reasoning' is required and must be at least 10 characters"
        }), 400

    # Look up the original submission
    submission = audit.get_submission(content_id)
    if submission is None:
        return jsonify({"error": f"No submission found with content_id '{content_id}'"}), 404

    if submission["status"] == "under_review":
        return jsonify({
            "message": "An appeal is already under review for this content",
            "content_id": content_id,
            "status": "under_review",
        }), 200

    appeal_id = str(uuid.uuid4())
    audit.log_appeal(
        appeal_id=appeal_id,
        content_id=content_id,
        creator_id=submission["creator_id"],
        creator_reasoning=creator_reasoning,
    )

    return jsonify({
        "message": "Appeal received. Your submission is now under review.",
        "appeal_id": appeal_id,
        "content_id": content_id,
        "original_attribution": submission["attribution"],
        "original_confidence": submission["confidence"],
        "status": "under_review",
    })


# ---------------------------------------------------------------------------
# GET /log
# ---------------------------------------------------------------------------

@app.route("/log", methods=["GET"])
def get_log():
    limit = request.args.get("limit", 50, type=int)
    limit = max(1, min(limit, 200))
    entries = audit.get_log(limit=limit)
    return jsonify({"count": len(entries), "entries": entries})


# ---------------------------------------------------------------------------
# GET /health
# ---------------------------------------------------------------------------

@app.route("/health", methods=["GET"])
def health():
    return jsonify({"status": "ok", "service": "provenance-guard"})


# ---------------------------------------------------------------------------
# Error handlers
# ---------------------------------------------------------------------------

@app.errorhandler(429)
def rate_limit_exceeded(e):
    return jsonify({
        "error": "Rate limit exceeded",
        "message": "You have made too many requests. Limit: 10 per minute, 100 per day.",
        "retry_after": str(e.retry_after) if hasattr(e, "retry_after") else "60 seconds",
    }), 429


if __name__ == "__main__":
    app.run(debug=True, port=5000)
