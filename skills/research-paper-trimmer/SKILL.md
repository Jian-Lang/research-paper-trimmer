---
name: research-paper-trimmer
description: "Trim short final lines in English LaTeX papers from a local Overleaf checkout. Use when asked to save lines by deleting redundant words, remove stray words at paragraph endings, or check final lines by word count or column width. Supports requests such as 论文段落瘦身、只删词省行、末行几个词、半行模式. Recompile with pdfLaTeX and verify the rendered PDF."
---

# Research Paper Trimmer

Use `scripts/trim.py` to measure the PDF and test deletions. Read the prose yourself to decide which words can go without changing the meaning. Reply in the user's language.

## Establish the inputs

- Work from a trusted local project. If given only an Overleaf link, direct the user to clone it first using **Integrations → Git** and provide the local path. Inspect custom build commands and latexmk configuration before compiling.
- If the user hasn't chosen a mode, ask them to choose **few words** (at most N words, default 3) or **half line** (at most 50% of the available width, including exactly half). Run the chosen mode alone. Use separate runs for a requested comparison.
- Check the main file, compiler and TeX Live version against Overleaf settings or a downloaded compiler log when available. A checkout alone cannot confirm the remote settings. When those settings are unknown, disclose that only the local engine was verified. Stop on a mismatch and explain the incompatibility. Never silently switch engines or edit the template.
- Require Git, Python 3.10+, Poppler's `pdftotext` and TeX Live 2026 with pdfLaTeX (pdfTeX 1.40.29). The default binary directory is `$HOME/texlive/2026/bin/universal-darwin`. Use `TRIMMER_TEXBIN` for the same distribution elsewhere. Resolve missing packages with that distribution's `tlmgr search --global --file '/name.sty'` and `tlmgr install`, then retry.

## Scan the rendered paper

Set `S` to this skill's absolute directory, `P` to the local project root, and `R` to a new absolute output path outside the project. Choose one command. Replace `main.tex` with the root-level main file or omit `--main` for automatic detection. Append `--overleaf-log /path/to/output.log` when available.

```bash
python3 "$S/scripts/trim.py" scan "$P" --main main.tex --words 3 --out "$R"
python3 "$S/scripts/trim.py" scan "$P" --main main.tex --half --out "$R"
```

The script enables SyncTeX on a temporary copy, runs `latexmk -pdf -interaction=nonstopmode -halt-on-error -file-line-error main.tex` and checks the log header. It matches line boxes and PDF word positions to the source files used in the build.

Read `report.md`, `scan.json` and the source around every `candidate`. Check captions, footnotes and prose before displayed equations as well as body text. Inspect `unmapped`, `ambiguous` and `review_lines` against the PDF for missed prose, hyphenation, citations and unusual layouts. Exclude single-line paragraphs, headings, table data, code and bibliography entries. Stop here for a scan-only request.

## Plan deletions

Read each entire paragraph. Look for redundant wording throughout it, including combinations across sentences. Preserve grammar, references, negation, scope, quantities, comparisons, confidence and technical terms. Keep capitalization, punctuation, line breaks, macros, math, citations and comments intact. Never add, replace or move text, adjust spacing commands or shorten a claim to meet the layout target.

Write `$R/plan.json` keyed by exact IDs from the scan. Use a `pool` of 1–8 phrases only when **any subset** can safely be deleted. Use a list of alternatives when phrases must be removed together. Each inner list is one complete option. The following illustrates the format.

```json
{
  "intro.tex:12": {"pool": ["also", "in this study"]},
  "methods.tex:28": [["in practice"], ["also@ report", "in our experiments"]]
}
```

Match complete, case-sensitive words or phrases on a single source line. For a repeated phrase, append `@` and enough exact following text to identify the occurrence. For example, `also@ report` deletes only `also` before ` report`. The script removes one adjacent horizontal space automatically. Use `[]` for a passage with no safe option and record the specific reason in your review.

## Recompile and resolve outstanding items

```bash
python3 "$S/scripts/trim.py" verify "$R" "$R/plan.json"
```

The verifier starts with small deletions, tries alternatives based on the observed line breaks, then rebuilds the exported patch on a fresh copy. Each edit must save exactly one line and leave the last line at least 85% full. Check for extra pages, new short endings, overfull boxes, missing glyphs and reference warnings.

- Exit 0 writes `changes.patch`. Review the edits for meaning and grammar and compare `before.pdf` with `after.pdf`, including floats and page breaks.
- Exit 2 writes `preview.patch`. Read `remaining.json` and `verified.json`. For each remaining candidate, inspect `attempts[].rejected_layout`. Try longer combinations if no line was saved, or shorter or different deletions if the new line is too short. Copy `next.json` to `plan.json` to retain successful edits and untried options. Add alternatives for exhausted entries and rerun verification. The default search budget is 16 passes per call.
- Other failures invalidate the result. Resolve the error and retry. Rescan into a fresh directory if the project changed.

Recheck all remaining candidates and unmatched PDF lines after the combined rebuild. Inspect possible missed prose in context and verify any additional edits on a temporary copy. Never guess at a source mapping. If further deletions would damage meaning or no safe edit passes, identify the passage and explain why it remains. Report unresolved items explicitly, even when most edits passed.

## Deliver or apply

Preview by default. Apply only on an explicit request, after reviewing the final patch and PDF. Use a nonempty `changes.patch` for a clear run. A `preview.patch` needs manual review of all outstanding items first. If prose remains unresolved, apply a partial patch only when the user accepts that scope.

```bash
git -C "$P" apply --check "$R/changes.patch" && git -C "$P" apply "$R/changes.patch"
```

Substitute the reviewed patch name if needed. Preserve existing edits. Rescan the applied sources with identical settings in a new output directory and confirm the layout matches the preview. Leave commits and remote synchronization to the user.

Report the mode, engine and remote verification status, coverage, edits and lines saved, page counts, unresolved items, file paths and whether changes were applied.
