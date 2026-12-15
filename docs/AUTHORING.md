# Docs authoring

The docs site (`https://panemog.pdl.wtf/docs/`) is generated. Never hand-edit `site/docs/*.html`.

```
docs/pages/<slug>.md      one page per feature area (you write these)
scripts/build_docs.py     md + argparse -> site/docs/*.html   (--check verifies)
scripts/serve_docs.py     local preview with clean URLs: http://127.0.0.1:8799/docs/
site/docs/docs.css        hand-written stylesheet
```

## The loop

```sh
python3 scripts/build_docs.py
python3 scripts/build_docs.py --check              # what CI runs
```

`--check` (and `tests/test_docs_site.py`) fails when a page is stale, a public `mog` command is not owned by any page, a page lacks a `## \`mog <cmd>\`` section for a command it owns, or a page names an unknown command.

## Page format

```markdown
---
title: Grid control
nav: Grid control            # sidebar label (optional)
order: 50                    # sidebar position
summary: One sentence. Shows as the lede and the meta description.
commands: balance add close  # top-level commands this page owns (each exactly once site-wide)
---

Intro paragraph.

{{commands}}                 <- table of this page's commands with their argparse help line

## `mog balance`             <- required heading form for every owned command (anchor #cmd-balance)

What it does, when to use it, the hotkey if any.


{{help balance}}             <- live `mog balance --help`, rendered from argparse at build time
{{help wt list}}             <- nested subcommands work too
```

Markdown subset: `##`/`###` headings, paragraphs, `-`/`1.` lists, fenced code, pipe tables, `>` notes, inline code, bold, italics, links. Keep it to that.

## Voice

