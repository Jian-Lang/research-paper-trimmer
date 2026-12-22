#!/usr/bin/env python3
"""Scan a local Overleaf checkout and verify deletion-only plans on disposable copies."""
import argparse
from collections import Counter, defaultdict
import difflib
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from layout import analyze
from source import segments, deletion_spans
from search import assessment, prepare_choices, prioritize, words

BIN = Path(os.environ.get("TRIMMER_TEXBIN", Path.home() / "texlive/2026/bin/universal-darwin")).expanduser().resolve()
ENGINE = "pdfTeX 1.40.29 (TeX Live 2026)"
COMMAND = ["latexmk", "-pdf", "-interaction=nonstopmode", "-halt-on-error", "-file-line-error"]
MIN_FILL = .85


def read(path):
    return path.read_bytes().decode("utf-8")


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def check_engine(log):
    head = log.split("\n", 1)[0]
    if not (head.startswith("This is pdfTeX,") and "1.40.29 (TeX Live 2026)" in head
            and re.search(r"(?:preloaded )?format=pdflatex\b", head)):
        raise ValueError(f"expected pdfLaTeX / {ENGINE}, found {head[:180]}")


def find_main(project, name):
    if not project.is_dir():
        raise ValueError("provide a local project directory. Clone Overleaf first.")
    if not name:
        options = [f.name for f in project.glob("*.tex")
                   if re.search(r"(?m)^\s*\\documentclass\b", read(f))]
        if len(options) != 1:
            raise ValueError(f"specify Overleaf's main file with --main, found {options}")
        name = options[0]
    if (Path(name).name != name or name.startswith("-") or not name.endswith(".tex")
            or not (project / name).is_file()):
        raise ValueError("--main must name a .tex file at the project root")
    hint = re.search(r"(?im)^\s*%\s*!\s*tex\s+program\s*=\s*(\S+)", read(project / name))
    if hint and hint[1].lower() != "pdflatex":
        raise ValueError(f"project requests {hint[1]}, check Overleaf settings before compiling")
    for rc in (project / ".latexmkrc", project / "latexmkrc"):
        if rc.exists() and re.search(r"(?m)^[^#\n]*(?:\b(?:xe|lua)latex\b|\btectonic\b|\$pdf_mode\s*=\s*[245])", read(rc)):
            raise ValueError(f"check incompatible compiler settings in {rc.name}")
    return name


def prepare(project, work, job):
    for path in project.rglob("*"):
        if ".git" not in path.relative_to(project).parts and path.is_symlink():
            raise ValueError(f"copy symlinked inputs into the project first: {path}")
    shutil.copytree(project, work, ignore=shutil.ignore_patterns(".git", ".DS_Store", "__pycache__"))
    for ext in ("pdf", "log", "aux", "fls", "synctex.gz", "fdb_latexmk", "toc", "out", "blg", "bcf", "run.xml"):
        (work / f"{job}.{ext}").unlink(missing_ok=True)
    manifest = {str(p.relative_to(work)): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in sorted(work.rglob("*")) if p.is_file()}
    # This switch writes a sidecar only. Keep the project's rc and TeX sources intact.
    rc = work / (".latexmkrc" if (work / ".latexmkrc").exists() else "latexmkrc")
    with rc.open("a", encoding="utf-8") as stream:
        stream.write('\n$pdflatex =~ s/%O/%O -synctex=1/;\n')
    return manifest


def build(work, config, run):
    if not (BIN / "latexmk").is_file() or not (BIN / "pdflatex").is_file():
        raise ValueError(f"missing TeX Live 2026 tools in {BIN}")
    if not shutil.which("pdftotext"):
        raise ValueError("install Poppler to provide pdftotext")
    env = dict(os.environ, PATH=str(BIN) + os.pathsep + os.environ["PATH"])
    main = config["main"]
    job = Path(main).stem
    with (run / "build.txt").open("wb") as output:
        proc = subprocess.run(COMMAND + [main], cwd=work, env=env, stdin=subprocess.DEVNULL,
                              stdout=output, stderr=subprocess.STDOUT, timeout=600)
    if proc.returncode:
        raise ValueError(f"latexmk failed, inspect {run / 'build.txt'}")
    log = (work / (job + ".log")).read_text(errors="replace")
    check_engine(log)
    if not (work / (job + ".synctex.gz")).is_file():
        raise ValueError("SyncTeX missing, check the project's latexmkrc and output directory")
    warnings = re.findall(r"(?im)^.*(?:Overfull \\[hv]box|undefined (?:citations|references)|"
                          r"(?:Citation|Reference) .* undefined|multiply defined|Missing character:).*$", log)
    result = analyze(work, job, config["max_words"])
    result.update(warnings=warnings, engine=log.splitlines()[0])
    return result


def export(work, run, job, prefix):
    for ext in (".pdf", ".log"):
        shutil.copyfile(work / (job + ext), run / (prefix + ext))


def report(run, baseline, after=None, accepted=None, reasons=None):
    rows = baseline["paragraphs"]
    final = after or baseline
    gate = assessment(final, reasons or {})
    save(run / "remaining.json", gate)
    candidates = {k: v for k, v in rows.items() if v["status"] == "candidate"}
    limit = baseline["config"]["max_words"]
    mode = f"≤ {limit} words" if limit else "≤ 50% of the available width"
    lines = ["# Paragraph endings", "", f"{mode} · {ENGINE}", "",
             f"Scanned {len(rows)} passages. Flagged {len(candidates)}. "
             f"Accepted {len(accepted or {})}. Remaining {len(gate['remaining'])}. "
             f"Pages {baseline['pages']} → {final['pages']}.",
             f"Unmapped {len(gate['unmapped'])}. PDF lines to check {len(gate['review_lines'])}."]
    if after:
        lines.append(f"Layout status **{gate['status']}**")
    print("\n".join(lines[4:]))
    if not baseline["config"]["overleaf_log_checked"]:
        lines += ["", "Local engine verified. Overleaf settings were not independently verified."]
    if baseline["poppler_messages"] or final["poppler_messages"]:
        lines += ["", f"PDF extraction diagnostics {baseline['poppler_messages']} → "
                  f"{final['poppler_messages']}. See the JSON reports for details."]
    if gate["unmapped"]:
        lines += ["", "Check source locations " + ", ".join(gate["unmapped"])]
    lines += ["", "| Source | Page | Original final line | Words | Width | Result |",
              "|---|---:|---|---:|---:|---|"]
    for key, v in candidates.items():
        status = "Review"
        if after:
            status = gate["remaining"].get(key, "Recheck source mapping")
            if key in accepted:
                new = after["paragraphs"][key]
                removed = " / ".join(s.partition("@")[0] for s in accepted[key])
                status = f"Removed {removed}, {v['lines']} → {new['lines']} lines, {new['fill']:.1%} full"
        tail = v["tail"].replace("|", r"\|")
        lines.append(f"| `{key}` | {v['page']} | {tail} | {v['words']} | {v['fill']:.1%} | {status} |")
    if gate["review_lines"]:
        lines += ["", "## Unmatched PDF lines", "",
                  "Check for missed prose, table cells, figures and bibliography entries."]
        for item in gate["review_lines"]:
            lines.append(f"- Page {item['page']}, y = {item['y']} pt — {item['tail']}")
    (run / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def scan(args):
    project, run = args.project.resolve(), args.out.resolve()
    if run.is_relative_to(project):
        raise ValueError("--out must be outside the paper directory")
    if args.words is not None and args.words <= 0:
        raise ValueError("word limit must be positive")
    main = find_main(project, args.main)
    if args.overleaf_log:
        remote = args.overleaf_log.read_text(errors="replace")
        check_engine(remote)
        entry = re.search(r"(?m)^\*\*(?:\./)?([^\n]+\.tex)\s*$", remote)
        if entry and entry[1] != main:
            raise ValueError(f"Overleaf compiled {entry[1]}, local entry is {main}")
    config = dict(project=str(project), main=main, max_words=args.words,
                  overleaf_log_checked=bool(args.overleaf_log))
    run.mkdir(parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory(dir=run) as tmp:
        work = Path(tmp) / "paper"
        config["manifest"] = prepare(project, work, Path(main).stem)
        result = build(work, config, run)
        result["config"] = config
        save(run / "scan.json", result)
        export(work, run, Path(main).stem, "before")
    report(run, result)


def write_changes(work, raw, choices, spans):
    per_file = defaultdict(list)
    for key, phrases in choices.items():
        per_file[key.rsplit(":", 1)[0]].extend(spans[key, tuple(phrases)])
    for file, text in raw.items():
        for a, b in sorted(per_file[file], reverse=True):
            text = text[:a] + text[b:]
        (work / file).write_bytes(text.encode("utf-8"))


def make_patch(work, raw):
    diff = []
    for file, text in raw.items():
        for line in difflib.unified_diff(text.splitlines(True), read(work / file).splitlines(True),
                                         fromfile="a/" + file, tofile="b/" + file):
            diff.append(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n")
    return "".join(diff)


def improved(old, new):
    return (new.get("status") in ("ok", "single") and new["lines"] == old["lines"] - 1
            and MIN_FILL <= new["fill"] <= 1.02)


def regression(baseline, result):
    if Counter(result["poppler_diagnostics"]) - Counter(baseline["poppler_diagnostics"]):
        return "New PDF extraction diagnostics"
    if result["paragraphs"].keys() != baseline["paragraphs"].keys():
        return "Source paragraph IDs changed"
    if result["pages"] > baseline["pages"]:
        return "Page count increased"
    if Counter(result["warnings"]) - Counter(baseline["warnings"]):
        return "New typesetting, reference or glyph warning"
    for key, old in baseline["paragraphs"].items():
        status = result["paragraphs"].get(key, {}).get("status")
        if ((old["status"] in ("ok", "single") and status not in ("ok", "single")) or
                (old["status"] == "candidate" and status in ("unmapped", "ambiguous"))):
            return f"New short or unmapped ending at {key}"
    return None


def isolate_conflicts(choices, is_safe):
    """Preserve small edits first when a combination causes a document-wide regression."""
    keep = {}
    pending = sorted(choices, key=lambda k: words(choices[k]))
    # The full set has already failed. Try removing the largest change first.
    while pending:
        dropped = pending.pop()
        if pending and is_safe({k: choices[k] for k in pending}):
            keep = {k: choices[k] for k in pending}
            break
    # Reconsider other removed changes in the context that now compiles cleanly.
    for key in choices:
        if key not in keep and key != dropped and is_safe({**keep, key: choices[key]}):
            keep[key] = choices[key]
    return keep


def verify(args):
    run = args.run.resolve()
    baseline = json.loads(read(run / "scan.json"))
    config, rows = baseline["config"], baseline["paragraphs"]
    # A failed retry must not leave a previous deliverable looking current.
    for name in ("changes.patch", "preview.patch", "verified.json", "after.pdf", "after.log",
                 "remaining.json", "report.md"):
        (run / name).unlink(missing_ok=True)
    plan = json.loads(read(args.plan))
    if not isinstance(plan, dict):
        raise ValueError("expected a JSON object mapping paragraph IDs to deletion alternatives")
    job = Path(config["main"]).stem
    with tempfile.TemporaryDirectory(dir=run) as tmp:
        work = Path(tmp) / "paper"
        if prepare(Path(config["project"]), work, job) != config["manifest"]:
            raise ValueError("project changed since scan, run a new scan")
        raw, spans, options, accepted, reasons, targets = {}, {}, {}, {}, {}, {}
        rounds = getattr(args, "rounds", 16)
        if rounds < 1:
            raise ValueError("rounds must be positive")
        for key, alternatives in plan.items():
            if key not in rows or rows[key]["status"] != "candidate":
                raise ValueError(f"not a candidate: {key}")
            if alternatives == []:
                # A resume plan may have exhausted the options for just this passage.
                reasons[key] = "No remaining alternatives"
                continue
            file = rows[key]["file"]
            if file not in raw:
                raw[file] = read(work / file)
            p = targets[key] = next(p for p in segments(file, raw[file]) if p.key == key)
            try:
                options[key] = prepare_choices(alternatives, raw[file], p)
            except ValueError as exc:
                raise ValueError(f"{key}: {exc}") from exc
        # Try independent paragraphs together. Every retained combination must be rebuilt
        # without failed alternatives, including failures due to changed pagination.
        result = baseline
        attempts = []

        def safe_combination(subset):
            write_changes(work, raw, subset, spans)
            test = build(work, config, run)
            return (not regression(baseline, test) and
                    all(improved(rows[k], test["paragraphs"].get(k, {})) for k in subset))

        while True:
            proposed = {k: opts.pop(0) for k, opts in options.items()
                        if opts and k not in accepted and len(attempts) < rounds}
            for key, phrases in proposed.items():
                p = targets[key]
                spans[key, tuple(phrases)] = deletion_spans(raw[p.file], p, phrases)
            current = {**accepted, **proposed}
            if not current:
                result = baseline
                break
            write_changes(work, raw, current, spans)
            print(f"Pass {len(attempts)+1}: testing {len(proposed)}, retaining {len(accepted)}", flush=True)
            result = build(work, config, run)
            new = result["paragraphs"]
            failed = {k for k in current if not improved(rows[k], new.get(k, {}))}
            problem = regression(baseline, result) if not failed else None
            if problem:
                safe = isolate_conflicts(current, safe_combination)
                failed = set(current) - set(safe)
            outcomes = {k: {field: new.get(k, {}).get(field) for field in ("lines", "fill", "tail")}
                        for k in failed}
            attempts.append(dict(tried=proposed, rejected=sorted(failed), problem=problem,
                                 rejected_layout=outcomes))
            for k in failed:
                new_row = new.get(k, {})
                if not problem:
                    prioritize(options[k], current[k], rows[k], new_row)
                reasons[k] = problem or ("No line saved" if new_row.get("lines", 0) >= rows[k]["lines"]
                                         else "Did not save exactly one line with at least 85% fill")
                if options[k] and len(attempts) >= rounds:
                    reasons[k] += " (more alternatives available)"
            accepted = {k: v for k, v in current.items() if k not in failed}
            if not failed:
                break
        if accepted:
            # Construct the patch from the validated spans, never from build side effects.
            write_changes(work, raw, accepted, spans)
            patch = make_patch(work, raw)
            # Compile the exact exported patch against fresh sources and auxiliary files.
            clean = Path(tmp) / "clean"
            if prepare(Path(config["project"]), clean, job) != config["manifest"]:
                raise ValueError("source changed during verification")
            subprocess.run(["git", "apply", "--no-index", "-"], input=patch.encode(),
                           cwd=clean, check=True, env=dict(os.environ, GIT_CEILING_DIRECTORIES=str(clean.parent)))
            if any(read(clean / file) != read(work / file) for file in raw):
                raise ValueError("patch did not reproduce the validated source")
            check = build(clean, config, run)
            if (regression(baseline, check) or check["paragraphs"] != result["paragraphs"]
                    or check["pages"] != result["pages"]):
                raise ValueError("clean rebuild differs from the trial layout")
            result = check
            export(clean, run, job, "after")
        else:
            patch = ""
            for ext in (".pdf", ".log"):
                shutil.copyfile(run / ("before" + ext), run / ("after" + ext))
        gate = assessment(result, reasons)
        pending = gate["status"] != "clear"
        filename = "preview.patch" if pending else "changes.patch"
        (run / filename).write_bytes(patch.encode("utf-8"))
        resume = {k: [v] for k, v in accepted.items()}
        resume.update({k: options.get(k, []) for k in gate["remaining"]})
        save(run / "next.json", resume)
        save(run / "verified.json", dict(accepted=accepted, attempts=attempts, result=result,
                                          status=gate["status"], patch=filename))
        report(run, baseline, result, accepted, reasons)
        return 2 if pending else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(required=True)
    s = sub.add_parser("scan", help="build a baseline and locate short final lines")
    s.add_argument("project", type=Path)
    s.add_argument("--main")
    s.add_argument("--overleaf-log", type=Path, help="check the downloaded Overleaf compiler log")
    mode = s.add_mutually_exclusive_group(required=True)
    mode.add_argument("--words", nargs="?", const=3, type=int, metavar="N", help="at most N words (default 3)")
    mode.add_argument("--half", action="store_true", help="no more than half the line width")
    s.add_argument("--out", type=Path, required=True, help="new directory outside the paper")
    s.set_defaults(func=scan)
    v = sub.add_parser("verify", help="rebuild and export only successful deletions")
    v.add_argument("run", type=Path)
    v.add_argument("plan", type=Path)
    v.add_argument("--rounds", type=int, default=16, help="search passes per batch (default 16)")
    v.set_defaults(func=verify)
    args = parser.parse_args()
    try:
        return args.func(args)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"error: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
