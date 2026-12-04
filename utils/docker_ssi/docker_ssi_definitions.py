LINUX_AMD64 = "linux/amd64"
LINUX_ARM64 = "linux/arm64"


class RuntimeInstallableVersion:
    """Encapsulates information of the version of the language that can be installed automatically"""

    def __init__(self, version_id: str, version: str) -> None:
        self.version_id = version_id
        self.version = version


class JavaRuntimeInstallableVersions:
    """Java runtime versions that can be installed automatically"""

    JAVA_28 = RuntimeInstallableVersion("JAVA_28", "28.0.0.0+ea.26-open")  # Preview
    JAVA_27 = RuntimeInstallableVersion("JAVA_27", "27.0.1.0+9-zulu")
    JAVA_26 = RuntimeInstallableVersion("JAVA_26", "26.0.2.1+1-zulu")
    JAVA_25 = RuntimeInstallableVersion("JAVA_25", "25.0.5.0+8-zulu")
    JAVA_24 = RuntimeInstallableVersion("JAVA_24", "24.0.1-zulu")
    JAVA_21 = RuntimeInstallableVersion("JAVA_21", "21.0.7-zulu")
    JAVA_17 = RuntimeInstallableVersion("JAVA_17", "17.0.15-zulu")
    JAVA_11 = RuntimeInstallableVersion("JAVA_11", "11.0.27-zulu")

    @staticmethod
    def get_all_versions() -> list["RuntimeInstallableVersion"]:
        return [
            JavaRuntimeInstallableVersions.JAVA_28,
            JavaRuntimeInstallableVersions.JAVA_27,
            JavaRuntimeInstallableVersions.JAVA_26,
            JavaRuntimeInstallableVersions.JAVA_25,
            JavaRuntimeInstallableVersions.JAVA_24,
            JavaRuntimeInstallableVersions.JAVA_21,
            JavaRuntimeInstallableVersions.JAVA_17,
            JavaRuntimeInstallableVersions.JAVA_11,
        ]

    @staticmethod
    def get_version_id(version: str) -> str:
        for version_check in JavaRuntimeInstallableVersions.get_all_versions():
            if version_check.version == version:
                return version_check.version_id
        raise ValueError(f"Java version {version} not supported")


class PHPRuntimeInstallableVersions:
    """PHP runtime versions that can be installed automatically"""

    PHP56 = RuntimeInstallableVersion("PHP56", "5.6")  # Not supported (EOL runtime)
    PHP70 = RuntimeInstallableVersion("PHP70", "7.0")
    PHP71 = RuntimeInstallableVersion("PHP71", "7.1")
    PHP72 = RuntimeInstallableVersion("PHP72", "7.2")
    PHP73 = RuntimeInstallableVersion("PHP73", "7.3")
    PHP74 = RuntimeInstallableVersion("PHP74", "7.4")
    PHP80 = RuntimeInstallableVersion("PHP80", "8.0")
    PHP81 = RuntimeInstallableVersion("PHP81", "8.1")
    PHP82 = RuntimeInstallableVersion("PHP82", "8.2")
    PHP83 = RuntimeInstallableVersion("PHP83", "8.3")
    PHP84 = RuntimeInstallableVersion("PHP84", "8.4")
    PHP85 = RuntimeInstallableVersion("PHP85", "8.5")
    PHP86 = RuntimeInstallableVersion("PHP86", "8.6")

    @staticmethod
    def get_all_versions() -> list["RuntimeInstallableVersion"]:
        return [
            PHPRuntimeInstallableVersions.PHP56,
            PHPRuntimeInstallableVersions.PHP70,
            PHPRuntimeInstallableVersions.PHP71,
            PHPRuntimeInstallableVersions.PHP72,
            PHPRuntimeInstallableVersions.PHP73,
            PHPRuntimeInstallableVersions.PHP74,
            PHPRuntimeInstallableVersions.PHP80,
            PHPRuntimeInstallableVersions.PHP81,
            PHPRuntimeInstallableVersions.PHP82,
            PHPRuntimeInstallableVersions.PHP83,
            PHPRuntimeInstallableVersions.PHP84,
            PHPRuntimeInstallableVersions.PHP85,
            PHPRuntimeInstallableVersions.PHP86,
        ]

    @staticmethod
    def get_version_id(version: str) -> str:
        for version_check in PHPRuntimeInstallableVersions.get_all_versions():
            if version_check.version == version:
                return version_check.version_id
        raise ValueError(f"PHP version {version} not supported")


class PythonRuntimeInstallableVersions:
    """Python runtime versions that can be installed automatically"""

    PY36 = RuntimeInstallableVersion("PY36", "3.6.15")  # Not supported (EOL runtime)
    PY37 = RuntimeInstallableVersion("PY37", "3.7.16")
    PY38 = RuntimeInstallableVersion("PY38", "3.8.20")
    PY39 = RuntimeInstallableVersion("PY39", "3.9.20")
    PY310 = RuntimeInstallableVersion("PY310", "3.10.15")
    PY311 = RuntimeInstallableVersion("PY311", "3.11.10")
    PY312 = RuntimeInstallableVersion("PY312", "3.12.7")
    PY313 = RuntimeInstallableVersion("PY313", "3.13.18")
    PY314 = RuntimeInstallableVersion("PY314", "3.14.10")
    PY315 = RuntimeInstallableVersion("PY315", "3.15.2")
    PY316A2 = RuntimeInstallableVersion("PY316A2", "3.16.0a2")  # Not supported (expected_ssi_result: abort)

    @staticmethod
    def get_all_versions() -> list["RuntimeInstallableVersion"]:
        return [
            PythonRuntimeInstallableVersions.PY36,
            PythonRuntimeInstallableVersions.PY37,
            PythonRuntimeInstallableVersions.PY38,
            PythonRuntimeInstallableVersions.PY39,
            PythonRuntimeInstallableVersions.PY310,
            PythonRuntimeInstallableVersions.PY311,
            PythonRuntimeInstallableVersions.PY312,
            PythonRuntimeInstallableVersions.PY313,
            PythonRuntimeInstallableVersions.PY314,
            PythonRuntimeInstallableVersions.PY315,
            PythonRuntimeInstallableVersions.PY316A2,
        ]

    @staticmethod
    def get_version_id(version: str) -> str:
        for version_check in PythonRuntimeInstallableVersions.get_all_versions():
            if version_check.version == version:
                return version_check.version_id
        raise ValueError(f"Python version {version} not supported")


class JSRuntimeInstallableVersions:
    """Node.js runtime versions that can be installed automatically"""

    JS1200 = RuntimeInstallableVersion("JS1200", "12.0")
    JS1222 = RuntimeInstallableVersion("JS1222", "12.22")
    JS1400 = RuntimeInstallableVersion("JS1400", "14.0")
    JS1421 = RuntimeInstallableVersion("JS1421", "14.21")
    JS1600 = RuntimeInstallableVersion("JS1600", "16.0")
    JS1620 = RuntimeInstallableVersion("JS1620", "16.20")
    JS1800 = RuntimeInstallableVersion("JS1800", "18.0")
    JS1820 = RuntimeInstallableVersion("JS1820", "18.20")
    JS2000 = RuntimeInstallableVersion("JS2000", "20.0")
    JS2018 = RuntimeInstallableVersion("JS2018", "20.18")
    JS2200 = RuntimeInstallableVersion("JS2200", "22.0")
    JS2211 = RuntimeInstallableVersion("JS2211", "22.11")
    JS2300 = RuntimeInstallableVersion("JS2300", "23.0")
    JS2303 = RuntimeInstallableVersion("JS2303", "23.3")
    JS2422 = RuntimeInstallableVersion("JS2422", "24.22")
    JS2509 = RuntimeInstallableVersion("JS2509", "25.9")
    JS2613 = RuntimeInstallableVersion("JS2613", "26.13")
    JS2700 = RuntimeInstallableVersion("JS2700", "27.0")  # Not supported (expected_ssi_result: abort)

    @staticmethod
    def get_all_versions() -> list["RuntimeInstallableVersion"]:
        return [
            JSRuntimeInstallableVersions.JS1200,
            JSRuntimeInstallableVersions.JS1222,
            JSRuntimeInstallableVersions.JS1400,
            JSRuntimeInstallableVersions.JS1421,
            JSRuntimeInstallableVersions.JS1600,
            JSRuntimeInstallableVersions.JS1620,
            JSRuntimeInstallableVersions.JS1800,
            JSRuntimeInstallableVersions.JS1820,
            JSRuntimeInstallableVersions.JS2000,
            JSRuntimeInstallableVersions.JS2018,
            JSRuntimeInstallableVersions.JS2200,
            JSRuntimeInstallableVersions.JS2211,
            JSRuntimeInstallableVersions.JS2300,
            JSRuntimeInstallableVersions.JS2303,
            JSRuntimeInstallableVersions.JS2422,
            JSRuntimeInstallableVersions.JS2509,
            JSRuntimeInstallableVersions.JS2613,
            JSRuntimeInstallableVersions.JS2700,
        ]

    @staticmethod
    def get_version_id(version: str) -> str:
        for version_check in JSRuntimeInstallableVersions.get_all_versions():
            if version_check.version == version:
                return version_check.version_id
        raise ValueError(f"Node.js version {version} not supported")


class DotnetRuntimeInstallableVersions:
    """.NET runtime versions that can be installed automatically"""

    DOTNET11 = RuntimeInstallableVersion("DOTNET11", "11.0.100")
    DOTNET10 = RuntimeInstallableVersion("DOTNET10", "10.0.403")
    DOTNET9 = RuntimeInstallableVersion("DOTNET9", "9.0.320")
    DOTNET80 = RuntimeInstallableVersion("DOTNET80", "8.0.404")
    DOTNET70 = RuntimeInstallableVersion("DOTNET70", "7.0.410")
    DOTNET60 = RuntimeInstallableVersion("DOTNET60", "6.0.428")

    @staticmethod
    def get_all_versions() -> list["RuntimeInstallableVersion"]:
        return [
            DotnetRuntimeInstallableVersions.DOTNET11,
            DotnetRuntimeInstallableVersions.DOTNET10,
            DotnetRuntimeInstallableVersions.DOTNET9,
            DotnetRuntimeInstallableVersions.DOTNET80,
            DotnetRuntimeInstallableVersions.DOTNET70,
            DotnetRuntimeInstallableVersions.DOTNET60,
        ]

    @staticmethod
    def get_version_id(version: str) -> str:
        for version_check in DotnetRuntimeInstallableVersions.get_all_versions():
            if version_check.version == version:
                return version_check.version_id
        raise ValueError(f".NET version {version} not supported")


class RubyRuntimeInstallableVersions:
    """Ruby runtime versions that can be installed automatically"""

    RB26 = RuntimeInstallableVersion("RB26", "2.6.10")
    RB27 = RuntimeInstallableVersion("RB27", "2.7.8")
    RB30 = RuntimeInstallableVersion("RB30", "3.0.7")
    RB31 = RuntimeInstallableVersion("RB31", "3.1.7")
    RB32 = RuntimeInstallableVersion("RB32", "3.2.9")
    RB33 = RuntimeInstallableVersion("RB33", "3.3.9")
    RB34 = RuntimeInstallableVersion("RB34", "3.4.7")
    RB40 = RuntimeInstallableVersion("RB40", "4.0.5")

    @staticmethod
    def get_all_versions() -> list["RuntimeInstallableVersion"]:
        return [
            RubyRuntimeInstallableVersions.RB26,
            RubyRuntimeInstallableVersions.RB27,
            RubyRuntimeInstallableVersions.RB30,
            RubyRuntimeInstallableVersions.RB31,
            RubyRuntimeInstallableVersions.RB32,
            RubyRuntimeInstallableVersions.RB33,
            RubyRuntimeInstallableVersions.RB34,
            RubyRuntimeInstallableVersions.RB40,
        ]

    @staticmethod
    def get_version_id(version: str) -> str:
        for version_check in RubyRuntimeInstallableVersions.get_all_versions():
            if version_check.version == version:
                return version_check.version_id
        raise ValueError(f"Ruby version {version} not supported")
