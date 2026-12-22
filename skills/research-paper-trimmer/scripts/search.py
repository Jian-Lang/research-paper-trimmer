"""Generate deletion alternatives only from phrases the editor has approved."""
from itertools import combinations

from source import deletion_spans


def words(choice):
    return sum(len(s.partition("@")[0].split()) for s in choice)


def length(choice):
    return sum(len(s.partition("@")[0]) + 1 for s in choice)


def prepare_choices(spec, raw, paragraph):
    """Explicit alternatives are indivisible. A pool permits every nonempty subset."""
    if isinstance(spec, dict):
        pool = spec.get("pool")
        if (set(spec) != {"pool"} or not isinstance(pool, list) or not 1 <= len(pool) <= 8
                or not all(isinstance(s, str) for s in pool)):
            raise ValueError("expected a pool of 1–8 independently removable phrases")
        deletion_spans(raw, paragraph, pool)  # validate existence and disjointness
        variants = [list(c) for n in range(1, len(pool)+1) for c in combinations(pool, n)]
    else:
        if not isinstance(spec, list) or not spec:
            raise ValueError("expected a list of alternatives or a pool")
        variants = spec
    for variant in variants:
        deletion_spans(raw, paragraph, variant)
    return sorted(variants, key=lambda c: (words(c), length(c)))


def prioritize(options, tried, old, new):
    """Use the observed reflow to change direction without dropping alternatives."""
    if not options or "lines" not in new:
        return
    size = length(tried)
    if new["lines"] >= old["lines"]:
        # Estimate the remaining text in characters from the rendered last line.
        target = size + max(1, len(new["tail"].strip()))
        direction = 1
    else:
        target = max(1, size - round((1 - min(new["fill"], 1)) * 60))
        direction = -1
    options.sort(key=lambda c: ((length(c)-size)*direction <= 0,
                                abs(length(c)-target), words(c)))


def assessment(result, reasons):
    remaining = {k: reasons.get(k, "No deletion proposed")
                 for k, row in result["paragraphs"].items() if row["status"] == "candidate"}
    missing = [k for k, row in result["paragraphs"].items()
               if row["status"] in ("unmapped", "ambiguous")]
    review = result["review_lines"]
    status = "incomplete" if remaining else ("review" if missing or review else "clear")
    return dict(status=status, remaining=remaining, unmapped=missing, review_lines=review)
