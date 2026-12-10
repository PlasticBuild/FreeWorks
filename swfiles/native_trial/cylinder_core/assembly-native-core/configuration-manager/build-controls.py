"""Regenerate native assembly metadata while retaining only its Config-0 stream."""

from pathlib import Path
from runpy import run_path


HERE = Path(__file__).resolve().parent
ROOT, WORK = HERE.parent, HERE.parents[1]
GEN = run_path(str(HERE / "encode-config-manager.py"))
HISTORY = run_path(str(ROOT / "resolved-history" / "encode-history.py"))
META = run_path(str(ROOT / "construction" / "assembly-records.py"))
API = run_path(str(WORK / "standalone-feature-writer.py"))
ARCHIVE = run_path(str(WORK / "source-less-native-structure" / "native-container.py"))["build"]
CMGR = GEN["MANAGER_STREAM"]
RF = HISTORY["RESOLVED"]
CONFIG = "Contents/Config-0"


def check_oracle(name, **flags):
    original = API["read_archive"](ROOT / "oracle" / name).streams[CMGR].expanded
    generated = GEN["encode"](**flags)
    if generated != original:
        changes = [(i,a,b) for i,(a,b) in enumerate(zip(original,generated)) if a!=b]
        raise ValueError(f"Native config manager differs {len(original)}/{len(generated)} bytes: {changes[:25]}")


def payloads(title, config, *, template=False, datum=False):
    """Create every stream from fields except the supplied Config-0."""
    streams = {
        CMGR: GEN["encode"](template=template, datum=datum),
        CONFIG: config,
        CONFIG + "-ModelHeader": META["model_header"](title, template=template,
                                                      datum_name=HISTORY["DATUM_NAME"] if datum else None),
        RF: HISTORY["encode_datum"](.01625) if datum else HISTORY["encode_empty"](),
        "Contents/Definition": META["complete_definition"](template=template, minimal_styles=True),
        "_MO_VERSION_17000/Biography": META["empty_biography"](),
        "_MO_VERSION_17000/History": META["history"](template=template),
    }
    if not template and not datum:
        streams["swXmlContents/COMPINSTANCETREE"] = META["empty_component_tree"](title)
    return streams


def writer_case(source_path, output, *, template=False, datum=False):
    config = API["read_archive"](source_path).streams[CONFIG].expanded
    streams = payloads(output.stem, config, template=template, datum=datum)
    payload = ARCHIVE(streams)
    archive = API["parse_archive"](payload)
    if {name: item.expanded for name,item in archive.streams.items()} != streams:
        raise ValueError("Could not verify generated archive")
    with output.open("xb") as file:
        file.write(payload)
    print(f"{output.name}: {len(payload)} bytes, {len(streams)} streams")


def main():
    check_oracle("01-empty-resave.SLDASM")
    check_oracle("03-offset-datum-resave.SLDASM", datum=True)
    check_oracle("04-template-extension-only.SLDASM", template=True)
    print("Independently emitted all 1,332 CMgr bytes for each of three native modes")
    dest = HERE / "controls"
    dest.mkdir()
    envelope = ROOT / "construction" / "complete-definition"
    writer_case(envelope / "FreeWorks-Empty-Assembly.SLDASM", dest / "FreeWorks-Empty-Assembly.SLDASM")
    writer_case(envelope / "33-minimum-typed-template.ASMDOT", dest / "FreeWorks-Empty-Assembly.ASMDOT", template=True)
    writer_case(ROOT / "resolved-history" / "FreeWorks-Datum-Assembly.SLDASM", dest / "FreeWorks-Datum-Assembly.SLDASM", datum=True)


if __name__ == "__main__":
    main()
