"""Runnable example of the shared progress bar: eight steps, one deliberate failure."""

import time

try:
    from common.testlib.progress_bar import ProgressBar
except ImportError:
    from progress_bar import ProgressBar

STEPS = ["load config", "connect", "upload", "transcribe",
         "summarize", "notify", "cleanup", "done"]
OPTIONS = {"title": "example", "cell_width": 3}


def main():
    bar = ProgressBar(len(STEPS), options=OPTIONS)
    bar.start()
    failed = []
    for i, name in enumerate(STEPS):
        bar.begin(i, name)
        time.sleep(0.35)
        ok = name != "summarize"
        if not ok:
            failed.append(name)
        bar.record("ok" if ok else "fail")
        bar.say(f"[{i + 1}/{len(STEPS)}] {'PASS' if ok else 'FAIL'}  {name}")
    bar.stop()
    bar.redraw(end="\n")
    print(f"\n{len(STEPS) - len(failed)}/{len(STEPS)} passed"
          + (f" - failed: {', '.join(failed)}" if failed else ""))


if __name__ == "__main__":
    main()