"""Every OMADA_* variable the code reads is documented."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "open_omada_device_agent"
# Read through a prefix (OMADA_CAP_<name>); each switch is listed on its own.
PREFIXES = {"OMADA_CAP_"}
# Left out of .env.example on purpose: state-file paths the agent picks itself,
# an old variable that is now ignored, and a lab-only switch. The reference
# (docs/configuration.md) covers them.
NOT_IN_ENV_EXAMPLE = {
    "OMADA_CONTROLLER_HOST",
    "OMADA_DEVICE_ACCOUNT_FILE",
    "OMADA_DEVICE_MAC_FILE",
    "OMADA_LAB_ACK_CONTROL_PLANE_CONFIG",
    "OMADA_ROAMING_STATE_FILE",
}


def _code_vars() -> set[str]:
    found: set[str] = set()
    for path in SRC.rglob("*.py"):
        found |= set(re.findall(r"""["'](OMADA_[A-Z0-9_]+)["']""", path.read_text()))
    return found - PREFIXES


def _names(path: Path) -> set[str]:
    return set(re.findall(r"OMADA_[A-Z0-9_]+", path.read_text()))


def test_every_variable_is_in_the_configuration_reference():
    missing = _code_vars() - _names(ROOT / "docs" / "configuration.md")
    assert not missing, f"add these to docs/configuration.md: {sorted(missing)}"


def test_every_variable_is_in_env_example():
    missing = _code_vars() - NOT_IN_ENV_EXAMPLE - _names(ROOT / ".env.example")
    assert not missing, f"add these to .env.example: {sorted(missing)}"


def test_the_reference_names_no_variable_the_code_does_not_read():
    documented = {name for name in _names(ROOT / "docs" / "configuration.md") if not name.endswith("_")}
    caps = {name for name in documented if name.startswith("OMADA_CAP_")}
    stale = documented - caps - _code_vars()
    assert not stale, f"docs/configuration.md names unknown variables: {sorted(stale)}"
