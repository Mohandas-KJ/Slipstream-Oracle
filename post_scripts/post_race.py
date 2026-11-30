"""
This Script is used to evaluate post Race Scenario
1. It takes the predicted dataset and Driver Actual position after race
2. Calculates and fills in the error column for each Driver
3. Displays the average Error
"""

# Imports
import pandas as pd
from pathlib import Path
import json,fastf1,os
from Generals import streamlib
from sliplog import logs

# CONFIG
PRESENT_LOC = f"predictions/2026/{streamlib.get_eventname(streamlib.get_current_gp_no())}/Predicted.csv"
COMPLETED_TAB = "catalog/2026/completed.json" # Hardcoded Year for now
ROUND_MAP = "catalog/2026/Schedule.csv"
DATA_DIR = Path("data/2026")
MANIFEST_PATH = "predictions/2026/manifest.json"
ERROR_DB = "predictions/2026/Error_Hist/Error_db.csv"

def read_prediction(location):
    df = pd.read_csv(location)
    return df

def get_latest():
    with open(COMPLETED_TAB) as f:
        completed = json.load(f)
    
    return completed[max(completed,key=completed.get)]

def get_race_result(round_no):

    fastf1.Cache.enable_cache("cache")

    session = fastf1.get_session(2026,round_no,"R")
    session.load()

    return session.results[["Abbreviation", "ClassifiedPosition"]].rename(
    columns={"Abbreviation": "Driver", "ClassifiedPosition": "Position"}
    ).reset_index(drop=True)

def get_post_position_calc_error(pos_df, data, loc):

    df1 = data.copy()

    # TargetFinish may contain numeric positions as well as "R", "DNF", etc.
    df1["TargetFinish"] = df1["TargetFinish"].astype("object")

    # Update actual race results
    for d in pos_df["Driver"]:
        pos = pos_df.loc[
            pos_df["Driver"] == d, "Position"
        ].iloc[0]

        df1.loc[
            df1["Driver"] == d,
            "TargetFinish"
        ] = pos

    # Preserve the original race classification
    df1["RaceStatus"] = df1["TargetFinish"]

    # Numeric version for calculations
    df1["TargetFinish_num"] = pd.to_numeric(
        df1["TargetFinish"],
        errors="coerce"
    )

    # Calculate prediction error
    df1["Error"] = abs(
        df1["TargetFinish_num"] -
        df1["PredictedFinish"]
    )

    # Save
    dir_save = Path(loc).parent
    output_path = dir_save / "Final_Data.csv"

    df1.to_csv(output_path, index=False)

    print("Final File Generated Successfully!")

    return str(output_path)

def calculate_error(loc):

    df = pd.read_csv(loc)

    return df["Error"].mean()

def mark_manifest(round_no):

    #Get Round Name
    round_sc = pd.read_csv(ROUND_MAP)
    Round_name = round_sc[round_sc["RoundNumber"] == round_no]["EventName"].iloc[0] # We use this for Path

    with open(MANIFEST_PATH,"r") as r_js:
        manifest = json.load(r_js)

    manifest["races"].append({
        "name": Round_name.replace("_"," "),
        "slug": Round_name,
        "data": f"{Round_name}/Final_Data.csv"
    })

    with open(MANIFEST_PATH,"w") as f:
        json.dump(manifest,f,indent=2)

def mark_round_complete():
    """
    1. This Function maps the current round as completed
    2. It reads the json
    3. Gets the Highest RoundNumber's Key -> EventName
    4. Increment the RoundNumber and access the Schedule
    5. Write the key and It's RoundNumber to json
    """

    # Open the json file
    with open(COMPLETED_TAB) as f:
        Completed_RM = json.load(f)
    
    # Select Highest Key
    current_event_no = Completed_RM[max(Completed_RM,key=Completed_RM.get)] + 1

    # Import the Scedule 
    round_mp = pd.read_csv(ROUND_MAP)
    
    # Get the EventName and RoundNumber and write it to json
    Completed_RM[round_mp[round_mp["RoundNumber"] == current_event_no]["EventName"].iloc[0]] = current_event_no

    # Write it Safely
    with open(COMPLETED_TAB,"w") as fl:
        json.dump(Completed_RM,fl,indent=4)

def get_post_event_data(round_no):
    """
    1. This function downloads the post race data and save it to data
    2. Get the event name with Round Number
    3. Build Path
    4. Load qualifying results and export
    5. Load Race Results and export
    6. Load Race Laps and export
    """

    # Get the event
    round_sc = pd.read_csv(ROUND_MAP)
    Round_name = round_sc[round_sc["RoundNumber"] == round_no]["EventName"].iloc[0] # We use this for Path

    # Path Building
    Target_path = DATA_DIR / Round_name

    # Load F1
    fastf1.Cache.enable_cache("cache")
    # Load session
    events = ["Q","R"]
    for e in events:
        session = fastf1.get_session(2026,str(Round_name).replace("_"," "),e)
        session.load()

        if e.__eq__("Q"):
            Q_Results = session.results
            Q_Results.to_csv(Target_path / "qualifying_results.csv",index=False)
            print("Qualifying Results saved!")
        else:
            R_Laps = session.laps
            R_Results = session.results
            
            # Export
            R_Laps.to_csv(Target_path / "race_laps.csv",index=False)
            print("Race Lap Results saved!")
            R_Results.to_csv(Target_path / "race_results.csv",index=False)
            print("Race Results Saved!")

def store_error(round_no, mean_error):

    # Create a single-row DataFrame
    df = pd.DataFrame(
        {"Round No": [round_no], "Name": [streamlib.get_eventname(round_no)], "Mean Error": [mean_error]}
    )

    # Check if the file already exists to avoid repeating headers
    file_exists = os.path.isfile(ERROR_DB)

    # Append without writing the DataFrame index
    df.to_csv(ERROR_DB, mode="a", index=False, header=not file_exists)

        
if __name__ == "__main__":

    
    #LOCATION = input("Prediction File (Relative): ")
    print(f"Location: {PRESENT_LOC}")
    df = read_prediction(PRESENT_LOC)
    print("Prediction File Loaded!\n")

    print("Loading Race data....")
    file = get_post_position_calc_error(get_race_result(streamlib.get_current_gp_no()),df,PRESENT_LOC)
    mark_manifest(streamlib.get_current_gp_no())

    error = calculate_error(file)
    print(f"The Average Error: {error}\n")
    store_error(streamlib.get_current_gp_no(),error)
    logs.write("Performed post race routines: Calculated Errors")

    print(f"{df["Race"].unique()[0]} is marked as completed!")
    mark_round_complete()

    get_post_event_data(get_latest())

    print("\nScript Execution Complete!")