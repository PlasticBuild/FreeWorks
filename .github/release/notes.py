"""notes.py <notes.md> <zip.sha256>: print the release page text: the notes without HTML comments and without a
leading "# " title line (the release has its own title), then the zip's SHA-256. Fails if a comment is left open."""
import re
import sys

text = open(sys.argv[1], encoding="utf-8").read()
text = re.sub(r"<!--.*?-->[ \t]*\n?", "", text, flags=re.S)
if "<!--" in text or "-->" in text:
    sys.exit("notes.md has an unclosed HTML comment")
lines = text.lstrip("\n").split("\n")
if lines and lines[0].startswith("# "):
    lines = lines[1:]
text = "\n".join(lines).strip("\n")
sha = open(sys.argv[2], encoding="utf-8").read().split()[0]
if not re.fullmatch(r"[0-9a-f]{64}", sha):
    sys.exit("bad .sha256 file")
print(text + "\n\nSHA-256 `%s`" % sha)
