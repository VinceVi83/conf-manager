"""Generic colored progress bar for test suites (stdlib only: os/sys/threading)."""

import os
import sys
import threading

__all__ = ["BarOptions", "ProgressBar"]


class BarOptions:
    """Look & behaviour of a bar; every field has a default value."""

    DEFAULTS = {
        "title": "",
        "cell_width": 1,
        "max_cells": 48,
        "bar_width": 48,
        "filled": "█",
        "pending": "░",
        "running": "▓",
        "ok_color": "32",
        "fail_color": "31",
        "run_color": "33",
        "skip_color": "33",
        "show_counter": True,
        "show_percent": True,
        "spinner": "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏",
        "tick": 0.15,
    }

    def __init__(self, **overrides):
        for key, value in self.DEFAULTS.items():
            setattr(self, key, value)
        for key, value in overrides.items():
            if key not in self.DEFAULTS:
                raise KeyError(f"unknown bar option: {key!r} (see BarOptions.DEFAULTS)")
            setattr(self, key, value)

    @classmethod
    def coerce(cls, mapping):
        return cls(**dict(mapping or {}))


class ProgressBar:
    """In-place 0->100% progress bar with one colored cell per item."""

    def __init__(self, total, options=None, out=None, on=None, env="PROGRESS_BAR"):
        self.out = out if out is not None else sys.stdout
        if on is None:
            value = os.environ.get(env)
            on = value == "1" or (value != "0" and bool(self.out.isatty()))
        self.on = on
        self.color = on
        self.opts = BarOptions.coerce(options)
        self.total = total
        self.cells = []
        self.current = -1
        self.current_name = ""
        self._spin = 0
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        if not self.on:
            return
        self.redraw()
        if self.opts.spinner:
            self._thread = threading.Thread(target=self._animate, daemon=True)
            self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1)

    def begin(self, index, name=""):
        with self._lock:
            self.current = index
            self.current_name = name
            if self.on:
                self._draw()

    def record(self, outcome, end=""):
        with self._lock:
            self.cells.append(outcome)
            self.current = -1
            self.current_name = ""
            if self.on:
                self._draw(end=end)

    def say(self, line):
        with self._lock:
            if not self.on:
                self.out.write(line + "\n")
            else:
                self.out.write("\r\033[K" + line + "\n")
                self._draw()
            self.out.flush()

    def set_options(self, options):
        with self._lock:
            self.opts = BarOptions.coerce(options)
            if self.on:
                self._draw()

    def redraw(self, end=""):
        with self._lock:
            if self.on:
                self._draw(end=end)

    def paint(self, text, color):
        return self._paint(text, color)

    def _paint(self, text, color):
        return f"\033[{color}m{text}\033[0m" if self.color else text

    def _animate(self):
        while not self._stop.wait(self.opts.tick):
            with self._lock:
                if self.current >= 0:
                    self._spin += 1
                    self._draw()

    def _render(self):
        o = self.opts
        done = min(len(self.cells), self.total)
        colors = {"ok": o.ok_color, "fail": o.fail_color, "skip": o.skip_color}
        if o.cell_width and self.total <= o.max_cells:
            cells = []
            for i in range(self.total):
                if i < done:
                    cells.append(self._paint(o.filled * o.cell_width,
                                             colors.get(self.cells[i], o.fail_color)))
                elif i == self.current:
                    cells.append(self._paint(o.running * o.cell_width, o.run_color))
                else:
                    cells.append(o.pending * o.cell_width)
            bar = "".join(cells)
        else:
            filled = round(o.bar_width * done / self.total) if self.total else 0
            last = colors.get(self.cells[-1], o.ok_color) if self.cells else o.ok_color
            bar = self._paint(o.filled * filled, last) + o.pending * (o.bar_width - filled)
        text = (o.title + " ") if o.title else ""
        text += f"[{bar}]"
        if o.show_counter:
            text += f" {done}/{self.total}"
        if o.show_percent and self.total:
            text += f" ({round(100 * done / self.total)}%)"
        fails = sum(1 for c in self.cells if c == "fail")
        skips = sum(1 for c in self.cells if c == "skip")
        if fails:
            text += self._paint(f"  {fails} failed", o.fail_color)
        if skips:
            text += self._paint(f"  {skips} skipped", o.skip_color)
        if self.current >= 0 and o.spinner:
            text += f"  {o.spinner[self._spin % len(o.spinner)]}"
            text += f" {self.current_name}..." if self.current_name else "..."
        return text

    def _draw(self, end=""):
        self.out.write("\r\033[K" + self._render() + end)
        self.out.flush()
