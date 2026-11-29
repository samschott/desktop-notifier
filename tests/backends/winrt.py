from __future__ import annotations

from typing import Any
from unittest.mock import Mock

from winrt.system import box_string
from winrt.windows.ui.notifications import (
    ToastActivatedEventArgs,
    ToastDismissalReason,
)

from desktop_notifier import DesktopNotifier
from desktop_notifier.backends.winrt import (
    BUTTON_ACTION_PREFIX,
    DEFAULT_ACTION,
    REPLY_ACTION,
    REPLY_TEXTBOX_NAME,
    WinRTDesktopNotifier,
)


def _make_boxed_activated_args(
    arguments: str, user_input: dict[str, object] | None = None
) -> Any:
    activated_args = Mock()
    activated_args.arguments = arguments
    activated_args.user_input = user_input
    boxed = Mock()
    boxed.as_.side_effect = lambda cls: (
        activated_args if cls is ToastActivatedEventArgs else None
    )
    return boxed


def simulate_clicked(notifier: DesktopNotifier, identifier: str) -> None:
    assert isinstance(notifier._backend, WinRTDesktopNotifier)
    sender: Any = Mock()
    sender.tag = identifier
    notifier._backend._on_activated(sender, _make_boxed_activated_args(DEFAULT_ACTION))
    dismissed_args: Any = Mock()
    dismissed_args.reason = ToastDismissalReason.APPLICATION_HIDDEN
    notifier._backend._on_dismissed(sender, dismissed_args)


def simulate_dismissed(notifier: DesktopNotifier, identifier: str) -> None:
    assert isinstance(notifier._backend, WinRTDesktopNotifier)
    sender: Any = Mock()
    sender.tag = identifier
    dismissed_args: Any = Mock()
    dismissed_args.reason = ToastDismissalReason.USER_CANCELED
    notifier._backend._on_dismissed(sender, dismissed_args)


def simulate_button_pressed(
    notifier: DesktopNotifier, identifier: str, button_identifier: str
) -> None:
    assert isinstance(notifier._backend, WinRTDesktopNotifier)
    sender: Any = Mock()
    sender.tag = identifier
    notifier._backend._on_activated(
        sender,
        _make_boxed_activated_args(BUTTON_ACTION_PREFIX + button_identifier),
    )


def simulate_replied(notifier: DesktopNotifier, identifier: str, reply: str) -> None:
    assert isinstance(notifier._backend, WinRTDesktopNotifier)
    sender: Any = Mock()
    sender.tag = identifier
    notifier._backend._on_activated(
        sender,
        _make_boxed_activated_args(
            REPLY_ACTION,
            user_input={REPLY_TEXTBOX_NAME: box_string(reply)},
        ),
    )
