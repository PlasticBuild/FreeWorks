# SPDX-License-Identifier: LGPL-2.1-or-later
"""Build the offline UI dictionaries from FreeCAD 1.1.4 TS files. See THIRD-PARTY.md."""
import argparse
import ast
from collections import defaultdict
import json
from pathlib import Path
import re
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
MODULES = ("FreeCAD", "PartDesign", "Sketcher", "Part", "TechDraw", "Assembly", "Draft")
LANGUAGES = ("ja", "fr", "es-ES", "zh-CN", "zh-TW", "de", "it", "pt-BR")


def plain(text):
    # QAction mnemonics are markup. Ribbon captions and labels are plain text.
    return re.sub(r"\s*\(&[A-Za-z0-9]\)", "", text).replace("&&", "\x00").replace("&", "").replace("\x00", "&")


def key(text):
    return plain(text).removesuffix("...").removesuffix("…").strip().casefold()


def ui_vocabulary():
    words = set()
    for path in (ROOT / "swstyle").glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                s = node.value.strip()
                if s and s[0].isalpha() and len(s) <= 220 and "<" not in s and "\n" not in s:
                    words.add(key(s))
    return words


def extract(directory, language, wanted):
    candidates = defaultdict(set)
    # Conflicting translations of a word can represent distinct commands. Only
    # use a generic match when FreeCAD's contexts agree on its wording.
    for module in MODULES:
        root = ET.parse(directory / f"{module}_{language}.ts").getroot()
        for msg in root.iter("message"):
            trans = msg.find("translation")
            source = msg.findtext("source") or ""
            if trans is None or trans.get("type") or len(trans) or not trans.text or "%" in source:
                continue
            k = key(source)
            if k in wanted:
                value = plain(trans.text.strip()).removesuffix("...").removesuffix("…").strip()
                if value and "\n" not in value and "<" not in value:
                    candidates[k].add(value)
    return {s: next(iter(values)) for s, values in sorted(candidates.items()) if len(values) == 1}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ts_directory", type=Path)
    args = parser.parse_args()
    words = ui_vocabulary()
    out = ROOT / "swstyle" / "resources" / "languages"
    out.mkdir(parents=True, exist_ok=True)
    for lang in LANGUAGES:
        records = extract(args.ts_directory, lang, words)
        (out / f"{lang}.json").write_text(json.dumps(records, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        print(lang, len(records))
