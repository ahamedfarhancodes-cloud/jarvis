"""
Tests for Ubuntu screenshots in os_helper.py. Run with:  pytest

No real screenshot is taken: jeepney's D-Bus connection is replaced with a
fake "portal" that answers the way GNOME's screenshot portal does.
"""

import subprocess
import threading
from types import SimpleNamespace

import pytest
from jeepney import MessageType
from jeepney.io import blocking

from jarvis import os_helper


class FakePortal:
    """
    Stands in for a jeepney connection to the session bus.
    response_code: 0 = success, 1 = user said no.
    release: if given, the Response signal only arrives once it is set
             (like a user who hasn't clicked "Allow" yet).
    """

    def __init__(self, picture, response_code=0, release=None):
        self.unique_name = ":1.42"
        self.picture = picture
        self.response_code = response_code
        self.release = release
        self.sent = []   # every D-Bus message Jarvis sent

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def send_and_get_reply(self, message, timeout=None):
        self.sent.append(message)
        # Both AddMatch and Screenshot get a normal (non-error) reply.
        return SimpleNamespace(header=SimpleNamespace(message_type=MessageType.method_return),
                               body=("/org/freedesktop/portal/desktop/request/1_42/x",))

    def filter(self, rule):
        self.rule = rule
        return FakeFilter()

    def recv_until_filtered(self, queue, timeout=None):
        if self.release is not None and not self.release.wait(timeout):
            raise TimeoutError
        uri = "file://" + str(self.picture).replace(" ", "%20")
        return SimpleNamespace(body=(self.response_code, {"uri": ("s", uri)}))


class FakeFilter:
    def __enter__(self):
        return "queue"

    def __exit__(self, *exc):
        return False


@pytest.fixture
def ubuntu(monkeypatch, tmp_path):
    """A fake Ubuntu Wayland session. Returns (portal picture, where Jarvis should save it)."""
    monkeypatch.setattr(os_helper, "is_windows", lambda: False)
    monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
    picture = tmp_path / "Pictures" / "Screenshot from 2026-12-14 11-29-49.png"
    picture.parent.mkdir()
    picture.write_bytes(b"fake png")
    target = tmp_path / "Jarvis" / "screenshot_2026-12-14_11-29-49.png"
    target.parent.mkdir()
    return picture, target


def use_portal(monkeypatch, portal):
    monkeypatch.setattr(blocking, "open_dbus_connection", lambda bus: portal)


def test_portal_screenshot_is_moved_to_our_folder(ubuntu, monkeypatch):
    picture, target = ubuntu
    portal = FakePortal(picture)
    use_portal(monkeypatch, portal)

    assert os_helper.take_screenshot(target) == "saved"
    assert target.read_bytes() == b"fake png"
    assert not picture.exists()   # moved, not copied

    # The Screenshot call asked for the whole screen without the area picker,
    # and we listened on the request path built from our name and token.
    call = portal.sent[-1]
    assert call.header.fields[3] == "Screenshot"   # 3 = the "member" header field
    parent_window, options = call.body
    assert options["interactive"] == ("b", False)
    token = options["handle_token"][1]
    assert portal.rule.header_fields["path"] == f"/org/freedesktop/portal/desktop/request/1_42/{token}"


def test_user_says_no(ubuntu, monkeypatch):
    picture, target = ubuntu
    use_portal(monkeypatch, FakePortal(picture, response_code=1))
    assert os_helper.take_screenshot(target) == "denied"
    assert not target.exists()


def test_waiting_for_permission_then_saved_later(ubuntu, monkeypatch):
    picture, target = ubuntu
    allow_clicked = threading.Event()
    use_portal(monkeypatch, FakePortal(picture, release=allow_clicked))
    monkeypatch.setattr(os_helper, "PORTAL_WAIT_SECONDS", 0.1)

    # GNOME is still asking, so Jarvis should tell the user...
    assert os_helper.take_screenshot(target) == "waiting"
    assert not target.exists()

    # ...and once they click Allow the background thread still saves it.
    allow_clicked.set()
    for _ in range(50):
        if target.exists():
            break
        threading.Event().wait(0.05)
    assert target.read_bytes() == b"fake png"


def test_no_portal_falls_back_to_gnome_screenshot_with_short_timeout(ubuntu, monkeypatch):
    picture, target = ubuntu

    def no_dbus(bus):
        raise ConnectionRefusedError("no session bus")

    monkeypatch.setattr(blocking, "open_dbus_connection", no_dbus)
    monkeypatch.setattr(os_helper.shutil, "which", lambda name: "/usr/bin/" + name)
    timeouts = []

    def stuck_gnome_screenshot(command, **kwargs):
        timeouts.append(kwargs["timeout"])
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr(os_helper.subprocess, "run", stuck_gnome_screenshot)
    assert os_helper.take_screenshot(target) == "timeout"
    assert timeouts == [5]


def test_no_portal_and_no_gnome_screenshot(ubuntu, monkeypatch):
    picture, target = ubuntu
    monkeypatch.setattr(blocking, "open_dbus_connection",
                        lambda bus: (_ for _ in ()).throw(OSError("no bus")))
    monkeypatch.setattr(os_helper.shutil, "which", lambda name: None)
    assert os_helper.take_screenshot(target) == "unavailable"
