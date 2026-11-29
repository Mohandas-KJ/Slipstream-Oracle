"""
Slipstream Oracle — Post Qualifying Update
==========================================
Multi-Source Hybrid Grid Architecture:

    FastF1  →  QualiPosition   (official qualifying lap times & session classification)
    Gemini  →  GridPosition    (realtime FIA penalties & starting grid via Gemini agent)
    Manual  →  Final Review    (user verification & penalty cascade adjustments)

WHY MULTI-SOURCE HYBRID:
  FastF1 Q session GridPosition is always empty before the race happens.
  FastF1 R session GridPosition is only populated after the race finishes.
  Google AI Studio Gemini Agent dynamically scrapes and synthesizes official
  FIA Starting Grid documents, penalty decisions (PU/gearbox drops, pit lane starts).
  Combining FastF1 timing with Gemini penalty intelligence produces a mostly
  corrected starting grid automatically before requesting any final manual verification.

WORKFLOW:
  1. FastF1 auto-fetches pure Qualifying positions (QualiPosition)
  2. Gemini Agent auto-fetches starting grid with FIA penalties (GridPosition)
  3. Combines FastF1 + Gemini into a mostly corrected starting grid
  4. Displays the starting grid with penalty deltas for user review
  5. User can confirm or enter any additional manual penalty adjustments
  6. Script writes updated Prediction.csv ready for race_predictor.py
"""

import sys
from pathlib import Path

# Ensure project root is in sys.path
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import fastf1
import pandas as pd
import numpy as np
from typing import Optional
import Generals.streamlib as stlib
from sliplog import logs
from agents.gemini.quali_collector import collect_realtime_quali_data

fastf1.Cache.enable_cache("cache")

# ============================================================
# CONFIG
# ============================================================

YEAR      = 2026
ROUND     = stlib.get_current_gp_no()
EVENT     = stlib.get_eventname(ROUND)
CSV_PATH  = f"outputs/{YEAR}_{EVENT}/Prediction.csv"

# ============================================================
# STEP 1 — FastF1: fetch QualiPosition
# ============================================================

# spl-cl: fetch_quali_positions — pulls Q session Position from FastF1.
# spl-cl: This is the ONLY reliable thing FastF1 gives us before the race.
# spl-cl: GridPosition in Q results is always empty (confirmed empirically).
def fetch_quali_positions(year: int, round_number: int) -> pd.DataFrame:
    """
    Returns DataFrame matching both FastF1 API names and Slipstream Oracle names:
        ["Driver", "Abbreviation", "QualiPosition", "Position", "Team", "TeamName", "Q1", "Q2", "Q3"]
    Source: FastF1 qualifying session results → Position column
    Available: ~45 min after qualifying chequered flag
    """
    print(f"  Fetching FastF1 qualifying session (Year={year}, Round={round_number}) ...")
    q = fastf1.get_session(year, round_number, "Q")

    # spl-cl: bare q.load() — no arguments. Passing ANY kwarg (laps=False etc.)
    # spl-cl: causes results to come back all NaN. Confirmed empirically.
    q.load()

    if q.results.empty:
        raise ValueError("FastF1 returned empty qualifying results. Session may not be available yet.")

    cols = ["Abbreviation", "Position", "Q1", "Q2", "Q3"]
    if "TeamName" in q.results.columns:
        cols.append("TeamName")

    df = q.results[cols].copy()
    df["Driver"] = df["Abbreviation"]
    df["QualiPosition"] = pd.to_numeric(df["Position"], errors="coerce")
    df["Position"] = df["QualiPosition"]
    if "TeamName" in df.columns:
        df["Team"] = df["TeamName"]
    else:
        df["Team"] = ""
        df["TeamName"] = ""

    df = df.sort_values("QualiPosition").reset_index(drop=True)

    # spl-cl: display full FastF1 quali table so user can verify before penalty prompt
    print(f"\n  ── FastF1 Qualifying Results ───────────────────────────")
    print(f"  {'P':<4} {'Driver':<8} {'Team':<22} {'Q1':>10} {'Q2':>10} {'Q3':>10}")
    print("  " + "─" * 70)
    for _, row in df.iterrows():
        q1 = str(row["Q1"])[:10] if pd.notna(row.get("Q1")) else "    —"
        q2 = str(row["Q2"])[:10] if pd.notna(row.get("Q2")) else "    —"
        q3 = str(row["Q3"])[:10] if pd.notna(row.get("Q3")) else "    —"
        team = str(row.get("Team", ""))[:22]
        print(f"  {int(row['QualiPosition']) if pd.notna(row['QualiPosition']) else '?':<4} {row['Driver']:<8} {team:<22} {q1:>10} {q2:>10} {q3:>10}")
    print()
    print(f"  ✓  {df['QualiPosition'].notna().sum()} drivers fetched from FastF1.")
    print()

    return df


# ============================================================
# STEP 2 — Combine FastF1 + Gemini into Mostly Corrected Grid
# ============================================================

def combine_grids(
    fastf1_df: Optional[pd.DataFrame],
    gemini_df: Optional[pd.DataFrame]
) -> pd.DataFrame:
    """
    Combines FastF1 timing results with Gemini starting grid data.

    FastF1  → Authoritative ground truth for qualifying lap-time rank (QualiPosition / Position)
    Gemini  → Synthesized official starting grid with FIA penalties applied (GridPosition)

    Ensures both FastF1 API names (Abbreviation, Position, TeamName) and Slipstream Oracle
    names (Driver, QualiPosition, Team, GridPosition) are synchronized without conflict.
    """
    if (fastf1_df is None or fastf1_df.empty) and (gemini_df is None or gemini_df.empty):
        raise ValueError("Cannot combine grids: both FastF1 and Gemini data are missing.")

    # Case A: Only FastF1 is available
    if gemini_df is None or gemini_df.empty:
        grid_df = fastf1_df.copy()
        grid_df["GridPosition"] = grid_df["QualiPosition"]
        return grid_df

    # Case B: Only Gemini is available
    if fastf1_df is None or fastf1_df.empty:
        grid_df = gemini_df.copy()
        if "GridPosition" not in grid_df.columns:
            grid_df["GridPosition"] = grid_df["QualiPosition"]
        return grid_df

    # Case C: Both FastF1 and Gemini are available
    # Build quick lookup from Gemini by driver code
    gemini_map = {}
    for _, row in gemini_df.iterrows():
        driver = str(row.get("Driver", row.get("Abbreviation", ""))).strip().upper()
        if driver:
            gemini_map[driver] = {
                "GridPosition": row.get("GridPosition"),
                "QualiPosition": row.get("QualiPosition", row.get("Position")),
                "Team": row.get("Team", row.get("TeamName", "")),
            }

    combined_rows = []
    seen_drivers = set()

    for _, row in fastf1_df.iterrows():
        driver = str(row.get("Driver", row.get("Abbreviation", ""))).strip().upper()
        seen_drivers.add(driver)

        # FastF1 is ground truth for qualifying session times
        q_pos = row.get("QualiPosition", row.get("Position"))

        # Gemini provides starting grid position with penalties
        if driver in gemini_map and pd.notna(gemini_map[driver]["GridPosition"]):
            g_pos = gemini_map[driver]["GridPosition"]
        else:
            g_pos = q_pos

        team = row.get("Team") or gemini_map.get(driver, {}).get("Team") or ""

        combined_rows.append({
            "Driver": driver,
            "Abbreviation": driver,
            "QualiPosition": q_pos,
            "Position": q_pos,
            "GridPosition": g_pos,
            "Team": team,
            "TeamName": team,
            "Q1": row.get("Q1"),
            "Q2": row.get("Q2"),
            "Q3": row.get("Q3"),
        })

    # Add any extra driver present in Gemini but not in FastF1 (e.g. reserve entries)
    for driver, g_data in gemini_map.items():
        if driver and driver not in seen_drivers:
            q_pos = g_data.get("QualiPosition")
            g_pos = g_data.get("GridPosition") or q_pos
            combined_rows.append({
                "Driver": driver,
                "Abbreviation": driver,
                "QualiPosition": q_pos,
                "Position": q_pos,
                "GridPosition": g_pos,
                "Team": g_data.get("Team", ""),
                "TeamName": g_data.get("Team", ""),
                "Q1": None,
                "Q2": None,
                "Q3": None,
            })

    combined_df = pd.DataFrame(combined_rows)
    combined_df["QualiPosition"] = pd.to_numeric(combined_df["QualiPosition"], errors="coerce")
    combined_df["Position"] = combined_df["QualiPosition"]
    combined_df["GridPosition"] = pd.to_numeric(combined_df["GridPosition"], errors="coerce")

    # Sort by GridPosition ascending
    combined_df = combined_df.sort_values("GridPosition", ascending=True).reset_index(drop=True)
    return combined_df


# ============================================================
# STEP 3 — Review Mostly Corrected Grid & Collect Manual Updates
# ============================================================

def collect_grid_positions(
    quali_df: Optional[pd.DataFrame] = None,
    gemini_df: Optional[pd.DataFrame] = None
) -> pd.DataFrame:
    """
    Combines FastF1 + Gemini (if available) into a starting grid,
    displays it with penalty deltas, and asks the user if any further
    adjustments or manual overrides are needed.
    """
    print()
    has_gemini = gemini_df is not None and not gemini_df.empty

    if has_gemini:
        print("  ── Starting Grid Synthesis (FastF1 + Gemini) ──────────")
    else:
        print("  ── Starting Grid Verification (FastF1 Baseline) ──────────")

    # 1. Combine FastF1 and Gemini (or use FastF1 as baseline)
    grid_df = combine_grids(fastf1_df=quali_df, gemini_df=gemini_df)

    # 2. Check for penalties automatically applied by Gemini
    penalties_detected = []
    for _, row in grid_df.iterrows():
        try:
            q = int(row["QualiPosition"])
            g = int(row["GridPosition"])
            if q != g:
                penalties_detected.append((row["Driver"], q, g, g - q))
        except Exception:
            pass

    if penalties_detected:
        print(f"\n  ✓ Gemini Agent detected & applied {len(penalties_detected)} FIA penalty shift(s):")
        for driver, q, g, delta in penalties_detected:
            direction = f"▼ {delta:+d} positions" if delta > 0 else f"▲ {abs(delta)} positions"
            print(f"    • {driver:<4}: Quali P{q:<2} → Starting Grid P{g:<2} ({direction})")
    elif has_gemini:
        print("\n  ✓ Gemini Agent verified starting grid (clean order, no penalties found).")

    # 3. Display the grid before manual adjustments
    if has_gemini:
        print("\n  MOSTLY CORRECTED STARTING GRID (BEFORE MANUAL ADJUSTMENTS):")
    else:
        print("\n  STARTING GRID (FASTF1 QUALI ORDER BEFORE PENALTIES):")
    print_grid(grid_df)

    # 4. User review: prompt for any manual overrides
    print("  ── Manual Starting Grid Adjustments ────────────────────")
    print("  Official FIA Reference: fia.com / F1 App Starting Grid")
    prompt_msg = (
        "\n  Any further grid penalties or manual changes to adjust? [y/n]: "
        if has_gemini
        else "\n  Any grid penalties or manual changes to apply? [y/n]: "
    )
    has_penalties = input(prompt_msg).strip().lower()

    if has_penalties in ("y", "yes"):
        print()
        print("  Enter each penalty as:  DRIVER  FINAL_GRID_POSITION")
        print("  Example:  SAI 14   (drops driver to final P14)")
        print("  Back of grid (BOG) / Pit lane: enter final position (e.g. ALO 21)")
        print("  Empty line to finish.")
        print()

        penalties = {}
        while True:
            entry = input("  Penalty > ").strip().upper()
            if not entry:
                break
            parts = entry.split()
            if len(parts) != 2:
                print("  ⚠  Format: DRIVER POSITION  (e.g. SAI 14)")
                continue
            driver, pos = parts[0], parts[1]
            if not pos.isdigit():
                print("  ⚠  Position must be a number")
                continue
            penalties[driver] = int(pos)
            print(f"  ✓  {driver} → Grid P{pos}")

        if penalties:
            # Cascade algorithm: shift clean drivers and insert penalized ones
            penalised_set = set(penalties.keys())
            clean = grid_df[~grid_df["Driver"].isin(penalised_set)].copy()
            clean = clean.sort_values("GridPosition").reset_index(drop=True)
            clean_grid = {row["Driver"]: i + 1 for i, (_, row) in enumerate(clean.iterrows())}

            for driver, pen_pos in sorted(penalties.items(), key=lambda x: x[1]):
                for d in clean_grid:
                    if clean_grid[d] >= pen_pos:
                        clean_grid[d] += 1
                clean_grid[driver] = pen_pos

            for driver, final_pos in clean_grid.items():
                grid_df.loc[grid_df["Driver"] == driver, "GridPosition"] = final_pos

            grid_df = grid_df.sort_values("GridPosition", ascending=True).reset_index(drop=True)
            print(f"\n  ✓ Cascade applied — {len(penalties)} manual penalty update(s) incorporated.")
    else:
        if has_gemini:
            print("  ✓ Keeping Gemini + FastF1 starting grid.")
        else:
            print("  ✓ Keeping FastF1 qualifying order as starting grid (no penalties).")

    return grid_df


# ============================================================
# STEP 4 — Update Prediction.csv
# ============================================================

def update_prediction_csv(csv_path: str, grid_df: pd.DataFrame) -> pd.DataFrame:
    """
    Write QualiPosition and GridPosition into Prediction.csv.
    Sort by GridPosition (actual race start order).
    """
    if not Path(csv_path).exists():
        print(f"  ⚠  Prediction file not found at '{csv_path}'.")
        Path(csv_path).parent.mkdir(parents=True, exist_ok=True)
        base_df = pd.DataFrame({
            "Year": YEAR,
            "RoundNumber": ROUND,
            "Race": EVENT,
            "Driver": grid_df["Driver"],
            "Team": grid_df.get("Team", ""),
            "QualiPosition": grid_df["QualiPosition"],
            "GridPosition": grid_df["GridPosition"]
        })
        base_df.to_csv(csv_path, index=False)
        return base_df

    df = pd.read_csv(csv_path)

    for _, row in grid_df.iterrows():
        driver = row.get("Driver", row.get("Abbreviation"))
        mask = df["Driver"] == driver

        if not mask.any():
            print(f"  ⚠  {driver} in results but not in Prediction.csv — skipping")
            continue

        q_val = row.get("QualiPosition", row.get("Position"))
        g_val = row.get("GridPosition")
        df.loc[mask, "QualiPosition"] = q_val
        df.loc[mask, "GridPosition"]  = g_val

    # spl-cl: sort by final grid position — this is race start order
    df = df.sort_values("GridPosition", ascending=True).reset_index(drop=True)
    df.to_csv(csv_path, index=False)
    return df


# ============================================================
# DISPLAY
# ============================================================

def print_grid(df: pd.DataFrame) -> None:
    """Print the starting grid with penalty flags for visual verification."""

    print()
    print(f"  ╔{'═'*54}╗")
    title = f"STARTING GRID  —  {EVENT.replace('_',' ').upper()}"
    print(f"  ║{title:^54}║")
    print(f"  ╠{'═'*54}╣")
    print(f"  │  {'P':<4} {'Driver':<8} {'Team':<22} {'Quali':>5} {'Grid':>5}   │")
    print(f"  ├{'─'*54}┤")

    for _, row in df.sort_values("GridPosition").iterrows():
        q = row.get("QualiPosition", row.get("Position"))
        g = row.get("GridPosition")
        driver = row.get("Driver", row.get("Abbreviation", ""))
        team = str(row.get("Team", row.get("TeamName", "")))[:22]
        try:
            delta = int(g - q)
            penalty_flag = f" ▼{delta:+d}" if delta != 0 else "    "
        except Exception:
            penalty_flag = "    "
        print(
            f"  │  {int(g) if pd.notna(g) else '?':<4}"
            f" {driver:<8}"
            f" {team:<22}"
            f" {str(int(q)) if pd.notna(q) else '—':>5}"
            f" {str(int(g)) if pd.notna(g) else '—':>5}"
            f"  {penalty_flag} │"
        )

    print(f"  ╚{'═'*54}╝")
    print()


# ============================================================
# MAIN
# ============================================================

def main():
    print(f"\n── Post-Quali Update : {EVENT}  (Round {ROUND}) ──────")
    print()
    print("  MULTI-SOURCE HYBRID ARCHITECTURE:")
    print("  FastF1  →  QualiPosition  (official session classification)")
    print("  Gemini  →  Starting Grid  (realtime FIA penalties agent)")
    print("  Manual  →  Final Review   (user verification & adjustments)")
    print()

    # Step 1 — FastF1 quali fetch with graceful fallback
    quali_df = None
    try:
        quali_df = fetch_quali_positions(YEAR, ROUND)
    except Exception as e:
        print(f"  ⚠  FastF1 unavailable: {e}")
        print(f"     Will attempt to retrieve grid via Gemini agent or manual entry.\n")

    # Step 2 — Option to query Gemini Realtime Agent
    gemini_df = None
    use_gemini = input("  Query Gemini AI Agent for live FIA starting grid & penalties? [y/n] (default: y): ").strip().lower()
    if use_gemini in ("", "y", "yes"):
        try:
            print("\n  Querying Gemini Agent for live FIA starting grid & penalties ...")
            clean_event = EVENT.replace("_", " ")
            gemini_df = collect_realtime_quali_data(gp_name=clean_event, round_number=ROUND, auto_approve=True)
        except Exception as e:
            print(f"  ⚠  Gemini Agent unavailable: {e}")
            print(f"     Continuing with FastF1 baseline.\n")
    else:
        print("\n  Skipping Gemini Agent. Proceeding directly to manual verification & adjustments.\n")

    # Fallback if both FastF1 and Gemini are unavailable
    if (quali_df is None or quali_df.empty) and (gemini_df is None or gemini_df.empty):
        print("  Both FastF1 and Gemini unavailable. Falling back to manual quali order entry.\n")
        d = input("  Enter drivers in QUALI order (space-separated): ").split()
        quali_df = pd.DataFrame({
            "Driver": d,
            "Abbreviation": d,
            "QualiPosition": list(range(1, len(d) + 1)),
            "Position": list(range(1, len(d) + 1)),
            "Team": "",
            "TeamName": ""
        })

    # Step 3 — Combine FastF1 + Gemini to produce mostly corrected grid & ask user for final changes
    grid_df = collect_grid_positions(quali_df=quali_df, gemini_df=gemini_df)

    # Step 4 — Update and save Prediction.csv
    print()
    print("  Updating Prediction.csv ...")
    df_updated = update_prediction_csv(CSV_PATH, grid_df)

    print_grid(df_updated)

    if input("Final Check: Final Grid ok? [y/n]: ").strip().lower() == "n":
        print("Problem with Grid. Rerun the script")
        sys.exit(1)

    print(f"  ✓  Saved → {CSV_PATH}")
    print(f"  Next: run race_predictor.py on race day\n")

    if gemini_df is not None and not gemini_df.empty:
        logs.write(f"Post-quali complete: {EVENT} R{ROUND} — FastF1 + Gemini hybrid starting grid")
    else:
        logs.write(f"Post-quali complete: {EVENT} R{ROUND} — FastF1 + manual starting grid")


if __name__ == "__main__":
    main()