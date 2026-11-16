import csv
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import process  # noqa: E402


def plays_df(rows):
    """(date, artist, song, plays, minutes, source) → the frame process.py works with."""
    out = []
    for date, artist, song, plays, minutes, source in rows:
        d = pd.Timestamp(date)
        out.append({"date": d, "year": d.year, "month": d.strftime("%Y-%m"), "weekday": d.day_name(),
                    "artist": artist, "song": song, "minutes": minutes, "Play Count": plays,
                    "Hours": "12", "Source Type": source, "source": source.lower()})
    return pd.DataFrame(out)


def write_base(out: Path, rows) -> None:
    df = plays_df(rows)
    files = {"artist-month.json": process.make_artist_month(df), "songs.json": process.make_songs(df),
             "weekday-month.json": process.make_weekday_month(df), "source-month.json": process.make_source_month(df),
             "hourly-month.json": process.make_hourly_month(df), "loops.json": process.make_loops(df)}
    for name, data in files.items():
        (out / name).write_text(json.dumps(data, ensure_ascii=False))


def write_export(path: Path, rows) -> None:
    """(YYYYMMDD, "Artist - Song", plays, minutes) → an Apple «Daily Tracks» CSV."""
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["Date Played", "Track Description", "Play Duration Milliseconds", "Play Count", "Hours", "Source Type"])
        for day, track, plays, minutes in rows:
            w.writerow([day, track, int(minutes * 60000), plays, "12", "IPHONE"])


BASE = [
    ("2009-07-10", "Viejo", "Una", 60, 240.0, "SPOTIFY"),    # Spotify: only git has it
    ("2021-11-10", "Medio", "Dos", 50, 150.0, "SPOTIFY"),    # overlaps the Apple export, still frozen
    ("2024-03-10", "Viejo", "Una", 6, 24.0, "SPOTIFY"),      # last frozen month
    ("2024-05-10", "Medio", "Dos", 300, 900.0, "IPHONE"),    # Apple: the export rebuilds it
    ("2025-05-10", "Medio", "Dos", 4, 12.0, "IPHONE"),       # the old export ended halfway through May
]
EXPORT = [
    ("20211110", "Medio - Dos", 99, 300.0),     # inside the frozen history: ignored
    ("20240510", "Medio - Dos", 300, 900.0),    # same as git
    ("20250510", "Medio - Dos", 10, 30.0),      # the whole month now
    ("20261005", "Nuevo - Tres", 5, 15.0),
]


class BuildOnBaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out = Path(self.tmp.name) / "data"
        self.out.mkdir()
        self.csv = Path(self.tmp.name) / "daily.csv"

    def tearDown(self):
        self.tmp.cleanup()

    def build(self, base=BASE, export=EXPORT):
        write_base(self.out, base)
        write_export(self.csv, export)
        with patch.object(process, "DAILY_TRACKS", self.csv):
            return process.build_on_base(self.out)

    def test_frozen_history_stays_and_later_months_come_from_the_export(self):
        out = self.build()
        am = {(r["a"], r["m"]): r["p"] for r in out["artist-month.json"]}
        self.assertEqual(am[("Viejo", "2009-07")], 60)
        self.assertEqual(am[("Medio", "2021-11")], 50)       # the export's 99 is ignored
        self.assertEqual(am[("Medio", "2025-05")], 10)
        self.assertEqual(am[("Nuevo", "2026-10")], 5)
        songs = {(r["a"], r["s"]): r["pm"] for r in out["songs.json"]}
        self.assertEqual(songs[("Medio", "Dos")]["2021-11"], [50, 150.0])
        self.assertEqual(songs[("Medio", "Dos")]["2025-05"][0], 10)
        sources = {(r["src"], r["m"]) for r in out["source-month.json"]}
        self.assertIn(("SPOTIFY", "2009-07"), sources)
        self.assertEqual(out["resurface.json"]["meta"]["recentCutoff"], "2026-04")

    def test_running_twice_gives_the_same_files(self):
        first = self.build()
        for name, data in first.items():
            (self.out / name).write_text(json.dumps(data, ensure_ascii=False))
        with patch.object(process, "DAILY_TRACKS", self.csv):
            second = process.build_on_base(self.out)
        self.assertEqual(first, second)

    def test_an_export_that_disagrees_with_git_is_refused(self):
        export = [row if row[0] != "20240510" else ("20240510", "Medio - Dos", 30, 90.0) for row in EXPORT]
        with self.assertRaises(SystemExit):
            self.build(export=export)

    def test_an_export_older_than_git_is_refused(self):
        with self.assertRaises(SystemExit):
            self.build(export=[r for r in EXPORT if r[0] < "20250101"])

    def test_without_the_base_nothing_is_written(self):
        write_export(self.csv, EXPORT)
        with patch.object(process, "DAILY_TRACKS", self.csv), self.assertRaises(SystemExit):
            process.build_on_base(self.out)


class ResurfaceTests(unittest.TestCase):
    def test_loved_before_and_silent_for_six_months(self):
        artist_month = [{"a": "Olvidado", "m": "2020-01", "h": 5.0, "p": 40, "s": 2},
                        {"a": "Vigente", "m": "2020-01", "h": 5.0, "p": 40, "s": 1},
                        {"a": "Vigente", "m": "2026-09", "h": 2.0, "p": 10, "s": 1}]
        songs = [{"a": "Olvidado", "s": "Hit", "pm": {"2020-01": [30, 90.0], "2020-02": [0, 0.5]}},
                 {"a": "Olvidado", "s": "Otra", "pm": {"2020-01": [10, 30.0]}},
                 {"a": "Vigente", "s": "Sigue", "pm": {"2020-01": [40, 120.0], "2026-09": [10, 30.0]}}]
        r = process.make_resurface(artist_month, songs)
        self.assertEqual(r["meta"]["recentCutoff"], "2026-03")
        self.assertEqual([a["artist"] for a in r["artists"]], ["Olvidado"])
        self.assertEqual(r["artists"][0]["topSongs"][0], {"song": "Hit", "plays": 30})
        self.assertEqual([(s["song"], s["totalPlays"], s["peakPeriod"], s["lastPlayed"]) for s in r["songs"]],
                         [("Hit", 30, "2020-01", "2020-02"), ("Otra", 10, "2020-01", "2020-01")])


if __name__ == "__main__":
    unittest.main()
