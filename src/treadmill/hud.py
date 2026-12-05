"""A big on-screen overlay for the speed, shown briefly from the client (macOS only).

Uses AppKit through PyObjC, which Bleak already pulls in on macOS. The
first client to show the overlay keeps it on screen and listens on a Unix
socket; later clients just send their text, which replaces the label in
place and extends the display time, so rapid presses never blink.
"""

from __future__ import annotations

import contextlib
import select
import socket
import subprocess
import sys
import time
import warnings

from . import config

SOCKET_PATH = config._config_dir() / "hud.sock"
# Wire format over the HUD socket: "<how long>|<text>", where <how long> is
# "hold" (stay until the next message), a number of seconds, or empty for the default.
MAX_HOLD = 60.0  # safety net for a held message if the daemon never reports back
DEFAULT_SECONDS = 1.2
FONT_SCALE = 0.09  # font size as a fraction of the screen height, so laptops and big displays match


def text_for(message: str) -> str:
    """Turn a daemon reply into something short enough for the overlay."""
    if message.startswith("starting at "):
        return "▶ " + message.removeprefix("starting at ")
    if message.startswith("already running at "):
        return message.removeprefix("already running at ")
    if message == "stopping":
        return "■ STOP"
    return message


def notify(text: str, hold: bool = False, seconds: float | None = None) -> None:
    """Show ``text`` without blocking: update a live overlay or spawn a detached one.

    With ``hold`` the text stays on screen until the next message (or
    ``MAX_HOLD``), for a pending value that is still unconfirmed. ``seconds``
    sets how long a normal message stays before fading.
    """
    how_long = "hold" if hold else ("" if seconds is None else f"{seconds:g}")
    message = f"{how_long}|{text}"
    if _send_to_existing(message):
        return
    with contextlib.suppress(OSError):
        subprocess.Popen(
            [sys.executable, "-m", "treadmill.hud", message],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )


def _send_to_existing(text: str) -> bool:
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.3)
            sock.connect(str(SOCKET_PATH))
            sock.sendall(text.encode() + b"\n")
        return True
    except OSError:
        return False


def _listen() -> socket.socket | None:
    SOCKET_PATH.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(FileNotFoundError):
        SOCKET_PATH.unlink()  # stale: nobody answered on it
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        server.bind(str(SOCKET_PATH))
    except OSError:
        server.close()
        return None
    server.listen(8)
    server.setblocking(False)
    return server


def show(text: str, seconds: float = DEFAULT_SECONDS) -> None:
    """Display ``text`` centred low on the main screen; reuse the overlay if one is up."""
    if _send_to_existing(text):
        return
    server = _listen()
    if server is None:  # lost a race with another client that just became the owner
        if not _send_to_existing(text):
            return
        return
    try:
        _run_overlay(server, text, seconds)
    finally:
        server.close()
        with contextlib.suppress(FileNotFoundError):
            SOCKET_PATH.unlink()


def _run_overlay(server: socket.socket, text: str, seconds: float) -> None:
    try:
        import AppKit
        import Foundation
        import objc
    except ImportError:  # not macOS, or PyObjC missing
        return
    warnings.filterwarnings("ignore", category=objc.ObjCPointerWarning)

    app = AppKit.NSApplication.sharedApplication()
    app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyAccessory)

    screen = AppKit.NSScreen.mainScreen().frame()
    font_size = round(screen.size.height * FONT_SCALE)
    pad_x, pad_y = round(font_size * 0.47), round(font_size * 0.22)

    label = AppKit.NSTextField.labelWithString_(text)
    label.setFont_(AppKit.NSFont.monospacedDigitSystemFontOfSize_weight_(font_size, AppKit.NSFontWeightBold))
    label.setTextColor_(AppKit.NSColor.whiteColor())
    label.setFrameOrigin_((pad_x, pad_y))
    window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
        ((0, 0), (10, 10)), AppKit.NSWindowStyleMaskBorderless, AppKit.NSBackingStoreBuffered, False
    )
    window.setOpaque_(False)
    window.setBackgroundColor_(AppKit.NSColor.clearColor())
    window.setLevel_(AppKit.NSStatusWindowLevel)
    window.setIgnoresMouseEvents_(True)
    window.setHasShadow_(False)
    window.setCollectionBehavior_(
        AppKit.NSWindowCollectionBehaviorCanJoinAllSpaces | AppKit.NSWindowCollectionBehaviorStationary
    )
    content = window.contentView()
    content.setWantsLayer_(True)
    NORMAL_BG = AppKit.NSColor.colorWithWhite_alpha_(0.08, 0.82)
    content.layer().setCornerRadius_(round(font_size * 0.3))
    content.addSubview_(label)

    def layout(new_text: str) -> None:
        error = new_text.startswith("✕")
        content.layer().setBackgroundColor_(
            (
                AppKit.NSColor.colorWithRed_green_blue_alpha_(0.55, 0.1, 0.1, 0.88) if error else NORMAL_BG
            ).CGColor()
        )
        label.setStringValue_(new_text)
        label.sizeToFit()
        width = label.frame().size.width + 2 * pad_x
        height = label.frame().size.height + 2 * pad_y
        x = screen.origin.x + (screen.size.width - width) / 2
        y = screen.origin.y + screen.size.height * 0.18
        window.setFrame_display_(((x, y), (width, height)), True)
        label.setFrameOrigin_((pad_x, pad_y))

    window.setAlphaValue_(1.0)
    window.orderFrontRegardless()

    run_loop = Foundation.NSRunLoop.currentRunLoop()

    def spin(duration: float) -> None:
        run_loop.runUntilDate_(Foundation.NSDate.dateWithTimeIntervalSinceNow_(duration))

    def poll() -> str | None:
        """Return the newest text sent by another client, if any."""
        newest = None
        while True:
            ready, _, _ = select.select([server], [], [], 0)
            if not ready:
                return newest
            conn, _ = server.accept()
            with conn:
                conn.settimeout(0.2)
                with contextlib.suppress(OSError):
                    data = conn.recv(4096)
                    if data:
                        newest = data.decode(errors="replace").strip() or newest

    def deadline(message: str) -> tuple[str, float]:
        how_long, sep, body = message.partition("|")
        if not sep:
            return message, time.monotonic() + seconds
        if how_long == "hold":
            return body, time.monotonic() + MAX_HOLD
        try:
            return body, time.monotonic() + (float(how_long) if how_long else seconds)
        except ValueError:
            return body, time.monotonic() + seconds

    text, end = deadline(text)
    layout(text)
    alpha = 1.0
    while True:
        if (new_text := poll()) is not None:
            new_text, end = deadline(new_text)
            layout(new_text)
            alpha = 1.0
            window.setAlphaValue_(alpha)
        now = time.monotonic()
        if now >= end:
            alpha -= 1 / 12
            if alpha <= 0:
                break
            window.setAlphaValue_(alpha)
        spin(0.03)
    window.orderOut_(None)


if __name__ == "__main__":
    show(" ".join(sys.argv[1:]) or "treadmill")  # may carry the "<how long>|" prefix from notify()
