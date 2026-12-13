"""CONTROLLER_LINK follows the ECSP session for other threads."""
from open_omada_device_agent.controller_link import ControllerLink


def test_up_from_the_first_answer_until_the_session_ends():
    link = ControllerLink()
    assert link.up() is False
    link.answered()
    assert link.up() is True
    link.ended()
    assert link.up() is False
