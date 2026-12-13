"""Hybrid search-view enumerator (v0.7.0).

Offline tests for :mod:`kshstatinfo.enumerate` and for the
``search_view=True`` path of ``update_member_inventory``.

The Terület fixture is the real saved NT5C01 search view
(``search_view_terulet.html`` — 251 options in DFS preorder).
The other family fixtures are small literal trees (DFS order +
expected parents) built from the swept inventory shapes. The
offline validation harness (``/tmp/validate_reconstruct.py``,
not part of the package) validated the rulebook against all
2,720 swept dimensions: 94.0% exact overall (Age 96.3%,
Időszak 99.8%, Other 92.9%, Terület 94.5%, TEÁOR 81.1%);
the rest fall back to the expansion walk, never a wrong tree.
"""
import pytest

from conftest import FakeResponse, FakeSession, fixture_bytes
from kshstatinfo.enumerate import (
    fetch_search_view,
    parse_search_view,
    reconstruct_tree,
)
from kshstatinfo.errors import ReconstructionError
from kshstatinfo.inventory import update_member_inventory

BASE = "https://statinfo.ksh.hu/Statinfo"
DETAIL_URL = f"{BASE}/haDetails.jsp?query=kshquery&lang=hu"


def _parents(rows):
    return {r["member_code"]: (r["parent_code"], r["depth"])
            for r in rows}


# --- parse_search_view ---------------------------------------------------------

def test_parse_search_view_terulet_fixture():
    ordered = parse_search_view(fixture_bytes("search_view_terulet.html"))
    assert len(ordered) == 251
    assert len({c for c, _n in ordered}) == 251  # all distinct
    assert ordered[0] == ("TERU_T150B_TOTAL", "Mindösszesen Terület")
    assert ordered[1][0] == "064_01"
    assert ordered[2][0] == "T03_01"
    assert ordered[3][0] == "T150_001#T03_01"
    assert ordered[-1][0] == "T150_999#T03_21"
    # A district code keeps its '#' path segments intact.
    assert any("#" in c for c, _n in ordered)


def test_parse_search_view_missing_select_raises():
    with pytest.raises(Exception, match="searchselect"):
        parse_search_view(b"<html><body>no select here</body></html>")


def test_parse_search_view_empty_select_raises():
    with pytest.raises(Exception, match="empty"):
        parse_search_view(
            b'<html><select name="searchselect"></select></html>')


def test_parse_search_view_strips_brackets():
    ordered = parse_search_view(
        b'<html><select name="searchselect">'
        b'<option value="[T03_01]">Budapest</option>'
        b'<option value="064_01">Kozep-Magyarorszag</option>'
        b'</select></html>')
    assert ordered == [("T03_01", "Budapest"),
                       ("064_01", "Kozep-Magyarorszag")]


# --- reconstruct_tree: Terület (real fixture) ----------------------------------

def test_reconstruct_terulet_nt5c01():
    ordered = parse_search_view(fixture_bytes("search_view_terulet.html"))
    rows = reconstruct_tree(ordered, ["TERU_T150B_TOTAL"], "Terület")
    assert len(rows) == 251
    depths = {}
    for r in rows:
        depths[r["depth"]] = depths.get(r["depth"], 0) + 1
    assert depths == {"0": 1, "1": 9, "2": 22, "3": 219}
    parents = _parents(rows)
    assert parents["TERU_T150B_TOTAL"] == ("", "0")
    assert parents["064_01"] == ("TERU_T150B_TOTAL", "1")
    assert parents["T03_01"] == ("064_01", "2")
    assert parents["T150_001#T03_01"] == ("T03_01", "3")
    assert parents["T150_163#T03_16"] == ("T03_16", "3")
    assert parents["T150_999#T03_21"] == ("T03_21", "3")


def test_reconstruct_terulet_nev_segment():
    # A '#NEV_<settlement>' segment is stripped before the parent
    # is derived (the settlement's parent is its district node,
    # whose parent is the county).
    ordered = [
        ("TERU_TOTAL", "Mindösszesen"),
        ("064_01", "Közép-Magyarország"),
        ("T03_13", "Pest megye"),
        ("T46_4301#T03_13", "Aszódi járás"),
        ("009_0480#T46_4301#T03_13#NEV_Domony", "Domony"),
    ]
    rows = reconstruct_tree(ordered, ["TERU_TOTAL"], "Terület")
    parents = _parents(rows)
    assert parents["T46_4301#T03_13"] == ("T03_13", "3")
    assert parents["009_0480#T46_4301#T03_13#NEV_Domony"] == (
        "T46_4301#T03_13", "4")


# --- reconstruct_tree: other families (literal trees) --------------------------

def test_reconstruct_gfo_digit_groups():
    # GFO (1-digit groups): the d4 codes 0472_2151/2152 belong under
    # 0472_212= (Szövetkezet), not the prefix-derived 0472_215=
    # (no such node) nor the grandparent 0472_21==.
    ordered = [
        ("0472_TOTAL", "Mindösszesen"),
        ("0472_1===", "1 Gazdasági társaság"),
        ("0472_11==", "11 ..."),
        ("0472_111=", "111 ..."),
        ("0472_1111", "1111 ..."),
        ("0472_2===", "2 Szövetkezet"),
        ("0472_21==", "21 ..."),
        ("0472_211=", "211 ..."),
        ("0472_2113", "2113 ..."),
        ("0472_212=", "212 Szövetkezet"),
        ("0472_2121", "2121 ..."),
        ("0472_2151", "2151 Közérdekű nyugdíjas szövetkezet"),
        ("0472_2152", "2152 Kisgyermekkel otthon lévők szövetkezete"),
    ]
    rows = reconstruct_tree(ordered, ["0472_TOTAL"],
                            "Gazdálkodási formák 2014-től")
    parents = _parents(rows)
    assert parents["0472_1==="] == ("0472_TOTAL", "1")
    assert parents["0472_11=="] == ("0472_1===", "2")
    assert parents["0472_111="] == ("0472_11==", "3")
    assert parents["0472_1111"] == ("0472_111=", "4")
    assert parents["0472_2151"] == ("0472_212=", "4")
    assert parents["0472_2152"] == ("0472_212=", "4")
    assert parents["0472_2121"] == ("0472_212=", "4")


def test_reconstruct_halalok_digit_groups():
    # Halálok (2-digit groups): 090301 -> 0903== -> 01==== -> TOTAL.
    ordered = [
        ("N033_TOTAL", "Mindösszesen"),
        ("N033_01====", "01 ..."),
        ("N033_0903==", "0903 ..."),
        ("N033_090301", "090301 ..."),
    ]
    rows = reconstruct_tree(ordered, ["N033_TOTAL"], "Halálok")
    parents = _parents(rows)
    assert parents["N033_01===="] == ("N033_TOTAL", "1")
    assert parents["N033_0903=="] == ("N033_01====", "2")
    assert parents["N033_090301"] == ("N033_0903==", "3")


def test_reconstruct_teaor_with_aggregates():
    # LD2A01 "Nemzetgazdasági ágak TEÁOR 08": aggregates sit above
    # sections (B+C+D+E+F, G-U), sections under them, a division
    # (47==) under its section, S+T+U under G-U.
    ordered = [
        ("Y581_UWAANG==", "Mindösszesen TEÁOR 08"),
        ("Y581_ABAAA", "A Mezőgazdaság, erdőgazdaság, halászat"),
        ("Y581_FFNAIPEP", "B+C+D+E+F ..."),
        ("Y581_CNCCC", "C Feldolgozóipar"),
        ("Y581_ELXABV==", "B+D+E ..."),
        ("Y581_FFFFF", "F Építőipar"),
        ("Y581_UVANGU==", "G-U ..."),
        ("Y581_GGGGG", "G Kereskedelem, gépjárműjavítás"),
        ("Y581_GGAA47==", "47== Kiskereskedelem"),
        ("Y581_UVANSU==", "S+T+U Egyéb szolgáltatás"),
    ]
    rows = reconstruct_tree(
        ordered, ["Y581_UWAANG=="], "Nemzetgazdasági ágak TEÁOR 08")
    parents = _parents(rows)
    assert parents["Y581_ABAAA"] == ("Y581_UWAANG==", "1")
    assert parents["Y581_FFNAIPEP"] == ("Y581_UWAANG==", "1")
    assert parents["Y581_CNCCC"] == ("Y581_FFNAIPEP", "2")
    assert parents["Y581_ELXABV=="] == ("Y581_FFNAIPEP", "2")
    assert parents["Y581_FFFFF"] == ("Y581_FFNAIPEP", "2")
    assert parents["Y581_UVANGU=="] == ("Y581_UWAANG==", "1")
    assert parents["Y581_GGGGG"] == ("Y581_UVANGU==", "2")
    assert parents["Y581_GGAA47=="] == ("Y581_GGGGG", "3")
    assert parents["Y581_UVANSU=="] == ("Y581_UVANGU==", "2")


def test_reconstruct_teaor_section_total_parent():
    # Regression (v0.7.1, LG3001 TEÁOR'25, 2026-12-10): sections of
    # the 058x families classify as "section_total" (their code ends
    # in "="), and the division branch must accept them as parents.
    # Before the fix the whole H-section subtree flattened one level
    # (divisions under TOTAL at depth 1, 4-digit classes at depth 3)
    # and still passed verification because the flattened tree keeps
    # the same DFS preorder. Fixture is the real LG3001 H-section
    # subtree (names verbatim from the swept inventory).
    ordered = [
        ("0583G_====",
         "Mindösszesen TEÁOR'25 és összevont szakágazatok"),
        ("0583_H===", "H=== SZÁLLÍTÁS, RAKTÁROZÁS"),
        ("0583_53==", "53== Postai, futárpostai tevékenység"),
        ("0583_531=",
         "531= Postai tevékenység (egyetemes kötelezettséggel)"),
        ("0583_5310",
         "5310 Postai tevékenység (egyetemes kötelezettséggel)"),
        ("0583_532=", "532= Egyéb postai, futárpostai tevékenység"),
        ("0583_5320", "5320 Egyéb postai, futárpostai tevékenység"),
        ("0583_533=", "533= Postai, futárpostai tevékenység közvetítése"),
        ("0583_5330",
         "5330 Postai, futárpostai tevékenység közvetítése"),
        ("0583_52==",
         "52== Raktározás, tárolás, szállítást kiegészítő tevékenység"),
        ("0583_521=", "521= Raktározás, tárolás"),
        ("0583_5210", "5210 Raktározás, tárolás"),
    ]
    rows = reconstruct_tree(
        ordered, ["0583G_===="], "TEÁOR'25 és összevont szakágazatok")
    parents = _parents(rows)
    assert parents["0583_H==="] == ("0583G_====", "1")
    assert parents["0583_53=="] == ("0583_H===", "2")
    assert parents["0583_531="] == ("0583_53==", "3")
    assert parents["0583_5310"] == ("0583_531=", "4")
    assert parents["0583_533="] == ("0583_53==", "3")
    assert parents["0583_5330"] == ("0583_533=", "4")
    assert parents["0583_52=="] == ("0583_H===", "2")
    assert parents["0583_5210"] == ("0583_521=", "4")
    assert max(int(d) for _p, d in parents.values()) == 4


def test_reconstruct_teaor_skipped_level_raises():
    # Regression (v0.7.1, LC315 'Összevont létszám-kategória II.'):
    # the Y014_ headcount family is misdetected as TEÁOR (Y\d{3}_
    # codes) and the `=`-gap rule parents a 2-digit member under a
    # 1-digit member of the same level ("division" under "division").
    # H3 (verification hardening) must refuse that tree so the
    # dimension falls back to the expansion walk instead of shipping
    # a wrong tree. Fixture is the real LC315 Y014_ shape.
    ordered = [
        ("Y014A_TOTAL", "Mindösszesen Összevont létszám-kategória II."),
        ("Y014_1==", "0 - 9 fő"),
        ("Y014_11=", "0 - 4 fő"),
        ("Y014_2==", "10 - 49 fő"),
        ("Y014_21=", "10 - 19 fő"),
        ("Y014_3==", "50 fő és afelett"),
        ("Y014_31=", "50 - 299 fő"),
    ]
    with pytest.raises(ReconstructionError, match="division"):
        reconstruct_tree(ordered, ["Y014A_TOTAL"],
                         "Összevont létszám-kategória II.")


def test_reconstruct_idoszak_quarters_are_flat_roots():
    # Regression (v0.7.1, ID421-like flat Időszak dims): the member
    # page lists years, half-years and cumulative months but NOT
    # quarters; the search view adds the 4 quarters per year as flat
    # depth-0 members. Before the fix the reconstruction parented
    # the quarters under the year and raised ("rebuilt '2000-N1'
    # vs listed '2000-F1'").
    ordered = [
        ("2000", "2000. év"),
        ("2000-F1", "2000. I. félév"),
        ("2000-F2", "2000. II. félév"),
        ("2000-0102", "2000. január-február"),
        ("2000-0103", "2000. január-március"),
        ("2000-N1", "2000. I. negyedév"),
        ("2000-N2", "2000. II. negyedév"),
        ("2000-N3", "2000. III. negyedév"),
        ("2000-N4", "2000. IV. negyedév"),
        ("2001", "2001. év"),
        ("2001-F1", "2001. I. félév"),
        ("2001-N1", "2001. I. negyedév"),
    ]
    tops = ["2000", "2000-F1", "2000-F2", "2000-0102", "2000-0103",
            "2001", "2001-F1"]
    rows = reconstruct_tree(ordered, tops, "Időszak")
    parents = _parents(rows)
    assert all(depth == "0" for _p, depth in parents.values())


def test_reconstruct_teaor_000_group_nests_under_division():
    # Regression (v0.7.1, LC504/LC506/PI205/PI206 TEÁOR'08): the
    # "000= Nincs besorolva" group classified as "unclassified"
    # from its name and fell to the flat fallback (TOTAL), breaking
    # the DFS order ("rebuilt 'Y581_UUAA99==' vs listed
    # 'Y581_UUAA0000'"). The code carries the structural level
    # (group), so it nests under its division "00==".
    ordered = [
        ("Y581_UWAANG==", "Mindösszesen TEÁOR 08"),
        ("Y581_UUUUU", "U Területen kívüli szervezet"),
        ("Y581_UUAA00==", "00== Nincs besorolva"),
        ("Y581_UUAA000=", "000= Nincs besorolva"),
        ("Y581_UUAA0000", "0000 Nincs besorolva"),
        ("Y581_UUAA99==", "99== Területen kívüli szervezet"),
        ("Y581_UUAA990=", "990= Területen kívüli szervezet"),
        ("Y581_UUAA9900", "9900 Területen kívüli szervezet"),
    ]
    rows = reconstruct_tree(
        ordered, ["Y581_UWAANG=="], "TEÁOR'08 és összevont szakágazatok")
    parents = _parents(rows)
    assert parents["Y581_UUAA00=="] == ("Y581_UUUUU", "2")
    assert parents["Y581_UUAA000="] == ("Y581_UUAA00==", "3")
    assert parents["Y581_UUAA0000"] == ("Y581_UUAA000=", "4")
    assert parents["Y581_UUAA99=="] == ("Y581_UUUUU", "2")
    assert parents["Y581_UUAA9900"] == ("Y581_UUAA990=", "4")


def test_reconstruct_teaor_underscore_range_aggregate():
    # Regression (v0.7.1, YE208C 'Tevékenység'): the division-range
    # aggregate "C22_23" parsed to no number and no level, so the
    # whole dimension failed ("no rule determines a parent"). It
    # parses to "C22-23" (aggregate) and parents to the TOTAL, like
    # the bare "10-12" aggregates and like the flat Y032_ listings
    # (YE204: divisions under the aggregate, not under sections).
    ordered = [
        ("Y032_BTSXO_S94", "Mindösszesen"),
        ("Y032_C", "C Feldolgozóipar"),
        ("Y032_C22", "C22 - Gumi-, műanyag termék gyártása"),
        ("Y032_C22_23",
         "C22_23 - Gumi-, műanyag termék gyártása; nemfém ásványi "
         "termék gyártása"),
        ("Y032_C23", "C23 - Nemfém ásványi termék gyártása"),
    ]
    rows = reconstruct_tree(ordered, ["Y032_BTSXO_S94"], "Tevékenység")
    parents = _parents(rows)
    assert parents["Y032_C22_23"] == ("Y032_BTSXO_S94", "1")


def test_reconstruct_digit_group_d45():
    # Regression (v0.7.1, DE1A02 'Üzembentartó típusa'): digit-group
    # codes without "=" padding (D45_1, D45_11, D45_21) failed with
    # "no rule determines a parent" — the "=" level rule cannot see
    # them and the flat fallback cannot nest them. The parent is the
    # nearest preceding member whose significant part prefixes the
    # member's, one digit-group shorter. D45_0 is present to pin
    # the tens-guard fix: a 1-digit code must not be blocked by a
    # "0" sibling (D45_1 under D45_0 is a sibling, not a tens group).
    ordered = [
        ("D45_=", "Mindösszesen"),
        ("D45_0", "Ismeretlen"),
        ("D45_1", "Természetes személy"),
        ("D45_11", "Egyéni vállalkozó"),
        ("D45_12", "Őstermelő"),
        ("D45_2", "Jogi személy"),
        ("D45_21", "Kft."),
        ("D45_22", "Rt."),
    ]
    rows = reconstruct_tree(ordered, ["D45_="], "Üzembentartó típusa")
    parents = _parents(rows)
    assert parents["D45_0"] == ("D45_=", "1")
    assert parents["D45_1"] == ("D45_=", "1")
    assert parents["D45_11"] == ("D45_1", "2")
    assert parents["D45_12"] == ("D45_1", "2")
    assert parents["D45_21"] == ("D45_2", "2")


def test_reconstruct_digit_group_k66_cross_family_total():
    # Regression (v0.7.1, KK1A04 'Üzlettípus'): the TOTAL belongs to
    # a different code family than the members (K67B_TOTAL vs K66_
    # members), so the flat fallback's stem check can never match
    # and the first-level member needs the digit-group rule plus
    # the TOTAL as its parent. (The flat single-top fallback was
    # tried and reverted: it flattens geo dimensions whose TOTAL
    # is a different family, e.g. N073_01 under N088_TOTAL instead
    # of N088_01. Here the TOTAL is reached because K66_01 has no
    # digit-group parent and no "=" ancestor — it is first-level.)
    ordered = [
        ("K67B_TOTAL", "Mindösszesen"),
        ("K66_01", "Kiskereskedelem"),
        ("K66_011", "Élelmiszer jellegű"),
        ("K66_0113", "Termelőibor-kimérés"),
        ("K66_02", "Nagykereskedelem"),
    ]
    rows = reconstruct_tree(ordered, ["K67B_TOTAL"], "Üzlettípus")
    parents = _parents(rows)
    assert parents["K66_01"] == ("K67B_TOTAL", "1")
    assert parents["K66_011"] == ("K66_01", "2")
    assert parents["K66_0113"] == ("K66_011", "3")


def test_reconstruct_digit_group_g42():
    # Regression (v0.7.1, GA1D01 'Határátkelő').
    ordered = [
        ("G05_TOTAL", "Mindösszesen"),
        ("G42_01", "Közúti"),
        ("G42_010", "Határátkelőhely"),
        ("G42_0100", "Budapest"),
    ]
    rows = reconstruct_tree(ordered, ["G05_TOTAL"], "Határátkelő")
    parents = _parents(rows)
    assert parents["G42_01"] == ("G05_TOTAL", "1")
    assert parents["G42_010"] == ("G42_01", "2")
    assert parents["G42_0100"] == ("G42_010", "3")


def test_reconstruct_idoszak_months_under_quarters():
    ordered = [
        ("2015", "2015. év"),
        ("2015-N1", "2015. I. negyedév"),
        ("2015-01", "2015. január"),
        ("2015-02", "2015. február"),
        ("2015-N2", "2015. II. negyedév"),
        ("2015-04", "2015. április"),
    ]
    rows = reconstruct_tree(ordered, ["2015", "2015-N1", "2015-N2"],
                            "Időszak")
    parents = _parents(rows)
    assert parents["2015-01"] == ("2015-N1", "1")
    assert parents["2015-02"] == ("2015-N1", "1")
    assert parents["2015-04"] == ("2015-N2", "1")
    assert parents["2015-N1"] == ("", "0")
    assert parents["2015"] == ("", "0")


def test_reconstruct_age_range_containment():
    ordered = [
        ("N104_TOTAL", "Mindösszesen"),
        ("N104_0", "0-14"),
        ("N103_00", "0-4"),
        ("N103_01", "5-9"),
        ("N103_02", "10-14"),
    ]
    rows = reconstruct_tree(ordered, ["N104_TOTAL"], "Korcsoport")
    parents = _parents(rows)
    assert parents["N104_0"] == ("N104_TOTAL", "1")
    assert parents["N103_00"] == ("N104_0", "2")
    assert parents["N103_01"] == ("N104_0", "2")
    assert parents["N103_02"] == ("N104_0", "2")


# --- verification failures ------------------------------------------------------

def test_reconstruct_misassigned_parent_raises():
    # A district listed under the wrong county's block: the '#'-rule
    # assigns it to T03_02, which comes *after* it in the list, so
    # the parent does not precede the child — verification fails.
    ordered = [
        ("TERU_TOTAL", "Mindösszesen"),
        ("064_01", "Közép-Magyarország"),
        ("T03_01", "Budapest"),
        ("T150_001#T03_02", "I. kerület (rossz blokkban)"),
        ("T03_02", "Baranya megye"),
    ]
    with pytest.raises(ReconstructionError, match="does not precede"):
        reconstruct_tree(ordered, ["TERU_TOTAL"], "Terület")


def test_reconstruct_unresolved_member_raises():
    # FO07_41 ("3 percentil alatt") next to its tens-code FO07_40:
    # a child of the 40s group or a sibling — the code alone cannot
    # tell, so no rule claims it and reconstruction fails (the
    # caller falls back to the expansion walk).
    ordered = [
        ("FO07_==", "Mindösszesen"),
        ("FO07_10", "10 ..."),
        ("FO07_20", "20 ..."),
        ("FO07_40", "40 ..."),
        ("FO07_41", "3 percentil alatt"),
    ]
    with pytest.raises(ReconstructionError, match="no rule determines"):
        reconstruct_tree(ordered, ["FO07_=="], "Észlelt elváltozások")


def test_reconstruct_empty_list_raises():
    with pytest.raises(ReconstructionError, match="empty"):
        reconstruct_tree([], ["X_TOTAL"], "Terület")


def test_reconstruct_duplicate_codes_raise():
    with pytest.raises(ReconstructionError, match="duplicate"):
        reconstruct_tree(
            [("T03_01", "Budapest"), ("T03_01", "Budapest")],
            ["T03_01"], "Terület")


# --- fetch_search_view (mocked session) ------------------------------------------

_MEMBER_PAGE = (
    b'<html><body><form action="haDetails.jsp">'
    b'<input type="hidden" name="wcf123" value="1">'
    b'<input type="submit" name="search" value="Keres">'
    b'<input type="checkbox" id="box-N101_TOTAL">'
    b'</form></body></html>'
)
_SEARCH_VIEW = (
    b'<html><body><select name="searchselect">'
    b'<option value="[N101_TOTAL]">Mindosszesen</option>'
    b'<option value="[N101_1]">Ferfi</option>'
    b'<option value="[N101_2]">No</option>'
    b'</select></body></html>'
)


def test_fetch_search_view_posts_keres():
    session = FakeSession([
        ("post", "haDetails.jsp",
         FakeResponse(_SEARCH_VIEW, 200, f"{BASE}/haDetails.jsp")),
    ])
    ordered = fetch_search_view(session, _MEMBER_PAGE,
                                f"{BASE}/haDetails.jsp")
    assert ordered == [("N101_TOTAL", "Mindosszesen"),
                       ("N101_1", "Ferfi"), ("N101_2", "No")]
    assert len(session.calls) == 1


def test_fetch_search_view_missing_button_raises():
    session = FakeSession([])
    with pytest.raises(Exception, match="no search"):
        fetch_search_view(session, b"<html><body>no form</body></html>",
                          f"{BASE}/haDetails.jsp")


def test_fetch_search_view_error_page_raises():
    session = FakeSession([
        ("post", "haDetails.jsp",
         FakeResponse(b"error", 200, f"{BASE}/error.jsp")),
    ])
    with pytest.raises(Exception, match="error page"):
        fetch_search_view(session, _MEMBER_PAGE, f"{BASE}/haDetails.jsp")


# --- update_member_inventory with search_view=True (mocked) ----------------------

class _SearchSession(FakeSession):
    """FakeSession routing POSTs by data: a ``search`` key serves the
    search view, anything else serves the member page.
    """

    def __init__(self, member_resp, search_resp):
        super().__init__([])
        self.member_resp = member_resp
        self.search_resp = search_resp

    def request(self, method, url, timeout=None, **kw):
        self.calls.append((method.lower(), url))
        data = kw.get("data") or {}
        if method.lower() == "post" and "search" in data:
            return self.search_resp
        if "index.jsp" in url:
            return FakeResponse(b"<html></html>", 200,
                                f"{BASE}/index.jsp")
        if "QueryServlet" in url:
            return FakeResponse(fixture_bytes("step1a_queryservlet.html"),
                                200, DETAIL_URL)
        return self.member_resp


def _nt5_search_session(nem_search_members=None, fail_dim=None):
    """A session serving the captured NT5C01 detail/member pages and
    a search view per dimension. ``nem_search_members`` overrides
    the Nem search view (default: TOTAL + two children, from the
    expanded page); ``fail_dim`` makes that dimension's search view
    return a page without the select (fallback path).
    """
    member = FakeResponse(fixture_bytes("member_select.html"), 200,
                          f"{BASE}/haDetails.jsp")
    nem = FakeResponse(fixture_bytes("nem_member_page.html"), 200,
                       f"{BASE}/haDetails.jsp")

    def search_html(dim):
        if dim == fail_dim:
            return b"<html><body>no select</body></html>"
        if dim == "Nem":
            members = nem_search_members
            if members is None:
                from kshstatinfo.inventory import parse_member_page
                exp, _ = parse_member_page(
                    fixture_bytes("nem_expanded_page.html"))
                members = [(c, n) for c, n, _t, _k in exp]
        else:
            from kshstatinfo.inventory import parse_member_page
            ms, _ = parse_member_page(fixture_bytes("member_select.html"))
            members = [(c, n) for c, n, _t, _k in ms]
        options = "".join(
            f'<option value="[{c}]">{n}</option>' for c, n in members)
        return (f'<html><select name="searchselect">{options}'
                f'</select></html>').encode("utf-8")

    class Session(_SearchSession):
        def request(self, method, url, timeout=None, **kw):
            # Route the search view per dimension by call order is
            # unreliable; instead the member POST and its search-view
            # POST alternate, and the dimension is tracked by the
            # member POSTs seen so far.
            self.calls.append((method.lower(), url))
            data = kw.get("data") or {}
            if "index.jsp" in url:
                return FakeResponse(b"<html></html>", 200,
                                    f"{BASE}/index.jsp")
            if "QueryServlet" in url:
                return FakeResponse(
                    fixture_bytes("step1a_queryservlet.html"), 200,
                    DETAIL_URL)
            if method.lower() == "post" and "search" in data:
                dim = self._dims_seen[-1] if self._dims_seen else "Mutatók"
                return FakeResponse(search_html(dim), 200,
                                    f"{BASE}/haDetails.jsp")
            # Member POST: the dimension is the next one in detail
            # order (Mutatók, Időszak, Nem, Korcsoport, Terület).
            dim = ["Mutatók", "Időszak", "Nem", "Korcsoport",
                   "Terület"][len(self._dims_seen) % 5]
            self._dims_seen.append(dim)
            return nem if dim == "Nem" else member

        def __init__(self):
            super().__init__(member, None)
            self._dims_seen = []

    return Session()


def test_update_member_inventory_search_view(tmp_data_dir):
    session = _nt5_search_session()
    summary = update_member_inventory(
        "NT5C01", data_dir=tmp_data_dir, session=session, sleep=0,
        workers=1, search_view=True)
    assert summary["status"] == "ok"
    # 4 flat dims x 2 members + Nem x 3 (TOTAL + 2 children via the
    # search view) = 11 rows; the plain top-level run has 9.
    assert summary["members"] == 11
    assert summary["max_depth_reached"] == 1
    assert summary["expands"] == 0  # no expand POSTs were used
    # No search-view fallback: every dimension was reconstructed.
    # (The Nem member page itself still records its usual
    # "hierarchical dimension" quirk from the top-level parse.)
    assert not any("falling back" in q for q in summary["quirks"])
    from kshstatinfo.inventory import query_member_inventory
    rows = query_member_inventory("NT5C01", data_dir=tmp_data_dir)
    nem = rows[rows["dimension_name"] == "Nem"]
    assert len(nem) == 3
    assert set(nem["member_code"]) == {"N101_TOTAL", "N101_1", "N101_2"}
    assert set(nem[nem["depth"] == "1"]["member_code"]) == {
        "N101_1", "N101_2"}


def test_update_member_inventory_search_view_fallback(tmp_data_dir):
    # Nem's search view is broken: Nem falls back to the top-level
    # path (TOTAL only) and the reason is recorded; the other
    # dimensions still use the search view.
    session = _nt5_search_session(fail_dim="Nem")
    summary = update_member_inventory(
        "NT5C01", data_dir=tmp_data_dir, session=session, sleep=0,
        workers=1, search_view=True)
    assert summary["status"] == "ok"
    assert summary["members"] == 9  # Nem contributes only its TOTAL
    assert any("Nem" in q and "falling back" in q
               for q in summary["quirks"])
    from kshstatinfo.inventory import query_member_inventory
    rows = query_member_inventory("NT5C01", data_dir=tmp_data_dir)
    nem = rows[rows["dimension_name"] == "Nem"]
    assert len(nem) == 1
    assert nem.iloc[0]["member_code"] == "N101_TOTAL"


def test_search_view_fallback_returns_to_elements_before_expand(
        tmp_data_dir):
    """Regression: the Keres POST moves the server session to the
    search view; expanding with the stale member-page form then
    returns the search page again (no members), silently losing the
    whole tree. The fallback must submit Elemek first to restore
    the member page, then expand from the restored page."""
    member = FakeResponse(fixture_bytes("member_select.html"), 200,
                          f"{BASE}/haDetails.jsp")
    nem = FakeResponse(fixture_bytes("nem_member_page.html"), 200,
                       f"{BASE}/haDetails.jsp")
    nem_exp = FakeResponse(fixture_bytes("nem_expanded_page.html"),
                           200, f"{BASE}/haDetails.jsp")

    def search_page(members):
        options = "".join(
            f'<option value="[{c}]">{n}</option>' for c, n in members)
        return FakeResponse(
            ('<html><body><form action="haDetails.jsp">'
             '<input type="submit" name="elements" value="Elemek">'
             f'<select name="searchselect">{options}</select>'
             '</form></body></html>').encode("utf-8"),
            200, f"{BASE}/haDetails.jsp")

    class StatefulSession(FakeSession):
        def __init__(self):
            super().__init__([])
            self.dims_seen = []
            self.current_dim = None
            self.on_search_view = False
            self.events = []

        def request(self, method, url, timeout=None, **kw):
            self.calls.append((method.lower(), url))
            data = kw.get("data") or {}
            if "index.jsp" in url:
                return FakeResponse(b"<html></html>", 200,
                                    f"{BASE}/index.jsp")
            if "QueryServlet" in url:
                return FakeResponse(
                    fixture_bytes("step1a_queryservlet.html"), 200,
                    DETAIL_URL)
            if "search" in data:
                self.events.append(("search", self.current_dim))
                self.on_search_view = True
                if self.current_dim == "Nem":
                    # Child listed before its root: reconstruction
                    # must refuse and fall back to expansion.
                    return search_page(
                        [("N101_1", "Ferfi"),
                         ("N101_TOTAL", "Mindosszesen")])
                from kshstatinfo.inventory import parse_member_page
                ms, _ = parse_member_page(
                    fixture_bytes("member_select.html"))
                return search_page([(c, n) for c, n, _t, _k in ms])
            if "elements" in data:
                self.events.append(("elements", self.current_dim))
                self.on_search_view = False
                return nem
            if any(k.endswith(".expand.x") for k in data):
                self.events.append(("expand", self.current_dim,
                                    self.on_search_view))
                if self.on_search_view:
                    # Server state is still the search view: the
                    # stale expand form just re-serves it.
                    return search_page(
                        [("N101_TOTAL", "Mindosszesen")])
                return nem_exp
            dim = ["Mutatók", "Időszak", "Nem", "Korcsoport",
                   "Terület"][len(self.dims_seen) % 5]
            self.dims_seen.append(dim)
            self.current_dim = dim
            self.on_search_view = False
            return nem if dim == "Nem" else member

    session = StatefulSession()
    summary = update_member_inventory(
        "NT5C01", data_dir=tmp_data_dir, session=session, sleep=0,
        workers=1, search_view=True, expand=True)
    assert summary["status"] == "ok"
    assert ("elements", "Nem") in session.events
    assert ("expand", "Nem", False) in session.events
    assert summary["members"] == 11
    from kshstatinfo.inventory import query_member_inventory
    rows = query_member_inventory("NT5C01", data_dir=tmp_data_dir)
    nem_rows = rows[rows["dimension_name"] == "Nem"]
    assert set(nem_rows["member_code"]) == {
        "N101_TOTAL", "N101_1", "N101_2"}


def test_update_member_inventory_search_view_must_be_bool(tmp_data_dir):
    with pytest.raises(ValueError, match="search_view must be True or False"):
        update_member_inventory(
            "NT5C01", data_dir=tmp_data_dir,
            session=_nt5_search_session(), sleep=0, workers=1,
            search_view="yes")


def test_reconstruct_empty_top_mutatok_flat():
    # Some cubes' Mutatók member page lists no members at all (the
    # indicators are hidden mirrors); the search view lists them
    # flat. They are all depth-0 roots.
    rows = reconstruct_tree(
        [("LGAA601", "Létszám (fő)"), ("LGAA602", "Kereset (Ft)")],
        [], "Mutatók")
    assert [(r["member_code"], r["parent_code"], r["depth"])
            for r in rows] == [("LGAA601", "", "0"),
                               ("LGAA602", "", "0")]


def test_reconstruct_empty_top_total_first():
    rows = reconstruct_tree(
        [("D45_=", "Mindösszesen Üzembentartó típusa"),
         ("D45_1", "Természetes személy"),
         ("D45_2", "Jogi személy")],
        [], "Üzembentartó típusa")
    assert [(r["member_code"], r["parent_code"], r["depth"])
            for r in rows] == [("D45_=", "", "0"),
                               ("D45_1", "D45_=", "1"),
                               ("D45_2", "D45_=", "1")]


def test_reconstruct_teaor08_unclassified_group_nests():
    # VB TEÁOR08 tail: 00== division -> 000= group -> 0000 class,
    # listed before 99==. The group name is exactly
    # "Nincs besorolva" but it nests by number, not top-level.
    ordered = [
        ("TEAOR08_TOTAL", "Mindösszesen TEÁOR08"),
        ("Y691_U=", "U= TERÜLETEN KÍVÜLI SZERVEZET"),
        ("Y691_U", "U TERÜLETEN KÍVÜLI SZERVEZET"),
        ("0581_00==", "00== Nincs besorolva"),
        ("0581_000=", "Nincs besorolva"),
        ("0581_0000", "0000 Nincs besorolva"),
        ("0581_99==", "99== Területen kívüli szervezet"),
        ("0581_990=", "Területen kívüli szervezet"),
        ("0581_9900", "9900 Területen kívüli szervezet"),
    ]
    rows = reconstruct_tree(ordered, ["TEAOR08_TOTAL"], "TEÁOR08")
    parents = {r["member_code"]: r["parent_code"] for r in rows}
    assert parents["0581_000="] == "0581_00=="
    assert parents["0581_0000"] == "0581_000="
    assert parents["0581_99=="] == "Y691_U"


def test_reconstruct_ito_product_tree():
    # ITO (IA cubes): TEÁOR-shaped section/division/group/class,
    # then product codes nesting by dash depth in the name.
    ordered = [
        ("I71_====", "Mindösszesen ITO"),
        ("I71_B=", "B= BÁNYÁSZAT"),
        ("I71_B", "B BÁNYÁSZAT"),
        ("I71_05==", "05== Szénbányászat"),
        ("I71_051=", "051= Feketeszén-bányászat"),
        ("I71_0510", "0510 Feketeszén-bányászat"),
        ("I71_051000 00 0 706", "051000 00 0 706 Feketeszén (1000 Ft)"),
        ("I71_051010 00 0 055", "051010 00 0 055 - Feketeszén (t)"),
        ("I71_051010 50 0 055", "051010 50 0 055 - - Antracit (t)"),
        ("I71_052=", "052= Barnaszén-bányászat"),
    ]
    rows = reconstruct_tree(
        ordered, ["I71_====", "I71_B="],
        "Az éves ipari termékjegyzék ágazati rendszere ITO'12")
    parents = {r["member_code"]: r["parent_code"] for r in rows}
    assert parents["I71_05=="] == "I71_B"
    assert parents["I71_051000 00 0 706"] == "I71_0510"
    assert parents["I71_051010 00 0 055"] == "I71_051000 00 0 706"
    assert parents["I71_051010 50 0 055"] == "I71_051010 00 0 055"


def test_reconstruct_cross_family_rules():
    # SITC: K43_ aggregate over K39_ sections/divisions.
    rows = reconstruct_tree(
        [("K39A001_TOTAL", "Összesen"),
         ("K43_1", "Élelmiszerek"),
         ("K39_0====", "Élelmiszer és élő állat"),
         ("K39_00===", "Élő állat"),
         ("K39_01===", "Hús")],
        ["K39A001_TOTAL"], "Termék (SITC 1-2.poz. szerint)")
    parents = {r["member_code"]: r["parent_code"] for r in rows}
    assert parents["K43_1"] == "K39A001_TOTAL"
    assert parents["K39_0===="] == "K43_1"
    assert parents["K39_00==="] == "K39_0===="
    # Országok: G124_ countries under G123_ groups.
    rows = reconstruct_tree(
        [("G123_===", "Mindösszesen Országok"),
         ("G123_1==", "Európa"),
         ("G123_13=", "Szomszédos országok"),
         ("G123_131", "Szomszédos országok"),
         ("G124_131010", "Ausztria")],
        ["G123_==="], "Országok")
    parents = {r["member_code"]: r["parent_code"] for r in rows}
    assert parents["G124_131010"] == "G123_131"
    # TEÁOR25 section codes without letter in the name (0693_A).
    rows = reconstruct_tree(
        [("0583DA_0693_TOTAL", "Mindösszesen TEÁOR25"),
         ("0693_A", "MEZŐGAZDASÁG"),
         ("0583_01==", "Növénytermesztés")],
        ["0583DA_0693_TOTAL"], "TEÁOR25")
    parents = {r["member_code"]: r["parent_code"] for r in rows}
    assert parents["0693_A"] == "0583DA_0693_TOTAL"
    assert parents["0583_01=="] == "0693_A"


def test_reconstruct_kn_product_tree():
    # KN (CN) product dimension (KA0130 'Termék (KN 1-8. poz.
    # szerint)'): TOTAL + K132_ sections are top-level; K921_
    # chapters nest under the preceding section, then 4/6-digit
    # headings by prefix, then 8-digit CN8 codes carrying a
    # supplementary-unit suffix (PCE/KGM/...) under their 6-digit
    # parent. Live search view 2026-12-12: 20,128 options.
    rows = reconstruct_tree(
        [("K921A01_TOTAL", "Mindösszesen Termék (KN 1-8. poz. szerint)"),
         ("K132_01", "I. Élő állatok, állati termékek (01-05)"),
         ("K921_01", "01 Élő állatok"),
         ("K921_0101", "0101 Ló, szamár"),
         ("K921_010110", "010110 Fajtiszta tenyészló és szamár"),
         ("K921_01011010PCE", "01011010 (PCE) Fajtatiszta tenyészló"),
         ("K921_02", "02 Hús"),
         ("K132_02", "II. Növényi termékek (06-14)"),
         ("K921_06", "06 Élő fa")],
        ["K921A01_TOTAL", "K132_01", "K132_02"],
        "Termék (KN 1-8. poz. szerint)")
    parents = _parents(rows)
    assert parents["K921_01"] == ("K132_01", "1")
    assert parents["K921_0101"] == ("K921_01", "2")
    assert parents["K921_010110"] == ("K921_0101", "3")
    assert parents["K921_01011010PCE"] == ("K921_010110", "4")
    assert parents["K921_02"] == ("K132_01", "1")
    assert parents["K921_06"] == ("K132_02", "1")


def test_reconstruct_tree_malformed_input():
    from kshstatinfo import reconstruct_tree
    from kshstatinfo.errors import ReconstructionError
    with pytest.raises(ReconstructionError):
        reconstruct_tree({"A": "a"}, ["A"], "Nem")
    with pytest.raises(ReconstructionError):
        reconstruct_tree("AB", ["A"], "Nem")
    with pytest.raises(ReconstructionError):
        reconstruct_tree([("A", "a")], "A", "Nem")
