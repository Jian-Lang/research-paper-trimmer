# Research Paper Trimmer

A Codex skill that pulls short final lines back into English LaTeX paragraphs. Codex reads the surrounding text and suggests redundant words to delete. The skill recompiles the paper and keeps an edit only when it saves exactly one line and leaves the new final line at least 85% full.

## Install

Run this in Codex with the [skill installer](https://github.com/openai/skills#installing-a-skill), then restart Codex.

```text
$skill-installer install https://github.com/Jian-Lang/research-paper-trimmer/tree/main/skills/research-paper-trimmer
```

You'll need Git, Python 3.10+, Poppler (`pdftotext`), and TeX Live 2026 with `latexmk` and pdfLaTeX (pdfTeX 1.40.29). Set `TRIMMER_TEXBIN` to your TeX Live binary directory if it differs from `~/texlive/2026/bin/universal-darwin`.

## Prepare your paper

1. Clone your trusted Overleaf project locally using the command from [Integrations → Git](https://docs.overleaf.com/integrations-and-add-ons/git-integration-and-github-synchronization/git-integration). Skip this step if you already have a local copy.
2. In [Settings → Compiler](https://docs.overleaf.com/getting-started/recompiling-your-project/selecting-a-tex-live-version-and-latex-compiler), check the main file and confirm that the project uses pdfLaTeX and TeX Live 2026. You can also give Codex the Overleaf build log to verify the engine.

## Usage

Choose one mode and paste the corresponding prompt into Codex. Replace `~/paper` with your project path.

**Few words** flags final lines with at most three words by default. You can specify another limit.

```text
$research-paper-trimmer Preview ~/paper using a limit of 3 words on the final line.
```

**Half line** flags final lines occupying 50% or less of the available line width.

```text
$research-paper-trimmer Preview ~/paper in half-line mode.
```

## Review changes

Preview runs on a temporary copy. Compare `before.pdf` and `after.pdf`, then check `report.md` for edits and unresolved passages. The skill produces `changes.patch` when all checks pass or `preview.patch` when items still need review.

Ask Codex to apply the reviewed patch locally when you're ready. The skill leaves your template, equations, and citations intact and never pushes to Overleaf.
