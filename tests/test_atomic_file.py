import os

from open_omada_device_agent.util import atomic_file
from open_omada_device_agent.util.atomic_file import write_text_atomic


def test_write_text_atomic_syncs_the_file_and_its_directory(tmp_path, monkeypatch):
    synced = []
    real_fsync = os.fsync

    def recording_fsync(fd):
        synced.append(fd)
        real_fsync(fd)

    monkeypatch.setattr(atomic_file.os, "fsync", recording_fsync)
    target = tmp_path / "state.json"
    target.write_text("old\n")

    write_text_atomic(target, "new\n")

    assert target.read_text() == "new\n"
    assert not (tmp_path / "state.json.tmp").exists()
    assert len(synced) == 2  # the file, then the directory


def test_managed_state_save_goes_through_the_atomic_write(tmp_path, monkeypatch):
    from open_omada_device_agent.contexts.lifecycle.domain import ManagedState
    from open_omada_device_agent.contexts.lifecycle.infrastructure import session_state

    written = []
    real = session_state.write_text_atomic
    monkeypatch.setattr(
        session_state, "write_text_atomic", lambda path, text: (written.append(path), real(path, text))
    )
    path = tmp_path / "state.json"
    repository = session_state.JsonSessionStateRepository(path, device_mac="02:aa:bb:cc:dd:01")
    state = ManagedState(
        version=1,
        mac="02:aa:bb:cc:dd:01",
        controller_host="192.0.2.60",
        controller_id="controller",
        manage_port=29814,
        site_id="",
        username="",
        config_version=3,
        sequence_id=1,
        updated_at=0,
    )

    repository.save(state)

    assert written == [path]
    assert repository.load().config_version == 3
