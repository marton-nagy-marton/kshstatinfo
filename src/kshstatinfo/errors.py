"""Error types for kshstatinfo.

All package errors derive from :class:`KSHStatinfoError`. Validation
problems (including unknown/ambiguous cube and member values) are also
:class:`ValueError` subclasses, so callers can catch either.
"""


class KSHStatinfoError(Exception):
    """Base class for all kshstatinfo errors."""


class ValidationError(KSHStatinfoError, ValueError):
    """The user's query or arguments are malformed.

    Raised *before* any HTTP request to statinfo.ksh.hu.
    """


class UnknownCubeError(ValidationError):
    """The requested cube is not in the cube inventory."""


class UnknownMemberError(ValidationError):
    """A requested member is not in the member inventory for the cube."""


class AmbiguousMemberError(ValidationError):
    """A member name/code matches more than one inventory entry."""


class AmbiguousCubeError(ValidationError):
    """A cube name/title matches more than one inventory entry."""


class ScrapingError(KSHStatinfoError, RuntimeError):
    """Something failed while talking to statinfo.ksh.hu
    (unexpected page, missing form, unparseable export, ...)."""


class ReconstructionError(KSHStatinfoError, RuntimeError):
    """The hybrid search-view enumerator could not rebuild a
    dimension's member tree from its flat search-view list.

    Raised when no rule determines a parent for a member, or when
    the rebuilt tree fails verification against the search view's
    depth-first order. This is *not* a user error and *not* a site
    failure — it means the rulebook does not cover this dimension,
    and the caller must fall back to the expansion walk for it (see
    ``update_member_inventory(..., search_view=True)``). It is a
    :class:`RuntimeError` subclass, not a :class:`ValidationError`,
    because it is raised after HTTP requests, never before them."""


class PartialDataError(KSHStatinfoError, RuntimeError):
    """Some cubes in :func:`kshstatinfo.get_data_many` failed.

    ``results`` maps the cubes that succeeded (by resolved cube
    code) to their DataFrames; ``errors`` maps the cubes that
    failed (by the cube spec as given, when the cube could not even
    be resolved) to the exception raised for them; ``failed`` lists
    the failed cube specs. The message lists the failed cubes.
    Catch this instead of a plain error when a partial result is
    still useful — the successful cubes are on ``.results``.
    """

    def __init__(self, results, errors):
        self.results = dict(results)
        self.errors = dict(errors)
        self.failed = sorted(errors)
        total = len(results) + len(errors)
        detail = "; ".join(
            f"{code} ({type(exc).__name__}: {exc})"
            for code, exc in sorted(errors.items()))
        super().__init__(
            f"get_data_many: {len(errors)} of {total} cube(s) failed: "
            f"{detail}. Successful results are on .results.")

