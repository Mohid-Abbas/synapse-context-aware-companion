"""Ollama task extraction with bilingual (Urdu/English) understanding.

Calls a local Ollama instance (default qwen2.5:7b-instruct) and uses
dateparser to convert natural-language time phrases into epoch seconds.
"""
from __future__ import annotations

import asyncio
import datetime
import json
import logging
import re
import time
from typing import Optional

log = logging.getLogger(__name__)


# ----------------------------------------------------------------------------
# Cheap regex pre-filter: if a transcript has no task-like vocabulary, skip
# the LLM call entirely. Saves ~500 ms and removes a major over-extraction
# source ("the weather is nice today" should not become a 4 PM task).
# ----------------------------------------------------------------------------
_TASK_HINTS = re.compile(
    r"\b(remind|reminder|remember to|don't forget|"
    r"schedule|appointment|meeting|"
    r"tomorrow|tonight|today|later today|this evening|this morning|"
    r"at \d|by \d|after \d|before \d|"
    r"o'?clock|"
    r"call|pick up|buy|send|email|text|meet|due|deadline|"
    r"alarm|wake|"
    r"\d{1,2}\s*(am|pm|a\.m\.|p\.m\.))",
    re.IGNORECASE,
)


def looks_task_like(text: str) -> bool:
    """True if the text contains any words/phrases suggestive of a task or time."""
    return bool(_TASK_HINTS.search(text))


SYSTEM_PROMPT = """\
You extract reminders / scheduled events from short conversation transcripts.
The transcript may be in English, Urdu (Naskh script), or Roman Urdu.

A "task" is any utterance describing a CONCRETE FUTURE EVENT with a CLEAR
TIME that the wearer should be reminded about. Grammatical voice doesn't
matter - first-person, third-person, plural ("we"), suggestive ("let's"),
or imperative all count, as long as the event has a specific time.

EXAMPLES - EXTRACT these as tasks:
  "I have a meeting at 5 PM"              -> task: meeting, 5 PM today
  "The meeting is at 3 o'clock"           -> task: meeting, 3 PM today
  "We're playing football at 4 PM"        -> task: playing football, 4 PM
  "Let's grab dinner at 7"                -> task: dinner, 7 PM
  "remind me to call mom at 5 PM"         -> task: call mom, 5 PM (priority >= 2)
  "Dinner with father at 8 PM"            -> task: dinner with father, 8 PM (priority >= 2)
  "Class starts at 9 in the morning"      -> task: class, 9 AM
  "I have to play with friends at 3"      -> task: play with friends, 3 PM

EXAMPLES - DO NOT extract (intent=chitchat):
  "Hello, how are you?"
  "What time is it?"
  "I called mom at 5 yesterday"            (past tense)
  "Sometime later we should meet"          (vague time)
  "If I go to the store..."                (hypothetical)
  "thank you for watching"                 (transcription artifact)
  "yeah" / "uh-huh" / "ok" / single words  (fragments)
  "The weather is nice today"              (no event + time)
  "Did you call mom yet?"                  (question)

For each extracted task, output:
  - description : task in concise English (translate from Urdu if needed)
  - when        : the time phrase as the speaker said it, e.g.
                  "3 o'clock", "5 PM today", "tomorrow at 9 AM",
                  "in 30 minutes". Keep "o'clock" if spoken that way;
                  downstream code normalises it.
  - priority    : 0 (info), 1 (normal), 2 (important), 3 (urgent).
                  Mentions of family (mom, dad, father, mother, brother,
                  sister, parent), authority (boss, teacher, sir, professor),
                  or urgency ("emergency", "urgent", "ASAP") -> priority >= 2.
                  Medical / hospital -> priority 3.

Output ONLY valid JSON, no prose, matching this schema EXACTLY:
{
  "tasks": [
    {"description": "...", "when": "...", "priority": 1}
  ],
  "intent": "schedule_task | navigate | chitchat",
  "destination": null,
  "summary": ""
}
If no actionable task is found, output:
  {"tasks": [], "intent": "chitchat", "destination": null, "summary": ""}
"""


class OllamaTaskExtractor:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.url       = cfg.get("ollama_url", "http://127.0.0.1:11434")
        self.model     = cfg.get("model", "qwen2.5:7b-instruct")
        self.timeout_s = float(cfg.get("timeout_s", 30))
        self._client = None

    def _ensure_client(self):
        if self._client is None:
            import ollama
            self._client = ollama.AsyncClient(host=self.url)
        return self._client

    async def preload(self) -> None:
        """Warm the LLM into VRAM and pin it with a 24h keep_alive.

        Ollama lazy-loads models on first request; without keep_alive it
        unloads after ~5 minutes of idleness. A 1-token "Hi" chat both
        triggers the load and resets the idle timer to 24h, so the model
        stays resident across long quiet periods.
        """
        client = self._ensure_client()
        await asyncio.wait_for(
            client.chat(
                model=self.model,
                messages=[{"role": "user", "content": "Hi"}],
                options={"num_predict": 1, "temperature": 0.0},
                keep_alive="24h",
            ),
            timeout=120.0,
        )

    async def extract(self, transcript: str) -> dict:
        client = self._ensure_client()
        try:
            resp = await asyncio.wait_for(
                client.chat(
                    model=self.model,
                    messages=[
                        {"role": "system", "content": SYSTEM_PROMPT},
                        {"role": "user",   "content": transcript},
                    ],
                    format="json",
                    options={"temperature": 0.2},
                ),
                timeout=self.timeout_s,
            )
        except asyncio.TimeoutError:
            log.warning("Ollama timed out on transcript: %s", transcript[:80])
            return _empty()
        except Exception:
            log.exception("Ollama call failed")
            return _empty()

        content = resp["message"]["content"]
        try:
            data = json.loads(content)
        except json.JSONDecodeError:
            log.warning("Ollama returned non-JSON: %s", content[:200])
            return _empty()

        data.setdefault("tasks", [])
        data.setdefault("intent", "chitchat")
        data.setdefault("destination", None)
        data.setdefault("summary", "")
        return data


def _empty() -> dict:
    return {"tasks": [], "intent": "chitchat",
            "destination": None, "summary": ""}


# ----------------------------------------------------------------------------
# Time-phrase normalisation.
# "5 o'clock" / "5 oclock" / "5 baje" are ambiguous AM-or-PM. We default to
# PM (everyday casual usage) and only flip to AM on explicit morning context.
# ----------------------------------------------------------------------------
_OCLOCK_RE = re.compile(
    r"\b(\d{1,2})\s*(?:o'?\s*clock|baje)\b",
    re.IGNORECASE,
)
_MORNING_RE = re.compile(
    r"\b(morning|dawn|sunrise|fajr|breakfast|subah)\b",
    re.IGNORECASE,
)


def _normalize_time_phrase(phrase: str) -> str:
    """Replace bare 'X o'clock' with explicit 'X PM' (or AM if morning)."""
    if not phrase:
        return phrase
    is_morning = bool(_MORNING_RE.search(phrase))
    suffix = "AM" if is_morning else "PM"

    def _replace(m):
        hour = int(m.group(1))
        if hour == 12:
            return "12 PM" if not is_morning else "12 AM"
        if hour == 0 or hour >= 13:
            return str(hour)
        return f"{hour} {suffix}"

    return _OCLOCK_RE.sub(_replace, phrase)


def parse_when(phrase: str, now: Optional[float] = None) -> Optional[int]:
    """Convert a natural-language time phrase to an epoch timestamp.

    Falls back to (now + 5s) on parse failure so non-empty intents still fire.
    Returns None for empty input.
    """
    if not phrase:
        return None
    now = now if now is not None else time.time()
    p = phrase.strip().lower()
    if p in ("now", "right now", "immediately", "abhi", "ab"):
        return int(now + 5)

    normalized = _normalize_time_phrase(phrase)

    try:
        import dateparser
        dt = dateparser.parse(
            normalized,
            settings={
                "PREFER_DATES_FROM": "future",
                "RELATIVE_BASE": datetime.datetime.fromtimestamp(now),
            },
        )
        if dt is None:
            return int(now + 5)
        return int(dt.timestamp())
    except Exception:
        log.exception("dateparser failed for %r", phrase)
        return int(now + 5)


# ----------------------------------------------------------------------------
# Priority keyword boost. Deterministic floor on task priority based on
# relationship / authority / urgency words in the description.
# ----------------------------------------------------------------------------
PRIORITY_KEYWORDS = {
    # Priority 3 (urgent / medical)
    "emergency":   3, "urgent": 3, "asap": 3,
    "ambulance":   3, "hospital": 3, "doctor": 3, "dr": 3,

    # Priority 2 (family - English)
    "mom":         2, "mommy": 2, "mama": 2, "mother": 2,
    "dad":         2, "daddy": 2, "papa": 2, "father": 2,
    "parent":      2, "parents": 2,
    "brother":     2, "sister": 2, "sibling": 2,
    "grandmother": 2, "grandfather": 2, "grandma": 2, "grandpa": 2,
    "wife":        2, "husband": 2, "spouse": 2,
    "son":         2, "daughter": 2, "kid": 2, "kids": 2, "child": 2,

    # Priority 2 (family - Urdu / Hindi, romanised)
    "ammi":        2, "amma": 2, "ami": 2,
    "abbu":        2, "abba": 2, "abu": 2,
    "bhai":        2, "bhaiya": 2, "bhaiyya": 2,
    "baji":        2, "behn": 2, "behan": 2, "appi": 2,
    "dadi":        2, "dada": 2, "nani": 2, "nana": 2,
    "chacha":      2, "chachi": 2, "khala": 2, "mamu": 2, "phupho": 2,

    # Priority 2 (authority / work)
    "boss":        2, "manager": 2, "supervisor": 2,
    "teacher":     2, "professor": 2, "instructor": 2,
    "ustad":       2, "ustaad": 2,
    "principal":   2, "dean": 2, "director": 2,
    "sir":         2, "madam": 2, "maam": 2,
}


def boost_priority_for_keywords(text: str, base_priority: int) -> int:
    """Bump priority based on relationship / authority / urgency keywords."""
    if not text:
        return base_priority
    norm = text.lower()
    best = base_priority
    for kw, p in PRIORITY_KEYWORDS.items():
        if p <= best:
            continue
        pattern = r"\b" + re.escape(kw) + r"(?:'s|s)?\b"
        if re.search(pattern, norm):
            best = p
    return best
