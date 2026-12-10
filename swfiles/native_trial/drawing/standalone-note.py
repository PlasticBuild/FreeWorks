# SPDX-License-Identifier: LGPL-2.1-or-later
"""Edit the measured same-length sheet note in a bounded native drawing."""

from argparse import ArgumentParser
from dataclasses import dataclass
from pathlib import Path
import re
import runpy
import sys


@dataclass(frozen=True)
class Fixture:
    text: str
    definition: tuple[int, int]
    keyword: int


DEFINITION = "Contents/Definition"
KEYWORDS = "swXmlContents/KeyWords"
DISPLAY = "Contents/DisplayLists"
TEXT_MARKER = b"\xff\xfe\xff\x09"
CHARACTER_TABLE_OFFSET = 420
CHARACTER_RECORD_SIZE = 40
CACHE_MODES = {"definition", "keywords", "all"}


def reject_external_access(event, _args):
    if event.startswith(("subprocess.", "socket.", "ctypes.", "winreg.")) or event in {
        "os.system", "os.spawn", "os.exec", "os.startfile"
    }:
        raise RuntimeError(f"External access blocked: {event}")


def patch_text(payload, offsets, old, new, prefix, suffix=b""):
    if len(old) != len(new):
        raise ValueError("The native note edit must preserve the encoded text length")
    if payload.count(prefix + old + suffix) != len(offsets):
        raise ValueError("Unexpected number of native note records")
    data = bytearray(payload)
    for offset in offsets:
        start = offset - len(prefix)
        end = offset + len(old)
        if data[start:end + len(suffix)] != prefix + old + suffix:
            raise ValueError(f"Unexpected note bytes in expanded stream at {offset}")
        data[offset:end] = new
    return bytes(data)


def patch_definition(payload, fixture, old, new):
    data = bytearray(patch_text(payload, fixture.definition, old, new, TEXT_MARKER))
    # Native editing uses individual character records in addition to the
    # complete rendered/display strings. The two digit records have fixed widths.
    characters = fixture.definition[0] + CHARACTER_TABLE_OFFSET
    for index in range(len(fixture.text)):
        offset = characters + index * CHARACTER_RECORD_SIZE
        begin = index * 2
        end = begin + 2
        if data[offset:offset + 2] != old[begin:end]:
            raise ValueError(f"Unexpected editable native note character at {offset}")
        data[offset:offset + 2] = new[begin:end]
    return bytes(data)


def inspect_fixture(streams):
    definition = streams[DEFINITION].expanded
    keywords = streams[KEYWORDS].expanded
    markers = (b"moDisplayNote_c", b"moNoteData_c", b"moAbsoluteView")
    if not all(definition.count(marker) == 1 for marker in markers):
        raise ValueError("Unrecognized drawing and note classes")
    notes = list(re.finditer(rb"<Note>(FWNOTE:[0-9]{2})</Note>", keywords))
    if (len(notes) != 1 or keywords.count(b"<Note>") != 1
            or b">A4</PaperSize>" not in keywords
            or definition.count("*Front".encode("utf-16-le")) != 1):
        raise ValueError("Unrecognized one-note A4 front-view drawing")
    note = notes[0]
    text = note.group(1).decode("ascii")
    note_prefix = TEXT_MARKER + text.encode("utf-16-le")
    positions = tuple(match.start() + len(TEXT_MARKER)
                      for match in re.finditer(re.escape(note_prefix), definition))
    if len(positions) != 2 or positions[1] - positions[0] != 1439:
        raise ValueError("Unrecognized drawing note layout")
    return Fixture(text, positions, note.start(1))


def write_note(source: Path, target: Path, new_text: str, *, caches="keywords"):
    """Write edited native note text and the searchable representation by default.

    The optional `all` trial patches the display-list text string as well.
    Rendered thumbnail and glyph geometry caches remain opaque.
    """
    if source.suffix.lower() != ".slddrw" or target.suffix.lower() != ".slddrw":
        raise ValueError("Expected .SLDDRW input and output")
    if source.resolve() == target.resolve():
        raise ValueError("Output must differ from the native source path")
    if not re.fullmatch(r"FWNOTE:[0-9]{2}", new_text):
        raise ValueError("Expected the fixture’s nine-character note format FWNOTE:nn")
    if caches not in CACHE_MODES:
        raise ValueError("Unknown note cache mode")

    helper = Path(__file__).resolve().parents[1] / "standalone-feature-writer.py"
    api = runpy.run_path(str(helper))
    archive = api["read_archive"](source)
    streams = archive.streams
    fixture = inspect_fixture(streams)
    if fixture.text == new_text:
        raise ValueError("The new note text is unchanged")

    old_wide = fixture.text.encode("utf-16-le")
    new_wide = new_text.encode("utf-16-le")
    replacements = {
        DEFINITION: patch_definition(streams[DEFINITION].expanded, fixture, old_wide, new_wide),
    }
    if caches in ("keywords", "all"):
        replacements[KEYWORDS] = patch_text(
            streams[KEYWORDS].expanded, (fixture.keyword,), fixture.text.encode("ascii"),
            new_text.encode("ascii"), b"<Note>", b"</Note>")
    if caches == "all":
        display = streams[DISPLAY].expanded
        offset, = tuple(match.start() + len(TEXT_MARKER) for match in
                        re.finditer(re.escape(TEXT_MARKER + old_wide), display))
        replacements[DISPLAY] = patch_text(
            display, (offset,), old_wide, new_wide, TEXT_MARKER)

    rewrite = api["rewrite_archive"]
    try:
        native = rewrite(archive, replacements)
    except api["ArchiveError"] as exc:
        if "will not fit" not in str(exc):
            raise
        native = rewrite(archive, replacements, relocate=True)
    with target.open("xb") as output:
        output.write(native)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("target", type=Path)
    parser.add_argument("text")
    parser.add_argument("--caches", choices=sorted(CACHE_MODES), default="keywords")
    args = parser.parse_args()
    sys.addaudithook(reject_external_access)
    write_note(args.source, args.target, args.text, caches=args.caches)
    print(f"Wrote {args.target} with editable drawing note {args.text}.")


if __name__ == "__main__":
    main()
