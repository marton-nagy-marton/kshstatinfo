"""Top-level import surface: the five API functions + error types."""
import kshstatinfo
from kshstatinfo import (
    get_data,
    query_cube_inventory,
    query_member_inventory,
    update_cube_inventory,
    update_member_inventory,
)


def test_all_five_functions_importable():
    for fn in (
        get_data,
        update_cube_inventory,
        update_member_inventory,
        query_cube_inventory,
        query_member_inventory,
    ):
        assert callable(fn)


def test_version_present():
    assert isinstance(kshstatinfo.__version__, str)
    assert kshstatinfo.__version__


def test_error_types_importable():
    from kshstatinfo import (
        AmbiguousCubeError,
        AmbiguousMemberError,
        KSHStatinfoError,
        ScrapingError,
        UnknownCubeError,
        UnknownMemberError,
        ValidationError,
    )

    assert issubclass(ValidationError, ValueError)
    assert issubclass(UnknownCubeError, ValidationError)
    assert issubclass(UnknownMemberError, ValidationError)
    assert issubclass(AmbiguousMemberError, ValidationError)
    assert issubclass(AmbiguousCubeError, ValidationError)
    assert issubclass(ScrapingError, KSHStatinfoError)


def test_bundled_data_files_are_exactly_the_shipped_set():
    # A stray backup file in data/ would be shipped in the wheel/sdist
    # and bloat/confuse the bundle; the shipped set is exactly these.
    from importlib import resources

    names = {p.name for p in resources.files("kshstatinfo.data").iterdir()
             if p.is_file()}
    assert names == {
        "countries.csv",
        "cubes.csv",
        "dimensions.json",
        "members.csv",
        "reference_tables_meta.json",
        "teaor.csv",
        "themes.json",
    }
