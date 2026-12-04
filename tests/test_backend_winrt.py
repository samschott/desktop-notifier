from __future__ import annotations

import asyncio
import logging
import platform
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, Mock, PropertyMock
from xml.etree import ElementTree as ET

import pytest

if platform.system() != "Windows":
    pytest.skip("WinRT backend tests only run on Windows", allow_module_level=True)

from winrt.system import box_string
from winrt.windows.ui.notifications import (
    NotificationSetting,
    ToastActivatedEventArgs,
    ToastDismissalReason,
    ToastNotificationPriority,
)

import desktop_notifier.backends.winrt as winrt_module
from desktop_notifier.backends.winrt import (
    BUTTON_ACTION_PREFIX,
    DEFAULT_ACTION,
    DEFAULT_GROUP,
    REPLY_ACTION,
    REPLY_TEXTBOX_NAME,
    WinRTDesktopNotifier,
    eventloop_wrapper,
    register_hkey,
)
from desktop_notifier.common import (
    DEFAULT_SOUND,
    Attachment,
    Button,
    Capability,
    Icon,
    Notification,
    ReplyField,
    Sound,
    Urgency,
)


def _make_backend(
    monkeypatch: pytest.MonkeyPatch,
    *,
    core_app_id: str = "com.example.App",
    app_icon: Icon | None = None,
) -> tuple[WinRTDesktopNotifier, Mock, Mock]:
    fake_notifier = Mock()
    fake_notifier.setting = NotificationSetting.ENABLED

    fake_manager = Mock()
    fake_manager.create_toast_notifier.return_value = fake_notifier
    fake_manager.history = Mock()
    fake_manager.history.get_history.return_value = []

    fake_manager_cls = Mock()
    fake_manager_cls.get_default.return_value = fake_manager

    monkeypatch.setattr(winrt_module, "ToastNotificationManager", fake_manager_cls)
    monkeypatch.setattr(
        winrt_module, "CoreApplication", SimpleNamespace(id=core_app_id)
    )
    monkeypatch.setattr(winrt_module, "register_hkey", Mock())

    backend = WinRTDesktopNotifier("TestApp", app_icon=app_icon)
    return backend, fake_manager, fake_notifier


def test_init_uses_core_application_id_or_registers_hkey(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake_register = Mock()
    fake_manager = Mock()
    fake_manager.create_toast_notifier.return_value = Mock()
    fake_manager_cls = Mock()
    fake_manager_cls.get_default.return_value = fake_manager
    monkeypatch.setattr(winrt_module, "ToastNotificationManager", fake_manager_cls)
    monkeypatch.setattr(winrt_module, "register_hkey", fake_register)

    # Non-empty CoreApplication.id: skips register_hkey
    monkeypatch.setattr(
        winrt_module, "CoreApplication", SimpleNamespace(id="RealAppId")
    )
    backend = WinRTDesktopNotifier("MyApp")
    assert backend.app_id == "RealAppId"
    fake_register.assert_not_called()

    # Empty CoreApplication.id: falls back to app_name and calls register_hkey
    icon = Icon(path=tmp_path / "app.png")
    monkeypatch.setattr(winrt_module, "CoreApplication", SimpleNamespace(id=""))
    backend2 = WinRTDesktopNotifier("MyApp", app_icon=icon)
    assert backend2.app_id == "MyApp"
    fake_register.assert_called_once_with(
        app_id="MyApp", app_name="MyApp", app_icon=icon
    )


def test_init_raises_when_manager_or_notifier_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_manager_cls = Mock()
    fake_manager_cls.get_default.return_value = None
    monkeypatch.setattr(winrt_module, "ToastNotificationManager", fake_manager_cls)

    with pytest.raises(RuntimeError, match="ToastNotificationManagerForUser"):
        WinRTDesktopNotifier("MyApp")

    fake_manager = Mock()
    fake_manager.create_toast_notifier.return_value = None
    fake_manager_cls.get_default.return_value = fake_manager
    monkeypatch.setattr(winrt_module, "CoreApplication", SimpleNamespace(id="AppId"))

    with pytest.raises(RuntimeError, match="ToastNotifier"):
        WinRTDesktopNotifier("MyApp")


def test_register_hkey(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    fake_winreg = MagicMock()
    fake_winreg.HKEY_CURRENT_USER = 1
    fake_winreg.REG_SZ = 2
    master_key = Mock()
    fake_winreg.CreateKeyEx.return_value.__enter__.return_value = master_key
    monkeypatch.setattr(winrt_module, "winreg", fake_winreg)

    icon_path = tmp_path / "icon.png"
    register_hkey("AppId", "App Name", Icon(path=icon_path))

    fake_winreg.ConnectRegistry.assert_called_once_with(None, 1)
    fake_winreg.SetValueEx.assert_any_call(master_key, "DisplayName", 0, 2, "App Name")
    fake_winreg.SetValueEx.assert_any_call(
        master_key, "IconUri", 0, 2, icon_path.as_uri()
    )

    # Named icon or None should not set IconUri
    fake_winreg.SetValueEx.reset_mock()
    register_hkey("AppId", "App Name", Icon(name="system-icon"))
    assert fake_winreg.SetValueEx.call_count == 1

    # Non-win32 returns immediately
    fake_winreg.ConnectRegistry.reset_mock()
    monkeypatch.setattr(sys, "platform", "linux")
    register_hkey("AppId", "App Name", None)
    fake_winreg.ConnectRegistry.assert_not_called()


@pytest.mark.asyncio
async def test_authorisation_statuses_and_oserror_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend, _, fake_notifier = _make_backend(monkeypatch)

    fake_notifier.setting = NotificationSetting.ENABLED
    assert await backend.has_authorisation() is True
    assert await backend.request_authorisation() is True

    fake_notifier.setting = NotificationSetting.DISABLED_FOR_APPLICATION
    assert await backend.has_authorisation() is False

    type(fake_notifier).setting = PropertyMock(side_effect=OSError("registry error"))
    assert await backend.has_authorisation() is True


@pytest.mark.asyncio
async def test_send_generates_expected_toast_xml(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app_icon_path = tmp_path / "app.png"
    notif_icon_path = tmp_path / "notif.png"
    attachment_path = tmp_path / "hero.png"
    sound_path = tmp_path / "sound.wav"

    backend, _, fake_notifier = _make_backend(
        monkeypatch, app_icon=Icon(path=app_icon_path)
    )

    captured_xml: list[str] = []
    created_toasts: list[Mock] = []

    class FakeXmlDocument:
        def load_xml(self, xml: str) -> None:
            captured_xml.append(xml)

    def make_toast(xml_doc: object) -> Mock:
        toast = Mock()
        created_toasts.append(toast)
        return toast

    monkeypatch.setattr(winrt_module, "XmlDocument", FakeXmlDocument)
    monkeypatch.setattr(winrt_module, "ToastNotification", make_toast)

    # 1. Full notification: thread, icon override, attachment, reply + buttons, default sound, critical
    n_full = Notification(
        title="Full",
        message="Message",
        urgency=Urgency.Critical,
        icon=Icon(path=notif_icon_path),
        attachment=Attachment(path=attachment_path),
        buttons=(Button(title="Open", identifier="open-1"),),
        reply_field=ReplyField(title="Reply", button_title="Send"),
        sound=DEFAULT_SOUND,
        thread="thread-1",
    )
    await backend.send(n_full)

    root = ET.fromstring(captured_xml[-1])
    assert root.attrib["launch"] == DEFAULT_ACTION
    header = root.find("header")
    assert header is not None and header.attrib["id"] == "thread-1"
    assert header.attrib["activationType"] == "foreground"
    images = root.findall("./visual/binding/image")
    assert {img.attrib["placement"]: img.attrib["src"] for img in images} == {
        "appLogoOverride": notif_icon_path.as_uri(),
        "hero": attachment_path.as_uri(),
    }
    actions = root.findall("./actions/action")
    assert actions[0].attrib["content"] == "Send"
    assert actions[0].attrib["activationType"] == "foreground"
    assert actions[0].attrib["arguments"] == REPLY_ACTION
    assert "hint-inputId" not in actions[0].attrib
    assert actions[1].attrib["activationType"] == "foreground"
    assert actions[1].attrib["arguments"] == BUTTON_ACTION_PREFIX + "open-1"
    audio = root.find("audio")
    assert (
        audio is not None
        and audio.attrib["src"] == "ms-winsoundevent:Notification.Default"
    )
    assert created_toasts[-1].tag == n_full.identifier
    assert created_toasts[-1].group == DEFAULT_GROUP
    assert created_toasts[-1].priority == ToastNotificationPriority.HIGH
    fake_notifier.show.assert_called_with(created_toasts[-1])

    # 2. Reply field WITHOUT buttons sets hint-inputId, uses app_icon fallback, silent audio
    n_reply_only = Notification(
        title="Reply only",
        message="No buttons",
        urgency=Urgency.Low,
        reply_field=ReplyField(button_title="Go"),
        sound=None,
    )
    await backend.send(n_reply_only)
    root2 = ET.fromstring(captured_xml[-1])
    reply_action = root2.find("./actions/action")
    assert reply_action is not None
    assert reply_action.attrib["hint-inputId"] == REPLY_TEXTBOX_NAME
    logo = root2.find("./visual/binding/image[@placement='appLogoOverride']")
    assert logo is not None and logo.attrib["src"] == app_icon_path.as_uri()
    audio2 = root2.find("audio")
    assert audio2 is not None and audio2.attrib == {"silent": "true"}
    assert created_toasts[-1].priority == ToastNotificationPriority.DEFAULT

    # 3. Named sound & named icon (named icon ignored because not a file)
    n_named = Notification(
        title="Named",
        message="Sound",
        icon=Icon(name="ignored-icon"),
        sound=Sound(name="ms-winsoundevent:Notification.Mail"),
    )
    await backend.send(n_named)
    root3 = ET.fromstring(captured_xml[-1])
    assert root3.find("./visual/binding/image") is None
    audio3 = root3.find("audio")
    assert (
        audio3 is not None
        and audio3.attrib["src"] == "ms-winsoundevent:Notification.Mail"
    )

    # 4. File sound URI
    n_file_sound = Notification(
        title="File sound",
        message="URI",
        sound=Sound(path=sound_path),
    )
    await backend.send(n_file_sound)
    root4 = ET.fromstring(captured_xml[-1])
    audio4 = root4.find("audio")
    assert audio4 is not None and audio4.attrib["src"] == sound_path.as_uri()


@pytest.mark.asyncio
async def test_callbacks_guards_and_error_handling(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    backend, _, _ = _make_backend(monkeypatch)
    on_clicked = Mock()
    on_dismissed = Mock()
    on_replied = Mock()
    on_button = Mock()
    backend.on_clicked = on_clicked
    backend.on_dismissed = on_dismissed
    backend.on_replied = on_replied
    backend.on_button_pressed = on_button

    sender: Any = Mock()
    sender.tag = "notif-1"
    any_mock: Any = Mock()

    # Guards on None inputs
    backend._on_activated(None, any_mock)
    backend._on_activated(sender, None)
    backend._on_dismissed(None, any_mock)
    backend._on_dismissed(sender, None)
    backend._on_failed(None, any_mock)

    # Non-USER_CANCELED dismissal reasons do not fire on_dismissed
    for reason in (
        ToastDismissalReason.APPLICATION_HIDDEN,
        ToastDismissalReason.TIMED_OUT,
    ):
        backend._on_dismissed(sender, SimpleNamespace(reason=reason))  # type: ignore[arg-type]
    on_dismissed.assert_not_called()

    # USER_CANCELED fires on_dismissed
    backend._on_dismissed(
        sender,
        SimpleNamespace(reason=ToastDismissalReason.USER_CANCELED),  # type: ignore[arg-type]
    )
    on_dismissed.assert_called_once_with("notif-1")

    # _on_activated for click, button, reply, and unknown action
    def make_boxed(arguments: str, user_input: dict[str, object] | None = None) -> Any:
        args = SimpleNamespace(arguments=arguments, user_input=user_input)
        boxed = Mock()
        boxed.as_.side_effect = lambda cls: (
            args if cls is ToastActivatedEventArgs else None
        )
        return boxed

    backend._on_activated(sender, make_boxed(DEFAULT_ACTION))
    on_clicked.assert_called_once_with("notif-1")

    backend._on_activated(sender, make_boxed(BUTTON_ACTION_PREFIX + "btn-9"))
    on_button.assert_called_once_with("notif-1", "btn-9")

    on_button.reset_mock()
    nested_id = BUTTON_ACTION_PREFIX + "nested"
    backend._on_activated(sender, make_boxed(BUTTON_ACTION_PREFIX + nested_id))
    on_button.assert_called_once_with("notif-1", nested_id)

    backend._on_activated(
        sender,
        make_boxed(REPLY_ACTION, user_input={REPLY_TEXTBOX_NAME: box_string("hello")}),
    )
    on_replied.assert_called_once_with("notif-1", "hello")

    on_replied.reset_mock()
    backend._on_activated(sender, make_boxed(REPLY_ACTION, user_input={}))
    on_replied.assert_called_once_with("notif-1", "")

    backend._on_activated(sender, make_boxed("unknown-action"))

    # _on_failed clears cache and logs with and without failed_args
    notification = Notification(title="Fail", message="Msg", identifier="notif-1")
    backend._notification_cache[notification.identifier] = notification

    with caplog.at_level(logging.WARNING):
        backend._on_failed(
            sender,
            SimpleNamespace(error_code=SimpleNamespace(value=12345)),  # type: ignore[arg-type]
        )
    assert "notif-1" not in backend._notification_cache
    assert "12345" in caplog.text

    caplog.clear()
    with caplog.at_level(logging.WARNING):
        backend._on_failed(sender, None)
    assert "unknown error" in caplog.text


@pytest.mark.asyncio
async def test_history_and_capabilities(monkeypatch: pytest.MonkeyPatch) -> None:
    backend, fake_manager, _ = _make_backend(monkeypatch)
    fake_manager.history.get_history.return_value = [
        SimpleNamespace(tag="a"),
        SimpleNamespace(tag="b"),
    ]

    assert await backend.get_current_notifications() == ["a", "b"]
    await backend.clear("a")
    fake_manager.history.remove.assert_called_once_with(
        "a", DEFAULT_GROUP, backend.app_id
    )
    await backend.clear_all()
    fake_manager.history.clear.assert_called_once_with(backend.app_id)

    # Capabilities depend on Windows build number
    monkeypatch.setattr(
        sys, "getwindowsversion", lambda: SimpleNamespace(build=1607), raising=False
    )
    assert Capability.SOUND_FILE in await backend._get_capabilities()

    monkeypatch.setattr(
        sys, "getwindowsversion", lambda: SimpleNamespace(build=1024), raising=False
    )
    assert Capability.SOUND_FILE not in await backend._get_capabilities()


@pytest.mark.asyncio
async def test_eventloop_wrapper_dispatches_from_worker_thread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    done = asyncio.Event()
    received: list[tuple[str, int]] = []
    loop = asyncio.get_running_loop()

    def callback(name: str, value: int) -> None:
        assert asyncio.get_running_loop() is loop
        received.append((name, value))
        done.set()

    wrapped = eventloop_wrapper(callback)
    thread = threading.Thread(target=lambda: wrapped("ok", 42))
    thread.start()
    thread.join(timeout=2.0)

    await asyncio.wait_for(done.wait(), timeout=2.0)
    assert received == [("ok", 42)]

    # Calling wrapper after loop close is a safe no-op
    closed_loop = Mock(is_closed=Mock(return_value=True))
    monkeypatch.setattr(asyncio, "get_running_loop", lambda: closed_loop)
    wrapped_closed = eventloop_wrapper(callback)
    wrapped_closed("ignored", 0)
    closed_loop.call_soon_threadsafe.assert_not_called()


def test_dismissed_callback_called(monkeypatch: pytest.MonkeyPatch) -> None:
    backend, fake_manager, _ = _make_backend(monkeypatch)

    class_handler = Mock()
    notification_handler = Mock()
    backend.on_dismissed = class_handler

    notification = Notification(
        title="Julius Caesar",
        message="Et tu, Brute?",
        on_dismissed=notification_handler,
        identifier="notif-1",
    )
    backend._notification_cache[notification.identifier] = notification

    sender: Any = SimpleNamespace(tag=notification.identifier)
    dismissed_args: Any = SimpleNamespace(reason=ToastDismissalReason.USER_CANCELED)
    backend._on_dismissed(sender, dismissed_args)

    class_handler.assert_not_called()
    notification_handler.assert_called_once()


def test_dismissed_fallback_handler_called(monkeypatch: pytest.MonkeyPatch) -> None:
    backend, fake_manager, _ = _make_backend(monkeypatch)

    class_handler = Mock()
    backend.on_dismissed = class_handler

    notification = Notification(
        title="Julius Caesar",
        message="Et tu, Brute?",
        identifier="notif-1",
    )
    backend._notification_cache[notification.identifier] = notification

    sender: Any = SimpleNamespace(tag=notification.identifier)
    dismissed_args: Any = SimpleNamespace(reason=ToastDismissalReason.USER_CANCELED)
    backend._on_dismissed(sender, dismissed_args)

    class_handler.assert_called_once_with(notification.identifier)


def test_dismissed_callback_not_called_if_notification_in_history(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend, fake_manager, _ = _make_backend(monkeypatch)

    class_handler = Mock()
    notification_handler = Mock()
    backend.on_dismissed = class_handler

    notification = Notification(
        title="Julius Caesar",
        message="Et tu, Brute?",
        on_dismissed=notification_handler,
        identifier="notif-1",
    )
    backend._notification_cache[notification.identifier] = notification
    fake_manager.history.get_history.return_value = [
        SimpleNamespace(tag=notification.identifier)
    ]

    sender: Any = SimpleNamespace(tag=notification.identifier)
    dismissed_args: Any = SimpleNamespace(reason=ToastDismissalReason.USER_CANCELED)
    backend._on_dismissed(sender, dismissed_args)

    notification_handler.assert_not_called()
    class_handler.assert_not_called()
