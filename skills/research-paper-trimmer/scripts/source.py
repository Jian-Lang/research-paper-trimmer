"""Find prose in active LaTeX inputs. All offsets refer to the original UTF-8 text."""
from dataclasses import dataclass
import re

SKIP = (r"figure\*?|table\*?|tabular[x*]?|longtable|tikzpicture|algorithm\w*\*?|"
        r"verbatim\*?|lstlisting|minted|comment|thebibliography|filecontents\*?|forest")
MATH = r"equation\*?|align(?:at)?\*?|gather\*?|multline\*?|displaymath|eqnarray\*?"
# Replace ignored spans with spaces, keeping offsets and physical line numbers stable.
BLOCK = re.compile(r"\\begin\s*\{(" + SKIP + r")\}.*?\\end\s*\{\1\}", re.S)
DISPLAY = re.compile(r"\\begin\s*\{(" + MATH + r")\}.*?\\end\s*\{\1\}|\\\[.*?\\\]|\$\$.*?\$\$", re.S)
BRACES = r"\{(?:[^{}]|\{(?:[^{}]|\{[^{}]*\})*\})*\}"
BOUNDARY = re.compile(
    r"\\(?:part|chapter|(?:sub){0,2}section|(?:sub)?paragraph|input|include|bibliography|"
    r"bibliographystyle|includegraphics|caption|title|author|date|thanks|vspace|hspace)\*?"
    r"\s*(?:\[[^\]]*\]\s*)?" + BRACES +
    r"|\\(?:begin|end)\s*\{[^}]+\}(?:\[[^\]]*\])?"
    r"|\\(?:par|maketitle|newpage|clearpage|appendix|printbibliography|tableofcontents|item)\b(?:\[[^\]]*\])?"
    r"|^[ \t]*\r?\n", re.M)
COMMENT = re.compile(r"(?<!\\)(?:\\\\)*(%[^\r\n]*)")
WORD = r"[A-Za-z]+(?:['’\-][A-Za-z]+)*"


@dataclass
class Paragraph:
    file: str
    first: int
    last: int
    start: int
    end: int
    text: str
    display: bool = False
    kind: str = "body"
    ordinal: int = 1

    @property
    def key(self):
        suffix = "" if self.kind == "body" else f"#{self.kind}{self.ordinal}"
        return f"{self.file}:{self.first}{suffix}"


def annotations(file, raw):
    """Extract visible long captions and footnotes, preserving source offsets."""
    masked = list(raw)
    for match in COMMENT.finditer(raw):
        a, b = match.span(1)
        masked[a:b] = " " * (b-a)
    text = "".join(masked)
    begin = re.search(r"\\begin\s*\{document\}", text)
    end = re.search(r"\\end\s*\{document\}", text)
    # Floats are intentionally retained here. Ignore listings and verbatim examples.
    for m in BLOCK.finditer(text):
        if not m[1].startswith(("figure", "table", "longtable")):
            masked[m.start():m.end()] = " " * len(m[0])
    text = "".join(masked)
    commands = re.compile(r"(?<!\\)\\(caption|footnote(?:text)?)\*?\s*(?:\[(?:[^\]{}]|\{[^{}]*\})*\]\s*)?\{")
    counts = {}
    for m in commands.finditer(text, begin.end() if begin else 0, end.start() if end else len(text)):
        depth = 1
        for brace in re.compile(r"\\.|[{}]").finditer(text, m.end()):
            depth += (brace[0] == "{") - (brace[0] == "}")
            if depth:
                continue
            kind = "caption" if m[1] == "caption" else "footnote"
            line = raw.count("\n", 0, m.start()) + 1
            idx = counts[line, kind] = counts.get((line, kind), 0) + 1
            last = raw.count("\n", 0, brace.start()) + 1
            if text[m.end():brace.start()].strip():
                yield Paragraph(file, line, last, m.end(), brace.start(),
                                text[m.end():brace.start()], False, kind, idx)
            break


def segments(file, raw):
    yield from paragraphs(file, raw)
    yield from annotations(file, raw)


def paragraphs(file, raw):
    text = list(raw)

    def hide(start, end):
        text[start:end] = " " * (end - start)

    for match in COMMENT.finditer(raw):
        start, end = match.span(1)
        hide(start, end)
        # A commented line does not create a blank paragraph.
        text[start] = "\x01"
    body = "".join(text)
    begin = re.search(r"\\begin\s*\{document\}", body)
    finish = re.search(r"\\end\s*\{document\}", body)
    if begin:
        hide(0, begin.end())
    if finish:
        hide(finish.start(), len(raw))
    # Inline notes get separate IDs and must not vote for the surrounding body.
    for note in annotations(file, raw):
        if note.kind == "footnote":
            hide(note.start, note.end)
    for match in BLOCK.finditer(body):
        hide(*match.span())
        text[match.start()] = "\n"
    for match in DISPLAY.finditer("".join(text)):
        hide(*match.span())
        text[match.start()] = "\x02"
    masked = "".join(text)
    masked = re.sub(r"\\(?:label|index)\s*\{[^{}]*\}", lambda m: "\x01" * len(m[0]), masked)
    cuts = [m.span() for m in BOUNDARY.finditer(masked)]
    cuts += [m.span() for m in re.finditer("\x02", masked)]
    start = 0
    for end, following in sorted(cuts) + [(len(raw), len(raw))]:
        segment = masked[start:end].replace("\x01", " ")
        left = start + len(segment) - len(segment.lstrip())
        right = start + len(segment.rstrip())
        if re.search(r"[^\W\d_]", re.sub(r"\\[a-zA-Z@]+\*?", "", segment)):
            yield Paragraph(file, raw.count("\n", 0, left) + 1,
                            raw.count("\n", 0, right) + 1, left, right,
                            segment.strip(), masked[end:end+1] == "\x02")
        start = max(start, following)


def protected(text):
    """Mask comments, commands, braced/optional arguments, inline math and verbatim."""
    mask = list(text)
    token = re.compile(r"%[^\r\n]*|\\verb\*?(.).*?\1|\\\(.*?\\\)|\\\[.*?\\\]|"
                       r"\$\$.*?\$\$|\$(?:\\.|[^$])*?\$|\\(?:[A-Za-z@]+\*?|.)|[{}\[\]]", re.S)
    depth = 0
    start = 0
    for match in token.finditer(text):
        value = match[0]
        if value in ("{", "["):
            if not depth:
                start = match.start()
            depth += 1
        elif value in ("}", "]"):
            if depth:
                depth -= 1
                if not depth:
                    mask[start:match.end()] = " " * (match.end() - start)
        else:
            mask[match.start():match.end()] = " " * len(value)
    if depth:
        mask[start:] = " " * (len(mask) - start)
    return "".join(mask)


def deletion_spans(raw, paragraph, phrases):
    """Only whole words and one adjacent space. Optional @suffix disambiguates repeats."""
    if not isinstance(phrases, list) or not phrases:
        raise ValueError("expected a non-empty list of phrases")
    start, end = paragraph.start, paragraph.end
    # For captions and footnotes only the outer, visible argument is editable.
    if paragraph.kind == "body":
        plain = protected(raw)[start:end]
    else:
        plain = protected(raw[start:end])
    spans = []
    for spec in phrases:
        if not isinstance(spec, str):
            raise ValueError("expected a phrase string")
        phrase, sep, suffix = spec.partition("@")
        if not re.fullmatch(rf"{WORD}(?:[ \t]+{WORD})*", phrase) or (sep and not suffix):
            raise ValueError(f"whole words only: {spec!r}")
        pattern = r"(?<![\w’'\\-])" + re.escape(phrase) + r"(?![\w’'\-])"
        matches = [(m.start(), m.end()) for m in re.compile(pattern).finditer(raw, start, end)
                   if plain[m.start()-start:m.end()-start] == phrase
                   and paragraph.text[m.start()-start:m.end()-start] == phrase
                   and raw.startswith(suffix, m.end(), end)]
        if len(matches) != 1:
            raise ValueError(f"expected one unprotected match for {spec!r}, got {len(matches)}")
        spans.append(matches[0])
    joined = []
    for a, b in sorted(spans):
        if joined and a < joined[-1][1]:
            raise ValueError("overlapping deletions")
        if joined and raw[joined[-1][1]:a] in (" ", "\t"):
            a = joined.pop()[0]
        joined.append((a, b))
    cuts = []
    for a, b in joined:
        if b < end and raw[b] in " \t":
            b += 1
        elif a > start and raw[a-1] in " \t":
            a -= 1
        else:
            raise ValueError(f"no adjacent space for {raw[a:b]!r}")
        cuts.append((a, b))
    return cuts
