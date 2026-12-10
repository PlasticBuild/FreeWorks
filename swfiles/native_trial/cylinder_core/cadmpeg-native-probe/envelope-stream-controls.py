"""Delete selected entries from the verified compact cylinder archive."""

from argparse import ArgumentParser
from pathlib import Path
from runpy import run_path
from struct import pack_into


PROBE_DIR = Path(__file__).resolve().parent
API = run_path(str(PROBE_DIR.parent / "standalone-feature-writer.py"))
BIAS = API["OFFSET_BIAS"]


def central_records(archive):
    records = list(archive.streams.values())
    endings = [record.central for record in records[1:]] + [archive.central_entries_end]
    return {
        record.name: archive.data[record.central:end]
        for record, end in zip(records, endings, strict=True)
    }


def build_control(source, names):
    result = bytearray(source.data[:BIAS])
    offsets = {}
    for stream in sorted(source.streams.values(), key=lambda record: record.local):
        if stream.name in names:
            offsets[stream.name] = len(result) - BIAS
            result.extend(source.data[stream.local:stream.end])

    new_central = len(result)
    for name, record in central_records(source).items():
        if name in names:
            entry = bytearray(record)
            pack_into("<I", entry, 42, offsets[name])
            result.extend(entry)

    footer = bytearray(source.data[source.footer:])
    pack_into("<HHII", footer, 8, len(names), len(names),
              len(result) - new_central, new_central - BIAS)
    result.extend(footer)
    return result


def verify_control(source, result, names):
    if list(result.streams) != [name for name in source.streams if name in names]:
        raise ValueError("unexpected surviving stream names or order")
    if result.data[:BIAS] != source.data[:BIAS]:
        raise ValueError("outer header changed")
    if (result.data[result.footer:result.footer + 8] !=
            source.data[source.footer:source.footer + 8]
            or result.data[result.footer + 20:] != source.data[source.footer + 20:]):
        raise ValueError("unexpected EOCD change")

    before = central_records(source)
    after = central_records(result)
    for name, record in result.streams.items():
        old = source.streams[name]
        if (source.data[old.local:old.end] != result.data[record.local:record.end]
                or old.expanded != record.expanded):
            raise ValueError(f"surviving local header or payload changed for {name}")
        if before[name][:42] != after[name][:42] or before[name][46:] != after[name][46:]:
            raise ValueError(f"central metadata changed for {name}")

    if build_control(result, names) != result.data:
        raise ValueError("result is not a byte-consistent compact envelope")


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("compact_native", type=Path)
    parser.add_argument("normalized_source_less", type=Path)
    parser.add_argument("output_directory", type=Path)
    args = parser.parse_args()
    source = API["read_archive"](args.compact_native)
    all_names = source.streams.keys()
    if build_control(source, all_names) != source.data:
        raise ValueError("expected the byte-verified compact envelope control")
    generated = API["read_archive"](args.normalized_source_less)

    omissions = {
        "stream-control-no-model-headers": {"Header2", "Contents/Config-0-ModelHeader"},
        "stream-control-no-config-manager": {"Contents/CMgr", "Contents/CMgrHdr2"},
        "stream-control-no-definition-stamps": {"Contents/Definition", "ModelStamps"},
    }
    if any(not omitted <= all_names for omitted in omissions.values()):
        raise ValueError("one or more targeted streams are absent from the source")

    controls = {name: all_names - omitted for name, omitted in omissions.items()}
    controls["stream-control-common-only"] = all_names & generated.streams.keys()
    paths = {name: args.output_directory / f"{name}.SLDPRT" for name in controls}
    if any(path.exists() for path in paths.values()):
        raise FileExistsError("Use a fresh output directory for the controls")

    for name, names in controls.items():
        packed = build_control(source, names)
        verify_control(source, API["parse_archive"](packed), names)
        with paths[name].open("xb") as output:
            output.write(packed)
        result = API["read_archive"](paths[name])
        verify_control(source, result, names)
        print(f"{paths[name].name}  {len(result.streams)} members  {len(result.data)} bytes")


if __name__ == "__main__":
    main()
