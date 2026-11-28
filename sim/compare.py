"""Build the before/after markdown table from results/*.json.

    python -m sim.compare            # prints markdown
"""
import glob
import json
import os

ROWS = ["dials_placed", "never_dialed", "reached_rpc", "ptp_borrowers", "vendor_429s", "stuck_in_progress",
        "dup_dials_within_10min", "dials_after_ptp", "borrowers_over_attempt_cap", "out_of_window_dials",
        "latest_dial", "attempts_burned_without_dial", "log_lines_with_phone_numbers"]


def load(path):
    with open(path) as f:
        return json.load(f)


def main(folder="results"):
    scen = sorted({os.path.basename(p)[len("before_"):-5] for p in glob.glob(f"{folder}/before_*.json")})
    for s in scen:
        b, a = f"{folder}/before_{s}.json", f"{folder}/after_{s}.json"
        if not os.path.exists(a):
            continue
        b, a = load(b), load(a)
        print(f"\n**{s}**\n\n| metric | before | after |\n|---|---:|---:|")
        for k in ROWS:
            bv, av = b[k], a[k]
            if k == "latest_dial":
                bv, av = str(bv)[11:16], str(av)[11:16]
            print(f"| {k} | {bv} | {av} |")
    conc = sorted(glob.glob(f"{folder}/after_*conc*.json"), key=lambda p: int(p.split("conc")[1][:-5]))
    if conc:
        print("\n**Concurrency sweep (after fix, seed 7)**\n\n| concurrency | dials | 429s | reached | dials/h (peak) |\n|---:|---:|---:|---:|---:|")
        for p in conc:
            r = load(p)
            print(f"| {p.split('conc')[1][:-5]} | {r['dials_placed']} | {r['vendor_429s']} | {r['reached_rpc']} |"
                  f" {max(r['dials_per_hour'].values())} |")


if __name__ == "__main__":
    main()
