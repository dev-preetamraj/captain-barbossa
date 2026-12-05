"""Normalize wheel events to arrow keys, including on Apple's four-button curses."""

import curses
import re
import sys
import time
from contextlib import contextmanager

CLICK = curses.BUTTON1_CLICKED | curses.BUTTON1_DOUBLE_CLICKED
WHEEL_UP = getattr(curses, "BUTTON4_PRESSED", 0)
WHEEL_DOWN = getattr(curses, "BUTTON5_PRESSED", 0)
ESC_DELAY = 25
_SGR = re.compile(r"(\d{1,3});(\d{1,6});(\d{1,6})([Mm])")
_NO_MOUSE = (-1, 0)


def _timeout(screen, interval):
    millis = max(1, round(interval * 1000))
    screen.timeout(millis)
    return millis


def _mouse_mode(enable):
    seq = "\x1b[?1006h\x1b[?1000h" if enable else "\x1b[?1000l\x1b[?1006l"
    print(seq, end="", file=sys.stdout, flush=True)


class Mouse:
    def __init__(self, *, legacy=False):
        self.legacy = legacy
        self.pressed = self.last_click = None

    @contextmanager
    def reporting(self):
        if self.legacy:
            _mouse_mode(True)
        try:
            yield
        finally:
            if self.legacy:
                _mouse_mode(False)

    @contextmanager
    def suspended(self):
        if self.legacy:
            _mouse_mode(False)
            self.pressed = self.last_click = None
        try:
            yield
        finally:
            if self.legacy:
                _mouse_mode(True)

    def read(self, screen, timeout):
        """Return (key, mouse row, click bits); scrolls have no click bits."""
        key = screen.getch()
        if self.legacy and key == 27:
            return self._escape(screen, timeout)
        if key != curses.KEY_MOUSE:
            return key, *_NO_MOUSE
        try:
            _, _, y, _, buttons = curses.getmouse()
        except curses.error:
            return key, *_NO_MOUSE
        if buttons & WHEEL_UP:
            return curses.KEY_UP, *_NO_MOUSE
        if buttons & WHEEL_DOWN:
            return curses.KEY_DOWN, *_NO_MOUSE
        return key, y, buttons

    def _escape(self, screen, timeout):
        # Legacy curses discards wheel-down reports, so read SGR mouse reports directly.
        screen.timeout(ESC_DELAY)
        try:
            prefix = []
            for expected in (ord("["), ord("<")):
                code = screen.getch()
                if code != -1:
                    prefix.append(code)
                if code != expected:
                    for code in reversed(prefix):
                        curses.ungetch(code)
                    return 27, *_NO_MOUSE
            body = ""
            for _ in range(18):  # Maximum complete report after ESC [ <.
                code = screen.getch()
                if code in (ord("M"), ord("m")):
                    return self._sgr(body + chr(code))
                if code != ord(";") and not ord("0") <= code <= ord("9"):
                    if code != -1:
                        curses.ungetch(code)
                    break
                body += chr(code)
            return curses.KEY_MOUSE, *_NO_MOUSE
        finally:
            screen.timeout(timeout)

    def _sgr(self, report):
        match = _SGR.fullmatch(report)
        if not match:
            return curses.KEY_MOUSE, *_NO_MOUSE
        button, x, y = map(int, match.groups()[:3])
        if min(x, y) < 1:
            return curses.KEY_MOUSE, *_NO_MOUSE
        button &= ~28  # Ignore Shift, Alt, and Control modifier bits.
        down = match[4] == "M"
        if down and button in (64, 65):
            return (curses.KEY_UP if button == 64 else curses.KEY_DOWN), *_NO_MOUSE
        if button == 0:
            if down:
                self.pressed = (x, y)
            else:
                pressed, self.pressed = self.pressed, None
                if pressed == (x, y):
                    now = time.monotonic()
                    last = self.last_click
                    if last and last[:2] == (x, y) and now - last[2] <= 0.166:
                        self.last_click = None
                        return curses.KEY_MOUSE, y - 1, curses.BUTTON1_DOUBLE_CLICKED
                    self.last_click = (x, y, now)
                    return curses.KEY_MOUSE, y - 1, curses.BUTTON1_CLICKED
        return curses.KEY_MOUSE, *_NO_MOUSE
