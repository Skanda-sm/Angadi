import difflib
import re
from decimal import Decimal

from apps.ledger.models import Customer

_UNITS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
    "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50,
    "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
}
_SCALES = {
    "hundred": 100,
    "thousand": 1000,
    "lakh": 100000,
    "lac": 100000,
    "crore": 10000000,
}

_CREDIT_WORDS = {
    "credit", "udhaar", "udhar", "khata", "add", "give", "given", "bill", "baki",
    "debit", "plus", "kodo", "kodri", "haku", "hakri", "salak", "sala",
}
_PAYMENT_WORDS = {
    "paid", "pay", "payment", "receive", "received", "jama", "collect", "collected",
    "settled", "settle", "wapas", "vapasi", "gave", "return", "returned", "kottidare",
    "kotta", "bandide", "minus",
}
_OPEN_WORDS = {"open", "show", "check", "balance", "ledger", "hisab", "view"}

_MODE_SYNONYMS = {
    "UPI": {"upi", "gpay", "googlepay", "phonepe", "paytm", "bhim", "qr", "online"},
    "CASH": {"cash", "nagad", "nugad", "rokka", "duggu"},
    "CARD": {"card", "swipe", "pos"},
    "BANK": {"bank", "neft", "rtgs", "imps", "transfer"},
}

_STOP_WORDS = (
    _CREDIT_WORDS
    | _PAYMENT_WORDS
    | _OPEN_WORDS
    | {w for s in _MODE_SYNONYMS.values() for w in s}
    | {
        "this", "is", "for", "to", "from", "by", "via", "in", "on", "of", "the", "a", "an",
        "person", "customer", "owner", "rupee", "rupees", "rs", "inr", "amount", "only",
        "account", "entry", "please", "pls", "make", "record", "note", "and", "with", "ge",
    }
)


def _words_to_number(tokens: list[str]) -> tuple[Decimal | None, set[int]]:
    """Parse spoken English number sequences like 'two thousand five hundred' into Decimal."""
    best_val = None
    best_indices: set[int] = set()
    n = len(tokens)
    i = 0
    while i < n:
        w = tokens[i]
        if w in _UNITS or w in _SCALES:
            total = 0
            current = 0
            used = set()
            j = i
            while j < n:
                tok = tokens[j]
                if tok == "and" and j + 1 < n and (tokens[j + 1] in _UNITS or tokens[j + 1] in _SCALES):
                    used.add(j)
                    j += 1
                    continue
                if tok in _UNITS:
                    current += _UNITS[tok]
                    used.add(j)
                elif tok in _SCALES:
                    scale = _SCALES[tok]
                    if scale == 100:
                        current = (current or 1) * 100
                    else:
                        total += (current or 1) * scale
                        current = 0
                    used.add(j)
                else:
                    break
                j += 1
            val = total + current
            if val > 0:
                best_val = Decimal(val).quantize(Decimal("0.01"))
                best_indices = used
                break
        i += 1
    return best_val, best_indices


def _extract_amount(raw_text: str) -> tuple[Decimal | None, str]:
    """Extract numeric or spoken-word amount and return (Decimal|None, text_without_amount)."""
    # Normalize "google pay" -> "googlepay" for clean mode parsing
    cleaned = re.sub(r"\bgoogle\s+pay\b", "googlepay", raw_text, flags=re.IGNORECASE)
    cleaned = re.sub(r"[₹]", " ", cleaned)

    # Match numbers like 1,250.50 or 500
    num_match = re.search(r"(?<![a-zA-Z0-9])(\d{1,3}(?:,\d{2,3})+(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?)(?![a-zA-Z0-9])", cleaned)
    if num_match:
        raw_num = num_match.group(1).replace(",", "")
        try:
            amt = Decimal(raw_num).quantize(Decimal("0.01"))
            if amt > Decimal("0.00"):
                without = (cleaned[: num_match.start()] + " " + cleaned[num_match.end() :]).strip()
                return amt, without
        except Exception:
            pass

    tokens = re.findall(r"[a-zA-Z]+", cleaned.lower())
    word_amt, used_idx = _words_to_number(tokens)
    if word_amt is not None:
        kept = [tok for idx, tok in enumerate(tokens) if idx not in used_idx]
        return word_amt, " ".join(kept)
    return None, cleaned


def _phonetic_key(name: str) -> str:
    s = re.sub(r"[^a-z]", "", name.lower())
    s = re.sub(r"(.)\1+", r"\1", s)
    s = s.replace("ph", "f").replace("ee", "i").replace("oo", "u").replace("th", "t").replace("sh", "s")
    return s


def _score_customer_match(query_tokens: list[str], query_phrase: str, customer_name: str) -> float:
    cust_lower = customer_name.lower().strip()
    cust_tokens = re.findall(r"[a-z0-9]+", cust_lower)
    if not cust_tokens or not query_phrase:
        return 0.0

    if query_phrase == cust_lower:
        return 1.0

    # Check if customer full name appears verbatim inside query
    if cust_lower in query_phrase:
        return 0.96

    # Check single or multi-token matches
    best = 0.0
    for qt in query_tokens:
        if len(qt) < 2:
            continue
        for ct in cust_tokens:
            if qt == ct:
                best = max(best, 0.92 if len(cust_tokens) == 1 else 0.88)
            elif ct.startswith(qt) and len(qt) >= 3:
                best = max(best, 0.83)
            else:
                ratio = difflib.SequenceMatcher(None, qt, ct).ratio()
                p_ratio = difflib.SequenceMatcher(None, _phonetic_key(qt), _phonetic_key(ct)).ratio()
                best = max(best, ratio * 0.85, p_ratio * 0.82)

    seq = difflib.SequenceMatcher(None, query_phrase, cust_lower).ratio()
    return round(max(best, seq), 3)


def parse_voice_command(shop, transcript: str) -> dict:
    raw = (transcript or "").strip()
    if not raw:
        return {
            "transcript": "",
            "intent": "UNKNOWN",
            "confidence": 0.0,
            "amount": None,
            "payment_mode": None,
            "description": "",
            "spoken_name": "",
            "matched_customer": None,
            "customer_candidates": [],
            "ambiguous_intent": False,
        }

    amount, text_no_amt = _extract_amount(raw)
    words = re.findall(r"[a-zA-Z0-9]+", text_no_amt.lower())

    # Detect payment mode
    payment_mode = None
    for mode, synonyms in _MODE_SYNONYMS.items():
        if any(w in synonyms for w in words):
            payment_mode = mode
            break

    # Detect intent
    has_credit = any(w in _CREDIT_WORDS for w in words)
    has_payment = any(w in _PAYMENT_WORDS for w in words)
    has_open = any(w in _OPEN_WORDS for w in words)

    ambiguous_intent = False
    if has_open and amount is None:
        intent = "OPEN_CUSTOMER"
    elif has_payment and not has_credit:
        intent = "PAYMENT"
    elif has_credit and not has_payment:
        intent = "CREDIT"
    elif payment_mode is not None and amount is not None:
        intent = "PAYMENT"
    elif amount is not None:
        # e.g. "Ramesh 500" or "for Suresh add 500" (if 'gave' wasn't used)
        intent = "CREDIT"
        ambiguous_intent = not has_credit
    elif has_open:
        intent = "OPEN_CUSTOMER"
    else:
        intent = "UNKNOWN"

    if intent == "PAYMENT" and payment_mode is None:
        payment_mode = "CASH"

    # Extract description from trailing "for <item...>" if multiple "for" or non-customer phrase
    description = ""
    name_source_text = text_no_amt
    # Remove known intent/mode/currency filler words to isolate candidate name & note
    candidate_tokens = [w for w in words if w not in _STOP_WORDS and not w.isdigit()]
    candidate_phrase = " ".join(candidate_tokens)

    customers = list(
        Customer.objects.filter(shop_id=shop.id, deleted_at__isnull=True, is_active=True).only(
            "id", "name", "phone", "current_balance"
        )
    )

    scored = []
    for c in customers:
        score = _score_customer_match(candidate_tokens, candidate_phrase, c.name)
        if score >= 0.55:
            scored.append((score, c))

    scored.sort(key=lambda item: (-item[0], item[1].name.lower()))
    top_candidates = [
        {
            "id": str(c.id),
            "name": c.name,
            "phone": c.phone,
            "current_balance": f"{c.current_balance:.2f}",
            "score": round(score, 2),
        }
        for score, c in scored[:5]
    ]
    matched_customer = top_candidates[0] if top_candidates and top_candidates[0]["score"] >= 0.65 else None

    # Remove matched customer tokens from spoken text to extract clean item/bill description
    if matched_customer:
        cust_words = set(re.findall(r"[a-z0-9]+", matched_customer["name"].lower()))
        leftover = [w for w in candidate_tokens if w not in cust_words]
        # Look for explicit item phrase after "for" if present in original text
        for_matches = re.findall(r"\bfor\s+([a-zA-Z0-9\s,&+-]+)", text_no_amt, flags=re.IGNORECASE)
        for seg in reversed(for_matches):
            seg_words = [
                w for w in re.findall(r"[a-zA-Z0-9]+", seg.lower())
                if w not in _STOP_WORDS and w not in cust_words and not w.isdigit()
            ]
            if seg_words:
                description = " ".join(seg_words).strip().capitalize()
                break
        if not description and leftover:
            description = " ".join(leftover).strip().capitalize()
        spoken_name = matched_customer["name"]
    else:
        spoken_name = " ".join(candidate_tokens).strip().title()

    confidence = 0.0
    if matched_customer and amount is not None:
        confidence = round(min(0.99, matched_customer["score"] * (0.95 if not ambiguous_intent else 0.85)), 2)
    elif matched_customer and intent == "OPEN_CUSTOMER":
        confidence = round(matched_customer["score"] * 0.9, 2)
    elif amount is not None or matched_customer:
        confidence = 0.5

    return {
        "transcript": raw,
        "intent": intent,
        "confidence": confidence,
        "amount": f"{amount:.2f}" if amount is not None else None,
        "payment_mode": payment_mode,
        "description": description[:200],
        "spoken_name": spoken_name,
        "matched_customer": matched_customer,
        "customer_candidates": top_candidates,
        "ambiguous_intent": ambiguous_intent,
    }
