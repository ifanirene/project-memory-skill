"""Bounded Markdown reading. Offsets refer to the unchanged decoded source."""
from bisect import bisect_right
from hashlib import sha256
import re


def sections(text: str, limit: int = 24000) -> list[dict]:
    """Pack whole heading sections. Split an oversized one at paragraph or line boundaries."""
    if limit <= 0:
        raise ValueError("Section limit must be positive")
    lines = [0]
    headings = {0: ""}
    fence = ""
    trail = {}
    for match in re.finditer(r".*(?:\n|$)", text):
        line = match[0].rstrip()
        if line.startswith(("```", "~~~")):
            fence = "" if fence == line[:3] else fence or line[:3]
        elif not fence and (m := re.match(r"^(#{1,6})\s+(.+)", line)):
            level = len(m[1])
            trail = {k: v for k, v in trail.items() if k < level}
            trail[level] = m[2].strip()[:160]
            headings[match.start()] = " / ".join(trail.values())
        if match.end() < len(text):
            lines.append(match.end())
    offsets = list(headings)
    start, chunks = 0, []
    while start < len(text) or not chunks:
        stop = min(start + limit, len(text))
        boundary = offsets[bisect_right(offsets, stop) - 1]
        if stop < len(text):
            if boundary > start:
                stop = boundary
            else:
                for delim in ("\n\n", "\n"):
                    split = text.rfind(delim, start, stop)
                    if split >= start:
                        stop = split + len(delim)
                        break
        anchor = offsets[bisect_right(offsets, start) - 1]
        chunks.append({"index": len(chunks) + 1, "heading": headings[anchor],
                       "start": start, "end": stop, "continued": anchor != start,
                       "start_line": bisect_right(lines, start),
                       "end_line": bisect_right(lines, max(start, stop - 1)),
                       "sha256": sha256(text[start:stop].encode()).hexdigest()})
        start = stop
    return chunks
