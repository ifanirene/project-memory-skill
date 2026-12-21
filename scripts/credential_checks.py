"""Shared filters for possible credentials. Never include matches in diagnostics."""
import re


# Allow quoted labels and values, line breaks and JSON-escaped separators.
# Require an assignment and an opaque run of characters so "token count" stays readable.
TOKEN_ASSIGNMENT = (
    r"""\btoken\b["'\x60*]*(?:\s*[:=]|\s+is\b)"""
    r"""(?:\s|\\[nrt]|\\?["'\x60*])*[a-z0-9_~+./=-]{16,}"""
)
CREDENTIAL = re.compile(
    r"""\b(?:password|passwd|api[_ -]?key|access[_ -]?token|secret)\b["']?\s*[:=]\s*\S+"""
    r"|\bBearer\s+\S+|\bsk-[A-Za-z0-9_-]{12,}"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----|\bAKIA[A-Z0-9]{16}\b|" + TOKEN_ASSIGNMENT,
    re.I,
)


def contains_credential(value):
    """Check decoded proposal fields, including assignments represented by JSON keys."""
    if isinstance(value, dict):
        return any(CREDENTIAL.search(key) or
                   (isinstance(v, str) and CREDENTIAL.search(key + ": " + v)) or
                   contains_credential(v) for key, v in value.items())
    if isinstance(value, list):
        return any(map(contains_credential, value))
    return isinstance(value, str) and bool(CREDENTIAL.search(value))
