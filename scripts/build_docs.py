#!/usr/bin/env python3
"""Build the panemog docs site (site/docs/) from docs/pages/*.md.

    python3 scripts/build_docs.py          # write site/docs/*.html
    python3 scripts/build_docs.py --check  # exit 1 if anything is stale or missing

Sources of truth:
  docs/pages/<slug>.md   hand-written page, with a small front-matter header
  src/panemog            argparse parser: every {{help ...}} block and the CLI
                         reference are rendered from it, so flags never drift

--check fails when: a generated page differs from what is on disk, a public
`mog` command is not owned by any page, a page names an unknown command, or a
page lacks a section for a command it owns. CI runs it, and
tests/test_docs_site.py runs it under pytest.

Standard library only, like the rest of panemog.
"""

from __future__ import annotations

import argparse
import html
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAGES = ROOT / "docs" / "pages"
OUT = ROOT / "site" / "docs"
HELP_COLUMNS = "88"
# argparse help layout changed in 3.13 ("-s, --session S" vs "-s S, --session S").
# Pages are rendered with 3.13+; older Pythons can still run the structural checks.
RENDER_PY = (3, 13)

# Hidden commands that still get documented (aura-farming extras behind `mog fun`).
DOCUMENTED_HIDDEN = {"scores", "pet", "vibe", "konami", "cart"}


# --------------------------------------------------------------------------- CLI

def _parser() -> argparse.ArgumentParser:
    sys.path.insert(0, str(ROOT / "src"))
    from panemog.cli_parser import build_parser

    p = build_parser()
    p.prog = "mog"
    return p


def _subparsers(p: argparse.ArgumentParser) -> argparse._SubParsersAction | None:
    for a in p._actions:
        if isinstance(a, argparse._SubParsersAction):
            return a
    return None


def cli_commands(p: argparse.ArgumentParser) -> dict[str, dict[str, object]]:
    """name -> {help, aliases, parser, hidden} for every top-level subcommand."""
    sp = _subparsers(p)
    assert sp is not None
    helps = {a.dest: a.help for a in sp._choices_actions}
    seen: dict[int, str] = {}
    out: dict[str, dict[str, object]] = {}
    for name, sub in sp.choices.items():
        if id(sub) in seen:  # alias of an earlier name
            out[seen[id(sub)]]["aliases"].append(name)  # type: ignore[union-attr]
            continue
        seen[id(sub)] = name
        h = helps.get(name)
        hidden = name.startswith("_") or h == argparse.SUPPRESS or h is None
        out[name] = {"help": "" if hidden else h, "aliases": [], "parser": sub, "hidden": hidden}
    return out


def public_commands(cmds: dict[str, dict[str, object]]) -> list[str]:
    return [n for n, c in cmds.items() if not c["hidden"] or n in DOCUMENTED_HIDDEN]


def help_text(p: argparse.ArgumentParser, path: list[str]) -> str:
    cur = p
    for part in path:
        sp = _subparsers(cur)
        if sp is None or part not in sp.choices:
            raise KeyError(" ".join(path))
        cur = sp.choices[part]
    cur.prog = "mog " + " ".join(path)
    return cur.format_help().rstrip()


# ---------------------------------------------------------------------- markdown

def parse_page(path: Path) -> tuple[dict[str, str], str]:
    text = path.read_text(encoding="utf-8")
    meta: dict[str, str] = {}
    if text.startswith("---\n"):
        head, _, text = text[4:].partition("\n---\n")
        for line in head.splitlines():
            if ":" in line:
                k, _, v = line.partition(":")
                meta[k.strip()] = v.strip()
    meta.setdefault("slug", path.stem)
    return meta, text


def inline(s: str) -> str:
    parts = re.split(r"(`[^`]+`)", s)
    out = []
    for part in parts:
        if part.startswith("`") and part.endswith("`") and len(part) > 1:
            out.append(f"<code>{html.escape(part[1:-1])}</code>")
            continue
        t = html.escape(part, quote=False)
        t = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", t)
        t = re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])", r"<em>\1</em>", t)

        def link(m: re.Match[str]) -> str:
            href = m.group(2)
            ext = href.startswith("http")
            rel = ' rel="noopener"' if ext else ""
            return f'<a href="{html.escape(href)}"{rel}>{m.group(1)}</a>'

        t = re.sub(r"\[([^\]]+)\]\(([^)\s]+)\)", link, t)
        out.append(t)
    return "".join(out)


def slugify(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", re.sub(r"<[^>]+>", "", s).lower()).strip("-")


class Ctx:
    def __init__(self, parser: argparse.ArgumentParser, toc: list[tuple[int, str, str]],
                 commands: list[str], cmds: dict[str, dict[str, object]], owner: dict[str, str]) -> None:
        self.parser = parser
        self.toc = toc
        self.commands = commands
        self.cmds = cmds
        self.owner = owner
        self.errors: list[str] = []


def directive(line: str, ctx: Ctx) -> str | None:
    m = re.fullmatch(r"\{\{\s*(\w+)\s*(.*?)\s*\}\}", line.strip())
    if not m:
        return None
    kind, arg = m.group(1), m.group(2)
    if kind == "help":
        path = arg.split()
        try:
            txt = help_text(ctx.parser, path)
        except KeyError:
            ctx.errors.append(f"{{{{help {arg}}}}}: no such command")
            return ""
        return (
            f'<details class="help" open><summary><code>mog {html.escape(arg)} --help</code></summary>'
            f"<pre><code>{html.escape(txt)}</code></pre></details>"
        )
    if kind == "commands":
        rows = []
        for name in ctx.commands:
            c = ctx.cmds.get(name)
            if not c:
                continue
            al = c["aliases"]
            alias = f' <span class="alias">({", ".join(al)})</span>' if al else ""  # type: ignore[arg-type]
            rows.append(
                f'<tr><th><a href="#cmd-{name}"><code>mog {name}</code></a>{alias}</th>'
                f"<td>{inline(str(c['help']))}</td></tr>"
            )
        return '<table class="cmds"><tbody>' + "".join(rows) + "</tbody></table>"
    ctx.errors.append(f"unknown directive {{{{{kind}}}}}")
    return ""


def render_md(text: str, ctx: Ctx) -> str:
    lines = text.splitlines()
    out: list[str] = []
    i = 0
    para: list[str] = []

    def flush() -> None:
        if para:
            out.append(f"<p>{inline(' '.join(para))}</p>")
            para.clear()

    while i < len(lines):
        line = lines[i]
        s = line.strip()
        if s.startswith("```"):
            flush()
            lang = s[3:].strip()
            body = []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith("```"):
                body.append(lines[i])
                i += 1
            cls = f' class="lang-{html.escape(lang)}"' if lang else ""
            out.append(f"<pre><code{cls}>{html.escape(chr(10).join(body))}</code></pre>")
            i += 1
            continue
        d = directive(s, ctx) if s.startswith("{{") else None
        if d is not None:
            flush()
            out.append(d)
            i += 1
            continue
        m = re.match(r"(#{2,4})\s+(.*)", s)
        if m:
            flush()
            level = len(m.group(1))
            title = inline(m.group(2))
            cmd = re.fullmatch(r"<code>mog ([\w-]+)[^<]*</code>", title)
            anchor = f"cmd-{cmd.group(1)}" if cmd else slugify(title)
            ctx.toc.append((level, anchor, title))
            out.append(f'<h{level} id="{anchor}"><a class="hash" href="#{anchor}">#</a>{title}</h{level}>')
            i += 1
            continue
        if re.match(r"[-*]\s+", s) or re.match(r"\d+\.\s+", s):
            flush()
            ordered = bool(re.match(r"\d+\.", s))
            tag = "ol" if ordered else "ul"
            items: list[str] = []
            while i < len(lines) and lines[i].strip():
                t = lines[i].strip()
                mm = re.match(r"(?:[-*]|\d+\.)\s+(.*)", t)
                if mm:
                    items.append(mm.group(1))
                elif items:
                    items[-1] += " " + t
                i += 1
            out.append(f"<{tag}>" + "".join(f"<li>{inline(x)}</li>" for x in items) + f"</{tag}>")
            continue
        if s.startswith("|"):
            flush()
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                rows.append([c.strip() for c in lines[i].strip().strip("|").split("|")])
                i += 1
            head, body = rows[0], [r for r in rows[1:] if not all(re.fullmatch(r":?-+:?", c) for c in r)]
            th = "".join(f"<th>{inline(c)}</th>" for c in head)
            tb = "".join("<tr>" + "".join(f"<td>{inline(c)}</td>" for c in r) + "</tr>" for r in body)
            out.append(f'<div class="tbl"><table><thead><tr>{th}</tr></thead><tbody>{tb}</tbody></table></div>')
            continue
        if s.startswith(">"):
            flush()
            quote = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                quote.append(lines[i].strip()[1:].strip())
                i += 1
            out.append(f'<aside class="note"><p>{inline(" ".join(quote))}</p></aside>')
            continue
        if not s:
            flush()
            i += 1
            continue
        para.append(s)
        i += 1
    flush()
    return "\n".join(out)


# ---------------------------------------------------------------------- template

HEAD = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>{title}</title>
<meta name="description" content="{desc}">
<meta name="theme-color" content="#000000">
<meta name="color-scheme" content="dark">
<link rel="canonical" href="https://panemog.pdl.wtf{url}">
<meta property="og:type" content="article">
<meta property="og:site_name" content="panemog">
<meta property="og:title" content="{title}">
<meta property="og:description" content="{desc}">
<meta property="og:url" content="https://panemog.pdl.wtf{url}">
<meta property="og:image" content="{og}">
<meta name="twitter:card" content="summary_large_image">
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect width='32' height='32' fill='%23000'/%3E%3Crect x='3' y='4' width='7' height='10' fill='%2300ffff'/%3E%3Crect x='12.5' y='4' width='7' height='10' fill='%2300ffff'/%3E%3Crect x='22' y='4' width='7' height='10' fill='%2300ffff'/%3E%3Crect x='3' y='18' width='7' height='10' fill='%23ffa700'/%3E%3Crect x='12.5' y='18' width='7' height='10' fill='%23ffff00'/%3E%3Crect x='22' y='18' width='7' height='10' fill='%23ffa700'/%3E%3C/svg%3E">
<link rel="stylesheet" href="/docs/docs.css">
<script>window.va = window.va || function () {{ (window.vaq = window.vaq || []).push(arguments); }};</script>
<script defer src="/_vercel/insights/script.js"></script>
</head>
<body>
<a class="skip" href="#main">Skip to content</a>
<header class="top">
  <a class="brand" href="/">panemog</a>
  <span class="crumb"><a href="/docs/">docs</a>{crumb}</span>
  <nav aria-label="Main">
    <a href="/docs/">Docs</a>
    <a href="/docs/cli">CLI</a>
    <a href="/play">Simulator</a>
    <a href="https://github.com/jcpsimmons/panemog" rel="noopener">GitHub</a>
  </nav>
  <button type="button" class="navtoggle" aria-controls="side" aria-expanded="false">menu</button>
</header>
<div class="layout">
"""

FOOT = """</div>
<footer class="foot">
  <p>Generated from <code>docs/pages</code> and the live <code>mog</code> argparse tree by <code>scripts/build_docs.py</code>.
  <a href="https://github.com/jcpsimmons/panemog/tree/master/docs/pages/{src}" rel="noopener">Edit this page</a>.</p>
  <p>Built by <a href="https://drjoshcsimmons.com?ref=panemog" rel="noopener">Dr. Josh C. Simmons</a> at <a href="https://pdl.wtf?ref=panemog" rel="noopener">Plausible Deniability Labs</a>. MIT licensed.</p>
</footer>
<script>
document.querySelector('.navtoggle').addEventListener('click', function (e) {{
  var open = document.body.classList.toggle('side-open');
  e.currentTarget.setAttribute('aria-expanded', open ? 'true' : 'false');
}});
document.querySelectorAll('pre').forEach(function (pre) {{
  var b = document.createElement('button');
  b.type = 'button'; b.className = 'copy'; b.textContent = 'copy';
  b.addEventListener('click', function () {{
    navigator.clipboard.writeText(pre.innerText.trim()).then(function () {{
      b.textContent = 'copied'; setTimeout(function () {{ b.textContent = 'copy'; }}, 1200);
    }});
  }});
  pre.appendChild(b);
}});
</script>
</body>
</html>
"""


def sidebar(pages: list[dict[str, str]], current: str) -> str:
    items = []
    for p in pages:
        cur = ' aria-current="page"' if p["slug"] == current else ""
        items.append(f'<li><a href="/docs/{p["slug"]}"{cur}>{html.escape(p.get("nav") or p["title"])}</a></li>')
    cur = ' aria-current="page"' if current == "cli" else ""
    items.append(f'<li class="sep"><a href="/docs/cli"{cur}>CLI reference</a></li>')
    return '<nav id="side" class="side" aria-label="Docs"><p class="side-h">:help panemog</p><ul>' + "".join(items) + "</ul></nav>"


def toc_html(toc: list[tuple[int, str, str]]) -> str:
    rows = [f'<li class="l{lvl}"><a href="#{a}">{t}</a></li>' for lvl, a, t in toc if lvl <= 3]
    if len(rows) < 3:
        return ""
    return '<nav class="toc" aria-label="On this page"><p class="side-h">on this page</p><ul>' + "".join(rows) + "</ul></nav>"


def page_html(meta: dict[str, str], body: str, pages: list[dict[str, str]], toc: list[tuple[int, str, str]]) -> str:
    slug = meta["slug"]
    idx = [p["slug"] for p in pages].index(slug) if slug in [p["slug"] for p in pages] else -1
    prev_ = pages[idx - 1] if idx > 0 else None
    next_ = pages[idx + 1] if 0 <= idx < len(pages) - 1 else None
    pager = '<nav class="pager" aria-label="Pages">'
    pager += f'<a class="prev" href="/docs/{prev_["slug"]}">&larr; {html.escape(prev_["title"])}</a>' if prev_ else "<span></span>"
    pager += f'<a class="next" href="/docs/{next_["slug"]}">{html.escape(next_["title"])} &rarr;</a>' if next_ else "<span></span>"
    pager += "</nav>"
    title = f'{meta["title"]} | panemog docs'
    head = HEAD.format(
        title=html.escape(title),
        desc=html.escape(meta.get("summary", ""), quote=True),
        url=f"/docs/{slug}",
        og="https://panemog.pdl.wtf/og.png",
        crumb=f' / <span>{html.escape(slug)}</span>',
    )
    lede = f'<p class="lede">{inline(meta["summary"])}</p>' if meta.get("summary") else ""
    main = (
        f'<main id="main" class="doc"><p class="cmdline">:help {html.escape(slug)}</p>'
        f'<h1>{html.escape(meta["title"])}</h1>{lede}{body}{pager}</main>'
    )
    return head + sidebar(pages, slug) + main + toc_html(toc) + FOOT.format(src=f"{slug}.md")


def index_html(pages: list[dict[str, str]]) -> str:
    cards = []
    for p in pages:
        cmds = " ".join(f"<code>{html.escape(c)}</code>" for c in p.get("commands", "").split()[:6])
        cards.append(
            f'<a class="card" href="/docs/{p["slug"]}"><span class="card-b"><span class="card-t">{html.escape(p["title"])}</span>'
            f'<span class="card-s">{inline(p.get("summary", ""))}</span><span class="card-c">{cmds}</span></span></a>'
        )
    head = HEAD.format(
        title="Docs | panemog",
        desc="Every panemog feature and every mog command, generated from the code.",
        url="/docs/",
        og="https://panemog.pdl.wtf/og.png",
        crumb="",
    )
    main = (
        '<main id="main" class="doc wide"><p class="cmdline">:help panemog</p><h1>panemog docs</h1>'
        '<p class="lede">Every feature and every <code>mog</code> command, generated from the code so the flags always match. '
        'New here? Start with <a href="/docs/install">Install and setup</a>, then <a href="/docs/launch">Launch the grid</a>.</p>'
        f'<div class="cards">{"".join(cards)}</div></main>'
    )
    return head + sidebar(pages, "") + main + FOOT.format(src="")


def cli_html(parser: argparse.ArgumentParser, cmds: dict[str, dict[str, object]], owner: dict[str, str],
             pages: list[dict[str, str]]) -> str:
    sections = [
        '<h2 id="cmd-mog"><a class="hash" href="#cmd-mog">#</a><code>mog</code></h2>'
        f"<pre><code>{html.escape(parser.format_help().rstrip())}</code></pre>"
    ]
    for name in sorted(public_commands(cmds)):
        own = owner.get(name)
        link = f' <a class="own" href="/docs/{own}#cmd-{name}">guide &rarr;</a>' if own else ""
        sections.append(
            f'<h2 id="cmd-{name}"><a class="hash" href="#cmd-{name}">#</a><code>mog {name}</code>{link}</h2>'
            f"<pre><code>{html.escape(help_text(parser, [name]))}</code></pre>"
        )
    head = HEAD.format(
        title="CLI reference | panemog docs",
        desc="Every mog command and flag, generated from the argparse tree.",
        url="/docs/cli",
        og="https://panemog.pdl.wtf/og.png",
        crumb=' / <span>cli</span>',
    )
    jump = " ".join(f'<a href="#cmd-{n}">{n}</a>' for n in sorted(public_commands(cmds)))
    main = (
        '<main id="main" class="doc"><p class="cmdline">:help mog</p><h1>CLI reference</h1>'
        '<p class="lede">Generated from the live argparse tree on every build, so it always matches the installed <code>mog</code>.</p>'
        f'<p class="jump">{jump}</p>{"".join(sections)}</main>'
    )
    return head + sidebar(pages, "cli") + main + FOOT.format(src="")


# ------------------------------------------------------------------------- build

def build() -> tuple[dict[Path, str], list[str]]:
    parser = _parser()
    cmds = cli_commands(parser)
    errors: list[str] = []
    metas = []
    for path in sorted(PAGES.glob("*.md")):
        meta, text = parse_page(path)
        for k in ("title", "summary", "order"):
            if k not in meta:
                errors.append(f"{path.name}: missing front matter '{k}'")
        meta.setdefault("title", path.stem)
        metas.append((meta, text))
    metas.sort(key=lambda mt: (int(mt[0].get("order", "999")), mt[0]["slug"]))
    pages = [m for m, _ in metas]

    owner: dict[str, str] = {}
    for meta in pages:
        for c in meta.get("commands", "").split():
            if c not in cmds:
                errors.append(f"{meta['slug']}.md: unknown command '{c}'")
            elif c in owner:
                errors.append(f"command '{c}' owned by both {owner[c]}.md and {meta['slug']}.md")
            else:
                owner[c] = meta["slug"]
    for c in public_commands(cmds):
        if c not in owner:
            errors.append(f"command 'mog {c}' is not documented: add it to some page's 'commands:' front matter")

    files: dict[Path, str] = {}
    for meta, text in metas:
        toc: list[tuple[int, str, str]] = []
        ctx = Ctx(parser, toc, meta.get("commands", "").split(), cmds, owner)
        body = render_md(text, ctx)
        errors += [f"{meta['slug']}.md: {e}" for e in ctx.errors]
        for c in ctx.commands:
            if c in cmds and not any(a == f"cmd-{c}" for _, a, _ in toc):
                errors.append(f"{meta['slug']}.md: command '{c}' has no '## `mog {c}`' section")
        files[OUT / f"{meta['slug']}.html"] = page_html(meta, body, pages, toc)
    files[OUT / "index.html"] = index_html(pages)
    files[OUT / "cli.html"] = cli_html(parser, cmds, owner, pages)

    return files, errors


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--check", action="store_true", help="verify instead of writing")
    args = ap.parse_args(argv)
    # argparse wraps help to the terminal width; pin it for the build and
    # restore it after, so an in-process caller (the test suite) is unaffected.
    saved = os.environ.get("COLUMNS")
    os.environ["COLUMNS"] = HELP_COLUMNS
    try:
        files, errors = build()
    finally:
        if saved is None:
            os.environ.pop("COLUMNS", None)
        else:
            os.environ["COLUMNS"] = saved
    keep = set(files) | {OUT / "docs.css"}
    can_render = sys.version_info >= RENDER_PY
    if args.check:
        for path, content in files.items():
            if not path.is_file():
                errors.append(f"{path.relative_to(ROOT)} is missing: run python3 scripts/build_docs.py")
            elif can_render and path.read_text(encoding="utf-8") != content:
                errors.append(f"{path.relative_to(ROOT)} is stale: run python3 scripts/build_docs.py")
        for extra in sorted(OUT.glob("*.html")):
            if extra not in keep:
                errors.append(f"{extra.relative_to(ROOT)} has no source page")
        if errors:
            print("docs out of sync:\n  " + "\n  ".join(errors), file=sys.stderr)
            return 1
        note = "" if can_render else f" (HTML byte check skipped: needs Python {RENDER_PY[0]}.{RENDER_PY[1]}+)"
        print(f"docs ok: {len(files)} pages{note}")
        return 0
    if not can_render:
        print(f"build_docs.py writes pages with Python {RENDER_PY[0]}.{RENDER_PY[1]}+ (argparse help layout differs before it)", file=sys.stderr)
        return 2
    OUT.mkdir(parents=True, exist_ok=True)
    for extra in OUT.glob("*.html"):
        if extra not in keep:
            extra.unlink()
    for path, content in files.items():
        path.write_text(content, encoding="utf-8")
    print(f"wrote {len(files)} pages to {OUT.relative_to(ROOT)}")
    if errors:
        print("warnings (these fail --check):\n  " + "\n  ".join(errors), file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
