from __future__ import annotations

import asyncio
import logging
import platform
import sys
import threading
import types
from unittest.mock import AsyncMock, Mock

import pytest
from packaging.version import Version

import desktop_notifier.main as main_module
from desktop_notifier import (
    DesktopNotifier,
    DesktopNotifierSync,
    Icon,
    Notification,
)
from desktop_notifier.backends.dummy import DummyNotificationCenter


def _install_stub_module(
    monkeypatch: pytest.MonkeyPatch, name: str, **attrs: object
) -> types.ModuleType:
    module = types.ModuleType(name)
    for key, value in attrs.items():
        setattr(module, key, value)
    monkeypatch.setitem(sys.modules, name, module)
    return module


def test_get_backend_class_darwin_signed_bundle(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    class FakeCocoa(DummyNotificationCenter):
        pass

    monkeypatch.setattr(platform, "system", lambda: "Darwin")
    _install_stub_module(
        monkeypatch,
        "desktop_notifier.backends.macos_support",
        macos_version=Version("14.0"),
        is_bundle=lambda: True,
        is_signed_bundle=lambda: True,
    )
    _install_stub_module(
        monkeypatch,
        "desktop_notifier.backends.macos",
        CocoaNotificationCenter=FakeCocoa,
    )

    with caplog.at_level(logging.WARNING):
        assert main_module.get_backend_class() is FakeCocoa
    assert not caplog.records


def test_get_backend_class_darwin_unsigned_bundle(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    class FakeCocoa(DummyNotificationCenter):
        pass

    monkeypatch.setattr(platform, "system", lambda: "Darwin")
    _install_stub_module(
        monkeypatch,
        "desktop_notifier.backends.macos_support",
        macos_version=Version("14.0"),
        is_bundle=lambda: True,
        is_signed_bundle=lambda: False,
    )
    _install_stub_module(
        monkeypatch,
        "desktop_notifier.backends.macos",
        CocoaNotificationCenter=FakeCocoa,
    )

    with caplog.at_level(logging.WARNING):
        assert main_module.get_backend_class() is FakeCocoa
    assert "signature of app bundle" in caplog.text


def test_get_backend_class_darwin_not_bundle(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(platform, "system", lambda: "Darwin")
    _install_stub_module(
        monkeypatch,
        "desktop_notifier.backends.macos_support",
        macos_version=Version("14.0"),
        is_bundle=lambda: False,
        is_signed_bundle=lambda: False,
    )

    with caplog.at_level(logging.WARNING):
        assert main_module.get_backend_class() is DummyNotificationCenter
    assert "app bundle" in caplog.text


def test_get_backend_class_darwin_old_version(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(platform, "system", lambda: "Darwin")
    _install_stub_module(
        monkeypatch,
        "desktop_notifier.backends.macos_support",
        macos_version=Version("10.13"),
        is_bundle=lambda: True,
        is_signed_bundle=lambda: True,
    )

    with caplog.at_level(logging.WARNING):
        assert main_module.get_backend_class() is DummyNotificationCenter
    assert "10.14" in caplog.text


def test_get_backend_class_linux(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeDBus(DummyNotificationCenter):
        pass

    monkeypatch.setattr(platform, "system", lambda: "Linux")
    _install_stub_module(
        monkeypatch,
        "desktop_notifier.backends.dbus",
        DBusDesktopNotifier=FakeDBus,
    )

    assert main_module.get_backend_class() is FakeDBus


def test_get_backend_class_windows_supported(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeWinRT(DummyNotificationCenter):
        pass

    monkeypatch.setattr(platform, "system", lambda: "Windows")
    monkeypatch.setattr(platform, "version", lambda: "10.0.19045")
    _install_stub_module(
        monkeypatch,
        "desktop_notifier.backends.winrt",
        WinRTDesktopNotifier=FakeWinRT,
    )

    assert main_module.get_backend_class() is FakeWinRT


def test_get_backend_class_windows_old(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(platform, "system", lambda: "Windows")
    monkeypatch.setattr(platform, "version", lambda: "6.1.7601")

    assert main_module.get_backend_class() is DummyNotificationCenter


def test_get_backend_class_unsupported_os(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(platform, "system", lambda: "FreeBSD")

    assert main_module.get_backend_class() is DummyNotificationCenter


@pytest.mark.asyncio
async def test_desktop_notifier_properties_and_auto_authorisation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        main_module, "get_backend_class", lambda: DummyNotificationCenter
    )

    with pytest.warns(DeprecationWarning, match="Notification limits"):
        dn = DesktopNotifier(app_name="InitialApp", notification_limit=5)

    assert dn.app_name == "InitialApp"
    dn.app_name = "UpdatedApp"
    assert dn.app_name == "UpdatedApp"

    new_icon = Icon(name="mail-unread")
    dn.app_icon = new_icon
    assert dn.app_icon == new_icon

    h_dispatched = Mock()
    h_clicked = Mock()
    h_dismissed = Mock()
    h_button = Mock()
    h_replied = Mock()

    dn.on_dispatched = h_dispatched
    dn.on_clicked = h_clicked
    dn.on_dismissed = h_dismissed
    dn.on_button_pressed = h_button
    dn.on_replied = h_replied

    assert dn.on_dispatched is h_dispatched
    assert dn.on_clicked is h_clicked
    assert dn.on_dismissed is h_dismissed
    assert dn.on_button_pressed is h_button
    assert dn.on_replied is h_replied

    auth_spy = AsyncMock(return_value=True)
    dn._backend.request_authorisation = auth_spy  # type: ignore[method-assign]

    await dn.send(title="First", message="Triggers auth")
    await dn.send(title="Second", message="Does not re-trigger auth")

    auth_spy.assert_awaited_once()
    assert await dn.has_authorisation() is True
    assert await dn.get_capabilities() == frozenset()


def test_desktop_notifier_sync_properties_and_methods(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        main_module, "get_backend_class", lambda: DummyNotificationCenter
    )

    dn = DesktopNotifierSync(app_name="SyncApp")
    try:
        assert dn.app_name == "SyncApp"
        dn.app_name = "SyncApp2"
        assert dn.app_name == "SyncApp2"

        new_icon = Icon(name="dialog-information")
        dn.app_icon = new_icon
        assert dn.app_icon == new_icon

        h_dispatched = Mock()
        h_clicked = Mock()
        h_dismissed = Mock()
        h_button = Mock()
        h_replied = Mock()

        dn.on_dispatched = h_dispatched
        dn.on_clicked = h_clicked
        dn.on_dismissed = h_dismissed
        dn.on_button_pressed = h_button
        dn.on_replied = h_replied

        assert dn.on_dispatched is h_dispatched
        assert dn.on_clicked is h_clicked
        assert dn.on_dismissed is h_dismissed
        assert dn.on_button_pressed is h_button
        assert dn.on_replied is h_replied

        assert dn.request_authorisation() is True
        assert dn.has_authorisation() is True
        assert dn.get_capabilities() == frozenset()

        notification = Notification(title="Sync", message="Direct")
        identifier = dn.send_notification(notification)
        assert identifier == notification.identifier
        assert identifier in dn.get_current_notifications()
        h_dispatched.assert_called_once_with(identifier)
    finally:
        dn._loop.close()


def test_desktop_notifier_sync_when_loop_already_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        main_module, "get_backend_class", lambda: DummyNotificationCenter
    )

    dn = DesktopNotifierSync(app_name="ThreadedSyncApp")
    started = threading.Event()

    def run_loop() -> None:
        asyncio.set_event_loop(dn._loop)
        dn._loop.call_soon(started.set)
        dn._loop.run_forever()

    thread = threading.Thread(target=run_loop, daemon=True)
    thread.start()
    assert started.wait(timeout=2.0)

    try:
        assert dn.has_authorisation() is True
        nid = dn.send(title="Threaded", message="Via run_coroutine_threadsafe")
        assert nid in dn.get_current_notifications()
        dn.clear(nid)
        assert nid not in dn.get_current_notifications()
    finally:
        dn._loop.call_soon_threadsafe(dn._loop.stop)
        thread.join(timeout=2.0)
        dn._loop.close()
