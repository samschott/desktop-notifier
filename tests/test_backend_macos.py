from __future__ import annotations

import logging
import platform
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable
from unittest.mock import Mock

import pytest
from packaging.version import Version

if platform.system() != "Darwin":
    pytest.skip("macOS backend tests only run on Darwin", allow_module_level=True)

from rubicon.objc import ObjCInstance
from rubicon.objc import py_from_ns as real_py_from_ns

import desktop_notifier.backends.macos as macos_module
import desktop_notifier.backends.macos_support as macos_support
from desktop_notifier.backends.macos import (
    CocoaNotificationCenter,
    UNAuthorizationStatusAuthorized,
    UNAuthorizationStatusEphemeral,
    UNAuthorizationStatusProvisional,
    UNNotificationInterruptionLevel,
    log_nserror,
)
from desktop_notifier.common import (
    DEFAULT_ICON,
    DEFAULT_SOUND,
    Attachment,
    Button,
    Capability,
    Notification,
    ReplyField,
    Sound,
    Urgency,
)


def _make_mock_center() -> Mock:
    nc = Mock()
    nc.categories = set()

    def get_categories(handler: Callable[[Any], None]) -> None:
        cat_set = Mock()
        cat_set.allObjects.return_value = list(nc.categories)

        def set_by_adding(obj: Any) -> Mock:
            nc.categories.add(obj)
            updated = Mock()
            updated.allObjects.return_value = list(nc.categories)
            return updated

        cat_set.setByAddingObject.side_effect = set_by_adding
        handler(cat_set)

    nc.getNotificationCategoriesWithCompletionHandler.side_effect = get_categories
    nc.addNotificationRequest.side_effect = lambda req, withCompletionHandler: (
        withCompletionHandler(None)
    )
    return nc


def _make_backend(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[CocoaNotificationCenter, Mock]:
    fake_nc = _make_mock_center()
    fake_center_cls = Mock()
    fake_center_cls.currentNotificationCenter.return_value = fake_nc
    monkeypatch.setattr(macos_module, "UNUserNotificationCenter", fake_center_cls)
    monkeypatch.setattr(
        macos_module,
        "py_from_ns",
        lambda obj: real_py_from_ns(obj) if isinstance(obj, ObjCInstance) else obj,
    )
    backend = CocoaNotificationCenter("TestApp")
    return backend, fake_nc


def test_macos_support_is_bundle(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_bundle = SimpleNamespace(
        mainBundle=SimpleNamespace(bundleIdentifier="com.test")
    )
    monkeypatch.setattr(macos_support, "NSBundle", fake_bundle)
    assert macos_support.is_bundle() is True

    fake_bundle.mainBundle.bundleIdentifier = None
    assert macos_support.is_bundle() is False


def test_macos_support_is_signed_bundle_paths(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    fake_bundle = SimpleNamespace(
        mainBundle=SimpleNamespace(bundleIdentifier=None, bundleURL="file:///App.app")
    )
    monkeypatch.setattr(macos_support, "NSBundle", fake_bundle)
    assert macos_support.is_signed_bundle() is False

    fake_bundle.mainBundle.bundleIdentifier = "com.test.app"

    # SecStaticCodeCreateWithPath fails
    fake_sec = Mock()
    fake_sec.SecStaticCodeCreateWithPath.return_value = -67062
    monkeypatch.setattr(macos_support, "sec", fake_sec)
    with caplog.at_level(logging.WARNING):
        assert macos_support.is_signed_bundle() is False
    assert "SecStaticCodeCreateWithPath" in caplog.text
    assert "-67062" in caplog.text

    # SecStaticCodeCreateWithPath succeeds, SecStaticCodeCheckValidity fails
    caplog.clear()
    fake_sec.SecStaticCodeCreateWithPath.return_value = 0
    fake_sec.SecStaticCodeCheckValidity.return_value = -67050
    with caplog.at_level(logging.WARNING):
        assert macos_support.is_signed_bundle() is False
    assert "SecStaticCodeCheckValidity" in caplog.text
    assert "-67050" in caplog.text

    # Both succeed
    fake_sec.SecStaticCodeCheckValidity.return_value = 0
    assert macos_support.is_signed_bundle() is True


def test_log_nserror(caplog: pytest.LogCaptureFixture) -> None:
    fake_error = SimpleNamespace(
        domain="UNErrorDomain", code=1, localizedDescription="Notifications not allowed"
    )
    with caplog.at_level(logging.WARNING):
        log_nserror(fake_error, "Failed to send")

    assert "Failed to send" in caplog.text
    assert "UNErrorDomain" in caplog.text
    assert "1" in caplog.text
    assert "Notifications not allowed" in caplog.text


@pytest.mark.asyncio
async def test_request_authorisation_outcomes(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    backend, fake_nc = _make_backend(monkeypatch)

    # Granted without error
    fake_nc.requestAuthorizationWithOptions.side_effect = (
        lambda opts, completionHandler: completionHandler(True, None)
    )
    assert await backend.request_authorisation() is True

    # Denied without error
    fake_nc.requestAuthorizationWithOptions.side_effect = (
        lambda opts, completionHandler: completionHandler(False, None)
    )
    with caplog.at_level(logging.INFO):
        assert await backend.request_authorisation() is False
    assert "Not authorized to send notifications." in caplog.text

    # Error returned
    caplog.clear()
    fake_error = SimpleNamespace(
        domain="UNErrorDomain", code=2, localizedDescription="Prompt failed"
    )
    fake_nc.requestAuthorizationWithOptions.side_effect = (
        lambda opts, completionHandler: completionHandler(False, fake_error)
    )
    with caplog.at_level(logging.WARNING):
        assert await backend.request_authorisation() is False
    assert "Error requesting notification authorization" in caplog.text
    assert "Prompt failed" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (UNAuthorizationStatusAuthorized, True),
        (UNAuthorizationStatusProvisional, True),
        (UNAuthorizationStatusEphemeral, True),
        (0, False),
        (1, False),
    ],
)
async def test_has_authorisation_statuses(
    monkeypatch: pytest.MonkeyPatch, status: int, expected: bool
) -> None:
    backend, fake_nc = _make_backend(monkeypatch)
    fake_nc.getNotificationSettingsWithCompletionHandler.side_effect = (
        lambda handler: handler(SimpleNamespace(authorizationStatus=status))
    )
    assert await backend.has_authorisation() is expected


@pytest.mark.asyncio
async def test_get_current_notifications_retains_and_autoreleases(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend, fake_nc = _make_backend(monkeypatch)
    n0 = Mock()
    n0.request.identifier = "id-0"
    n1 = Mock()
    n1.request.identifier = "id-1"
    fake_nc.getDeliveredNotificationsWithCompletionHandler.side_effect = (
        lambda handler: handler([n0, n1])
    )

    result = await backend.get_current_notifications()

    assert result == ["id-0", "id-1"]
    n0.retain.assert_called_once()
    n0.autorelease.assert_called_once()
    n1.retain.assert_called_once()
    n1.autorelease.assert_called_once()


@pytest.mark.asyncio
async def test_send_logs_nserror_on_completion_failure(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    backend, fake_nc = _make_backend(monkeypatch)
    fake_error = SimpleNamespace(
        domain="UNErrorDomain", code=5, localizedDescription="Scheduling failed"
    )
    fake_nc.addNotificationRequest.side_effect = lambda req, withCompletionHandler: (
        withCompletionHandler(fake_error)
    )

    with caplog.at_level(logging.WARNING):
        await backend.send(Notification(title="Hi", message="There"))

    assert "Error when scheduling notification" in caplog.text
    assert "Scheduling failed" in caplog.text


@pytest.mark.asyncio
async def test_send_category_reuse_attachment_and_sound(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    backend, fake_nc = _make_backend(monkeypatch)
    fake_nc.setNotificationCategories.reset_mock()

    n0 = Notification(
        title="Title",
        message="Body",
        urgency=Urgency.Critical,
        buttons=(Button(title="Approve", identifier="approve"),),
        reply_field=ReplyField(title="Reply", button_title="Send"),
        sound=DEFAULT_SOUND,
        attachment=Attachment(path=DEFAULT_ICON.as_path()),
        thread="chat-1",
    )
    await backend.send(n0)
    assert fake_nc.setNotificationCategories.call_count == 1
    req0 = fake_nc.addNotificationRequest.call_args.args[0]
    assert (
        req0.content.interruptionLevel
        == UNNotificationInterruptionLevel.TimeSensitive.value
    )
    assert len(req0.content.attachments) == 1

    # Sending another notification with the same buttons/reply_field reuses the category.
    n1 = Notification(
        title="Title 2",
        message="Body 2",
        buttons=(Button(title="Approve", identifier="approve"),),
        reply_field=ReplyField(title="Reply", button_title="Send"),
        sound=Sound(name="Tink"),
        attachment=Attachment(path=tmp_path / "does-not-exist.png"),
    )
    with caplog.at_level(logging.WARNING):
        await backend.send(n1)
    assert fake_nc.setNotificationCategories.call_count == 1
    assert "Could not access attachment file" in caplog.text


@pytest.mark.asyncio
async def test_capabilities_vary_by_macos_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend, _ = _make_backend(monkeypatch)

    monkeypatch.setattr(macos_module, "macos_version", Version("11.7"))
    caps_old = await backend._get_capabilities()
    assert Capability.URGENCY not in caps_old

    monkeypatch.setattr(macos_module, "macos_version", Version("12.0"))
    caps_new = await backend._get_capabilities()
    assert Capability.URGENCY in caps_new
