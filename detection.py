"""
detection.py — Multi-signal attribution detection pipeline

Signal 1: LLM semantic classifier via Groq (llama-3.3-70b-versatile)
Signal 2: Stylometric heuristics (pure Python, no extra libraries)
"""

import os
import re
import math
import json
from groq import Groq

_client = None


def _get_client() -> Groq:
    global _client
    if _client is None:
        _client = Groq(api_key=os.environ["GROQ_API_KEY"])
    return _client


# ---------------------------------------------------------------------------
# Signal 1 — LLM semantic classifier
# ---------------------------------------------------------------------------

_LLM_SYSTEM = """You are an expert at distinguishing human-written text from
AI-generated text. Analyse the provided text and respond ONLY with a JSON
object — no other text, no markdown fences.

The object must have exactly these two keys:
  "ai_probability": a float from 0.0 to 1.0 where 1.0 means you are certain
                    the text was AI-generated and 0.0 means you are certain it
                    was written by a human.
  "reasoning": a single sentence (≤ 30 words) explaining your assessment.

Consider: stylistic uniformity, hedging language, overly structured paragraphs,
absence of personal voice, predictable transitions, and unusual polish.
Remember that formal human writing (academic, legal) can look AI-like — weight
that uncertainty in your score."""

_LLM_USER = """Analyse this text and return ONLY the JSON object described:

---
{text}
---"""


def get_llm_score(text: str) -> tuple[float, str]:
    """
    Call Groq with the text and return (ai_probability, reasoning).
    Falls back to 0.5 with an error note if the API call fails.
    """
    try:
        response = _get_client().chat.completions.create(
            model="llama-3.3-70b-versatile",
            messages=[
                {"role": "system", "content": _LLM_SYSTEM},
                {"role": "user", "content": _LLM_USER.format(text=text[:4000])},
            ],
            temperature=0.1,
            max_tokens=120,
        )
        raw = response.choices[0].message.content.strip()
        # Strip any accidental markdown fences
        raw = re.sub(r"```(?:json)?", "", raw).strip().rstrip("`").strip()
        parsed = json.loads(raw)
        prob = float(parsed["ai_probability"])
        prob = max(0.0, min(1.0, prob))
        reasoning = str(parsed.get("reasoning", ""))
        return prob, reasoning
    except Exception as exc:
        return 0.5, f"LLM signal unavailable: {exc}"


# ---------------------------------------------------------------------------
# Signal 2 — Stylometric heuristics
# ---------------------------------------------------------------------------

def _split_sentences(text: str) -> list[str]:
    """Naïve sentence splitter — good enough for stylometrics."""
    sentences = re.split(r"(?<=[.!?])\s+", text.strip())
    return [s for s in sentences if s.strip()]


def _sentence_length_score(sentences: list[str]) -> float:
    """
    Measure uniformity of sentence length.
    AI text tends toward consistent lengths (low CV).
    Returns 0–1 where 1.0 = very uniform (AI-like).
    """
    if len(sentences) < 2:
        return 0.5  # not enough data — neutral

    lengths = [len(s.split()) for s in sentences]
    mean = sum(lengths) / len(lengths)
    if mean == 0:
        return 0.5

    variance = sum((l - mean) ** 2 for l in lengths) / len(lengths)
    std_dev = math.sqrt(variance)
    cv = std_dev / mean  # coefficient of variation

    # Low CV → uniform → AI-like → high score
    # Typical human CV ~ 0.5–1.2; AI CV ~ 0.1–0.4
    score = max(0.0, 1.0 - (cv / 1.2))
    return min(1.0, score)


def _type_token_ratio_score(text: str) -> float:
    """
    Type-token ratio: unique words / total words.
    AI text tends to have slightly higher TTR (no filler repetition)
    but the key tell is *absence* of informal repetition.
    We convert TTR to an AI-probability score.
    Returns 0–1 where 1.0 = AI-like.
    """
    words = re.findall(r"\b\w+\b", text.lower())
    if not words:
        return 0.5

    ttr = len(set(words)) / len(words)

    # TTR > 0.80 → very diverse vocab → leans AI
    # TTR 0.50–0.80 → typical human
    # TTR < 0.50 → repetitive → leans human
    if ttr >= 0.80:
        return 0.75
    elif ttr >= 0.60:
        return 0.50
    elif ttr >= 0.40:
        return 0.35
    else:
        return 0.20


def _punctuation_density_score(text: str, sentences: list[str]) -> float:
    """
    Punctuation density: punctuation chars per word.
    AI text uses punctuation predictably (comma + period mostly).
    Human text uses dashes, ellipses, parentheses, exclamation marks more freely.
    Returns 0–1 where 1.0 = AI-like (low variety / density).
    """
    words = re.findall(r"\b\w+\b", text)
    if not words:
        return 0.5

    punct_chars = re.findall(r"[^\w\s]", text)
    density = len(punct_chars) / len(words)

    # Variety: count distinct punctuation types
    punct_types = len(set(punct_chars))

    # Low density + low variety → AI-like
    density_score = max(0.0, 1.0 - (density / 0.25))  # 0.25 punct/word is high
    variety_score = max(0.0, 1.0 - (punct_types / 8))  # 8+ types is human-like

    return min(1.0, (density_score + variety_score) / 2)


def get_style_score(text: str) -> tuple[float, dict]:
    """
    Compute stylometric AI-probability score (0–1, 1.0 = AI-like).
    Returns (score, sub_scores_dict).
    """
    sentences = _split_sentences(text)
    too_short = len(sentences) < 3

    sl_score = _sentence_length_score(sentences) if not too_short else 0.5
    ttr_score = _type_token_ratio_score(text)
    pd_score = _punctuation_density_score(text, sentences)

    # Average the three sub-scores
    if too_short:
        # Downweight stylometrics on very short texts — defer to LLM
        combined = (sl_score + ttr_score + pd_score) / 3
        combined = 0.5 * combined + 0.5 * 0.5  # pull toward neutral
    else:
        combined = (sl_score + ttr_score + pd_score) / 3

    combined = max(0.0, min(1.0, combined))

    sub_scores = {
        "sentence_length_uniformity": round(sl_score, 4),
        "type_token_ratio_score": round(ttr_score, 4),
        "punctuation_score": round(pd_score, 4),
        "too_short_text": too_short,
    }

    return round(combined, 4), sub_scores


# ---------------------------------------------------------------------------
# Confidence scoring
# ---------------------------------------------------------------------------

LLM_WEIGHT = 0.65
STYLE_WEIGHT = 0.35

# Threshold boundaries (asymmetric — false positives are worse)
THRESHOLD_AI = 0.72        # score >= this → likely_ai
THRESHOLD_HUMAN = 0.40     # score <= this → likely_human
# else → uncertain


def compute_confidence(llm_score: float, style_score: float) -> float:
    """Weighted average of the two signal scores."""
    confidence = LLM_WEIGHT * llm_score + STYLE_WEIGHT * style_score
    return round(max(0.0, min(1.0, confidence)), 4)


def classify(confidence: float) -> str:
    """Map a confidence score to an attribution label."""
    if confidence >= THRESHOLD_AI:
        return "likely_ai"
    elif confidence <= THRESHOLD_HUMAN:
        return "likely_human"
    else:
        return "uncertain"


# ---------------------------------------------------------------------------
# Transparency label generator
# ---------------------------------------------------------------------------

def generate_label(attribution: str, confidence: float) -> dict:
    """
    Return a label dict with: verdict, confidence_pct, headline, body.
    Three variants depending on attribution.
    """
    pct = round(confidence * 100)

    if attribution == "likely_ai":
        return {
            "verdict": "likely_ai",
            "confidence_pct": pct,
            "headline": "Likely AI-generated",
            "body": (
                f"Our system's analysis suggests this content was probably created "
                f"with AI writing tools (confidence: {pct}%). This doesn't mean the "
                f"work is without value — AI-assisted writing is common — but readers "
                f"deserve to know. The creator can appeal this classification below."
            ),
        }
    elif attribution == "likely_human":
        return {
            "verdict": "likely_human",
            "confidence_pct": pct,
            "headline": "Likely human-written",
            "body": (
                f"Our system's analysis suggests this content was probably written by "
                f"a person (confidence: {pct}%). No system is perfect — if you have "
                f"concerns, use the report function."
            ),
        }
    else:  # uncertain
        return {
            "verdict": "uncertain",
            "confidence_pct": pct,
            "headline": "Attribution uncertain",
            "body": (
                f"Our system could not confidently determine whether this content was "
                f"written by a person or generated by AI (confidence: {pct}%). We've "
                f"shown this notice so you can weigh the content accordingly. The "
                f"creator may appeal if they believe this label is inaccurate."
            ),
        }
