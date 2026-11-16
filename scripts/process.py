"""
Process Apple Music data exports into JSON files for the analytics microsite.
Source: data/Apple Music - Play History Daily Tracks.csv
Output: app/public/data/*.json

Generates two core files optimised for client-side filtering:
  - artist-month.json  : every artist × month  → {hours, plays, songs}
  - songs.json         : every artist × song   → {plays, minutes, months:[]}
Plus lightweight helpers: weekday-month.json, source-month.json

Two modes, chosen by what is in data/:
  - With the raw Spotify history in data/spotify/: everything is rebuilt from scratch.
  - Without it (the normal case since the raw data was lost in October 2026): the history up
    to historico.FROZEN_UNTIL is taken as it is from the JSONs in git, and every later
    month is rebuilt from the Apple export.
"""

import json
import os
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from historico import FROZEN_UNTIL, export_start, month_shift  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
OUT_DIR = ROOT / "app" / "public" / "data"

DAILY_TRACKS = DATA_DIR / "Apple Music - Play History Daily Tracks.csv"
SPOTIFY_DIR = DATA_DIR / "spotify"


def load_apple_music() -> pd.DataFrame:
    """Load and clean Apple Music data."""
    df = pd.read_csv(DAILY_TRACKS)

    df["date"] = pd.to_datetime(df["Date Played"].astype(str), format="%Y%m%d")
    df["year"] = df["date"].dt.year
    df["month"] = df["date"].dt.to_period("M").astype(str)
    df["weekday"] = df["date"].dt.day_name()

    split = df["Track Description"].str.split(" - ", n=1, expand=True)
    df["artist"] = split[0]
    df["song"] = split[1]

    # Normalize artist names
    artist_map = {"ROSALÍA": "Rosalía", "Rosalía": "Rosalía"}
    for pattern, replacement in artist_map.items():
        df.loc[df["artist"].str.contains(pattern, na=False), "artist"] = replacement

    df["minutes"] = df["Play Duration Milliseconds"] / 1000 / 60

    # Apple Music Hours field is already local time of wherever the user was — no conversion needed

    # Filter noise
    noise_hours = {"0", "1", "2", "3", "4", "5", "6", "22", "23"}
    ipad_noise = (df["Source Type"] == "IPAD") & (df["Hours"].astype(str).isin(noise_hours))
    df = df[~ipad_noise].copy()
    df = df[~df["artist"].isin(["RNE R5 TN", "BBC Radio 6 Music", "Wp Sounds"])].copy()

    # Cap La Perla loop
    loop_mask = (
        (df["song"] == "La Perla")
        & (df["artist"] == "Sofia Kourtesis")
        & (df["Date Played"] == 20220405)
        & (df["Play Count"] >= 30)
    )
    if loop_mask.any():
        original = df.loc[loop_mask, "Play Count"].sum()
        df.loc[loop_mask, "Play Count"] = 5
        df.loc[loop_mask, "minutes"] = df.loc[loop_mask, "Play Duration Milliseconds"] / 1000 / 60 * (5 / original)
        print(f"  Capped loop session: La Perla 2022-04-05 ({original} → 5 plays)")

    df["source"] = "apple"
    return df[["date", "year", "month", "weekday", "artist", "song", "minutes",
               "Play Count", "Hours", "Source Type", "source"]].copy()


def load_spotify() -> pd.DataFrame:
    """Load Spotify extended streaming history and normalise to same schema."""
    if not SPOTIFY_DIR.exists():
        return pd.DataFrame()

    all_entries = []
    for f in sorted(SPOTIFY_DIR.glob("Streaming_History_Audio_*.json")):
        all_entries.extend(json.loads(f.read_text()))

    if not all_entries:
        return pd.DataFrame()

    df = pd.DataFrame(all_entries)

    # Only music (not podcasts/audiobooks)
    df = df[df["master_metadata_track_name"].notna()].copy()

    # Skip very short plays (<30s = likely skips)
    df = df[df["ms_played"] >= 30000].copy()

    # Convert UTC to local time based on conn_country
    # So hour-of-day reflects actual daily routine wherever the user was
    COUNTRY_UTC_OFFSET = {
        "CO": -5, "ES": 1, "PE": -5, "CZ": 1, "FR": 1, "DE": 1,
        "GB": 0, "US": -5, "MX": -6, "PT": 0, "IT": 1, "NL": 1,
    }
    df["_utc"] = pd.to_datetime(df["ts"])
    df["_offset"] = df["conn_country"].map(COUNTRY_UTC_OFFSET).fillna(0)
    df["date"] = df["_utc"] + pd.to_timedelta(df["_offset"], unit="h")
    df["date"] = df["date"].dt.tz_localize(None)
    df.drop(columns=["_utc", "_offset"], inplace=True)
    df["year"] = df["date"].dt.year
    df["month"] = df["date"].dt.to_period("M").astype(str)
    df["weekday"] = df["date"].dt.day_name()
    df["artist"] = df["master_metadata_album_artist_name"]
    df["song"] = df["master_metadata_track_name"]
    df["minutes"] = df["ms_played"] / 1000 / 60
    df["Play Count"] = 1  # Each Spotify entry is a single play
    df["Hours"] = df["date"].dt.hour
    df["Source Type"] = "SPOTIFY"
    df["source"] = "spotify"

    # Drop entries with no artist
    df = df[df["artist"].notna()].copy()

    # Normalize artist names
    artist_map = {"ROSALÍA": "Rosalía", "Rosalía": "Rosalía"}
    for pattern, replacement in artist_map.items():
        df.loc[df["artist"].str.contains(pattern, na=False), "artist"] = replacement

    # Dedupe by timestamp + track (some files overlap)
    df = df.drop_duplicates(subset=["ts", "song", "artist"])

    return df[["date", "year", "month", "weekday", "artist", "song", "minutes",
               "Play Count", "Hours", "Source Type", "source"]].copy()


def load_all_tracks() -> pd.DataFrame:
    """Load and merge Apple Music + Spotify data."""
    apple = load_apple_music()
    print(f"  Apple Music: {len(apple):,} rows")

    spotify = load_spotify()
    if len(spotify) > 0:
        print(f"  Spotify: {len(spotify):,} rows")
        df = pd.concat([apple, spotify], ignore_index=True)
    else:
        df = apple

    df = global_filters(df)
    df = df.sort_values("date").reset_index(drop=True)
    print(f"  Combined: {len(df):,} rows, {df['date'].min().date()} → {df['date'].max().date()}")
    return df


def global_filters(df: pd.DataFrame) -> pd.DataFrame:
    """Filters that apply to every source."""
    df = df[~df["artist"].isin(["Wp Sounds"])].copy()
    return df[~(df["song"] == "Rain Sounds")].copy()


# ---------------------------------------------------------------------------
# Core aggregations for client-side filtering
# ---------------------------------------------------------------------------

def make_artist_month(df: pd.DataFrame) -> list[dict]:
    """Every artist × month with hours, plays, unique songs."""
    agg = (
        df.groupby(["artist", "month"])
        .agg(
            h=("minutes", lambda x: round(x.sum() / 60, 3)),
            p=("Play Count", "sum"),
            s=("song", "nunique"),
        )
        .reset_index()
        .rename(columns={"artist": "a", "month": "m"})
    )
    # Drop rows with 0 hours and 0 plays (pure skips)
    agg = agg[(agg["h"] > 0) | (agg["p"] > 0)]
    # Convert plays to int
    agg["p"] = agg["p"].astype(int)
    agg["s"] = agg["s"].astype(int)
    return agg.to_dict(orient="records")


def make_songs(df: pd.DataFrame) -> list[dict]:
    """Every artist × song with per-month plays and minutes.

    Format: {a, s, pm: {month: [plays, minutes]}}
    This lets the client compute totals for any time range.
    """
    agg = (
        df.groupby(["artist", "song", "month"])
        .agg(
            p=("Play Count", "sum"),
            min=("minutes", lambda x: round(x.sum(), 1)),
        )
        .reset_index()
    )
    agg["p"] = agg["p"].astype(int)

    # Build nested structure: {artist, song} -> {month: [plays, mins]}
    rows = []
    for (artist, song), grp in agg.groupby(["artist", "song"]):
        pm = {}
        for _, r in grp.iterrows():
            pm[r["month"]] = [r["p"], r["min"]]
        rows.append({"a": artist, "s": song, "pm": pm})

    # Sort by total plays descending
    rows.sort(key=lambda r: sum(v[0] for v in r["pm"].values()), reverse=True)
    return rows


def make_weekday_month(df: pd.DataFrame) -> list[dict]:
    """Artist × weekday × month → hours, for filtering by artist + period."""
    agg = (
        df.groupby(["artist", "weekday", "month"])
        .agg(h=("minutes", lambda x: round(x.sum() / 60, 3)))
        .reset_index()
        .rename(columns={"artist": "a", "weekday": "w", "month": "m"})
    )
    agg = agg[agg["h"] > 0]
    return agg.to_dict(orient="records")


def make_source_month(df: pd.DataFrame) -> list[dict]:
    """Artist × source × month → hours + plays."""
    agg = (
        df.groupby(["artist", "Source Type", "month"])
        .agg(
            h=("minutes", lambda x: round(x.sum() / 60, 3)),
            p=("Play Count", "sum"),
        )
        .reset_index()
        .rename(columns={"artist": "a", "Source Type": "src", "month": "m"})
    )
    agg["p"] = agg["p"].astype(int)
    agg = agg[(agg["h"] > 0) | (agg["p"] > 0)]
    return agg.to_dict(orient="records")


def make_hourly_month(df: pd.DataFrame) -> list[dict]:
    """Hour × month → plays + minutes."""
    agg = (
        df.groupby(["Hours", "month"])
        .agg(
            p=("Play Count", "sum"),
            min=("minutes", lambda x: round(x.sum(), 1)),
        )
        .reset_index()
        .rename(columns={"Hours": "hr", "month": "m"})
    )
    agg["p"] = agg["p"].astype(int)
    return agg.to_dict(orient="records")


# ---------------------------------------------------------------------------
# Genre enrichment from MusicBrainz data
# ---------------------------------------------------------------------------

# Tags that are NOT genres — filter these out
NON_GENRE_TAGS = {
    # Countries / regions
    "american", "british", "uk", "usa", "german", "french", "japanese", "swedish",
    "australian", "canadian", "spanish", "italian", "irish", "brazilian", "colombian",
    "korean", "norwegian", "finnish", "icelandic", "belgian", "dutch", "mexican",
    "new zealand", "scottish", "welsh", "argentinian", "chilean", "cuban",
    "britannique", "united states", "united kingdom",
    # Descriptors, not genres
    "vocalist", "singer-songwriter", "female vocals", "male vocals", "icon",
    "trumpet", "guitar", "piano", "bass", "drums", "saxophone",
    "2000s", "2010s", "1990s", "1980s", "1970s", "1960s",
    "classic pop and rock", "campfire", "passionate", "mellow", "energetic",
    "united states", "seen live",
}

# Correct known misclassifications: use the most specific/accurate tag
GENRE_OVERRIDES: dict[str, list[str]] = {
    "Miles Davis": ["jazz", "jazz fusion", "modal jazz"],
    "Kendrick Lamar": ["hip hop", "rap", "west coast hip hop"],
    "Beyoncé": ["r&b", "pop", "dance"],
    "Kanye West": ["hip hop", "rap", "experimental hip hop"],
}

def make_artist_genres(enriched_path: Path, discogs_path: Path) -> list[dict]:
    """Load MusicBrainz enrichment + Discogs styles → artist genres mapping.

    Strategy: MusicBrainz as base, Discogs to fill gaps and add specificity.
    - Artists with MB genres: keep MB tags, append up to 2 Discogs styles
    - Artists without MB genres: use top 3 Discogs styles
    - Artists only in Discogs: add with their styles

    Returns: [{a: artist, g: [genres], country: "XX", type: "Group|Person"}]
    """
    # Load Discogs styles lookup
    discogs_map: dict[str, list[str]] = {}
    if discogs_path.exists():
        for entry in json.loads(discogs_path.read_text()):
            styles = entry.get("styles", [])
            if styles:
                discogs_map[entry["artist"]] = styles
        print(f"  Discogs: {len(discogs_map)} artists with styles")

    if not enriched_path.exists():
        print("  No MusicBrainz enrichment file found")
        # Fall back to Discogs only
        result = []
        for artist, styles in discogs_map.items():
            result.append({"a": artist, "g": styles[:3]})
        return result

    enriched = json.loads(enriched_path.read_text())
    seen = set()
    result = []
    mb_filled = 0
    dg_filled = 0
    dg_extended = 0

    for entry in enriched:
        artist = entry["artist"]
        seen.add(artist)

        # Use override if available
        if artist in GENRE_OVERRIDES:
            tags = GENRE_OVERRIDES[artist]
        else:
            tags = [t for t in entry.get("tags", []) if t.lower() not in NON_GENRE_TAGS][:3]

        # Complement with Discogs
        dg_styles = discogs_map.get(artist, [])
        if not tags and dg_styles:
            # No MB genres → use Discogs
            tags = [s.lower() for s in dg_styles[:3]]
            dg_filled += 1
        elif tags and dg_styles:
            # Has MB genres → add up to 2 distinct Discogs styles
            existing = {t.lower() for t in tags}
            extras = [s.lower() for s in dg_styles if s.lower() not in existing][:2]
            if extras:
                tags = tags + extras
                dg_extended += 1
            mb_filled += 1
        else:
            mb_filled += 1

        item = {
            "a": artist,
            "g": tags,
            "country": entry.get("country"),
            "type": entry.get("type"),
            "begin": entry.get("beginYear"),
        }
        if tags or item["country"] or item["begin"]:
            result.append(item)

    # Add Discogs-only artists (not in MusicBrainz)
    dg_only = 0
    for artist, styles in discogs_map.items():
        if artist not in seen:
            result.append({"a": artist, "g": [s.lower() for s in styles[:3]]})
            dg_only += 1

    print(f"  Genres: {mb_filled} MB-only, {dg_filled} Discogs-filled, {dg_extended} MB+Discogs, {dg_only} Discogs-only")
    return result


# ---------------------------------------------------------------------------
# Loops: songs played multiple times in a single day
# ---------------------------------------------------------------------------

def make_loops(df: pd.DataFrame) -> list[dict]:
    """Songs played 3+ times in a listening day (6am–6am window).

    Plays between midnight and 5:59 are assigned to the previous day,
    so a "listening day" runs from 6:00 to 5:59 next morning (~18h active window).

    Returns list of {a, s, d (date YYYY-MM-DD), m (month), p (play count)}.
    Sorted by play count descending.
    """
    loops_df = df[df["song"].notna()].copy()

    # Shift plays before 6am to previous day
    hour = loops_df["date"].dt.hour
    loops_df["day"] = loops_df["date"].dt.date
    loops_df.loc[hour < 6, "day"] = (loops_df.loc[hour < 6, "date"] - pd.Timedelta(days=1)).dt.date

    # Group by artist + song + day, sum play counts
    result = (
        loops_df.groupby(["artist", "song", "day", "month"])
        .agg(p=("Play Count", "sum"))
        .reset_index()
    )

    # Keep only days with 3+ plays (real loops, not just 2 listens)
    result = result[result["p"] >= 3].copy()

    result["d"] = pd.to_datetime(result["day"]).dt.strftime("%Y-%m-%d")
    result = result.rename(columns={"artist": "a", "song": "s", "month": "m"})
    result = result[["a", "s", "d", "m", "p"]].sort_values("p", ascending=False)
    result["p"] = result["p"].astype(int)

    return result.to_dict(orient="records")


# ---------------------------------------------------------------------------
# Recommendations: resurface
# ---------------------------------------------------------------------------

def make_resurface(artist_month: list[dict], songs: list[dict], recent_months: int = 6,
                   min_past_hours: float = 2) -> dict:
    """Artists and songs that were loved in the past but dropped off recently.

    Built from artist-month.json and songs.json rows, so it works without the raw plays.

    Returns:
        {
            "artists": [{artist, peakHours, peakPeriod, lastPlayed, totalHours, topSongs}],
            "songs": [{artist, song, peakPlays, peakPeriod, lastPlayed, totalPlays}]
        }
    """
    last = max(r["m"] for r in artist_month)
    cutoff = month_shift(last, -recent_months)

    # --- Artists ---
    months_by_artist: dict[str, dict[str, float]] = {}
    for r in artist_month:
        months_by_artist.setdefault(r["a"], {})[r["m"]] = r["h"]
    song_plays: dict[str, dict[str, int]] = {}
    for r in songs:
        song_plays.setdefault(r["a"], {})[r["s"]] = sum(v[0] for v in r["pm"].values())

    artist_results = []
    for artist in sorted(months_by_artist):
        months = months_by_artist[artist]
        past_hours = sum((h for m, h in months.items() if m < cutoff), 0.0)
        recent_hours = sum((h for m, h in months.items() if m >= cutoff), 0.0)
        if not any(m < cutoff for m in months) or past_hours < min_past_hours or recent_hours >= 1:
            continue
        peak = sorted(months, key=lambda m: -months[m])[:3]
        top = sorted(song_plays.get(artist, {}).items(), key=lambda kv: -kv[1])[:5]
        artist_results.append({
            "artist": artist,
            "totalHours": round(past_hours, 1),
            "peakHours": round(sum(months[m] for m in peak), 1),
            "peakPeriod": f"{min(peak)} — {max(peak)}" if len(peak) > 1 else peak[0],
            "lastPlayed": max(months),
            "recentHours": round(recent_hours, 2),
            "topSongs": [{"song": song, "plays": plays} for song, plays in top],
        })
    artist_results.sort(key=lambda x: x["totalHours"], reverse=True)

    # --- Songs: at least 10 past plays, none recent ---
    song_results = []
    for r in sorted(songs, key=lambda r: (r["a"], r["s"])):
        plays = {m: v[0] for m, v in r["pm"].items()}
        past = sum(p for m, p in plays.items() if m < cutoff)
        if not any(m < cutoff for m in plays) or past < 10 or sum(p for m, p in plays.items() if m >= cutoff):
            continue
        song_results.append({
            "artist": r["a"],
            "song": r["s"],
            "totalPlays": past,
            "peakPeriod": max(sorted(plays), key=lambda m: plays[m]),
            "lastPlayed": max(plays),
        })
    song_results.sort(key=lambda x: x["totalPlays"], reverse=True)

    return {
        "artists": artist_results[:50],
        "songs": song_results[:80],
        "meta": {"recentCutoff": cutoff, "recentMonths": recent_months},
    }


# ---------------------------------------------------------------------------
# Without the raw Spotify history: build on the JSONs in git
# ---------------------------------------------------------------------------

BASE_FILES = ["artist-month.json", "songs.json", "weekday-month.json", "source-month.json",
              "hourly-month.json", "loops.json"]
SORT_KEYS = {"artist-month.json": ("a", "m"), "weekday-month.json": ("a", "w", "m"),
             "source-month.json": ("a", "src", "m")}


def merge_rows(base: list[dict], new: list[dict], since: str, keys: tuple | None = None) -> list[dict]:
    """Base rows before `since` + rows computed from the export from `since` on."""
    rows = [r for r in base if r["m"] < since] + new
    if keys:
        rows.sort(key=lambda r: tuple(r[k] for k in keys))
    return rows


def merge_songs(base: list[dict], new: list[dict], since: str) -> list[dict]:
    """songs.json keeps one row per song with its months inside: merge month by month."""
    months: dict[tuple[str, str], dict] = {}
    for r in base:
        kept = {m: v for m, v in r["pm"].items() if m < since}
        if kept:
            months[(r["a"], r["s"])] = kept
    for r in new:
        months.setdefault((r["a"], r["s"]), {}).update(r["pm"])
    rows = [{"a": a, "s": s, "pm": dict(sorted(pm.items()))} for (a, s), pm in sorted(months.items())]
    rows.sort(key=lambda r: sum(v[0] for v in r["pm"].values()), reverse=True)
    return rows


def plays_by_month(rows: list[dict]) -> dict[str, int]:
    out: dict[str, int] = {}
    for r in rows:
        out[r["m"]] = out.get(r["m"], 0) + r["p"]
    return out


def check_overlap(base_am: list[dict], new_am: list[dict], since: str, base_last: str) -> None:
    """Months both the base and the export have (Apple only) must agree; the base's last month
    is left out because the old export may have ended halfway through it."""
    base, new = plays_by_month(base_am), plays_by_month(new_am)
    months = [m for m in sorted(base) if since <= m < base_last]
    if not months:
        return
    total_base, total_new = sum(base[m] for m in months), sum(new.get(m, 0) for m in months)
    print(f"  Solape {months[0]} → {months[-1]}: {total_base:,} escuchas en git, {total_new:,} en el export")
    off = [(m, base[m], new.get(m, 0)) for m in months if base[m] >= 200 and abs(new.get(m, 0) - base[m]) > 0.3 * base[m]]
    if abs(total_new - total_base) > 0.1 * total_base or off:
        detail = "; ".join(f"{m}: {b:,} → {n:,}" for m, b, n in off[:6])
        sys.exit(f"El export no cuadra con lo que hay en git en los meses que comparten "
                 f"({total_base:,} → {total_new:,} escuchas{'; ' + detail if detail else ''}). No escribo nada.")


def build_on_base(out_dir: Path | None = None) -> dict:
    """Outputs = what git has up to FROZEN_UNTIL + the Apple export from the next month on."""
    out_dir = out_dir or OUT_DIR
    base = {}
    for name in BASE_FILES:
        path = out_dir / name
        if not path.exists():
            sys.exit(f"Falta {name} en {out_dir}: es la única copia del historial anterior a "
                     f"{month_shift(FROZEN_UNTIL, 1)}, así que no escribo nada.")
        base[name] = json.loads(path.read_text())
    base_months = sorted({r["m"] for r in base["artist-month.json"]})
    if not base_months or base_months[0] > "2009-12" or base_months[-1] < FROZEN_UNTIL:
        sys.exit(f"La base de {out_dir} no cubre 2009 → {FROZEN_UNTIL}: no escribo nada.")

    df = global_filters(load_apple_music())
    first, last = df["month"].min(), df["month"].max()
    since = export_start(first)
    if last < base_months[-1]:
        sys.exit(f"El export de Apple llega hasta {last} y lo que hay en git hasta {base_months[-1]}: "
                 "parece un export antiguo, no escribo nada.")
    new = df[df["month"] >= since]
    print(f"  Historial de git hasta {month_shift(since, -1)} + export de Apple {since} → {last} ({len(new):,} filas)")

    new_am = make_artist_month(new)
    check_overlap(base["artist-month.json"], new_am, since, base_months[-1])
    outputs = {
        "artist-month.json": merge_rows(base["artist-month.json"], new_am, since, SORT_KEYS["artist-month.json"]),
        "songs.json": merge_songs(base["songs.json"], make_songs(new), since),
        "weekday-month.json": merge_rows(base["weekday-month.json"], make_weekday_month(new), since,
                                         SORT_KEYS["weekday-month.json"]),
        "source-month.json": merge_rows(base["source-month.json"], make_source_month(new), since,
                                        SORT_KEYS["source-month.json"]),
        "hourly-month.json": merge_rows(base["hourly-month.json"], make_hourly_month(new), since),
        "loops.json": sorted(merge_rows(base["loops.json"], make_loops(new), since), key=lambda r: -r["p"]),
    }
    outputs["resurface.json"] = make_resurface(outputs["artist-month.json"], outputs["songs.json"])
    return outputs


def build_from_scratch() -> dict:
    """With the raw Spotify history in data/spotify/: everything from the raw plays."""
    print("Loading data...")
    df = load_all_tracks()
    print(f"  {len(df):,} rows, {df['date'].min().date()} → {df['date'].max().date()}")
    outputs = {
        "artist-month.json": make_artist_month(df),
        "songs.json": make_songs(df),
        "weekday-month.json": make_weekday_month(df),
        "source-month.json": make_source_month(df),
        "hourly-month.json": make_hourly_month(df),
        "loops.json": make_loops(df),
    }
    outputs["resurface.json"] = make_resurface(outputs["artist-month.json"], outputs["songs.json"])
    return outputs


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    if not DAILY_TRACKS.exists():
        sys.exit(f"Falta {DAILY_TRACKS.name} en data/: importa un export de Apple (apple_export.py import).")

    if any(SPOTIFY_DIR.glob("Streaming_History_Audio_*.json")):
        outputs = build_from_scratch()
    else:
        print("Sin el historial bruto de Spotify: construyo sobre lo que hay en git.")
        outputs = build_on_base()

    if (DATA_DIR / "artists-enriched.json").exists():
        outputs["artist-genres.json"] = make_artist_genres(DATA_DIR / "artists-enriched.json",
                                                           DATA_DIR / "artists-discogs.json")
    else:
        print("  (sin data/artists-enriched.json: se conserva artist-genres.json tal cual)")

    for filename, data in outputs.items():
        path = OUT_DIR / filename
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
        size = os.path.getsize(path)
        print(f"  ✓ {filename} ({size / 1024:.1f} KB)")

    print("Done.")


if __name__ == "__main__":
    main()
