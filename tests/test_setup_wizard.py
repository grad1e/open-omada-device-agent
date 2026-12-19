"""Tests for scripts/setup-openwrt.sh, run with fake ssh, nc and deploy."""

import os
import shutil
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WIZARD = ROOT / "scripts" / "setup-openwrt.sh"
BASH = shutil.which("bash") or "/bin/bash"

JIO_DETECT = """RELEASE=25.12.6
BOARD=jiorouter,ax6000-jidu6101
MODEL=JioRouter AX6000 JIDU6101
HOSTNAME=OpenWrt
LAN_PROTO=static
LAN_IP=192.168.1.1
BANDS=2g 5g
COUNTRY=
FREE_KB=106000
NO_ROOT_PASSWORD=1
FLASH_MAC=
"""

GENERIC_DETECT = """RELEASE=24.10.4
BOARD=vendor,some-ap
MODEL=Some AP
HOSTNAME=hall-ap
LAN_PROTO=static
LAN_IP=192.0.2.5/24
BANDS=2g 5g 5g
COUNTRY=DE
FREE_KB=90000
"""

FAKE_SSH = """#!/bin/sh
# Records each call; answers the detection script with $FAKE_DETECT.
log="$FAKE_DIR/ssh.log"
last=""
for a in "$@"; do last="$a"; done
echo "ARGS $*" >> "$log"
# The AP got a new host key: SSH refuses it until ssh-keygen -R.
if [ -e "$FAKE_DIR/changed-host" ] && echo "$*" | grep -q "@$(cat "$FAKE_DIR/changed-host") "; then
  echo "@ WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED! @" >&2
  exit 255
fi
# The AP never answers at this address.
if [ -e "$FAKE_DIR/down-host" ] && echo "$*" | grep -q "@$(cat "$FAKE_DIR/down-host") "; then
  echo "ssh: connect to host: Connection refused" >&2
  exit 255
fi
# No key login yet: a login without the shared connection fails.
case "$*" in
  *ControlPath=none*) [ -e "$FAKE_DIR/no-key-login" ] && exit 255 ;;
esac
case "$last" in
  *authorized_keys*)
    cat > "$FAKE_DIR/copied-key"
    exit 0 ;;
  *omada-device-account*)
    # Whether the agent saved the site Device Account.
    [ -e "$FAKE_DIR/account-saved" ] || exit 2 ;;
  "sh -s"*)
    body=$(cat)
    case "$body" in
      *openwrt_release*) cat "$FAKE_DIR/detect" ;;
      *"iw reg get"*)
        printf '%s\\n' "$body" > "$FAKE_DIR/radios-script"
        [ -e "$FAKE_DIR/iw-list" ] && cat "$FAKE_DIR/iw-list" ;;
      *jsonfilter*)
        # One answer per call from $FAKE_DIR/check; the last one repeats.
        head -n 1 "$FAKE_DIR/check"
        [ "$(wc -l < "$FAKE_DIR/check")" -gt 1 ] && sed -i.bak 1d "$FAKE_DIR/check"
        ;;
      *) printf '%s\\n' "$body" >> "$FAKE_DIR/remote-commands" ;;
    esac ;;
esac
exit 0
"""

FAKE_DEPLOY = """#!/bin/sh
echo "$*" >> "$FAKE_DIR/deploy.log"
cp "$4" "$FAKE_DIR/env-at-deploy-$(wc -l < "$FAKE_DIR/deploy.log" | tr -d ' ')"
exit 0
"""


def _exe(path: Path, text: str) -> None:
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


@pytest.fixture
def fake(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _exe(bin_dir / "ssh", FAKE_SSH)
    _exe(bin_dir / "nc", "#!/bin/sh\nexit 0\n")
    _exe(bin_dir / "sleep", "#!/bin/sh\nexit 0\n")
    # Your SSH agent: its keys come from $FAKE_DIR/agent-keys, if there is one.
    _exe(bin_dir / "ssh-add", '#!/bin/sh\n[ -s "$FAKE_DIR/agent-keys" ] && exec cat "$FAKE_DIR/agent-keys"\n'
                              'echo "The agent has no identities."\nexit 1\n')
    _exe(bin_dir / "ssh-keygen", '#!/bin/sh\necho "$*" >> "$FAKE_DIR/ssh-keygen.log"\nrm -f "$FAKE_DIR/changed-host"\n')
    _exe(tmp_path / "deploy.sh", FAKE_DEPLOY)
    return tmp_path


@pytest.fixture(autouse=True)
def _log_dir(tmp_path, monkeypatch):
    """Keep each test's wizard log out of the repository."""
    monkeypatch.setenv("SETUP_LOG_DIR", str(tmp_path / "logs"))


def run_wizard(fake: Path, detect: str, answers: list[str], check: str = "ok\n", account_saved: bool = False):
    (fake / "detect").write_text(detect)
    (fake / "check").write_text(check)
    if account_saved:
        (fake / "account-saved").write_text("")
    env = dict(os.environ)
    env.update(
        # The wizard runs python3 for the model line: use the tests' own
        # Python, since macOS's python3 is too old (3.9).
        PATH=f"{fake / 'bin'}:{Path(sys.executable).parent}:{env['PATH']}",
        FAKE_DIR=str(fake),
        DEPLOY_SCRIPT=str(fake / "deploy.sh"),
        HOME=str(fake),
    )
    return subprocess.run(
        [BASH, str(WIZARD), "--env", str(fake / ".env.ap")],
        input="\n".join(answers) + "\n",
        capture_output=True,
        text=True,
        env=env,
        cwd=fake,
        timeout=30,
    )


def bash_fn(snippet: str) -> str:
    result = subprocess.run(
        [BASH, "-c", f'source "{WIZARD}"; {snippet}'],
        capture_output=True, text=True, check=True,
    )
    return result.stdout.strip()


def env_of(path: Path) -> dict[str, str]:
    out = {}
    for line in path.read_text().splitlines():
        if line and not line.startswith("#"):
            key, _, value = line.partition("=")
            out[key] = value
    return out


def test_wizard_parses_with_bash_and_the_macos_bash():
    subprocess.run([BASH, "-n", str(WIZARD)], check=True)
    if Path("/bin/bash").exists():
        subprocess.run(["/bin/bash", "-n", str(WIZARD)], check=True)


def test_wizard_is_executable_and_has_help():
    assert os.access(WIZARD, os.X_OK)
    out = subprocess.run([str(WIZARD), "--help"], capture_output=True, text=True, check=True)
    assert "Usage: scripts/setup-openwrt.sh" in out.stdout


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("02:AA:BB:CC:DD:01", "02:aa:bb:cc:dd:01"),
        ("02-aa-bb-cc-dd-01", "02:aa:bb:cc:dd:01"),
        ("02aabbccdd01", "02:aa:bb:cc:dd:01"),
        ("02:aa:bb:cc:dd", ""),
        ("zz:aa:bb:cc:dd:01", ""),
    ],
)
def test_normalize_mac(raw, expected):
    assert bash_fn(f"normalize_mac '{raw}'") == expected


@pytest.mark.parametrize(
    ("bands", "expected"),
    [("2g 5g ", "2g,5g"), ("2g 5g 5g", "2g,5g,5g2"), ("2g 5g 6g", "2g,5g,6g"), ("", "2g")],
)
def test_radio_bands(bands, expected):
    assert bash_fn(f"radio_bands '{bands}'") == expected


@pytest.mark.parametrize(
    ("value", "valid"),
    [("192.0.2.2", True), ("192.0.2.0", True), ("300.1.1.1", False), ("192.0.2", False),
     ("192.0.2.2.", False), ("abc", False), ("192.0.2.02", False)],
)
def test_valid_ipv4(value, valid):
    assert bash_fn(f"valid_ipv4 '{value}' >/dev/null && echo yes || echo no") == ("yes" if valid else "no")


def test_jio_fresh_install_end_to_end(fake):
    result = run_wizard(fake, JIO_DETECT, [
        "300.1.1.1",      # bad AP address, asked again
        "",               # AP address: 192.168.1.1
        "zz",             # bad label MAC, asked again
        "02-AA-BB-CC-DD-01",
        "",               # also pin br-lan: yes
        "",               # country: IN
        "",               # factory state: yes
        "",               # save and install: yes
    ])
    assert result.returncode == 0, result.stdout + result.stderr
    assert "That's not a MAC address" in result.stdout
    assert "Each part of an IPv4 address is 0 to 255" in result.stdout
    # No network questions: the AP goes to DHCP like an EAP.
    assert "Fixed address" not in result.stdout
    assert not (fake / "remote-commands").exists()

    log = (fake / "ssh.log").read_text()
    assert " passwd" in log
    assert "uci set network.@device[0].macaddr='02:aa:bb:cc:dd:01'" in log
    assert "reboot" not in log  # the factory reset reboots

    deploys = (fake / "deploy.log").read_text().splitlines()
    assert deploys == [f"--host root@192.168.1.1 --env {fake / '.env.ap'} --factory-reset"]

    first = env_of(fake / "env-at-deploy-1")
    assert "OMADA_CONTROLLER_HOST" not in first  # found by broadcast
    assert first["OMADA_DEVICE_PASSWORD"] == "admin"
    assert first["OMADA_DEVICE_MODEL"] == "EAP683 UR"
    assert first["OMADA_DEVICE_MAC"] == "02:aa:bb:cc:dd:01"
    assert first["OMADA_RADIO_BANDS"] == "2g,5g"
    assert first["OMADA_WIFI_COUNTRY"] == "IN"
    assert "OMADA_DEVICE_NAME" not in first
    # The agent finds the status LED itself, so setup writes no LED lines.
    assert "OMADA_LED_BRIGHTNESS_PATH" not in first

    assert "Plug one of the AP's LAN ports into your network" in result.stdout
    assert "named by its MAC address" in result.stdout
    assert "nothing else to set" in result.stdout
    assert "Device Account password" not in result.stdout
    assert "Command failed" not in result.stdout
    assert stat.S_IMODE((fake / ".env.ap").stat().st_mode) == 0o600


def test_generic_ap_kept_address_and_adopt_later(fake):
    result = run_wizard(fake, GENERIC_DETECT, [
        "192.0.2.5",      # AP address
        "",               # country: DE
        "n",              # keep its address and Wi-Fi
        "",               # save and install
        "n",              # don't wait for Connected
    ])
    assert result.returncode == 0, result.stdout + result.stderr
    assert not (fake / "remote-commands").exists()
    assert "passwd" not in (fake / "ssh.log").read_text()
    deploys = (fake / "deploy.log").read_text().splitlines()
    assert deploys == [f"--host root@192.0.2.5 --env {fake / '.env.ap'}"]
    env = env_of(fake / ".env.ap")
    assert env["OMADA_DEVICE_MODEL"] == "auto"
    assert env["OMADA_RADIO_BANDS"] == "2g,5g,5g2"
    assert env["OMADA_WIFI_COUNTRY"] == "DE"
    assert "OMADA_DEVICE_MAC" not in env
    assert "OMADA_LED_BRIGHTNESS_PATH" not in env
    assert "nothing else to set" in result.stdout  # adopting later needs nothing more
    assert "OMADA_DEVICE_PASSWORD" not in result.stdout


def test_declining_the_install_changes_nothing(fake):
    result = run_wizard(fake, JIO_DETECT.replace("FLASH_MAC=\n", "FLASH_MAC=02:aa:bb:cc:dd:01\n"), [
        "", "", "", "n",   # address, country, factory yes, then no install
    ])
    assert result.returncode == 1
    assert not (fake / "deploy.log").exists()
    assert "macaddr" not in (fake / "ssh.log").read_text()


def test_not_openwrt_stops(fake):
    result = run_wizard(fake, "NOT_OPENWRT=1\n", [""])
    assert result.returncode == 1
    assert "not running OpenWrt" in result.stderr
    assert not (fake / "deploy.log").exists()


def test_wrong_username_is_fixed_and_rejection_asks_again(fake):
    # --device-account, for an AP adopted with an older agent.
    (fake / ".env.ap").write_text("OMADA_CONTROLLER_HOST=192.0.2.10\nOMADA_DEVICE_PASSWORD=admin\n")
    (fake / "check").write_text("rejected\nok\n")
    answers = [
        "192.0.2.5",         # AP address
        "typo-user", "n",    # wrong username, not confirmed
        "siteadmin", "",     # right username
        "wrong", "wrong",    # password the controller rejects
        "",                  # type them again: yes
        "siteadmin", "",
        "right", "right",
    ]
    env = dict(os.environ)
    env.update(PATH=f"{fake / 'bin'}:{env['PATH']}", FAKE_DIR=str(fake),
               DEPLOY_SCRIPT=str(fake / "deploy.sh"))
    result = subprocess.run(
        [BASH, str(WIZARD), "--env", str(fake / ".env.ap"), "--device-account"],
        input="\n".join(answers) + "\n",
        capture_output=True, text=True, env=env, cwd=fake, timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "The controller rejected this username or password." in result.stderr
    assert "The controller accepted the Device Account" in result.stdout
    deploys = (fake / "deploy.log").read_text().splitlines()
    assert len(deploys) == 2
    assert all(d.endswith("--no-packages") for d in deploys)
    env = env_of(fake / ".env.ap")
    assert env["OMADA_DEVICE_USERNAME"] == "siteadmin"
    assert env["OMADA_DEVICE_PASSWORD"] == "right"
    assert "logger -t open_omada_setup setup-" in (fake / "ssh.log").read_text()


def test_deploy_hides_the_first_start_ubus_error():
    text = (ROOT / "scripts" / "deploy-openwrt.sh").read_text()
    assert 'grep -v "ubus call service delete"' in text


def test_device_account_mode_only_changes_the_account_lines(fake):
    (fake / ".env.ap").write_text(
        "OMADA_CONTROLLER_HOST=192.0.2.10\n"
        "OMADA_DEVICE_USERNAME=typo-user\n"
        "OMADA_DEVICE_PASSWORD=admin\n"
        "OMADA_WIFI_COUNTRY=IN\n"
    )
    (fake / "check").write_text("ok\n")
    env = dict(os.environ)
    env.update(PATH=f"{fake / 'bin'}:{env['PATH']}", FAKE_DIR=str(fake),
               DEPLOY_SCRIPT=str(fake / "deploy.sh"))
    result = subprocess.run(
        [BASH, str(WIZARD), "--env", str(fake / ".env.ap"), "--device-account"],
        input="192.0.2.5\nsiteadmin\n\npw1\npw1\n",
        capture_output=True, text=True, env=env, cwd=fake, timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "The controller accepted the Device Account" in result.stdout
    assert (fake / ".env.ap").read_text() == (
        "OMADA_CONTROLLER_HOST=192.0.2.10\n"
        "OMADA_DEVICE_USERNAME=siteadmin\n"
        "OMADA_DEVICE_PASSWORD=pw1\n"
        "OMADA_WIFI_COUNTRY=IN\n"
    )
    assert (fake / "deploy.log").read_text().strip().endswith("--no-packages")


CHECK_LOG = """\
Nov 28 22:02:31 daemon.err open-omada-agent[5314]: open_omada.adoption INFO RX/TCP INFORM_RESPONSE
Nov 28 22:02:32 user.notice open_omada_setup: setup-1-2-1
Nov 28 22:02:33 daemon.err open-omada-agent[5314]: open_omada.discovery WARNING Managed state found
Nov 28 22:02:33 daemon.err open-omada-agent[5314]: open_omada.discovery ERROR Device Account authentication rejected
{new}
"""


@pytest.mark.parametrize(
    ("new_lines", "pid", "expected"),
    [
        # The stopped agent (5314) was rejected; the new one (7153) is accepted.
        ("Nov 28 22:02:40 daemon.err open-omada-agent[7153]: x INFO RX/TCP INFORM_RESPONSE", "7153", "ok"),
        ("Nov 28 22:02:40 daemon.err open-omada-agent[7153]: x ERROR Device Account authentication rejected",
         "7153", "rejected"),
        # The new agent hasn't said anything yet: old lines must not answer.
        ("", "7153", "unknown"),
        # An INFORM_RESPONSE from before the mark doesn't count.
        ("", "5314", "rejected"),
        ("Nov 28 22:02:40 daemon.err open-omada-agent[7153]: x INFO RX/TCP INFORM_RESPONSE", "", "unknown"),
    ],
)
def test_check_script_reads_only_the_new_agent_after_the_mark(tmp_path, new_lines, pid, expected):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (tmp_path / "log").write_text(CHECK_LOG.format(new=new_lines))
    _exe(bin_dir / "logread", f"#!/bin/sh\ncat '{tmp_path / 'log'}'\n")
    _exe(bin_dir / "ubus", "#!/bin/sh\necho '{}'\n")
    _exe(bin_dir / "jsonfilter", f"#!/bin/sh\n[ -n '{pid}' ] && echo '{pid}'\nexit 0\n")
    script = bash_fn('printf "%s" "$CHECK_SCRIPT"')
    env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}")
    out = subprocess.run(["sh", "-c", script, "sh", "setup-1-2-1"],
                         capture_output=True, text=True, env=env, check=True)
    assert out.stdout.strip() == expected


def test_wizard_warns_when_the_account_was_not_saved(fake):
    result = run_wizard(fake, GENERIC_DETECT, [
        "192.0.2.5", "", "n", "",  # address, country, keep it, install
        "",                  # wait for Connected
        "",                  # Enter once Connected
    ])
    assert result.returncode == 0, result.stdout + result.stderr
    assert "has not saved the site Device Account" in result.stdout + result.stderr
    assert "--device-account" in result.stdout + result.stderr


# --- first install on a reset AP --------------------------------------------

JIO_WITH_FLASH_MAC = JIO_DETECT.replace("FLASH_MAC=\n", "FLASH_MAC=02:aa:bb:cc:dd:00\n")
TO_THE_END = ["", "", "", ""]              # address, country, factory state, install


def test_flash_mac_message_does_not_show_a_mac(fake):
    result = run_wizard(fake, JIO_WITH_FLASH_MAC, TO_THE_END)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "keeps its MAC address in flash" in result.stdout
    assert "02:AA:BB:CC:DD:00" not in result.stdout


def test_changed_host_key_at_the_first_connect_is_offered_for_removal(fake):
    (fake / "changed-host").write_text("192.0.2.5")
    result = run_wizard(fake, GENERIC_DETECT, ["192.0.2.5", ""] + ["", "", "", "n"])
    assert result.returncode == 0, result.stdout + result.stderr
    assert (fake / "ssh-keygen.log").read_text().strip() == "-R 192.0.2.5"


def test_ssh_key_is_copied_when_the_ap_has_none(fake):
    (fake / ".ssh").mkdir()
    (fake / ".ssh" / "id_ed25519.pub").write_text("ssh-ed25519 AAAAtestkey test@example\n")
    (fake / "no-key-login").write_text("")
    result = run_wizard(fake, GENERIC_DETECT, ["192.0.2.5", ""] + ["", "", "", "n"])
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Copied your SSH key to the AP" in result.stdout
    assert (fake / "copied-key").read_text() == "ssh-ed25519 AAAAtestkey test@example\n"
    # The key goes over stdin, not in the command line.
    assert "AAAAtestkey" not in (fake / "ssh.log").read_text()


def test_ssh_key_is_not_offered_when_it_already_works(fake):
    (fake / ".ssh").mkdir()
    (fake / ".ssh" / "id_ed25519.pub").write_text("ssh-ed25519 AAAAtestkey test@example\n")
    result = run_wizard(fake, GENERIC_DETECT, ["192.0.2.5"] + ["", "", "", "n"])
    assert result.returncode == 0, result.stdout + result.stderr
    assert "already accepts your SSH key" in result.stdout
    assert not (fake / "copied-key").exists()


def test_no_ssh_key_says_how_to_make_one(fake):
    (fake / "no-key-login").write_text("")
    result = run_wizard(fake, GENERIC_DETECT, ["192.0.2.5"] + ["", "", "", "n"])
    assert result.returncode == 0, result.stdout + result.stderr
    assert "ssh-keygen -t ed25519" in result.stdout


def test_ssh_key_from_the_agent_when_there_is_no_key_file(fake):
    (fake / "agent-keys").write_text(
        "ssh-ed25519 AAAAagentkey1 first@manager\nssh-ed25519 AAAAagentkey2 second@manager\n"
    )
    (fake / "no-key-login").write_text("")
    result = run_wizard(fake, GENERIC_DETECT, ["192.0.2.5", ""] + ["", "", "", "n"])
    assert result.returncode == 0, result.stdout + result.stderr
    # Two keys: the wizard asks which one, and Enter takes the first.
    assert "Which SSH key should the AP accept" in result.stdout
    assert "1) first@manager (ssh-ed25519, from your SSH agent)" in result.stdout
    assert "2) second@manager (ssh-ed25519, from your SSH agent)" in result.stdout
    assert "3) Don't copy a key" in result.stdout
    assert (fake / "copied-key").read_text() == "ssh-ed25519 AAAAagentkey1 first@manager\n"
    assert "AAAAagentkey" not in (fake / "ssh.log").read_text()


def test_one_key_is_offered_with_a_yes_no_question(fake):
    (fake / "agent-keys").write_text("ssh-ed25519 AAAAagentkey1\n")
    (fake / "no-key-login").write_text("")
    result = run_wizard(fake, GENERIC_DETECT, ["192.0.2.5", ""] + ["", "", "", "n"])
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Copy your SSH key, no comment (ssh-ed25519, from your SSH agent), to the AP" in result.stdout
    assert "Which SSH key" not in result.stdout
    assert (fake / "copied-key").read_text() == "ssh-ed25519 AAAAagentkey1\n"


def test_picker_copies_the_chosen_key(fake):
    (fake / ".ssh").mkdir()
    (fake / ".ssh" / "id_ed25519.pub").write_text("ssh-ed25519 AAAAfilekey me@laptop\n")
    (fake / ".ssh" / "work.pub").write_text("ssh-rsa AAAAworkkey me@work\n")
    (fake / "agent-keys").write_text("ssh-ed25519 AAAAagentkey1 first@manager\n")
    (fake / "no-key-login").write_text("")
    result = run_wizard(fake, GENERIC_DETECT, ["192.0.2.5", "3"] + ["", "", "", "n"])
    assert result.returncode == 0, result.stdout + result.stderr
    assert "1) me@laptop (ssh-ed25519, from ~/.ssh/id_ed25519.pub)" in result.stdout
    assert "2) me@work (ssh-rsa, from ~/.ssh/work.pub)" in result.stdout
    assert (fake / "copied-key").read_text() == "ssh-ed25519 AAAAagentkey1 first@manager\n"


def test_picker_can_copy_no_key(fake):
    (fake / "agent-keys").write_text("ssh-ed25519 AAAAagentkey1 a@x\nssh-ed25519 AAAAagentkey2 b@x\n")
    (fake / "no-key-login").write_text("")
    result = run_wizard(fake, GENERIC_DETECT, ["192.0.2.5", "3"] + ["", "", "", "n"])
    assert result.returncode == 0, result.stdout + result.stderr
    assert not (fake / "copied-key").exists()


def test_a_certificate_file_is_not_offered(fake):
    (fake / ".ssh").mkdir()
    (fake / ".ssh" / "id_ecdsa.pub").write_text("ecdsa-sha2-nistp256 AAAAecdsakey me@laptop\n")
    (fake / ".ssh" / "id_ecdsa-cert.pub").write_text("ecdsa-sha2-nistp256-cert-v01@openssh.com AAAAcert me@laptop\n")
    (fake / "no-key-login").write_text("")
    result = run_wizard(fake, GENERIC_DETECT, ["192.0.2.5", ""] + ["", "", "", "n"])
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Which SSH key" not in result.stdout
    assert (fake / "copied-key").read_text() == "ecdsa-sha2-nistp256 AAAAecdsakey me@laptop\n"


def test_a_key_in_a_file_and_the_agent_is_listed_once(fake):
    (fake / ".ssh").mkdir()
    (fake / ".ssh" / "id_ed25519.pub").write_text("ssh-ed25519 AAAAsamekey me@laptop\n")
    (fake / "agent-keys").write_text("ssh-ed25519 AAAAsamekey me@laptop\n")
    (fake / "no-key-login").write_text("")
    result = run_wizard(fake, GENERIC_DETECT, ["192.0.2.5", ""] + ["", "", "", "n"])
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Which SSH key" not in result.stdout
    assert "from ~/.ssh/id_ed25519.pub" in result.stdout


def test_key_file_comes_before_the_agent(fake):
    (fake / ".ssh").mkdir()
    (fake / ".ssh" / "id_ed25519.pub").write_text("ssh-ed25519 AAAAfilekey me@laptop\n")
    (fake / "agent-keys").write_text("ssh-ed25519 AAAAagentkey1 first@manager\n")
    (fake / "no-key-login").write_text("")
    result = run_wizard(fake, GENERIC_DETECT, ["192.0.2.5", ""] + ["", "", "", "n"])
    assert result.returncode == 0, result.stdout + result.stderr
    assert (fake / "copied-key").read_text() == "ssh-ed25519 AAAAfilekey me@laptop\n"


def test_agent_output_that_is_not_a_key_is_ignored(fake):
    (fake / "agent-keys").write_text("Could not open a connection to your authentication agent.\n")
    (fake / "no-key-login").write_text("")
    result = run_wizard(fake, GENERIC_DETECT, ["192.0.2.5"] + ["", "", "", "n"])
    assert result.returncode == 0, result.stdout + result.stderr
    assert "ssh-keygen -t ed25519" in result.stdout
    assert not (fake / "copied-key").exists()


@pytest.mark.parametrize(
    ("line", "valid"),
    [
        ("ssh-ed25519 AAAAkey user@host", True),
        ("ssh-ed25519 AAAAkey", True),
        ("ecdsa-sha2-nistp256 AAAAkey", True),
        ("sk-ssh-ed25519@openssh.com AAAAkey", True),
        ("ssh-ed25519", False),
        ("ecdsa-sha2-nistp256-cert-v01@openssh.com AAAAcert", False),
        ("sk-ecdsa-sha2-nistp256-cert-v01@openssh.com AAAAcert", False),
        ("ssh-ed25519-cert-v01@openssh.com AAAAcert", False),
        ("The agent has no identities.", False),
        ("", False),
    ],
)
def test_valid_public_key(line, valid):
    assert bash_fn(f"valid_public_key '{line}' && echo yes || echo no") == ("yes" if valid else "no")


JIO_ANSWERS = ["", "02-AA-BB-CC-DD-01", "", "", "", ""]


def _only_log(fake: Path) -> Path:
    logs = list((fake / "logs").glob("setup-*.log"))
    assert len(logs) == 1, logs
    return logs[0]


def test_each_run_is_saved_to_a_log_file(fake):
    (fake / "deploy.sh").write_text(FAKE_DEPLOY.replace("exit 0", 'echo "Installing OpenWrt packages"\nexit 0'))
    result = run_wizard(fake, JIO_DETECT, JIO_ANSWERS)
    assert result.returncode == 0, result.stdout + result.stderr
    log_file = _only_log(fake)
    assert stat.S_IMODE(log_file.stat().st_mode) == 0o600
    text = log_file.read_text()
    assert "Step 1 of 6: Connect to the access point" in text
    assert "Installing OpenWrt packages" in text  # deploy-openwrt.sh output
    assert "02-AA-BB-CC-DD-01" in text            # a typed answer
    assert "\033[" not in text                    # no colour codes
    assert "Saving a log of this run to" in result.stdout
    assert f"Log of this run: {log_file}" in result.stdout


def test_errors_go_to_the_log_and_still_to_stderr(fake):
    result = run_wizard(fake, "NOT_OPENWRT=1\n", [""])
    assert result.returncode == 1
    assert "not running OpenWrt" in result.stderr
    assert "not running OpenWrt" in _only_log(fake).read_text()


def test_hidden_passwords_are_not_in_the_log(fake):
    (fake / ".env.ap").write_text("OMADA_DEVICE_USERNAME=admin\nOMADA_DEVICE_PASSWORD=admin\n")
    (fake / "account-saved").write_text("")
    (fake / "check").write_text("ok\n")
    env = dict(os.environ)
    env.update(PATH=f"{fake / 'bin'}:{env['PATH']}", FAKE_DIR=str(fake),
               DEPLOY_SCRIPT=str(fake / "deploy.sh"))
    result = subprocess.run(
        [BASH, str(WIZARD), "--env", str(fake / ".env.ap"), "--device-account"],
        input="192.0.2.5\nsiteadmin\n\nS3cretPass9\nS3cretPass9\n",
        capture_output=True, text=True, env=env, cwd=fake, timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    text = _only_log(fake).read_text()
    assert "siteadmin" in text
    assert "S3cretPass9" not in text


def test_no_log_writes_no_file(fake):
    (fake / "detect").write_text("NOT_OPENWRT=1\n")
    env = dict(os.environ)
    env.update(PATH=f"{fake / 'bin'}:{env['PATH']}", FAKE_DIR=str(fake),
               DEPLOY_SCRIPT=str(fake / "deploy.sh"))
    result = subprocess.run(
        [BASH, str(WIZARD), "--env", str(fake / ".env.ap"), "--no-log"],
        input="\n", capture_output=True, text=True, env=env, cwd=fake, timeout=30,
    )
    assert result.returncode == 1
    assert not (fake / "logs").exists()
    assert "Log of this run" not in result.stdout


def test_an_unwritable_log_folder_does_not_stop_the_wizard(fake, monkeypatch):
    (fake / "blocked").write_text("a file, not a folder")
    monkeypatch.setenv("SETUP_LOG_DIR", str(fake / "blocked" / "logs"))
    result = run_wizard(fake, JIO_DETECT, JIO_ANSWERS)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Can't write a log" in result.stdout


def test_ctrl_c_still_shows_where_the_log_is(fake):
    (fake / "detect").write_text(JIO_DETECT)
    env = dict(os.environ)
    env.update(PATH=f"{fake / 'bin'}:{env['PATH']}", FAKE_DIR=str(fake),
               DEPLOY_SCRIPT=str(fake / "deploy.sh"), HOME=str(fake))
    proc = subprocess.Popen(
        [BASH, str(WIZARD), "--env", str(fake / ".env.ap")],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, env=env, cwd=fake, start_new_session=True,
    )
    # Wait until the wizard asks its first question, then press Ctrl+C.
    log_dir = fake / "logs"
    for _ in range(100):
        logs = list(log_dir.glob("setup-*.log")) if log_dir.exists() else []
        if logs and "Address of the AP" in logs[0].read_text():
            break
        time.sleep(0.05)
    os.killpg(proc.pid, signal.SIGINT)
    out, _ = proc.communicate(timeout=30)
    assert "Log of this run:" in out


GENERIC_ANSWERS = ["192.0.2.5", "", "n", "", "n"]
IW_LIST = Path(__file__).parent / "fixtures" / "iw_list_jio_6101_ax3000.txt"


def _model_line(out: str) -> str:
    return next(line for line in out.splitlines() if "Shown as model" in line)


def test_check_step_shows_the_model_the_agent_will_report(fake):
    shutil.copy(IW_LIST, fake / "iw-list")
    result = run_wizard(fake, GENERIC_DETECT, GENERIC_ANSWERS)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _model_line(result.stdout).split("Shown as model")[1].strip() == "EAP683 UR"
    # The power limits depend on the country, so the AP looks under DE.
    assert "C='DE'" in (fake / "radios-script").read_text()
    # The agent still picks it at start, so the .env keeps auto.
    assert "OMADA_DEVICE_MODEL=auto" in (fake / "env-at-deploy-1").read_text()


def test_check_step_falls_back_when_the_radios_cannot_be_read(fake):
    result = run_wizard(fake, GENERIC_DETECT, GENERIC_ANSWERS)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "auto (the closest Omada model to its radios; the install shows which)" in _model_line(result.stdout)
