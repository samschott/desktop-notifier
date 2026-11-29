from __future__ import annotations

import logging
import platform
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest

if platform.system() != "Linux":
    pytest.skip("DBus backend tests only run on Linux", allow_module_level=True)

from dbus_fast.errors import DBusError
from dbus_fast.signature import Variant

import desktop_notifier.backends.dbus as dbus_module
from desktop_notifier.backends.dbus import (
    DEFAULT_ACTION_KEY,
    INLINE_REPLY_ACTION_KEY,
    INLINE_REPLY_BUTTON_TEXT_KEY,
    NOTIFICATION_CLOSED_DISMISSED,
    NOTIFICATION_CLOSED_EXPIRED,
    NOTIFICATION_CLOSED_PROGRAMMATICALLY,
    NOTIFICATION_CLOSED_UNDEFINED,
    DBusDesktopNotifier,
    get_hints_signature,
)
from desktop_notifier.common import (
    Attachment,
    Button,
    Capability,
    Icon,
    Notification,
    ReplyField,
    Sound,
    Urgency,
)


def _make_fake_interface(
    *,
    hints_signature: str | None = "a{sv}",
    server_name: str = "gnome-shell",
    capabilities: list[str] | None = None,
    has_closed_signal: bool = True,
    has_action_signal: bool = True,
    has_reply_signal: bool = True,
    notify_return: int = 42,
) -> SimpleNamespace:
    in_args = [SimpleNamespace(signature="s") for _ in range(6)]
    if hints_signature is not None:
        in_args.append(SimpleNamespace(signature=hints_signature))
    notify_method = SimpleNamespace(name="Notify", in_args=in_args)
    introspection = SimpleNamespace(methods=[notify_method])

    attrs: dict[str, Any] = {
        "introspection": introspection,
        "call_notify": AsyncMock(return_value=notify_return),
        "call_close_notification": AsyncMock(),
        "call_get_server_information": AsyncMock(
            return_value=[server_name, "vendor", "1.0", "1.2"]
        ),
        "call_get_capabilities": AsyncMock(
            return_value=(
                capabilities
                if capabilities is not None
                else ["actions", "body", "sound", "inline-reply"]
            )
        ),
    }
    if has_closed_signal:
        attrs["on_notification_closed"] = Mock()
    if has_action_signal:
        attrs["on_action_invoked"] = Mock()
    if has_reply_signal:
        attrs["on_notification_replied"] = Mock()

    return SimpleNamespace(**attrs)


def test_get_hints_signature() -> None:
    iface_sv = _make_fake_interface(hints_signature="a{sv}")
    assert get_hints_signature(iface_sv) == "a{sv}"  # type: ignore[arg-type]

    iface_ss = _make_fake_interface(hints_signature="a{ss}")
    assert get_hints_signature(iface_ss) == "a{ss}"  # type: ignore[arg-type]

    iface_short = _make_fake_interface(hints_signature=None)
    assert get_hints_signature(iface_short) == ""  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_init_dbus_registers_available_signals(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_iface = _make_fake_interface()
    fake_proxy = Mock()
    fake_proxy.get_interface.return_value = fake_iface
    fake_bus = Mock()
    fake_bus.introspect = AsyncMock(return_value="introspection")
    fake_bus.get_proxy_object.return_value = fake_proxy
    fake_bus_cls = Mock()
    fake_bus_cls.return_value.connect = AsyncMock(return_value=fake_bus)
    monkeypatch.setattr(dbus_module, "MessageBus", fake_bus_cls)

    backend = DBusDesktopNotifier("TestApp")
    iface = await backend._init_dbus()

    assert iface is fake_iface
    fake_iface.on_notification_closed.assert_called_once_with(backend._on_closed)
    fake_iface.on_action_invoked.assert_called_once_with(backend._on_action)
    fake_iface.on_notification_replied.assert_called_once_with(backend._on_reply)


@pytest.mark.asyncio
async def test_init_dbus_skips_missing_signals(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_iface = _make_fake_interface(
        has_closed_signal=False, has_action_signal=False, has_reply_signal=False
    )
    fake_proxy = Mock()
    fake_proxy.get_interface.return_value = fake_iface
    fake_bus = Mock()
    fake_bus.introspect = AsyncMock(return_value="introspection")
    fake_bus.get_proxy_object.return_value = fake_proxy
    fake_bus_cls = Mock()
    fake_bus_cls.return_value.connect = AsyncMock(return_value=fake_bus)
    monkeypatch.setattr(dbus_module, "MessageBus", fake_bus_cls)

    backend = DBusDesktopNotifier("TestApp")
    assert await backend._init_dbus() is fake_iface


@pytest.mark.asyncio
async def test_get_capabilities_variations() -> None:
    # Full-featured server
    backend = DBusDesktopNotifier("TestApp")
    backend.interface = _make_fake_interface()  # type: ignore[assignment]
    caps = await backend._get_capabilities()
    assert {
        Capability.ON_DISMISSED,
        Capability.ON_CLICKED,
        Capability.BUTTONS,
        Capability.MESSAGE,
        Capability.SOUND,
        Capability.SOUND_NAME,
        Capability.REPLY_FIELD,
        Capability.URGENCY,
    }.issubset(caps)

    # Xfce Notify Daemon without on_notification_closed and unsupported hints signature
    backend_xfce = DBusDesktopNotifier("TestApp")
    backend_xfce.interface = _make_fake_interface(  # type: ignore[assignment]
        server_name="Xfce Notify Daemon",
        capabilities=[],
        has_closed_signal=False,
        hints_signature="a{si}",
    )
    caps_xfce = await backend_xfce._get_capabilities()
    assert Capability.ON_CLICKED not in caps_xfce
    assert Capability.ON_DISMISSED not in caps_xfce
    assert Capability.BUTTONS not in caps_xfce
    assert Capability.MESSAGE not in caps_xfce
    assert Capability.REPLY_FIELD not in caps_xfce
    assert Capability.SOUND not in caps_xfce
    assert Capability.SOUND_NAME not in caps_xfce
    assert Capability.URGENCY not in caps_xfce


@pytest.mark.asyncio
async def test_send_variants_payload_and_hints(tmp_path: Path) -> None:
    sound_file = tmp_path / "ding.ogg"
    attachment_file = tmp_path / "img.png"
    icon_file = tmp_path / "icon.png"

    backend = DBusDesktopNotifier("MyApp", app_icon=Icon(path=icon_file))
    fake_iface = _make_fake_interface(hints_signature="a{sv}", notify_return=101)
    backend.interface = fake_iface  # type: ignore[assignment]

    notification = Notification(
        title="Hello",
        message="World",
        urgency=Urgency.Critical,
        buttons=(Button(title="Open", identifier="open-btn"),),
        reply_field=ReplyField(title="Reply", button_title="Send"),
        sound=Sound(path=sound_file),
        attachment=Attachment(path=attachment_file),
        timeout=5,
    )
    await backend.send(notification)

    call_args = fake_iface.call_notify.call_args.args
    assert call_args[0] == "MyApp"
    assert call_args[1] == 0
    assert call_args[2] == icon_file.as_uri()
    assert call_args[3] == "Hello"
    assert call_args[4] == "World"
    assert call_args[5] == [
        DEFAULT_ACTION_KEY,
        "",
        "open-btn",
        "Open",
        INLINE_REPLY_ACTION_KEY,
        "Reply",
    ]
    hints = call_args[6]
    assert hints["urgency"] == Variant("y", 2)
    assert hints["sound-file"] == Variant("s", sound_file.as_uri())
    assert hints["image-path"] == Variant("s", attachment_file.as_uri())
    assert hints[INLINE_REPLY_BUTTON_TEXT_KEY] == Variant("s", "Send")
    assert call_args[7] == 5000


@pytest.mark.asyncio
async def test_send_legacy_a_ss_hints_and_named_resources() -> None:
    backend = DBusDesktopNotifier("MyApp", app_icon=Icon(name="app-icon"))
    fake_iface = _make_fake_interface(hints_signature="a{ss}", notify_return=7)
    backend.interface = fake_iface  # type: ignore[assignment]

    notification = Notification(
        title="Legacy",
        message="Hints",
        urgency=Urgency.Low,
        icon=Icon(name="mail-unread"),
        sound=Sound(name="message-new-instant"),
        timeout=-1,
    )
    await backend.send(notification)

    call_args = fake_iface.call_notify.call_args.args
    assert call_args[2] == "mail-unread"
    assert call_args[6] == {"urgency": "0", "sound-name": "message-new-instant"}
    assert call_args[7] == -1


@pytest.mark.asyncio
async def test_send_icon_fallback_and_unsupported_hints(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Named app_icon used when notification.icon is None; unknown signature sends {}
    backend = DBusDesktopNotifier("MyApp", app_icon=Icon(name="system-app"))
    fake_iface = _make_fake_interface(hints_signature="a{si}", notify_return=9)
    backend.interface = fake_iface  # type: ignore[assignment]

    await backend.send(Notification(title="A", message="B"))
    call_args = fake_iface.call_notify.call_args.args
    assert call_args[2] == "system-app"
    assert call_args[6] == {}

    # Empty hints signature logs warning and skips call_notify
    backend_unsupported = DBusDesktopNotifier("MyApp", app_icon=None)
    iface_unsupported = _make_fake_interface(hints_signature=None)
    backend_unsupported.interface = iface_unsupported  # type: ignore[assignment]

    with caplog.at_level(logging.WARNING):
        await backend_unsupported.send(Notification(title="A", message="B"))

    assert "Notification server not supported" in caplog.text
    iface_unsupported.call_notify.assert_not_awaited()


@pytest.mark.asyncio
async def test_clear_handles_dbus_error_and_race_with_on_closed() -> None:
    backend = DBusDesktopNotifier("MyApp")
    fake_iface = _make_fake_interface(notify_return=55)
    backend.interface = fake_iface  # type: ignore[assignment]

    n0 = Notification(title="One", message="Body")
    await backend.send(n0)

    # DBusError (notification already closed on server) is ignored
    fake_iface.call_close_notification.side_effect = DBusError(
        "org.freedesktop.DBus.Error.Failed", "already closed"
    )
    await backend.clear(n0.identifier)
    assert (
        n0.identifier
        not in backend._platform_to_interface_notification_identifier.inverse
    )

    # Race: _on_closed removes identifier while call_close_notification is awaiting
    fake_iface.call_notify.return_value = 56
    n1 = Notification(title="Two", message="Body")
    await backend.send(n1)

    async def close_and_trigger_signal(pid: int) -> None:
        backend._on_closed(pid, NOTIFICATION_CLOSED_PROGRAMMATICALLY)

    fake_iface.call_close_notification.side_effect = close_and_trigger_signal
    await backend.clear(n1.identifier)
    assert (
        n1.identifier
        not in backend._platform_to_interface_notification_identifier.inverse
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reason",
    [
        NOTIFICATION_CLOSED_EXPIRED,
        NOTIFICATION_CLOSED_PROGRAMMATICALLY,
        NOTIFICATION_CLOSED_UNDEFINED,
    ],
)
async def test_on_closed_non_dismissed_reasons_do_not_invoke_callback(
    reason: int,
) -> None:
    backend = DBusDesktopNotifier("MyApp")
    backend.interface = _make_fake_interface(notify_return=77)  # type: ignore[assignment]

    on_dismissed = Mock()
    notification = Notification(
        title="Expire", message="Soon", on_dismissed=on_dismissed
    )
    await backend.send(notification)

    backend._on_closed(77, reason)

    on_dismissed.assert_not_called()
    assert 77 not in backend._platform_to_interface_notification_identifier


@pytest.mark.asyncio
async def test_on_reply_and_on_closed_dismissed() -> None:
    backend = DBusDesktopNotifier("MyApp")
    fake_iface = _make_fake_interface(notify_return=88)
    backend.interface = fake_iface  # type: ignore[assignment]

    on_replied = Mock()
    n_reply = Notification(
        title="Chat",
        message="Ping",
        reply_field=ReplyField(on_replied=on_replied),
    )
    await backend.send(n_reply)
    backend._on_reply(88, "Pong")
    on_replied.assert_called_once_with("Pong")
    assert 88 not in backend._platform_to_interface_notification_identifier

    fake_iface.call_notify.return_value = 89
    on_dismissed = Mock()
    n_dismiss = Notification(title="Dismiss", message="Me", on_dismissed=on_dismissed)
    await backend.send(n_dismiss)
    backend._on_closed(89, NOTIFICATION_CLOSED_DISMISSED)
    on_dismissed.assert_called_once()


@pytest.mark.asyncio
async def test_authorisation_lazy_init_clear_all_and_on_action() -> None:
    backend = DBusDesktopNotifier("MyApp")
    assert await backend.request_authorisation() is True
    assert await backend.has_authorisation() is True

    fake_iface = _make_fake_interface(notify_return=10)
    init_spy = AsyncMock(return_value=fake_iface)
    backend._init_dbus = init_spy  # type: ignore[method-assign]

    # Lazy init via _get_capabilities
    await backend._get_capabilities()
    init_spy.assert_awaited_once()

    # Lazy init via _send
    backend.interface = None
    init_spy.reset_mock()
    n0 = Notification(title="First", message="Body")
    await backend.send(n0)
    init_spy.assert_awaited_once()

    # Lazy init via _clear
    backend.interface = None
    init_spy.reset_mock()
    await backend.clear(n0.identifier)
    init_spy.assert_awaited_once()

    # _clear_all clears every tracked notification
    fake_iface.call_notify.side_effect = [20, 21]
    n1 = Notification(title="One", message="Body")
    n2 = Notification(title="Two", message="Body")
    await backend.send(n1)
    await backend.send(n2)
    await backend.clear_all()
    assert not backend._platform_to_interface_notification_identifier

    # _on_action for default click and button press
    fake_iface.call_notify.side_effect = [30, 31]
    on_clicked = Mock()
    on_button = Mock()
    n_click = Notification(title="Click", message="Body", on_clicked=on_clicked)
    n_btn = Notification(
        title="Btn",
        message="Body",
        buttons=(Button(title="Go", identifier="go", on_pressed=on_button),),
    )
    await backend.send(n_click)
    await backend.send(n_btn)

    backend._on_action(30, DEFAULT_ACTION_KEY)
    backend._on_action(31, "go")

    on_clicked.assert_called_once()
    on_button.assert_called_once()
