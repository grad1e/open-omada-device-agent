"""A directory in /tmp another user made is not used."""
from open_omada_device_agent.adapters.outbound.openwrt.private_dir import private_dir


def test_a_new_directory_is_ours_only(tmp_path):
    made = private_dir(tmp_path / "a" / "b")
    assert made.is_dir() and made.stat().st_mode & 0o777 == 0o700


def test_our_own_directory_keeps_its_files(tmp_path):
    (tmp_path / "a").mkdir(mode=0o755)
    (tmp_path / "a" / "note").write_text("x")
    assert (private_dir(tmp_path / "a") / "note").exists()
    assert (tmp_path / "a").stat().st_mode & 0o777 == 0o700


def test_a_link_is_removed_and_its_target_left_alone(tmp_path):
    target = tmp_path / "target"
    target.mkdir()
    (target / "keep").write_text("x")
    (tmp_path / "a").symlink_to(target)
    made = private_dir(tmp_path / "a")
    assert not made.is_symlink() and list(made.iterdir()) == []
    assert (target / "keep").exists()


def test_a_directory_others_can_write_to_is_made_again(tmp_path):
    planted = tmp_path / "a"
    planted.mkdir()
    planted.chmod(0o777)
    (planted / "note.new").symlink_to(tmp_path / "victim")
    assert list(private_dir(planted).iterdir()) == []


def test_a_file_in_the_way_is_removed(tmp_path):
    (tmp_path / "a").write_text("x")
    assert private_dir(tmp_path / "a").is_dir()
