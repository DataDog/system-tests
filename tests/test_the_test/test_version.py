from utils import pytest
import semantic_version as semver
from utils.manifest._internal.types import SemverRange as CustomSpec
from utils._context.component_version import ComponentVersion, Version


pytestmark = pytest.mark.scenario("TEST_THE_TEST")


def test_version_comparizon():
    v = Version("1.0")

    assert v == "1.0"
    assert v != "1.1"

    assert v <= "1.1"
    assert v <= "1.0"
    assert v <= "1.1"
    assert v <= "1.0"

    assert v < "1.1"
    assert v < "1.1"

    assert v >= "0.9"
    assert v >= "1.0"
    assert v >= "0.9"
    assert v >= "1.0"

    assert v > "0.9"
    assert v > "0.9"

    assert str(Version("v1.3.1")) == "1.3.1"

    v = Version("0.53.0.dev70+g494e6dc0")
    assert v == "0.53.0.dev70+g494e6dc0"
    assert str(v) == "0.53.0+dev70.g494e6dc0"


def test_ruby_version():
    v = ComponentVersion("ruby", "0.53.0.appsec.180045")
    assert str(v.version) == "0.53.0-appsec+180045"

    v = ComponentVersion("ruby", "1.0.0.beta1 de82857")
    assert v.version == Version("1.0.0-beta1+de82857")

    v = ComponentVersion("ruby", "2.3.0 7dbcc40")
    assert str(v.version) == "2.3.0+7dbcc40"

    assert ComponentVersion("ruby", "1.0.0.beta1") == "ruby@1.0.0-beta1"
    assert ComponentVersion("ruby", "1.0.0.beta1 de82857") == "ruby@1.0.0-beta1+de82857"

    # very particular use case, because we hack the path for dev versions
    assert ComponentVersion("ruby", "1.0.0.beta1 de82857") < "ruby@1.0.1"
    assert ComponentVersion("ruby", "1.0.0.rc1") < "ruby@1.0.1"

    assert ComponentVersion("ruby", "2.3.0 7dbcc40") > "ruby@2.3.0-dev"
    assert ComponentVersion("ruby", "2.3.0") > "ruby@2.3.0-dev"


def test_library_version_comparizon():
    assert ComponentVersion("x", "1.31.1") < "x@1.34.1"
    assert ComponentVersion("x", "v1.34.1") > "x@1.31.1"
    assert ComponentVersion("x", "1.31.1") < ComponentVersion("x", "v1.34.1")

    assert ComponentVersion("python", "1.1.0rc2.dev15+gc41d325d") >= "python@1.1.0rc2.dev"
    assert ComponentVersion("python", "1.1.0") > "python@1.1.0rc2.dev"

    assert ComponentVersion("python", "2.1.0-dev") < "python@2.1.0.dev83+gac1037728"
    assert ComponentVersion("python", "2.1.0-dev") < "python@2.1.0"

    assert ComponentVersion("nodejs", "6.0.0-pre") > "nodejs@5.0.0"
    assert ComponentVersion("nodejs", "5.0.0") <= "nodejs@6.0.0-pre"


def test_spec():
    assert semver.Version("6.0.0-pre") in CustomSpec(">=5.0.0")
    assert semver.Version("1.2.5-rc1") in CustomSpec(">1.2.4-rc1")
    assert semver.Version("1.3.0-rc1") in CustomSpec(">1.2.4-rc1")

    assert semver.Version("1.2.4") in CustomSpec(">1.2.3")
    assert semver.Version("1.2.4-rc1") in CustomSpec(">1.2.3")
    assert semver.Version("1.2.4") in CustomSpec(">1.2.4-rc1")

    assert semver.Version("1.2.4-rc1") in CustomSpec("<1.2.4")
    assert semver.Version("1.2.3") in CustomSpec("<1.2.4")
    assert semver.Version("1.2.3") in CustomSpec("<1.2.4-rc1")

    assert semver.Version("3.1.2") in CustomSpec(">=5.0.0 || ^3.0.0")
    assert semver.Version("4.1.2") not in CustomSpec(">=5.0.0 || ^3.0.0")
    assert semver.Version("6.0.0") in CustomSpec(">=5.0.0 || ^3.0.0")


def test_version_serialization():
    assert ComponentVersion("cpp", "v1.3.1") == "cpp@1.3.1"

    v = ComponentVersion("libddwaf", "* libddwaf (1.0.14.1.0.beta1)")
    assert v.version == Version("1.0.14.1.0.beta1")
    assert v.version == "1.0.14+1.0.beta1"

    v = ComponentVersion("php", "1.0.0-nightly")
    assert v.version == "1.0.0-nightly"

    v = ComponentVersion("nodejs", "3.0.0-pre0")
    assert v.version == "3.0.0-pre0"

    v = ComponentVersion("agent", "7.43.1-beta-cache-hit-ratio")
    assert v.version == "7.43.1-beta-cache-hit-ratio"

    v = ComponentVersion("agent", "7.50.0-dbm-oracle-0.1")
    assert str(v.version) == "7.50.0-dbm-oracle-0.1"


def test_agent_version():
    v = ComponentVersion("agent", "7.54.0-installer-0.0.7+git.106.b0943ad")
    assert v == "agent@7.54.0-installer-0.0.7+git.106.b0943ad"


def test_in_operator():
    v = ComponentVersion("p", "1.0")

    assert v in ("p@1.0", "p@1.1")
    assert v not in ("p@1.1", "p@1.2")
    assert v not in ("a@1.0", "p@1.1")


def test_library_version():
    v = ComponentVersion("p")
    assert v == "p"
    assert v != "u"

    v = ComponentVersion("p", "1.0")

    assert v == "p@1.0"
    assert v == "p"
    assert v != "p@1.1"
    assert v != "u"

    assert v <= "p@1.1"
    assert v <= "p@1.0"
    assert v <= "p@1.1"
    assert v <= "p@1.0"

    assert v < "p@1.1"
    assert v < "p@1.1"

    assert v >= "p@0.9"
    assert v >= "p@1.0"
    assert v >= "p@0.9"
    assert v >= "p@1.0"

    assert v > "p@0.9"
    assert v > "p@0.9"

    assert (v <= "u@1.0") is False
    assert (v >= "u@1.0") is False

    assert (v >= "u@1.0") is False
    assert (v <= "u@1.0") is False

    v = ComponentVersion("p")

    assert (v == "u@1.0") is False
    assert (v >= "u@1.0") is False

    v = ComponentVersion("java", "0.94.1~dde6877139")
    assert v == "java@0.94.1+dde6877139"
    assert v >= "java@0.94.1"
    assert v < "java@0.94.2"

    v = ComponentVersion("java", "0.94.0-SNAPSHOT~57664cfbe5")
    assert v == "java@0.94.0-SNAPSHOT+57664cfbe5"
    assert v < "java@0.94.0"
    assert v < "java@0.94.1"

    assert ComponentVersion("agent", "7.39.0-devel") == "agent@7.39.0-devel"


def test_python_version():
    v = ComponentVersion("python", "0.53.0.dev70+g494e6dc0")
    assert v == "python@0.53.0-dev70+g494e6dc0"

    v0 = ComponentVersion("python", "1.2.3.dev")  # in theory, not possible with pypi version scheme
    v1 = ComponentVersion("python", "1.2.3.dev1")
    v2 = ComponentVersion("python", "1.2.3-dev2")
    v3 = ComponentVersion("python", "1.2.3.rc1")
    v4 = ComponentVersion("python", "1.2.3")

    assert v0 == "python@1.2.3-dev"
    assert v1 == "python@1.2.3-dev1"
    assert v2 == "python@1.2.3-dev2"
    assert v3 == "python@1.2.3-rc1"
    assert v4 == "python@1.2.3"

    assert v0 < v1
    assert v1 < v2
    assert v2 < v3
    assert v3 < v4

    v5 = ComponentVersion("python", "1.2.3+dev")  # if ever they declare explicity a + in manifest, keep it
    assert v5 == "python@1.2.3+dev"
    # build metadata is ignored in comparizon
    assert v5 >= "python@1.2.3"
    assert v5 <= "python@1.2.3"


def test_python_otel_version():
    # the version of the main branch of the OpenTelemetry Python SDK is a pre-release of the next one
    dev = ComponentVersion("python_otel", "1.46.0.dev0")
    assert dev == "python_otel@1.46.0-dev0"
    assert dev < "python_otel@1.46.0"
    assert dev > "python_otel@1.45.3"
    assert ComponentVersion("python_otel", "1.45.3") == "python_otel@1.45.3"


def test_php_version():
    v1 = ComponentVersion("php", "1.8.9")
    v2 = ComponentVersion("php", "1.9.0-prerelease")
    v3 = ComponentVersion("php", "1.9.0")
    v4 = ComponentVersion("php", "1.9.0+7ab1806dec09cbf6e7079ac59453b79fc5e9c91f")

    assert v3 == "php@v1.9.0"

    assert v1 < v2
    assert v1 < v3
    assert v2 < v3
    assert v3 <= v4

    # PHP may use a `-` to separate the version from the build
    # system-tests then replace the `-` with a `+`
    v5 = ComponentVersion("php", "1.9.0-7ab1806dec09cbf6e7079ac59453b79fc5e9c91f")  # hacked
    assert str(v5.version) == "1.9.0+7ab1806dec09cbf6e7079ac59453b79fc5e9c91f"
    assert v3 <= v5

    # but legit pre-release names are kept untouched
    assert str(ComponentVersion("php", "1.9.0-prerelease").version) == "1.9.0-prerelease"
    assert str(ComponentVersion("php", "1.9.0-dev").version) == "1.9.0-dev"


def test_custom_spec():
    def check(declaration: str, tested_version: str, *, should_be_inside: bool):
        spec = CustomSpec(declaration)

        if should_be_inside:
            assert semver.Version(tested_version) in spec
        else:
            assert semver.Version(tested_version) not in spec

    declaration = "^1.2.3 || ^2.3.4 || >=3.4.5"

    check(declaration, "1.2.2", should_be_inside=False)
    check(declaration, "2.0.0", should_be_inside=False)
    check(declaration, "2.3.3", should_be_inside=False)
    check(declaration, "3.0.0", should_be_inside=False)
    check(declaration, "3.4.4", should_be_inside=False)

    check(declaration, "1.2.3", should_be_inside=True)
    check(declaration, "1.9.9", should_be_inside=True)
    check(declaration, "2.3.4", should_be_inside=True)
    check(declaration, "2.9.9", should_be_inside=True)
    check(declaration, "3.4.5", should_be_inside=True)
    check(declaration, "3.9.9", should_be_inside=True)
    check(declaration, "4.0.0", should_be_inside=True)


def test_semver():
    assert ComponentVersion("nodejs", "v2.7.0-rc.4") > ComponentVersion("nodejs", "v2.7.0-dev")
    assert Version("2.7.0-rc.4") not in CustomSpec("<2.7.0-dev")
    assert ComponentVersion("nodejs", "v2.7.0-a") < ComponentVersion("nodejs", "v2.7.0-dev")
    assert Version("2.7.0-a") not in CustomSpec(">2.7.0-dev")


@pytest.mark.parametrize(
    ("spec", "version", "expected"),
    [
        # Equality operator
        ("1.0.0", "1.0.0", True),
        ("1.0.0", "1.0.1", False),
        ("1.0.0", "0.9.9", False),
        ("1.0.0", "1.0.0-alpha", False),
        ("1.0.0-alpha", "1.0.0-alpha", True),
        ("1.0.0-alpha", "1.0.0-beta", False),
        ("1.0.0-alpha", "1.0.0", False),
        ("1.0.0-alpha.1", "1.0.0-alpha.1", True),
        ("1.0.0-alpha.1", "1.0.0-alpha.2", False),
        # Build metadata ignored in precedence (semver rule 11.1)
        ("1.0.0", "1.0.0+build123", True),
        (">=1.0.0", "1.0.0+build", True),
        (">0.9.0", "1.0.0+build", True),
        ("<2.0.0", "1.0.0+build", True),
        (">1.0.0", "1.0.0+build", False),
        ("1.0.0", "1.0.0+other", True),
        (">=1.0.0-alpha", "1.0.0-alpha+build", True),
        ("<1.0.0", "1.0.0-alpha+build", True),
        ("^1.2.3", "1.5.0+build", True),
        ("1.0.0 - 2.0.0", "1.5.0+build", True),
        # Build metadata in the range spec is also ignored
        (">=1.0.0+build", "1.0.0", True),
        (">=1.0.0+build", "1.0.0+other", True),
        ("<2.0.0+build", "1.9.9", True),
        # Basic operators without prerelease
        (">1.0.0", "1.0.1", True),
        (">1.0.0", "1.0.0", False),
        (">1.0.0", "0.9.9", False),
        (">=1.0.0", "1.0.0", True),
        (">=1.0.0", "0.9.9", False),
        ("<2.0.0", "1.9.9", True),
        ("<2.0.0", "2.0.0", False),
        ("<=2.0.0", "2.0.0", True),
        ("<=2.0.0", "2.0.1", False),
        # Prereleases included in non-prerelease specs (different major.minor.patch)
        (">=1.0.0", "1.0.1-alpha", True),
        ("<2.0.0", "1.9.9-beta", True),
        (">1.0.0", "1.0.1-rc.1", True),
        # Prerelease has lower precedence than its normal version (semver rule 11.3)
        (">=1.0.0", "1.0.0-alpha", False),
        (">1.0.0", "1.0.0-rc.1", False),
        ("<1.0.0", "1.0.0-alpha", True),
        # GT/GTE with prerelease target: lexical prerelease comparison
        (">2.7.0-dev", "2.7.0", True),
        (">2.7.0-dev", "2.8.0", True),
        (">2.7.0-dev", "2.7.0-rc.4", True),
        (">2.7.0-dev", "2.7.0-dev", False),
        (">2.7.0-dev", "2.7.0-alpha", False),
        (">2.7.0-dev", "2.6.0", False),
        (">=2.7.0-dev", "2.7.0", True),
        (">=2.7.0-dev", "2.7.0-dev", True),
        (">=2.7.0-dev", "2.7.0-rc.4", True),
        (">=2.7.0-dev", "2.7.0-alpha", False),
        (">=2.7.0-dev", "2.6.9", False),
        # LT/LTE with prerelease target: lexical prerelease comparison
        ("<2.7.0-dev", "2.7.0-alpha", True),
        ("<2.7.0-dev", "2.7.0-beta", True),
        ("<2.7.0-dev", "2.6.0", True),
        ("<2.7.0-dev", "2.7.0-dev", False),
        ("<2.7.0-dev", "2.7.0-rc.4", False),
        ("<2.7.0-dev", "2.7.0", False),
        ("<=2.7.0-dev", "2.7.0-dev", True),
        ("<=2.7.0-dev", "2.7.0-alpha", True),
        ("<=2.7.0-dev", "2.7.0-rc.4", False),
        ("<=2.7.0-dev", "2.7.0", False),
        # Semver precedence chain (semver rule 11.4)
        (">1.0.0-alpha", "1.0.0-alpha.1", True),
        (">1.0.0-alpha.1", "1.0.0-alpha.beta", True),
        (">1.0.0-alpha.beta", "1.0.0-beta", True),
        (">1.0.0-beta", "1.0.0-beta.2", True),
        (">1.0.0-beta.2", "1.0.0-beta.11", True),
        (">1.0.0-beta.11", "1.0.0-rc.1", True),
        (">1.0.0-rc.1", "1.0.0", True),
        # Numeric prerelease identifiers compared numerically, not lexically (semver rule 11.4.1)
        ("<1.0.0-beta.11", "1.0.0-beta.2", True),
        # Numeric identifiers have lower precedence than non-numeric (semver rule 11.4.3)
        (">1.0.0-1", "1.0.0-alpha", True),
        # AND clauses (space-separated)
        (">=1.0.0 <2.0.0", "1.5.0", True),
        (">=1.0.0 <2.0.0", "2.0.0", False),
        (">=1.0.0 <2.0.0", "0.9.0", False),
        (">=1.0.0 <2.0.0", "1.5.0-beta", True),
        # OR clauses (||)
        (">=1.0.0 <2.0.0 || >=3.0.0", "1.5.0", True),
        (">=1.0.0 <2.0.0 || >=3.0.0", "3.0.0", True),
        (">=1.0.0 <2.0.0 || >=3.0.0", "2.5.0", False),
        # Caret (^) ranges: ^1.2.3 means >=1.2.3 <2.0.0
        ("^1.2.3", "1.2.3", True),
        ("^1.2.3", "1.9.9", True),
        ("^1.2.3", "1.2.2", False),
        ("^1.2.3", "2.0.0", False),
        ("^1.2.3", "1.5.0-alpha", True),
        ("^1.2.3", "1.2.3-alpha", False),
        ("^1.2.3", "2.0.0-alpha", False),
        # Caret with prerelease target: ^1.2.3-beta means >=1.2.3-beta <2.0.0-0
        ("^1.2.3-beta", "1.2.3-alpha", False),
        ("^1.2.3-beta", "1.2.3-beta", True),
        ("^1.2.3-beta", "1.2.3-rc.1", True),
        ("^1.2.3-beta", "1.2.3", True),
        ("^1.2.3-beta", "1.9.9", True),
        ("^1.2.3-beta", "2.0.0", False),
        # Caret with 0.x: ^0.2.3 means >=0.2.3 <0.3.0-0 (minor is locked)
        ("^0.2.3", "0.2.3", True),
        ("^0.2.3", "0.2.9", True),
        ("^0.2.3", "0.2.3-alpha", False),
        ("^0.2.3", "0.2.4-alpha", True),
        ("^0.2.3", "0.3.0", False),
        ("^0.2.3", "0.3.0-alpha", False),
        # Caret with 0.0.x: ^0.0.3 means >=0.0.3 <0.0.4-0 (patch is locked)
        ("^0.0.3", "0.0.3", True),
        ("^0.0.3", "0.0.3-alpha", False),
        ("^0.0.3", "0.0.4", False),
        ("^0.0.3", "0.0.4-alpha", False),
        # Caret with 0.0.x and prerelease: ^0.0.3-beta means >=0.0.3-beta <0.0.4-0
        ("^0.0.3-beta", "0.0.3-alpha", False),
        ("^0.0.3-beta", "0.0.3-beta", True),
        ("^0.0.3-beta", "0.0.3-rc.1", True),
        ("^0.0.3-beta", "0.0.3", True),
        ("^0.0.3-beta", "0.0.4", False),
        # Hyphen ranges: 1.0.0 - 2.0.0 means >=1.0.0 <=2.0.0
        ("1.0.0 - 2.0.0", "1.5.0", True),
        ("1.0.0 - 2.0.0", "1.0.0", True),
        ("1.0.0 - 2.0.0", "2.0.0", True),
        ("1.0.0 - 2.0.0", "2.0.1", False),
        ("1.0.0 - 2.0.0", "0.9.9", False),
        ("1.0.0 - 2.0.0", "1.0.0-alpha", False),
        ("1.0.0 - 2.0.0", "1.0.1-alpha", True),
        ("1.0.0 - 2.0.0", "2.0.0-rc.1", True),
        ("1.0.0 - 2.0.0", "2.0.1-alpha", False),
        # Hyphen with prerelease lower bound
        ("1.0.0-beta - 2.0.0", "1.0.0-alpha", False),
        ("1.0.0-beta - 2.0.0", "1.0.0-beta", True),
        ("1.0.0-beta - 2.0.0", "1.0.0-rc.1", True),
        ("1.0.0-beta - 2.0.0", "1.0.0", True),
        # Hyphen with prerelease upper bound
        ("1.0.0 - 2.0.0-rc.1", "2.0.0-alpha", True),
        ("1.0.0 - 2.0.0-rc.1", "2.0.0-rc.1", True),
        ("1.0.0 - 2.0.0-rc.1", "2.0.0-rc.2", False),
        ("1.0.0 - 2.0.0-rc.1", "2.0.0", False),
        ("1.0.0 - 2.0.0-rc.1", "1.9.9", True),
        # Hyphen with prerelease on both bounds
        ("1.0.0-alpha - 2.0.0-beta", "1.0.0-alpha", True),
        ("1.0.0-alpha - 2.0.0-beta", "1.0.0", True),
        ("1.0.0-alpha - 2.0.0-beta", "2.0.0-alpha", True),
        ("1.0.0-alpha - 2.0.0-beta", "2.0.0-beta", True),
        ("1.0.0-alpha - 2.0.0-beta", "2.0.0-rc.1", False),
        ("1.0.0-alpha - 2.0.0-beta", "2.0.0", False),
        ("1.0.0-alpha - 2.0.0-beta", "0.9.9", False),
    ],
)
def test_semver_ranges(spec: str, version: str, *, expected: bool) -> None:
    result = Version(version) in CustomSpec(spec)
    assert result == expected, f"Version('{version}') in CustomSpec('{spec}') = {result}, expected {expected}"
