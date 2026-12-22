"""Join SyncTeX line boxes to Poppler word coordinates and the input paragraphs."""
from collections import Counter, defaultdict
from dataclasses import dataclass, field
import gzip
import hashlib
from pathlib import Path
import re
import subprocess
import unicodedata
import xml.etree.ElementTree as ET

from source import segments


def pdf_words(pdf):
    proc = subprocess.run(["pdftotext", "-bbox", str(pdf), "-"], capture_output=True, check=True)
    xml = re.sub(rb"[\x00-\x08\x0b\x0c\x0e-\x1f]", b"", proc.stdout)
    pages = {}
    for page, node in enumerate(ET.fromstring(xml).findall("./{*}body/{*}doc/{*}page"), 1):
        words = defaultdict(list)
        for word in node.findall("./{*}word"):
            x, y, right, bottom = (float(word.get(k)) for k in ("xMin", "yMin", "xMax", "yMax"))
            # Approximate the baseline, then bin to avoid a quadratic page scan.
            base = y + .78 * (bottom - y)
            words[round(base)].append((x, right, word.text or ""))
        pages[page] = words
    if not pages:
        raise ValueError("no PDF pages found")
    return pages, proc.stderr.decode(errors="replace")


@dataclass
class Box:
    page: int
    x: float
    y: float
    width: float
    refs: Counter = field(default_factory=Counter)
    text: str = ""
    fill: float = 0

    def measure(self, words):
        line = sorted(w for i in range(round(self.y) - 3, round(self.y) + 4)
                      for w in words.get(i, ())
                      if self.x - 1 <= (w[0] + w[1]) / 2 <= self.x + self.width + 1)
        if line:
            self.text = " ".join(w[2] for w in line).strip()
            self.fill = (max(w[1] for w in line) - min(w[0] for w in line)) / self.width


def read_boxes(sync, root, pages):
    files, groups, stack, bibliography = {}, defaultdict(list), [], set()
    box_re = re.compile(r"\((\d+),(\d+):(-?\d+),(-?\d+):(-?\d+),(-?\d+),(-?\d+)")
    ref_re = re.compile(r"[xkg$](\d+),(\d+):")
    page = 0
    with gzip.open(sync, "rt", errors="replace") as stream:
        for s in stream:
            if s.startswith("Input:"):
                _, tag, path = s.rstrip().split(":", 2)
                path = (root / path).resolve()
                if path.suffix == ".bbl":
                    bibliography.add(int(tag))
                if path.suffix.lower() == ".tex" and path.is_relative_to(root) and path.is_file():
                    files[int(tag)] = str(path.relative_to(root))
            elif s.startswith(("Magnification:", "Unit:", "X Offset:", "Y Offset:")):
                name, value = s.strip().split(":")
                if int(value) != {"Magnification": 1000, "Unit": 1}.get(name, 0):
                    raise ValueError(f"unsupported SyncTeX scale or offset: {s.strip()}")
            elif s.startswith("{"):
                page = int(s[1:])
            elif s.startswith(("[", "(")):
                box = None
                match = box_re.match(s)
                if match and page in pages and stack and stack[-1][0] == "[":
                    tag, row, x, y, width, height, depth = map(int, match.groups())
                    # PDF points per TeX scaled point for pdfTeX with default magnification.
                    unit = 72 / 72.27 / 65536
                    if width * unit > 35 and 1 < height * unit < 35 and depth * unit < 20:
                        box = Box(page, x * unit, y * unit, width * unit)
                        box.measure(pages[page])
                        if box.text:
                            groups[(tag, row, width)].append(box)
                stack.append((s[0], box))
            elif s.startswith(("]", ")")):
                stack.pop()
            elif stack and stack[-1][1] and (match := ref_re.match(s)):
                stack[-1][1].refs[tuple(map(int, match.groups()))] += 1
    return files, groups, bibliography


def tokens(text):
    return re.findall(r"\d+(?:[.,]\d+)+|[^\W_]+(?:[-’'][^\W_]+)*", unicodedata.normalize("NFKC", text).lower())


def grams(text):
    words = tokens(re.sub(r"\\[A-Za-z@]+\*?", " ", text))
    return set(zip(words, words[1:], words[2:]))


def selected(lines, words, fill, max_words):
    return lines >= 2 and (words <= max_words if max_words is not None else fill <= .5)


def analyze(root, job, max_words):
    pages, errors = pdf_words(root / (job + ".pdf"))
    files, groups, bibliography = read_boxes(root / (job + ".synctex.gz"), root, pages)
    sources = {file: (root / file).read_bytes().decode("utf-8") for file in dict.fromkeys(files.values())}
    paras = [p for file, text in sources.items() for p in segments(file, text)]
    counts = Counter(p.key for p in paras)
    by_line = {(p.file, n): p.key for p in paras if p.kind == "body" for n in range(p.first, p.last + 1)}
    by_gram = defaultdict(set)
    for p in paras:
        for gram in grams(p.text):
            by_gram[gram].add(p.key)
    hits = defaultdict(list)
    by_id = {p.key: p for p in paras}
    notes = defaultdict(list)
    for p in paras:
        if p.kind != "body":
            for n in range(p.first, p.last + 1):
                notes[p.file, n].append(p)
    reference_lines = defaultdict(list)
    for key, boxes in groups.items():
        tag, line, _ = key
        if tag in bibliography:
            for box in boxes:
                reference_lines[box.page].append((box.x, box.y))
            continue
        # A caption may be wrapped in an outer box sharing its last baseline.
        # Use the innermost box with the most glyph evidence at each position.
        positions = {}
        for box in boxes:
            location = box.page, round(box.x, 1), round(box.y, 1)
            if location not in positions or box.refs.total() > positions[location].refs.total():
                positions[location] = box
        unique = sorted(positions.values(), key=lambda b: (b.page, b.x, b.y))
        note_choices = notes.get((files.get(tag), line), [])
        if note_choices:
            visible = " ".join(b.text for b in unique)
            matches = [(len(grams(p.text) & grams(visible)), p) for p in note_choices
                       if grams(p.text) & grams(visible) or
                       (tokens(p.text) and tokens(visible)[-len(tokens(p.text)):] == tokens(p.text))]
            if len(matches) == 1:
                score, note = matches[0]
                hits[note.key].append((1 + score, score, unique))
                continue
        evidence = []
        for box in boxes:
            votes, anchors = Counter(), Counter()
            for (tag, n), weight in box.refs.items():
                pid = by_line.get((files.get(tag), n))
                if pid:
                    votes[pid] += weight
            for gram in grams(box.text):
                ids = by_gram.get(gram, ())
                if len(ids) == 1:
                    anchors.update(ids)
            evidence.append((votes, anchors))
        # The horizontal box tag is where TeX broke the paragraph, sometimes
        # the next heading or even a different file. Use the glyphs inside it.
        marks = sum((v for v, _ in evidence), Counter())
        anchors = sum((a for _, a in evidence), Counter())
        if not marks and (not anchors or key[0] not in files):
            continue
        pid = (marks or anchors).most_common(1)[0][0]
        if by_id[pid].kind != "body":
            continue
        if not marks and anchors[pid] < 4:
            continue
        if len(marks) > 1 and marks.most_common(2)[1][1] >= 4:
            continue
        lines = []
        for box, (v, a) in zip(boxes, evidence):
            if v[pid] or a[pid] >= 1:
                lines.append(box)
            elif lines and not v and box.page == lines[-1].page and 5 < box.y - lines[-1].y < 20:
                # A one-word tail can have just the paragraph-break tag.
                tail = tokens(box.text)
                citation_end = (re.search(r"\\[a-zA-Z]*cite[a-zA-Z]*\{[^{}]*\}[.,;:]?\s*$", by_id[pid].text)
                                and re.search(r"\b(?:19|20)\d{2}[a-z]?\)[.,;:]?$", box.text))
                if tail and (citation_end or (len(tail) <= 3 and tokens(by_id[pid].text)[-len(tail):] == tail)):
                    lines.append(box)
        if lines:
            hits[pid].append((marks[pid], anchors[pid], lines))
    rows = {}
    for p in paras:
        row = rows[p.key] = dict(file=p.file, first=p.first, last=p.last, kind=p.kind, status="unmapped")
        if counts[p.key] > 1:
            row["status"] = "ambiguous"
            continue
        matches = sorted(hits[p.key], key=lambda hit: hit[:2], reverse=True)
        if not matches:
            continue
        if len(matches) > 1 and (p.kind != "body" or
                                 (matches[1][0] > matches[0][0] * .6 and matches[1][1] >= 2)):
            row["status"] = "ambiguous"
            continue
        _, _, boxes = matches[0]
        last = boxes[-1]
        words = len(tokens(last.text))
        status = "ok"
        if len(boxes) == 1:
            status = "single"
        elif not words:
            status = "unmapped"
        elif selected(len(boxes), words, last.fill, max_words):
            status = "candidate"
        row.update(status=status, before_display=p.display, page=last.page, lines=len(boxes), tail=last.text, words=words,
                   fill=last.fill, width_pt=round(last.width, 2), x=round(last.x, 1), y=round(last.y, 1))
    if not any("page" in r for r in rows.values()):
        raise ValueError("no prose could be matched to the PDF, inspect the input and SyncTeX output")
    messages = errors.splitlines()
    diagnostics = Counter(re.sub(r" \(\d+\):", ":", m) for m in messages)
    return {"pages": len(pages), "paragraphs": rows, "poppler_messages": len(messages),
            "poppler_diagnostics": diagnostics, "review_lines": unassigned_tails(pages, rows, max_words, reference_lines)}

def unassigned_tails(pages, rows, max_words, reference_lines=None):
    """Independently flag unmatched short lines that follow a full line in a known column."""
    columns = Counter((round(v["x"]), round(v["width_pt"])) for v in rows.values() if "x" in v)
    known = defaultdict(list)
    for row in rows.values():
        if "page" in row:
            known[row["page"]].append((row["x"], row["y"]))
    for page, positions in (reference_lines or {}).items():
        known[page].extend(positions)
    extra = []
    for n, bins in pages.items():
        for x, width in columns:
            if columns[x, width] < 2 and len(columns) > 1:
                continue
            previous = None
            for y in sorted(bins):
                group = sorted(w for dy in range(-2, 3) for w in bins.get(y+dy, ())
                               if x-2 <= w[0] < x+width-1)
                if not group or group[0][0] > x+20:
                    continue
                end = max(w[1] for w in group)
                if end-x >= .80*width:
                    previous = y
                    continue
                if previous is None or not 5 <= y-previous <= 20:
                    continue
                if any(abs(xx-x)<22 and abs(yy-y)<4 for xx, yy in known[n]):
                    continue
                text = " ".join(w[2] for w in group)
                fill = (end-group[0][0])/width
                if tokens(text) and selected(2, len(tokens(text)), fill, max_words):
                    fingerprint = hashlib.sha256(f"{n}/{x}/{y}/{text}".encode()).hexdigest()[:12]
                    extra.append(dict(id=f"pdf-{fingerprint}", page=n, x=x, y=y, tail=text, fill=fill))
                    known[n].append((x,y))
    return extra
