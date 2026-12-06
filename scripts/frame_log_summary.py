"""Auswertung des Rahmen-Logs fuer die Abnahme (Phase 111, E6, #1767).

Liest das Log des Dienstes (nur Metadaten, keine Bilddaten) und gibt je
Ausloesung aus: Ergebnis, Sekunden bis zur Anzeige (Portraet bzw.
Schockbild), Szene. Dazu: Haenger (Zyklus ohne Ende), Maximum gegen die
Grenze 95 s (A3/M7), gespeicherte Gemaelde (A6) und die FPS-Logzeilen.

Verwendung auf dem Rahmen-Pi::

    journalctl -u elder-berry-frame -o cat --since "2026-12-27 18:00" \\
        | .venv/bin/python scripts/frame_log_summary.py

Exit 0 = alle Zyklen beendet und Maximum <= Grenze, sonst 1.

"Anzeige" heisst: Portraet vollstaendig sichtbar (Tuer + 1,35 s Enthuellung)
bzw. Schockbild sichtbar (Rueckfall + 0,57 s), wie in house_animation.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

LIMIT_S = 95.0
REVEAL_VISIBLE_S = 1.35
SHOCK_VISIBLE_S = 0.57

_LINE = re.compile(
    r"^(?P<ts>\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3}) \[(?P<level>\w+)\] "
    r"(?P<name>[\w.]+): (?P<msg>.*)$"
)
_TRIGGER = re.compile(
    r"^Ausloesung (\d+): (Blitz und Aufnahme|Rueckfall ohne Aufnahme \((\w+)\))"
)
_PHASE = re.compile(r"^Portrait: (\w+) -> (\w+)")
_FAIL = re.compile(r"^Zyklus (\d+): Rueckfall \((\w+)\)")
_PAINT = re.compile(r"^Zyklus (\d+): Portraet nach ([\d.]+) s \(Szene (\w+)\)")
_FPS = re.compile(r"FPS \(Ueberblendung\): mittel ([\d.]+), min ([\d.]+)")


@dataclass
class Cycle:
    number: int
    start: datetime
    outcome: str = "offen"
    shown_s: float | None = None
    scene: str = "-"


@dataclass
class Summary:
    cycles: list[Cycle]
    saved: int
    fps_mean_min: float | None
    fps_min: float | None
    watchdog: int

    @property
    def hangs(self) -> list[Cycle]:
        return [c for c in self.cycles if c.shown_s is None]

    @property
    def max_s(self) -> float | None:
        values = [c.shown_s for c in self.cycles if c.shown_s is not None]
        return max(values) if values else None

    def passed(self, limit: float = LIMIT_S) -> bool:
        return not self.hangs and (self.max_s is None or self.max_s <= limit)


def _ts(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%d %H:%M:%S,%f")


def summarize(lines: Iterable[str]) -> Summary:
    cycles: list[Cycle] = []
    current: Cycle | None = None
    saved = watchdog = 0
    fps_means: list[float] = []
    fps_mins: list[float] = []
    for raw in lines:
        match = _LINE.match(raw.strip())
        if not match:
            continue
        when, msg = _ts(match["ts"]), match["msg"]
        if (m := _TRIGGER.match(msg)) is not None:
            current = Cycle(int(m[1]), when)
            cycles.append(current)
            if m[3]:
                # Rueckfall ohne Aufnahme: Die Zustandsmaschine loggt
                # "idle -> fallback" schon VOR dieser Zeile.
                current.outcome = f"rueckfall:{m[3]}"
                current.shown_s = SHOCK_VISIBLE_S
        elif (m := _PAINT.match(msg)) is not None and current is not None:
            current.scene = m[3]
        elif (m := _FAIL.match(msg)) is not None and current is not None:
            current.outcome = f"rueckfall:{m[2]}"
        elif (m := _PHASE.match(msg)) is not None and current is not None:
            seconds = (when - current.start).total_seconds()
            if m[2] == "reveal" and current.shown_s is None:
                current.outcome = "portraet"
                current.shown_s = seconds + REVEAL_VISIBLE_S
            elif m[2] == "fallback" and current.shown_s is None:
                if current.outcome == "offen":
                    current.outcome = "rueckfall:timeout"
                current.shown_s = seconds + SHOCK_VISIBLE_S
        elif msg.startswith("Gemaelde gespeichert"):
            saved += 1
        elif "Portrait-Zyklus haengt" in msg:
            watchdog += 1
        elif (m := _FPS.search(msg)) is not None:
            fps_means.append(float(m[1]))
            fps_mins.append(float(m[2]))
    return Summary(
        cycles=cycles,
        saved=saved,
        fps_mean_min=min(fps_means) if fps_means else None,
        fps_min=min(fps_mins) if fps_mins else None,
        watchdog=watchdog,
    )


def render(summary: Summary, limit: float = LIMIT_S) -> str:
    out = ["Nr  Start     Ergebnis                  bis Anzeige  Szene"]
    for c in summary.cycles:
        shown = "HAENGER" if c.shown_s is None else f"{c.shown_s:6.1f} s"
        out.append(
            f"{c.number:<3} {c.start:%H:%M:%S}  {c.outcome:<25} {shown:>11}  {c.scene}"
        )
    portraits = sum(1 for c in summary.cycles if c.outcome == "portraet")
    out.append("")
    out.append(
        f"Zyklen {len(summary.cycles)}, Portraets {portraits}, "
        f"Rueckfaelle {len(summary.cycles) - portraits - len(summary.hangs)}, "
        f"Haenger {len(summary.hangs)}, Watchdog {summary.watchdog}"
    )
    max_s = "-" if summary.max_s is None else f"{summary.max_s:.1f} s"
    out.append(f"Maximum bis Anzeige {max_s} (Grenze {limit:.0f} s)")
    out.append(f"Gemaelde gespeichert {summary.saved}")
    if summary.fps_mean_min is not None:
        out.append(
            f"FPS waehrend Animation: kleinster Mittelwert {summary.fps_mean_min:.1f}, "
            f"kleinster Wert {summary.fps_min:.1f}"
        )
    out.append("BESTANDEN" if summary.passed(limit) else "NICHT BESTANDEN")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Rahmen-Log fuer die Abnahme auswerten."
    )
    parser.add_argument("--limit", type=float, default=LIMIT_S, help="Grenze in s")
    args = parser.parse_args(argv)
    summary = summarize(sys.stdin)
    print(render(summary, args.limit))
    return 0 if summary.passed(args.limit) else 1


if __name__ == "__main__":
    sys.exit(main())
