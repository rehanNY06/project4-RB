# Provenance Guard — Planning Document

_Written before any implementation code. Updated before each stretch feature._

---

## Architecture

### Submission flow

```
POST /submit
    │  (text + creator_id)
    ▼
[Rate limiter] ← 10/min, 100/day per IP
    │
    ├──► Signal 1: LLM classifier (Groq)
    │         Sends text to llama-3.3-70b-versatile with a structured prompt.
    │         Returns a float 0.0–1.0 (1.0 = confident AI-generated).
    │
    ├──► Signal 2: Stylometric heuristics (pure Python)
    │         Computes sentence-length variance, type-token ratio,
    │         punctuation density. Returns a float 0.0–1.0.
    │
    ▼
[Confidence scoring]
    │  Weighted average: LLM 0.65 + Stylometric 0.35
    │  → single float 0.0–1.0
    ▼
[Label generator]
    │  score ≥ 0.72  → "Likely AI-generated"
    │  score ≤ 0.40  → "Likely human-written"
    │  else          → "Attribution uncertain"
    ▼
[Audit log]  ← SQLite, structured JSON rows
    ▼
JSON response: { content_id, attribution, confidence, llm_score,
                 style_score, label, label_text, status }
```

### Appeal flow

```
POST /appeal
    │  (content_id + creator_reasoning)
    ▼
[Lookup content_id in audit log]
    │
    ▼
[Status update → "under_review"]
    │
    ▼
[Audit log — append appeal record]
    │
    ▼
JSON response: { message: "Appeal received", content_id, status }
```

### Supporting endpoints

```
GET /log          → last N structured audit entries (submissions + appeals)
GET /health       → { status: "ok" }
```

---

## Detection signals

### Signal 1 — LLM semantic classifier (Groq)

**What it measures:** Whether the text reads holistically as AI-generated or
human-written. The LLM evaluates semantic coherence, stylistic uniformity,
hedging language, structural predictability, and prose register.

**Why it differs:** AI writing tends to be uniformly polished, avoid personal
anecdotes and typos, and use stock transitional phrases ("It is important to
note that…", "Furthermore…"). Human writing is messier, more idiosyncratic,
and varies in register within a piece.

**Output format:** A JSON object `{"ai_probability": 0.0–1.0, "reasoning":
"..."}`. We extract `ai_probability` as the signal score.

**Blind spots:** The LLM is itself an AI — it may have a bias toward certain
writing styles. Highly formal human writing (academic papers, legal briefs) may
score as AI-like. It also cannot detect AI writing that has been deliberately
edited to add errors and quirks.

---

### Signal 2 — Stylometric heuristics (pure Python)

**What it measures:** Three structural statistical properties computed directly
from the text:

1. **Sentence-length variance** — standard deviation of word counts per
   sentence, normalised against the mean. AI text is unusually uniform in
   sentence length; human text varies more.
2. **Type-token ratio (TTR)** — unique words ÷ total words. AI tends to use a
   broader and more varied vocabulary in a statistically smooth distribution;
   paradoxically this can push TTR high, but more importantly AI avoids
   repeating informal filler words that humans reuse.
3. **Punctuation density** — punctuation characters per word. AI text tends to
   use punctuation more sparingly and predictably; human text varies more and
   includes dashes, ellipses, and parenthetical asides.

These three sub-scores are averaged into a single stylometric score 0.0–1.0
where 1.0 = likely AI-generated.

**Why it differs:** Stylometric properties are structural and independent of
semantic meaning. A text can fool an LLM classifier by mimicking human content
but still betray itself through statistical uniformity.

**Blind spots:** Short texts (< 3 sentences) produce unreliable variance
estimates. Heavily edited AI output may have had structure randomised. Very
uniform human writing styles (minimalist fiction, telegraphic journalism) can
score as AI-like on stylometrics.

---

## Confidence scoring and uncertainty representation

**Combination formula:**

```
confidence = 0.65 × llm_score + 0.35 × style_score
```

The LLM signal gets higher weight because it captures semantic and holistic
properties that are more revealing than surface statistics alone.

**What does 0.6 mean?** A confidence of 0.6 indicates that both signals lean
weakly toward AI-generated but neither is certain. The system is genuinely
unsure. This is reflected in the label: the user sees "Attribution uncertain"
with an explanation that the system cannot confidently classify this content.

**Threshold calibration:**

| Score range | Attribution | Rationale |
|---|---|---|
| ≥ 0.72 | `likely_ai` | Both signals agree or LLM is strongly confident |
| 0.41–0.71 | `uncertain` | Mixed or weak signals |
| ≤ 0.40 | `likely_human` | Both signals lean human |

Thresholds are intentionally asymmetric: false positives (labelling a human's
work as AI) are worse than false negatives on a writing platform. We require a
higher score to call something AI-generated than to call it human-written.

**Validation approach:** Test with at least four inputs (clearly AI, clearly
human, two borderline cases) and verify that clearly AI text scores ≥ 0.75 and
clearly human text scores ≤ 0.35. If not, recalibrate weights.

---

## Transparency label variants

Three label objects are returned. Each contains: `verdict`, `confidence_pct`,
`headline`, and `body`.

### High-confidence AI (`likely_ai`, score ≥ 0.72)

```
Headline:  "Likely AI-generated"
Body:      "Our system's analysis suggests this content was probably created
            with AI writing tools (confidence: {pct}%). This doesn't mean the
            work is without value — AI-assisted writing is common — but readers
            deserve to know. The creator can appeal this classification below."
```

### Uncertain (`uncertain`, score 0.41–0.71)

```
Headline:  "Attribution uncertain"
Body:      "Our system could not confidently determine whether this content was
            written by a person or generated by AI (confidence: {pct}%). We've
            shown this notice so you can weigh the content accordingly. The
            creator may appeal if they believe this label is inaccurate."
```

### High-confidence human (`likely_human`, score ≤ 0.40)

```
Headline:  "Likely human-written"
Body:      "Our system's analysis suggests this content was probably written by
            a person (confidence: {pct}%). No system is perfect — if you have
            concerns, use the report function."
```

---

## Appeals workflow

**Who can appeal:** Any creator who submitted the content (identified by
`creator_id`). No authentication is required in this prototype — a real system
would verify identity.

**What they provide:**
- `content_id` — the UUID returned at submission
- `creator_reasoning` — free-text explanation (required, ≥ 10 characters)

**What the system does:**
1. Looks up the original submission record by `content_id`.
2. Updates the record's status from `classified` → `under_review`.
3. Appends an appeal log entry containing the original decision, the appeal
   reasoning, and a timestamp.
4. Returns a confirmation with the `content_id` and new status.

Automated re-classification is not performed. A human reviewer would use
`GET /log` to see the appeal alongside the original decision.

**What a human reviewer sees:** The `GET /log` response shows the original
submission entry (with both signal scores and the confidence score) followed by
the appeal entry (with `creator_reasoning`). The reviewer can compare them and
decide whether to override the classification.

---

## Rate limiting

**Chosen limits:** 10 requests per minute, 100 per day per IP address.

**Reasoning:** A legitimate writer submitting their own work would submit at
most a handful of pieces per session, and rarely more than a few dozen per
day. 10/minute prevents rapid scripted flooding while giving real users headroom
for testing and re-submission after edits. 100/day provides a generous daily
ceiling that no legitimate user would hit but would stop a sustained automated
attack. Rate limiting is applied only to `POST /submit` (the expensive
endpoint) — `GET /log` and `POST /appeal` are not rate-limited in this
prototype.

---

## Anticipated edge cases

**1. Non-native English speaker writing formally.**
A human non-native speaker may produce text with unusually uniform sentence
structure and higher-than-average punctuation predictability — patterns the
stylometric signal associates with AI. This is a likely false positive. The
threshold asymmetry and the appeal workflow are the mitigations: the uncertain
zone is wide, and creators can explain their situation.

**2. Lightly edited AI output.**
A user who generates AI text and then manually edits it — adding typos, varying
sentence lengths, inserting personal anecdotes — may fool both signals.
Detection here is genuinely hard; we should not over-promise accuracy in the
label text.

**3. Very short texts (< 3 sentences).**
The stylometric variance estimate is unreliable on short texts. We handle this
by capping the stylometric signal's contribution at 0.5 (neutral) when fewer
than 3 sentences are detected, defaulting to the LLM signal.

**4. Poetry and highly stylised fiction.**
Deliberate stylistic choices (anaphora, minimalism, sentence fragments) may
look like AI uniformity to the stylometric signal or like atypical human writing
to the LLM. These genres will produce inflated uncertain classifications.

---

## AI tool plan

### M3 — Submission endpoint + first signal

- **Spec sections provided:** Detection signals (Signal 1 section) + Architecture diagram
- **Request:** Flask app skeleton with POST /submit stub + `get_llm_score()` function that calls Groq and parses the JSON response
- **Verification:** Call `get_llm_score()` directly on 3 test texts; check that it returns a float 0–1 and doesn't throw on short texts

### M4 — Second signal + confidence scoring

- **Spec sections provided:** Detection signals (Signal 2 section) + Uncertainty representation section + Architecture diagram
- **Request:** `get_style_score()` function computing the 3 sub-metrics + `compute_confidence()` combining both signals per the weighted formula
- **Verification:** Run all 4 test inputs; verify clearly-AI ≥ 0.75 and clearly-human ≤ 0.35; print both signal scores separately to diagnose any disagreements

### M5 — Production layer

- **Spec sections provided:** Transparency label variants + Appeals workflow section + Architecture diagram
- **Request:** `generate_label()` function mapping score to the three label variants + POST /appeal endpoint with status update + audit log append
- **Verification:** Submit inputs at each threshold boundary; confirm all three label variants are reachable; test appeal with a real `content_id` and verify GET /log shows `under_review`
