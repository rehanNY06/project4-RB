# Provenance Guard

A backend API that classifies creative writing as likely AI-generated or
human-written, scores confidence, surfaces a transparency label to readers,
and handles creator appeals.

---

## Quick start

```bash
git clone https://github.com/YOUR_USERNAME/ai201-project4-provenance-guard
cd ai201-project4-provenance-guard
python -m venv .venv --without-pip
.\.venv\Scripts\activate
python -m ensurepip --upgrade
python -m pip install -r requirements.txt
echo GROQ_API_KEY=your_key_here > .env
python app.py
```

The server starts on `http://127.0.0.1:5000`.

---

## Architecture overview

A submission enters through `POST /submit`, passes through rate limiting, then
runs two independent detection signals. The results are combined into a single
confidence score, which drives a transparency label. Everything is written to a
structured SQLite audit log before the response is returned.

Appeals enter through `POST /appeal`, look up the original record, flip its
status to `under_review`, and append an appeal entry to the audit log. A human
reviewer can inspect the full picture with `GET /log`.

```
POST /submit
    │ (text + creator_id)
    ▼
[Rate limiter: 10/min, 100/day per IP]
    │
    ├──► Signal 1: LLM (Groq)  → llm_score (0–1)
    ├──► Signal 2: Stylometrics → style_score (0–1)
    │
    ▼
confidence = 0.65 × llm_score + 0.35 × style_score
    │
    ▼
attribution: likely_ai | uncertain | likely_human
    │
    ▼
label_text (one of three variants)
    │
    ▼
[Audit log: SQLite]
    │
    ▼
JSON response

POST /appeal
    │ (content_id + creator_reasoning)
    ▼
[Lookup + status → under_review + append appeal row]
    │
    ▼
JSON confirmation

GET /log  → structured entries (submissions + appeals)
```

---

## Detection signals

### Signal 1 — LLM semantic classifier (Groq `llama-3.3-70b-versatile`)

**What it measures:** The holistic semantic and stylistic character of the
text. The model evaluates prose register, structural predictability, hedging
language, transitional phrases, and whether the text reads as uniformly
polished or naturally variable.

**Why AI writing differs:** AI-generated text tends to be uniformly coherent,
avoids personal anecdote and typos, and reaches for stock phrases ("It is
important to note that…", "Furthermore…"). Human writing is messier — it
shifts register, uses colloquialisms, and has a distinctive voice.

**Output format:** A structured JSON response `{"ai_probability": 0.0–1.0,
"reasoning": "..."}`. The `ai_probability` float becomes `llm_score`.

**Blind spots:** Formal human writing (academic papers, legal briefs) can
score high. Deliberately humanised AI output (added errors, contractions,
anecdotes) can score low.

---

### Signal 2 — Stylometric heuristics (pure Python)

**What it measures:** Three structural statistical properties of the text:

1. **Sentence-length uniformity** — coefficient of variation of word counts
   per sentence. Low CV (uniform lengths) is AI-like.
2. **Type-token ratio (TTR)** — unique words ÷ total words. AI text skews
   toward high vocabulary diversity without informal filler repetition.
3. **Punctuation density and variety** — AI text uses punctuation predictably;
   human text reaches for dashes, ellipses, parentheses.

The three sub-scores are averaged into `style_score` (0–1, 1 = AI-like).

**Why it differs from Signal 1:** Purely structural, computed in pure Python,
with no semantic understanding. A text can fool the LLM classifier but still
betray itself through statistical uniformity. This independence makes the
combination more informative than either signal alone.

**Blind spots:** Unreliable on texts with fewer than 3 sentences (handled by
pulling the score toward 0.5). Minimalist fiction can look statistically
AI-like.

---

## Confidence scoring

### Combination formula

```
confidence = 0.65 × llm_score + 0.35 × style_score
```

The LLM signal gets higher weight (0.65) because it captures semantic and
holistic properties that are more revealing than surface statistics alone.

### Thresholds (asymmetric by design)

| Score | Attribution | Label headline |
|---|---|---|
| ≥ 0.72 | `likely_ai` | "Likely AI-generated" |
| 0.41–0.71 | `uncertain` | "Attribution uncertain" |
| ≤ 0.40 | `likely_human` | "Likely human-written" |

The thresholds are intentionally asymmetric: a false positive — labelling a
human's work as AI-generated — damages creator reputation and is worse than a
false negative. We require a higher score to assert AI generation than to
assert human authorship.

### Real example submissions with different confidence scores

**High-confidence AI-leaning example (confidence 0.719):**
```
Input: "Artificial intelligence represents a transformative paradigm shift in
modern society. It is important to note that while the benefits are numerous,
stakeholders must collaborate to ensure responsible deployment."

→ llm_score:   0.8   (LLM reasoning: "Overly structured sentence with hedging language")
→ style_score: 0.5685
→ confidence:  0.65×0.8 + 0.35×0.5685 = 0.719
→ attribution: uncertain (just under the 0.72 likely_ai threshold — text was
               flagged too_short_text: true, pulling stylometrics toward neutral)
```

**Low-confidence human example (confidence 0.2948):**
```
Input: "ok so i finally tried that new ramen place downtown and honestly?
underwhelming. the broth was fine but they put WAY too much sodium in it and
i was thirsty for like three hours after. my friend got the spicy version and
said it was better. probably wont go back unless someone drags me there"

→ llm_score:   0.1   (LLM reasoning: "Informal tone and casual language indicate human writing")
→ style_score: 0.6567
→ confidence:  0.65×0.1 + 0.35×0.6567 = 0.2948
→ attribution: likely_human
```

The two examples produce meaningfully different scores (0.719 vs 0.2948),
confirming the scoring produces a calibrated continuum rather than a binary
flip.

---

## Transparency label variants

All three variants are returned in every `/submit` response as the `label`
object.

### High-confidence AI (`likely_ai`, score ≥ 0.72)

```
headline: "Likely AI-generated"

body: "Our system's analysis suggests this content was probably created with
AI writing tools (confidence: {pct}%). This doesn't mean the work is without
value — AI-assisted writing is common — but readers deserve to know. The
creator can appeal this classification below."
```

### Attribution uncertain (`uncertain`, score 0.41–0.71)

```
headline: "Attribution uncertain"

body: "Our system could not confidently determine whether this content was
written by a person or generated by AI (confidence: {pct}%). We've shown
this notice so you can weigh the content accordingly. The creator may appeal
if they believe this label is inaccurate."
```

### Likely human-written (`likely_human`, score ≤ 0.40)

```
headline: "Likely human-written"

body: "Our system's analysis suggests this content was probably written by a
person (confidence: {pct}%). No system is perfect — if you have concerns,
use the report function."
```

---

## API reference

### `POST /submit`

**Curl example:**
```bash
Invoke-RestMethod -Method Post -Uri http://localhost:5000/submit `
  -ContentType "application/json" `
  -Body '{"text": "Your text here", "creator_id": "user-1"}'
```

**Real response (human text example):**
```json
{
  "attribution": "likely_human",
  "confidence": 0.2948,
  "content_id": "757b43d1-a636-42b6-84b8-bd63dd832094",
  "creator_id": "test-user-2",
  "label": {
    "body": "Our system's analysis suggests this content was probably written by a person (confidence: 29%). No system is perfect — if you have concerns, use the report function.",
    "confidence_pct": 29,
    "headline": "Likely human-written",
    "verdict": "likely_human"
  },
  "llm_reasoning": "Informal tone and casual language indicate human writing.",
  "llm_score": 0.1,
  "status": "classified",
  "style_score": 0.6567,
  "style_sub_scores": {
    "punctuation_score": 0.7295,
    "sentence_length_uniformity": 0.4907,
    "too_short_text": false,
    "type_token_ratio_score": 0.75
  }
}
```

---

### `POST /appeal`

**Real response:**
```json
{
  "appeal_id": "21b0d994-9f54-4583-aa5c-47c18bfaf9f6",
  "content_id": "5663059f-a7a4-423e-8bb9-ac8cddf0161e",
  "message": "Appeal received. Your submission is now under review.",
  "original_attribution": "uncertain",
  "original_confidence": 0.719,
  "status": "under_review"
}
```

---

### `GET /log`

**Real audit log output (5 entries from live testing):**
```json
{
  "count": 5,
  "entries": [
    {
      "appeal_id": "21b0d994-9f54-4583-aa5c-47c18bfaf9f6",
      "content_id": "5663059f-a7a4-423e-8bb9-ac8cddf0161e",
      "creator_id": "test-user-1",
      "creator_reasoning": "I wrote this myself. I am a non-native English speaker and my writing style may appear more formal than typical.",
      "entry_type": "appeal",
      "timestamp": "2026-06-29T02:41:47.709881+00:00"
    },
    {
      "attribution": "likely_human",
      "confidence": 0.2948,
      "content_id": "757b43d1-a636-42b6-84b8-bd63dd832094",
      "creator_id": "test-user-2",
      "entry_type": "submission",
      "label_body": "Our system's analysis suggests this content was probably written by a person (confidence: 29%). No system is perfect — if you have concerns, use the report function.",
      "label_headline": "Likely human-written",
      "label_verdict": "likely_human",
      "llm_reasoning": "Informal tone and casual language indicate human writing.",
      "llm_score": 0.1,
      "status": "classified",
      "style_score": 0.6567,
      "sub_scores": {
        "punctuation_score": 0.7295,
        "sentence_length_uniformity": 0.4907,
        "too_short_text": false,
        "type_token_ratio_score": 0.75
      },
      "timestamp": "2026-06-29T02:40:44.337564+00:00"
    },
    {
      "attribution": "uncertain",
      "confidence": 0.719,
      "content_id": "5663059f-a7a4-423e-8bb9-ac8cddf0161e",
      "creator_id": "test-user-1",
      "entry_type": "submission",
      "label_body": "Our system could not confidently determine whether this content was written by a person or generated by AI (confidence: 72%). We've shown this notice so you can weigh the content accordingly. The creator may appeal if they believe this label is inaccurate.",
      "label_headline": "Attribution uncertain",
      "label_verdict": "uncertain",
      "llm_reasoning": "Overly structured sentence with hedging language.",
      "llm_score": 0.8,
      "status": "under_review",
      "style_score": 0.5685,
      "sub_scores": {
        "punctuation_score": 0.6607,
        "sentence_length_uniformity": 0.5,
        "too_short_text": true,
        "type_token_ratio_score": 0.75
      },
      "timestamp": "2026-06-29T02:40:08.333041+00:00"
    },
    {
      "attribution": "uncertain",
      "confidence": 0.524,
      "content_id": "b1e0277d-3f9d-40f0-bd12-5a7db5ebc3d4",
      "creator_id": "test-user-1",
      "entry_type": "submission",
      "label_body": "Our system could not confidently determine whether this content was written by a person or generated by AI (confidence: 52%). We've shown this notice so you can weigh the content accordingly.",
      "label_headline": "Attribution uncertain",
      "label_verdict": "uncertain",
      "llm_reasoning": "LLM signal unavailable: 'GROQ_API_KEY'",
      "llm_score": 0.5,
      "status": "classified",
      "style_score": 0.5685,
      "sub_scores": {
        "punctuation_score": 0.6607,
        "sentence_length_uniformity": 0.5,
        "too_short_text": true,
        "type_token_ratio_score": 0.75
      },
      "timestamp": "2026-06-29T02:37:12.715353+00:00"
    },
    {
      "attribution": "uncertain",
      "confidence": 0.524,
      "content_id": "b65031e5-e407-45f2-b7d1-98992c142d84",
      "creator_id": "test-user-1",
      "entry_type": "submission",
      "label_body": "Our system could not confidently determine whether this content was written by a person or generated by AI (confidence: 52%). We've shown this notice so you can weigh the content accordingly.",
      "label_headline": "Attribution uncertain",
      "label_verdict": "uncertain",
      "llm_reasoning": "LLM signal unavailable: 'GROQ_API_KEY'",
      "llm_score": 0.5,
      "status": "classified",
      "style_score": 0.5685,
      "sub_scores": {
        "punctuation_score": 0.6607,
        "sentence_length_uniformity": 0.5,
        "too_short_text": true,
        "type_token_ratio_score": 0.75
      },
      "timestamp": "2026-06-29T02:36:05.985359+00:00"
    }
  ]
}
```

---

## Rate limiting

**Limits applied to `POST /submit`:** 10 requests per minute, 100 per day per IP.

**Reasoning:** A legitimate creator submitting their own work would rarely
exceed 10 submissions in a minute. 100/day provides a comfortable daily ceiling
for any real user while blocking scripted flooding. The LLM API call makes each
request non-trivial in cost, so limiting this endpoint specifically is
appropriate. `GET /log` and `POST /appeal` are not rate-limited.

**Real rate limit test output** (12 rapid requests):

```
200
200
200
200
200
200
200
200
200
429
429
```

First 9 succeed (plus the initial prompt confirmation = 10 total), then 429
Too Many Requests for the remaining two. The 429 response body:

```json
{
  "error": "Rate limit exceeded",
  "message": "You have made too many requests. Limit: 10 per minute, 100 per day.",
  "retry_after": "60 seconds"
}
```

---

## Known limitations

**1. Formal human writing scores as AI-like.**
Non-native English speakers, academic writers, and anyone who writes formally
will produce text with low sentence-length variance and high vocabulary
consistency — exactly what the stylometric signal flags as AI-like. The appeal
workflow exists specifically for this scenario.

**2. Short texts produce unreliable stylometric scores.**
Fewer than 3 sentences means the coefficient of variation estimate is
essentially meaningless. The system handles this by pulling the stylometric
score toward 0.5 (neutral), but a 30-word poem cannot be reliably classified.
These mostly land in `uncertain` — which is the honest answer.

**3. Deliberately humanised AI output is very difficult to detect.**
A user who generates AI text and edits it — adding contractions, typos,
sentence fragments — can defeat both signals. Perfect detection of post-edited
AI writing is an unsolved problem.

---

## Spec reflection

**One way the spec helped:** Writing the three label variants in plain English
before writing any code forced a key design question: what does a non-technical
reader need from the `uncertain` label? That answer shaped the copy in a way
that wouldn't have emerged from starting with the code.

**One way implementation diverged:** The spec said stylometrics would combine
three sub-scores with equal weighting. During testing on very short texts,
the sentence-length variance estimate was noisy. The implementation adds a
short-text guard that pulls the stylometric score toward 0.5 when fewer than
3 sentences are detected — this wasn't in the spec but was necessary for the
score to be meaningful on short creative pieces.

---

## AI usage

**Instance 1 — Generating the Groq prompt:**
I directed the AI to write a system prompt for the LLM classifier that would
produce a structured JSON response with an `ai_probability` float and a short
`reasoning` field. The initial output included instructions to "explain your
reasoning in detail" — I overrode this to cap reasoning at 30 words to keep
the response parse-safe and reduce token cost.

**Instance 2 — Stylometric coefficient of variation scoring:**
I asked the AI to implement the sentence-length uniformity sub-score using
coefficient of variation. The generated code mixed population and sample
variance in different places. I caught this during testing and corrected it
to consistent population variance throughout.

---

## Project structure

```
provenance-guard/
├── app.py           # Flask application and all endpoints
├── detection.py     # Signal 1 (LLM), Signal 2 (stylometrics), scoring, labels
├── audit.py         # SQLite audit log (read/write)
├── planning.md      # Architecture and spec (written before code)
├── requirements.txt
├── .gitignore
└── README.md
```
