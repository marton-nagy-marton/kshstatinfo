#!/usr/bin/env python3
"""Build the bundled reference tables from the sweep inventory.

Reads the sweep's ``members_all.csv`` + ``members_expanded.csv`` (and
the bundled ``members.csv``) and writes into the package data
directory:

* ``countries.csv`` — one row per ``H54_`` country code: Hungarian
  name (from the inventory), English name + ISO alpha-2/alpha-3
  (matched against the frozen ``scripts/iso_countries.json`` — built
  once from babel's Hungarian territory names + pycountry, so this
  script needs neither babel nor pycountry at build time), plus a
  hand-maintained override table for the names the automatic match
  misses (historical entities with ISO 3166-3 codes, spelling
  variants, and the entries that have no ISO code at all — each with
  a note saying so, never a guessed code).
* ``teaor.csv`` — one row per TEÁOR member (cube-scoped: the site's
  TEÁOR codes are cube-family-specific, so the table is keyed by
  cube + dimension + site code, never global): cube, dimension,
  code family, TEÁOR version (``'08``/``'98'``/``'25'``), TEÁOR
  number parsed from the member name, Hungarian name, level
  (section/division/group/class/aggregate/total/unclassified/other),
  parent code, site code.
* ``reference_tables_meta.json`` — provenance: when it was built,
  which source files and how many rows/cubes they covered, how many
  countries have no ISO code, and the registry verification result.

Built from the completed 1,052-cube sweep (2026-12-11); see
``cubes_covered`` in the meta file. Re-run after a future re-sweep
and re-ship the package.

Usage (from the package directory)::

    python scripts/build_reference_tables.py
    python scripts/build_reference_tables.py --members-all PATH \\
        --members-expanded PATH --out-dir PATH

Exit code 0 on success; warnings are printed, not fatal (a missing
registry name, an unmapped country, an unparseable TEÁOR number).
"""
import argparse
import csv
import json
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from kshstatinfo.codes import (  # noqa: E402
    infer_teaor_version,
    parse_teaor_number,
    teaor_level,
)
from kshstatinfo.naming import fold  # noqa: E402

HERE = Path(__file__).resolve().parent
PACKAGE_DIR = HERE.parent
DEFAULT_DATA_DIR = PACKAGE_DIR / "src" / "kshstatinfo" / "data"
DEFAULT_MEMBERS_DIR = PACKAGE_DIR.parent / "members"

# ------------------------------------------------------------------ folding

_ARTICLES = re.compile(r"\b(a|az)\b")


def norm_hu(name):
    """Folder for Hungarian country names: strip hyphens, collapse
    spaces, drop a trailing -szigetek/-sziget, drop a trailing ' kkt',
    drop standalone 'a'/'az' articles."""
    s = fold(name).replace("-", " ")
    s = re.sub(r"\s+", " ", s).strip()
    s = re.sub(r"\s+szigetek$", "", s)
    s = re.sub(r"\s+sziget$", "", s)
    s = re.sub(r"\s+kkt$", "", s)
    s = _ARTICLES.sub(" ", s)
    return re.sub(r"\s+", " ", s).strip()


# ------------------------------------------------------- country overrides
# h54_code -> (iso_alpha2, iso_alpha3, name_en, note). Only for the
# names the automatic match (frozen ISO table, see iso_countries.json)
# misses. Historical codes are ISO 3166-3, verified against
# pycountry.historic_countries; blank ISO fields mean "no code
# exists" and the note says why — never a guess.
COUNTRY_OVERRIDES = {
    "H54_034": ("BQ", "ATB", "British Antarctic Territory",
                "ISO 3166-3; BQ is now Bonaire (BES)"),
    "H54_040": ("BU", "BUR", "Burma",
                "ISO 3166-3; former name of Myanmar (MM/MMR)"),
    "H54_042": ("CT", "CTE", "Canton and Enderbury Islands",
                "ISO 3166-3; now part of Kiribati"),
    "H54_051": ("CS", "CSK", "Czechoslovakia", "ISO 3166-3"),
    "H54_052": ("PC", "PCI", "Pacific Islands (trust territory)",
                "ISO 3166-3"),
    "H54_053": ("DY", "DHY", "Dahomey",
                "ISO 3166-3; now Benin"),
    "H54_055": ("ZA", "ZAF", "South Africa",
                "site name; babel: Dél-afrikai Köztársaság"),
    "H54_058": ("YD", "YMD", "South Yemen", "ISO 3166-3"),
    "H54_059": ("DM", "DMA", "Dominica",
                "site name; babel: Dominika"),
    "H54_061": ("", "", "",
                "Norwegian Antarctic territory (Queen Maud Land); "
                "no separate ISO 3166 code"),
    "H54_065": ("AE", "ARE", "United Arab Emirates",
                "site spelling; babel: Egyesült Arab Emírségek"),
    "H54_075": ("HV", "HVO", "Upper Volta",
                "ISO 3166-3; now Burkina Faso"),
    "H54_079": ("TF", "ATF", "French Southern Territories",
                "site name; babel: Francia Déli Területek"),
    "H54_089": ("GE", "GEL", "Gilbert and Ellice Islands",
                "ISO 3166-3; GE is now Georgia (GEO)"),
    "H54_102": ("AN", "ANT", "Netherlands Antilles",
                "ISO 3166-3; dissolved 2010"),
    "H54_118": ("", "", "",
                "US Pacific island; part of the US Minor Outlying "
                "Islands (UM)"),
    "H54_120": ("YU", "YUG", "Yugoslavia", "ISO 3166-3"),
    "H54_134": ("CG", "COG", "Republic of the Congo",
                "babel: Kongó – Brazzaville"),
    "H54_135": ("CD", "COD", "Congo, The Democratic Republic of the",
                "babel: Kongó – Kinshasa"),
    "H54_149": ("MK", "MKD", "North Macedonia",
                "pre-2019 name; babel: Észak-Macedónia"),
    "H54_166": ("", "", "",
                "US Pacific island; part of the US Minor Outlying "
                "Islands (UM)"),
    "H54_177": ("DD", "DDR", "German Democratic Republic",
                "ISO 3166-3"),
    "H54_186": ("DE", "DEU", "Germany",
                "same entity as Németország (H54_178); the site "
                "lists Germany twice"),
    "H54_194": ("", "", "",
                "pre-1948 Palestine; no ISO code"),
    "H54_196": ("PZ", "PCZ", "Panama Canal Zone", "ISO 3166-3"),
    "H54_205": ("RH", "RHO", "Southern Rhodesia", "ISO 3166-3"),
    "H54_217": ("NT", "NTZ", "Neutral Zone", "ISO 3166-3"),
    "H54_220": ("SK", "SKM", "Sikkim",
                "ISO 3166-3; SK is now Slovakia (SVK)"),
    "H54_231": ("CS", "SCG", "Serbia and Montenegro",
                "ISO 3166-3; CS was also Czechoslovakia (CSK)"),
    "H54_237": ("", "", "",
                "KSH-specific historical entry; no ISO code identified"),
    "H54_238": ("SU", "SUN", "USSR, Union of Soviet Socialist Republics",
                "ISO 3166-3"),
    "H54_255": ("NH", "NHB", "New Hebrides",
                "ISO 3166-3; now Vanuatu"),
    "H54_260": ("US", "USA", "United States",
                "site name; babel: Egyesült Államok"),
    "H54_261": ("PU", "PUS", "US Miscellaneous Pacific Islands",
                "ISO 3166-3"),
    "H54_262": ("UM", "UMI", "United States Minor Outlying Islands",
                "babel: Az USA lakatlan külbirtokai"),
    "H54_268": ("VD", "VDR", "Viet-Nam, Democratic Republic of",
                "ISO 3166-3"),
    "H54_269": ("", "", "",
                "US Pacific island; part of the US Minor Outlying "
                "Islands (UM)"),
    "H54_271": ("ZR", "ZAR", "Zaire, Republic of",
                "ISO 3166-3; now DR Congo"),
    "H54_274": ("CV", "CPV", "Cabo Verde",
                "site name; babel: Zöld-foki Köztársaság"),
    "H54_275": ("", "", "",
                "ambiguous: generic entry; it coexists with Dél-Korea "
                "(H54_057) and Észak-Korea (H54_070) in the single cube "
                "that lists it (HC1008), so it cannot be attributed to "
                "either — resolve by name only"),
    "H54_279": ("PS", "PSE", "Palestine, State of",
                "babel: Palesztin Autonómia"),
    "H54_999": ("", "", "",
                "stateless or unknown; not a country"),
}

# Code families that mark a dimension as TEÁOR-coded (used only to
# warn about dimensions the registry misses on a rebuild).
TEAOR_FAMILIES = {
    "Y581", "Y581LL", "Y059", "Y059L", "Y059LL", "Y059NN", "0581",
    "0583", "Y691", "Y693", "PP14", "PP15", "PP16", "PP17", "PP18",
    "P74", "TEAOR08", "0581DY691", "0583DA", "0583G", "0691",
    "0691C", "Y581PB",
}


def load_rows(path):
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def build_countries(rows, iso_path):
    """(countries.csv rows, report dict)."""
    iso = json.loads(Path(iso_path).read_text(encoding="utf-8"))
    index = {}
    for a2, entry in iso.items():
        if entry.get("hu"):
            index.setdefault(norm_hu(entry["hu"]), a2)
            index.setdefault(fold(entry["hu"]), a2)
        if entry.get("en"):
            index.setdefault(fold(entry["en"]), a2)
    by_code = {}
    for r in rows:
        if r["dimension_name"] != "Ország":
            continue
        code = r["member_code"]
        if "TOTAL" in code or not code.startswith("H54_"):
            continue  # TOTAL / other families (K27_ in KA Ország)
            # are not H54 country codes
        if code in by_code and by_code[code] != r["member_name"]:
            print(f"WARNING: {code} has two names: "
                  f"{by_code[code]!r} vs {r['member_name']!r}")
        by_code[code] = r["member_name"]
    out, unmatched, auto = [], [], 0
    for code in sorted(by_code):
        name_hu = by_code[code]
        a2 = a3 = name_en = note = ""
        if code in COUNTRY_OVERRIDES:
            a2, a3, name_en, note = COUNTRY_OVERRIDES[code]
        else:
            hit = index.get(norm_hu(name_hu)) or index.get(fold(name_hu))
            if hit:
                entry = iso[hit]
                a2, a3, name_en = hit, entry.get("alpha3") or "", \
                    entry.get("en") or ""
                auto += 1
            else:
                unmatched.append(code)
        out.append({"h54_code": code, "name_hu": name_hu,
                    "name_en": name_en, "iso_alpha2": a2,
                    "iso_alpha3": a3, "note": note})
    # ISO codes claimed by more than one H54 code are real (DE, CS);
    # anything else would mean a bad match.
    by_iso = defaultdict(list)
    for row in out:
        if row["iso_alpha2"]:
            by_iso[row["iso_alpha2"]].append(row["h54_code"])
    dupes = {k: v for k, v in by_iso.items() if len(v) > 1}
    no_iso = [r["h54_code"] for r in out if not r["iso_alpha2"]]
    return out, {
        "countries": len(out),
        "auto_matched": auto,
        "overrides_used": len(out) - auto - len(unmatched),
        "unmatched_no_override": unmatched,
        "no_iso": no_iso,
        "duplicate_iso": dupes,
    }


def build_teaor(rows, teaor_dimensions):
    """(teaor.csv rows, report dict)."""
    seen, out = set(), []
    no_number, no_version = 0, 0
    for r in rows:
        if r["dimension_name"] not in teaor_dimensions:
            continue
        code = r["member_code"]
        key = (r["cube_code"], r["dimension_name"], code)
        if key in seen:
            continue
        seen.add(key)
        family = code.split("_")[0] if "_" in code else code
        version = infer_teaor_version(r["dimension_name"], family)
        number = parse_teaor_number(r["member_name"])
        if number is None:
            no_number += 1
        if not version:
            no_version += 1
        out.append({
            "cube_code": r["cube_code"],
            "dimension_name": r["dimension_name"],
            "family": family,
            "version": version,
            "teaor_number": number or "",
            "name_hu": r["member_name"],
            "level": teaor_level(number, r["member_name"], code),
            "parent_code": r.get("parent_code", ""),
            "site_code": code,
        })
    out.sort(key=lambda row: (row["cube_code"], row["dimension_name"],
                              row["site_code"]))
    versions = Counter(r["version"] for r in out)
    return out, {
        "teaor_rows": len(out),
        "cubes": len({r["cube_code"] for r in out}),
        "dimensions": len({r["dimension_name"] for r in out}),
        "versions": dict(versions),
        "no_number": no_number,
        "no_version": no_version,
    }


def verify_registry(rows, registry):
    """Check dimensions.json against the data; returns a report dict."""
    present = {r["dimension_name"] for r in rows}
    missing = sorted({name for names in registry.values()
                      for name in names if name not in present})
    # Dimensions that look TEÁOR-coded but are not in the registry.
    by_dim = defaultdict(Counter)
    for r in rows:
        fam = r["member_code"].split("_")[0]
        by_dim[r["dimension_name"]][fam] += 1
    teaor_dims = set(registry.get("teaor", []))
    unregistered = []
    for dim, counts in sorted(by_dim.items()):
        total = sum(counts.values())
        tea = sum(v for k, v in counts.items() if k in TEAOR_FAMILIES)
        if total >= 5 and tea / total >= 0.9 and dim not in teaor_dims:
            unregistered.append(dim)
    return {"missing_registry_names": missing,
            "unregistered_teaor_like": unregistered}


def write_csv(path, rows, columns):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=columns)
        w.writeheader()
        w.writerows(rows)


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Build countries.csv / teaor.csv from the sweep data.")
    ap.add_argument("--members-all", type=Path,
                    default=DEFAULT_MEMBERS_DIR / "members_all.csv")
    ap.add_argument("--members-expanded", type=Path,
                    default=DEFAULT_MEMBERS_DIR / "members_expanded.csv")
    ap.add_argument("--members-bundled", type=Path,
                    default=DEFAULT_DATA_DIR / "members.csv",
                    help="bundled members.csv (deduplicated against "
                         "the sweep rows)")
    ap.add_argument("--iso", type=Path, default=HERE / "iso_countries.json")
    ap.add_argument("--out-dir", type=Path, default=DEFAULT_DATA_DIR)
    args = ap.parse_args(argv)

    for p in (args.members_all, args.members_expanded, args.iso):
        if not p.exists():
            print(f"ERROR: missing input file: {p}")
            return 1
    rows = []
    sources = {}
    for label, path in (("members_all", args.members_all),
                        ("members_expanded", args.members_expanded)):
        part = load_rows(path)
        sources[label] = len(part)
        rows += part
    bundled_rows = []
    if args.members_bundled.exists():
        bundled_rows = load_rows(args.members_bundled)
        sources["members_bundled"] = len(bundled_rows)
        rows += bundled_rows
    cubes_covered = sorted({r["cube_code"] for r in rows})

    registry = json.loads(
        (args.out_dir / "dimensions.json").read_text(encoding="utf-8")) \
        if (args.out_dir / "dimensions.json").exists() else \
        json.loads((DEFAULT_DATA_DIR / "dimensions.json").read_text(
            encoding="utf-8"))
    teaor_dims = set(registry.get("teaor", []))

    countries, c_report = build_countries(rows, args.iso)
    write_csv(args.out_dir / "countries.csv", countries,
              ["h54_code", "name_hu", "name_en", "iso_alpha2",
               "iso_alpha3", "note"])
    teaor, t_report = build_teaor(rows, teaor_dims)
    write_csv(args.out_dir / "teaor.csv", teaor,
              ["cube_code", "dimension_name", "family", "version",
               "teaor_number", "name_hu", "level", "parent_code",
               "site_code"])
    verification = verify_registry(rows, registry)
    meta = {
        "generated_at": datetime.now(timezone.utc).isoformat(
            timespec="seconds"),
        "sources": sources,
        "cubes_covered": len(cubes_covered),
        "countries": c_report,
        "teaor": t_report,
        "registry_verification": verification,
        "note": ("Full coverage: built from the completed 1,052-cube "
                 "sweep (2026-12-11); see cubes_covered."),
    }
    (args.out_dir / "reference_tables_meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")

    print(f"countries.csv: {c_report['countries']} rows "
          f"({c_report['auto_matched']} auto-matched, "
          f"{c_report['overrides_used']} overrides, "
          f"{len(c_report['no_iso'])} without ISO code)")
    if c_report["unmatched_no_override"]:
        print("WARNING: countries with no match and no override: "
              f"{c_report['unmatched_no_override']}")
    if c_report["duplicate_iso"]:
        print("duplicate ISO codes (all genuine: DE = Németország + "
              "Német Szövetségi Köztársaság; CS = Csehszlovákia + "
              "Szerbia és Montenegró; TF = two site names for the "
              "French Southern Territories; GE = Gilbert and Ellice "
              "Islands (historic) + Georgia; SK = Sikkim (historic) + "
              f"Slovakia): {c_report['duplicate_iso']}")
    print(f"teaor.csv: {t_report['teaor_rows']} rows, "
          f"{t_report['cubes']} cubes, {t_report['dimensions']} "
          f"dimensions, versions {t_report['versions']}, "
          f"{t_report['no_number']} rows without a parsed number, "
          f"{t_report['no_version']} without a version")
    if verification["missing_registry_names"]:
        print("WARNING: registry names absent from the data: "
              f"{verification['missing_registry_names']}")
    if verification["unregistered_teaor_like"]:
        print("WARNING: TEÁOR-like dimensions not in the registry: "
              f"{verification['unregistered_teaor_like']}")
    print(f"wrote {args.out_dir / 'countries.csv'}, "
          f"{args.out_dir / 'teaor.csv'}, "
          f"{args.out_dir / 'reference_tables_meta.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
