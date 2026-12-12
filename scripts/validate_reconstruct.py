"""Offline reconstruction validation harness (rebuilt 2026-12-10, v0.7.1).

Validates :func:`kshstatinfo.enumerate.reconstruct_tree` against the
swept inventory in ``~/workspace/ksh-statinfo/members/`` (read-only):
for every (cube, dimension) with both top-level and expanded rows,
the tree is rebuilt from the CSVs' parent/depth columns, its DFS
preorder is synthesised (roots in top-file order, children in
expanded-file order), and the reconstruction is run on that order.
Exact = every member's (parent, depth) matches the swept ground
truth. Dimensions the rulebook cannot reconstruct raise
ReconstructionError and fall back to the expansion walk — a raise
counts as non-exact, never as a wrong tree.

Pairs with expanded rows but no top-level rows (the A1 defect) are
skipped: their top set is incomplete, so no ground truth exists.
Pairs with no expanded rows (flat dimensions) are skipped too: the
search view there is just the top list, which reconstructs
trivially. The v0.7.0 harness validated 2,720 dims this way
(94.0% exact overall; Age 96.3%, Időszak 99.8%, Other 92.9%,
Terület 94.5%, TEÁOR 81.1%).

Usage (no live requests):
    .venv/bin/python scripts/validate_reconstruct.py [--members DIR]
    [--family teaor] [--cube LG3001] [--limit N]
"""
import argparse
import csv
import importlib.util
import os
import sys
from collections import Counter, defaultdict

SRC = os.environ.get("KSHSTATINFO_SRC", os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "src"))
sys.path.insert(0, SRC)
from kshstatinfo.enumerate import reconstruct_tree  # noqa: E402
from kshstatinfo.errors import ReconstructionError  # noqa: E402


def _family(dim_name, ordered):
    from kshstatinfo.enumerate import (
        _has_teaor_codes, _is_age_dimension, _is_geo_dimension,
        _is_teaor_dimension, _is_time_dimension)
    if _is_teaor_dimension(dim_name) or _has_teaor_codes(ordered):
        return "TEÁOR"
    if _is_time_dimension(dim_name):
        return "Időszak"
    if _is_age_dimension(dim_name):
        return "Age"
    if _is_geo_dimension(dim_name):
        return "Terület"
    return "Other"


def load_trees(members_dir):
    top = defaultdict(list)   # (cube, dim) -> [(code, name)] in file order
    exp = defaultdict(list)   # (cube, dim) -> [(code, name, parent, depth)]
    with open(os.path.join(members_dir, "members_all.csv"),
              newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            top[(r["cube_code"], r["dimension_name"])].append(
                (r["member_code"], r["member_name"]))
    with open(os.path.join(members_dir, "members_expanded.csv"),
              newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            exp[(r["cube_code"], r["dimension_name"])].append(
                (r["member_code"], r["member_name"],
                 r["parent_code"], int(r["depth"])))
    return top, exp


def synthesize_dfs(top_rows, exp_rows):
    """DFS preorder from the CSV tree: roots in top-file order,
    children of a node in expanded-file order."""
    children = defaultdict(list)
    truth = {}
    for code, name in top_rows:
        truth[code] = ("", 0)
    for code, name, parent, depth in exp_rows:
        truth[code] = (parent, depth)
        children[parent].append(code)
    names = {c: n for c, n in top_rows}
    names.update({c: n for c, n, _p, _d in exp_rows})
    ordered = []

    def walk(code):
        ordered.append((code, names[code]))
        for child in children.get(code, []):
            walk(child)

    for code, _name in top_rows:
        walk(code)
    return ordered, truth


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--members",
                    default=os.path.expanduser(
                        "~/workspace/ksh-statinfo/members"))
    ap.add_argument("--family", default=None)
    ap.add_argument("--cube", default=None)
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--dump", default=None,
                    help="write all (cube, dim, family, error) failures "
                         "as JSON lines to this file")
    args = ap.parse_args()
    top, exp = load_trees(args.members)
    pairs = sorted(set(top) | set(exp))
    stats = Counter()
    family_stats = defaultdict(Counter)
    failures = []
    skipped_no_top = 0
    skipped_flat = 0
    for key in pairs:
        cube, dim = key
        if args.cube and cube != args.cube:
            continue
        top_rows = top.get(key, [])
        exp_rows = exp.get(key, [])
        if not top_rows:
            skipped_no_top += 1
            continue
        if not exp_rows:
            skipped_flat += 1
            continue
        ordered, truth = synthesize_dfs(top_rows, exp_rows)
        fam = _family(dim, ordered)
        if args.family and fam != args.family:
            continue
        stats["total"] += 1
        family_stats[fam]["total"] += 1
        try:
            rows = reconstruct_tree(ordered, [c for c, _n in top_rows], dim)
        except ReconstructionError as exc:
            stats["fail"] += 1
            family_stats[fam]["fail"] += 1
            failures.append((cube, dim, fam, f"ReconstructionError: {exc}"))
            continue
        except Exception as exc:  # noqa: BLE001 - harness must not die
            stats["fail"] += 1
            family_stats[fam]["fail"] += 1
            failures.append((cube, dim, fam, f"{type(exc).__name__}: {exc}"))
            continue
        got = {r["member_code"]: (r["parent_code"], int(r["depth"]))
               for r in rows}
        if got == truth:
            stats["exact"] += 1
            family_stats[fam]["exact"] += 1
        else:
            stats["mismatch"] += 1
            family_stats[fam]["mismatch"] += 1
            bad = [(c, got.get(c), truth[c]) for c in truth
                   if got.get(c) != truth[c]][:3]
            failures.append((cube, dim, fam, f"MISMATCH: {bad}"))
        if args.limit and stats["total"] >= args.limit:
            break
    total = stats["total"]
    print(f"validated: {total} (cube, dim) pairs "
          f"[skipped no-top {skipped_no_top}, flat {skipped_flat}]")
    print(f"exact: {stats['exact']} ({stats['exact']/total*100:.1f}%)  "
          f"fail-to-reconstruct: {stats['fail']}  "
          f"mismatch-but-verified: {stats['mismatch']}")
    for fam in ("Age", "Időszak", "Other", "Terület", "TEÁOR"):
        f = family_stats[fam]
        if f["total"]:
            print(f"  {fam}: {f['exact']}/{f['total']} exact "
                  f"({f['exact']/f['total']*100:.1f}%), "
                  f"fail {f['fail']}, mismatch {f['mismatch']}")
    print(f"\nfirst 25 failures:")
    for cube, dim, fam, err in failures[:25]:
        print(f"  {cube} {dim!r} [{fam}] {err[:220]}")
    if args.dump:
        import json as _json
        with open(args.dump, "w", encoding="utf-8") as f:
            for cube, dim, fam, err in failures:
                f.write(_json.dumps(
                    {"cube": cube, "dim": dim, "family": fam,
                     "error": err}, ensure_ascii=False) + "\n")
        print(f"failures dumped to {args.dump}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
