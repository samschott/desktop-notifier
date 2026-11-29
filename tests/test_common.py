from __future__ import annotations

from pathlib import Path

import pytest

from desktop_notifier.common import (
    Attachment,
    Button,
    FileResource,
    Icon,
    Notification,
    ReplyField,
    Resource,
    Sound,
)


def test_file_resource_requires_exactly_one_field(tmp_path: Path) -> None:
    file_path = tmp_path / "icon.png"

    with pytest.raises(RuntimeError, match="Either of"):
        FileResource()

    with pytest.raises(RuntimeError, match="Only a single field"):
        FileResource(path=file_path, uri=file_path.as_uri())

    with pytest.raises(RuntimeError, match="Either of"):
        Attachment()


def test_resource_requires_exactly_one_field(tmp_path: Path) -> None:
    file_path = tmp_path / "sound.wav"

    with pytest.raises(RuntimeError, match="Either of"):
        Resource()

    with pytest.raises(RuntimeError, match="Only a single field"):
        Icon(path=file_path, name="call-start")

    with pytest.raises(RuntimeError, match="Only a single field"):
        Sound(uri=file_path.as_uri(), name="default")

    with pytest.raises(RuntimeError, match="Only a single field"):
        Resource(path=file_path, uri=file_path.as_uri(), name="x")


def test_file_resource_conversions(tmp_path: Path) -> None:
    file_path = tmp_path / "my icon.png"
    uri = file_path.as_uri()

    from_path = Attachment(path=file_path)
    assert from_path.as_path() == file_path
    assert from_path.as_uri() == uri

    from_uri = Attachment(uri=uri)
    assert from_uri.as_uri() == uri
    assert from_uri.as_path().name == "my icon.png"

    encoded_uri = Attachment(uri="file:///tmp/hello%20world/test.png")
    assert encoded_uri.as_path() == Path("/tmp/hello world/test.png")


def test_resource_name_and_file_helpers(tmp_path: Path) -> None:
    file_path = tmp_path / "icon.png"

    named = Icon(name="call-start")
    assert named.is_named()
    assert not named.is_file()
    assert named.as_name() == "call-start"
    with pytest.raises(AttributeError):
        named.as_uri()
    with pytest.raises(AttributeError):
        named.as_path()

    by_path = Icon(path=file_path)
    assert not by_path.is_named()
    assert by_path.is_file()
    with pytest.raises(AttributeError):
        by_path.as_name()

    by_uri = Sound(uri=file_path.as_uri())
    assert not by_uri.is_named()
    assert by_uri.is_file()
    with pytest.raises(AttributeError):
        by_uri.as_name()


def test_button_identifier_defaults() -> None:
    b_auto = Button(title="OK")
    assert b_auto.identifier

    b_custom = Button(title="OK", identifier="custom-id")
    assert b_custom.identifier == "custom-id"

    b_none = Button(title="OK", identifier=None)  # type: ignore[arg-type]
    assert isinstance(b_none.identifier, str)
    assert len(b_none.identifier) > 0


def test_notification_post_init() -> None:
    b0 = Button(title="Accept", identifier="accept")
    b1 = Button(title="Decline", identifier="decline")

    n_custom = Notification(
        title="Hello",
        message="World",
        buttons=(b0, b1),
        reply_field=ReplyField(title="Reply", button_title="Send"),
        identifier="notif-1",
    )
    assert n_custom.identifier == "notif-1"
    assert dict(n_custom.buttons_dict) == {"accept": b0, "decline": b1}
    with pytest.raises(TypeError):
        n_custom.buttons_dict["other"] = b0  # type: ignore[index]

    n_none = Notification(
        title="Hello",
        message="World",
        identifier=None,  # type: ignore[arg-type]
    )
    assert isinstance(n_none.identifier, str)
    assert len(n_none.identifier) > 0
