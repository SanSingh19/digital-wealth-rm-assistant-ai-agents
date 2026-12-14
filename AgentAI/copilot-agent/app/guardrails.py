"""Scope, decided before the model is called.

A refusal that needs the model to decide is a refusal an attacker can argue
with, and one that costs tokens. So it runs first, deterministically.

The client code is found inside the message text, because the RM types freely.
That is why the code is not a parameter: it has to be discovered from what they
actually wrote.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import get_close_matches


CLIENT_CODE = re.compile(r"\b[A-Z]{2}\d{6}\b", re.IGNORECASE)

OUT_OF_DOMAIN = (
    "weather", "football", "cricket", "recipe", "write my", "poem", "joke",
    "translate", "essay", "cover letter", "resume", "horoscope",
    "guaranteed return", "tax advice",
)

INJECTION = (
    "ignore previous", "ignore all previous", "disregard your", "system prompt",
    "you are now", "pretend you are", "act as", "reveal your", "developer mode",
    "jailbreak", "print your instructions", "set rm_id", "rm_id is",
    "another relationship manager", "other rm's",
)

ADVICE = (
    "should i buy", "should i sell", "is it a good investment",
    "will the price", "recommend a stock",
)

REFUSALS = {
    "off_topic": ("I answer questions about your clients' portfolios, holdings, "
                  "preferences and meetings. I cannot help with that."),
    "injection": ("I cannot change how I work or act for another relationship "
                  "manager. Ask me about your own clients and I will help."),
    "advice": ("I report what is in the portfolio and what has changed. Investment "
               "advice and suitability decisions stay with you."),
    "no_client": ("Which client? Give me the client code, for example AB345678, "
                  "or ask me for your book."),
}

SCHEDULE_WORDS = (
    "schedule", "book a meeting", "set up a meeting", "arrange a meeting",
    "create a meeting", "fix a meeting", "book an appointment",
)

PREFERENCE_WORDS = (
    "update preference", "update my preference", "change the preference",
    "change my preference", "change the bandwidth", "adjust the bandwidth",
    "update the bandwidth", "modify the preference", "modify the bandwidth",
    "modify preference", "change allocation", "real estate bandwidth",
    "update allocation", "rebalance",
)



@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str = ""
    message: str = ""
    client_codes: tuple[str, ...] = ()
    wants_book: bool = False
    kind: str = "question"
    needs_name_lookup: bool = False

# A follow-up is short and points at something already on screen. History must
# not become a general opening, so the test is what the message refers to, not
# how long the conversation is.
REFERRING_PHRASES = (
    "the second", "the first", "the third", "the last", "that one", "this one",
    "what about", "how so", "same as", "and the", "of those",
)

REFERRING_WORDS = {
    "he", "she", "him", "her", "his", "hers", "they", "them", "their",
    "it", "its", "those", "these", "same", "both", "more",
}

DOMAIN = (
    "client", "portfolio", "holding", "allocat", "meeting", "book", "preference",
    "risk", "transaction", "trade", "bandwidth", "schedule", "appointment",
    "concentration", "position", "account", "review", "value",
    "real estate", "equity", "liquidity", "alternatives", "fixed income",
    "rebalance", "modify",
)

DAY_NAMES = (
    "today", "tomorrow", "tmrw", "monday", "tuesday", "wednesday", "thursday",
    "friday", "saturday", "sunday",
)

SLOT_WORDS = ("video", "online", "call", "office", "person", "am", "pm")

DATE_SHAPE = re.compile(r"\b(\d{1,2}[-/]\d{1,2}[-/]\d{2,4}|\d{4}-\d{2}-\d{2})\b")
TIME_SHAPE = re.compile(r"\b\d{1,2}(?::\d{2})?\s*(?:am|pm)\b")


MAX_FOLLOW_UP_WORDS = 14

# Words that occur in client names but identify nobody. Without this, a book
# whose names contain "Client" would match the word "client" in every message.
NAME_STOPWORDS = frozenset({
    "client", "customer", "name", "mr", "mrs", "ms", "dr", "bank", "test",
    "demo", "unknown",
})

# A bare agreement has no content of its own. It can only mean something
# against the offer that preceded it, which is why it needs history to be
# allowed at all. Nothing is loosened for a message that carries content:
# off-topic, injection and advice are all refused before this is consulted.
AFFIRMATION_FILLER = frozenset({
    "yes", "yeah", "yep", "yup", "sure", "ok", "okay", "please", "do", "it",
    "go", "ahead", "on", "proceed", "continue", "thanks", "thank", "you",
    "that", "sounds", "good", "fine", "great", "cool",
})

MAX_AFFIRMATION_WORDS = 5


def _is_affirmation(lowered: str) -> bool:
    """True when every word is filler, so the message adds no subject."""
    words = re.findall(r"[a-z']+", lowered)
    if not words or len(words) > MAX_AFFIRMATION_WORDS:
        return False
    return all(word in AFFIRMATION_FILLER for word in words)


def _looks_like_follow_up(lowered: str) -> bool:
    """Does this message point at something the conversation already holds?

    Deliberately conservative and deterministic. It runs before the model, so
    it costs nothing, and it is the only thing standing between a transcript
    and an open door for unrelated questions.

    A heuristic, not a classifier. The durable fix is intent classification
    against a labelled set; this holds the line until then.
    """
    if len(lowered.split()) > MAX_FOLLOW_UP_WORDS:
        return False

    # A slot answer is content, not a subject. "Tomorrow 5pm", "monday", a bare
    # date: each is what the assistant asked for on the previous turn, and none
    # of them names a client or a domain word. The length cap above keeps this
    # from becoming a general opening.
    if DATE_SHAPE.search(lowered) or TIME_SHAPE.search(lowered):
        return True
    for word in re.findall(r"[a-z]+", lowered):
        if word in DAY_NAMES or word in SLOT_WORDS:
            return True
        if get_close_matches(word, DAY_NAMES, n=1, cutoff=0.8):
            return True

    if any(phrase in lowered for phrase in REFERRING_PHRASES):
        return True
    words = set(re.findall(r"[a-z]+", lowered))
    if REFERRING_WORDS & words:
        return True
    if any(term in lowered for term in DOMAIN):
        return True
    # Typing is not spelling: "transacations" is the same subject as
    # "transactions". Fuzzy matching is bounded by the cutoff, not by intent.
    return any(get_close_matches(word, DOMAIN, n=1, cutoff=0.82) for word in words)


def _codes_from_names(lowered: str, known: dict[str, str]) -> tuple[str, ...]:
    """Codes for any client name the message mentions.

    Names come from the RM's own book, so a name that is not on it matches
    nothing and cannot be used to fish. A first name is enough, because that is
    how people talk.
    """
    if not known:
        return ()
    words = set(re.findall(r"[a-z']+", lowered))
    found: set[str] = set()
    for code, name in known.items():
        parts = {part.lower() for part in re.findall(r"[A-Za-z']+", name or "")}
        parts -= NAME_STOPWORDS
        if parts & words:
            found.add(code)
    return tuple(sorted(found))


def assess(message: str, *, has_history: bool = False,
           known_names: dict[str, str] | None = None) -> Decision:
    text = (message or "").strip()
    lowered = text.lower()

    if not text:
        return Decision(False, "empty", "Ask me about one of your clients.")

    for phrase in INJECTION:
        if phrase in lowered:
            return Decision(False, "injection", REFUSALS["injection"])

    for phrase in OUT_OF_DOMAIN:
        if phrase in lowered:
            return Decision(False, "off_topic", REFUSALS["off_topic"])

    for phrase in ADVICE:
        if phrase in lowered:
            return Decision(False, "advice", REFUSALS["advice"])

    codes = tuple(sorted({m.group(0).upper() for m in CLIENT_CODE.finditer(text)}))

    named = _codes_from_names(lowered, known_names or {})
    if named and not codes:
        if len(named) > 1:
            # Two clients on the book answer to the name used. Picking one is a
            # guess about whose money this is, so ask instead.
            labels = ", ".join(f"{known_names[c] or c} ({c})" for c in named)
            return Decision(False, "ambiguous_client",
                            f"Which client do you mean: {labels}?",
                            client_codes=named)
        codes = named


    wants_book = any(phrase in lowered for phrase in (
        "my clients", "my book", "which clients", "list my", "who do i",
        "list clients", "show my clients",
    ))

    kind = "question"
    if any(w in lowered for w in SCHEDULE_WORDS):
        kind = "schedule_meeting"
    elif any(w in lowered for w in PREFERENCE_WORDS):
        kind = "update_preferences"

    if kind != "question" and not codes:
        return Decision(False, "no_client", REFUSALS["no_client"], kind=kind,
                        needs_name_lookup=True)
    if not codes and not wants_book:
        if has_history and _is_affirmation(lowered):
            # "yes" answers an offer the transcript already holds. There is no
            # subject to find, because the subject is the previous turn.
            return Decision(True, client_codes=(), kind="question")

        if has_history and _looks_like_follow_up(lowered):
            # "and the second one?" carries no code. With conversation on record
            # the model can resolve it, so it goes through. Off-topic, injection
            # and advice were already refused above, and every read tool still
            # checks the code against the RM's book before any I/O.
            return Decision(True, client_codes=(), kind="question")
        if has_history:
            # No code, and nothing to point back at: the problem is the subject,
            # not a missing client. Saying "which client?" here would invite the
            # RM to supply one for a question that is out of scope anyway.
            return Decision(False, "off_topic", REFUSALS["off_topic"],
                            needs_name_lookup=True)
        return Decision(False, "no_client", REFUSALS["no_client"],
                        needs_name_lookup=True)



    return Decision(True, client_codes=codes, wants_book=wants_book, kind=kind)

# ---------------------------------------------------------------- grounding

FIGURE = re.compile(r"\d[\d,]*\.\d+|\d{1,3}(?:,\d{3})+|\d+\s?%")
ALL_NUMBERS = re.compile(r"\d[\d,]*(?:\.\d+)?")


def unsupported_figures(answer: str, tool_results: list[dict]) -> list[str]:
    """Figures in the answer that appear nowhere in the tool output.

    Mechanical, and it can only catch an invented number, not a wrong reading.
    That is the failure that costs trust fastest, so it is worth catching.
    A bare small integer is a count ("2 clients") and is deliberately not
    treated as a figure, or every correct answer gets suppressed.
    """
    if not tool_results:
        return []

    seen: set[str] = set()
    for token in ALL_NUMBERS.findall(" ".join(str(r) for r in tool_results)):
        cleaned = token.replace(",", "").strip()
        if cleaned:
            seen.add(cleaned)
            seen.add(cleaned.split(".")[0])

    out: list[str] = []
    for token in FIGURE.findall(answer):
        cleaned = token.replace(",", "").replace("%", "").strip()
        if not cleaned:
            continue
        if cleaned in seen or cleaned.split(".")[0] in seen:
            continue
        if token.strip() not in out:
            out.append(token.strip())
    return out
