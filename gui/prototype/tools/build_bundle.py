"""Bundle the prototype into ONE self-contained HTML file.

The result opens by double-click (file://), needs no server and makes no network request:
every stylesheet, script and the recorded replay data are inlined.

    python -I -X utf8 build_bundle.py        ->  E:\\cc-free\\gui\\cc-free-prototype.html

Only reads the prototype sources and writes the single output file. Deterministic: same input, same bytes.
"""
import hashlib
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent  # .../gui/prototype
OUT = ROOT.parent / "cc-free-prototype.html"

LINK = re.compile(r'<link rel="stylesheet" href="([^"]+)">')
SCRIPT = re.compile(r'<script src="([^"]+)"></script>')


def read(rel):
    p = (ROOT / rel).resolve()
    if ROOT not in p.parents:
        raise SystemExit("refusing to read outside the prototype folder: " + rel)
    return p.read_text(encoding="utf-8")


def inline_css(m):
    css = read(m.group(1))
    if re.search(r"</style", css, re.I) or "<!--" in css:
        raise SystemExit("css contains a sequence that would break an inline <style>: " + m.group(1))
    return "<style>\n" + css.rstrip() + "\n</style>"


def inline_js(m):
    js = read(m.group(1))
    if "<!--" in js:
        raise SystemExit("script contains '<!--' (unsafe to inline): " + m.group(1))
    js, n = re.subn(r"</(script)", r"<\\/\1", js, flags=re.I)  # keeps the same JS string/regex meaning
    if n:
        print("  escaped %d '</script' in %s" % (n, m.group(1)))
    return "<script>\n" + js.rstrip() + "\n</script>"


def main():
    html = read("index.html")
    html, nl = LINK.subn(inline_css, html)
    html, ns = SCRIPT.subn(inline_js, html)
    shell = re.sub(r"<(script|style)>.*?</\1>", "", html, flags=re.S)  # markup only, not the inlined code
    left = re.findall(r'<(?:link|script|img|iframe|source)\b[^>]*\b(?:src|href)="(?!data:|#)[^"]+"', shell, re.I)
    if left:
        raise SystemExit("external references left in the bundle: %s" % left)
    OUT.write_text(html, encoding="utf-8", newline="\n")
    data = OUT.read_bytes()
    print("inlined %d stylesheet(s), %d script(s)" % (nl, ns))
    print("wrote %s  (%d bytes)  sha256 %s" % (OUT, len(data), hashlib.sha256(data).hexdigest()[:16]))


if __name__ == "__main__":
    sys.exit(main())
