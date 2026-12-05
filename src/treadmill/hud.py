"""A big on-screen overlay for the speed, shown briefly from the client (macOS only).

Uses AppKit through PyObjC, which Bleak already pulls in on macOS. Each
client process shows its own panel; a pid file lets a new panel replace
the previous one so rapid presses never stack.
"""

from __future__ import annotations

import contextlib
import os
import signal
import time
import warnings

from . import config

PID_FILE = config._config_dir() / "hud.pid"


def _replace_previous() -> None:
    with contextlib.suppress(FileNotFoundError, ValueError, ProcessLookupError, PermissionError):
        previous = int(PID_FILE.read_text())
        if previous != os.getpid():
            os.kill(previous, signal.SIGTERM)
    PID_FILE.parent.mkdir(parents=True, exist_ok=True)
    PID_FILE.write_text(str(os.getpid()))


def show(text: str, seconds: float = 1.2, size: float = 170) -> None:
    """Display ``text`` centred low on the main screen, then fade out."""
    try:
        import AppKit
        import Foundation
        import objc
    except ImportError:  # not macOS, or PyObjC missing
        return
    warnings.filterwarnings("ignore", category=objc.ObjCPointerWarning)

    _replace_previous()
    signal.signal(signal.SIGTERM, lambda *_: os._exit(0))

    app = AppKit.NSApplication.sharedApplication()
    app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyAccessory)

    label = AppKit.NSTextField.labelWithString_(text)
    label.setFont_(AppKit.NSFont.monospacedDigitSystemFontOfSize_weight_(size, AppKit.NSFontWeightBold))
    label.setTextColor_(AppKit.NSColor.whiteColor())
    label.sizeToFit()
    pad_x, pad_y = 80, 36
    width = label.frame().size.width + 2 * pad_x
    height = label.frame().size.height + 2 * pad_y

    screen = AppKit.NSScreen.mainScreen().frame()
    x = screen.origin.x + (screen.size.width - width) / 2
    y = screen.origin.y + screen.size.height * 0.18
    window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
        ((x, y), (width, height)), AppKit.NSWindowStyleMaskBorderless, AppKit.NSBackingStoreBuffered, False
    )
    window.setOpaque_(False)
    window.setBackgroundColor_(AppKit.NSColor.clearColor())
    window.setLevel_(AppKit.NSStatusWindowLevel)
    window.setIgnoresMouseEvents_(True)
    window.setHasShadow_(False)  # the shadow draws a thin border line around the panel
    window.setCollectionBehavior_(
        AppKit.NSWindowCollectionBehaviorCanJoinAllSpaces | AppKit.NSWindowCollectionBehaviorStationary
    )
    content = window.contentView()
    content.setWantsLayer_(True)
    content.layer().setBackgroundColor_(AppKit.NSColor.colorWithWhite_alpha_(0.08, 0.82).CGColor())
    content.layer().setCornerRadius_(40)
    label.setFrameOrigin_((pad_x, pad_y))
    content.addSubview_(label)
    window.orderFrontRegardless()

    run_loop = Foundation.NSRunLoop.currentRunLoop()

    def spin(duration: float) -> None:
        run_loop.runUntilDate_(Foundation.NSDate.dateWithTimeIntervalSinceNow_(duration))

    end = time.monotonic() + seconds
    while time.monotonic() < end:
        spin(0.05)
    for step in range(12, 0, -1):
        window.setAlphaValue_(step / 12)
        spin(0.025)
    window.orderOut_(None)
    with contextlib.suppress(FileNotFoundError, ValueError):
        if int(PID_FILE.read_text()) == os.getpid():
            PID_FILE.unlink()


def text_for(message: str) -> str:
    """Turn a daemon reply into something short enough for the overlay."""
    if message.startswith("starting at "):
        return "▶ " + message.removeprefix("starting at ")
    if message.startswith("already running at "):
        return message.removeprefix("already running at ")
    if message == "stopping":
        return "■ STOP"
    return message
