"""Prepare a randomized 90-day reminder pilot and analyze its exported outcomes."""
import argparse
import csv
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from random import Random
from statistics import mean

WINDOW = timedelta(days=90)
ARMS = ("reminder", "control")
ASSIGNMENT = ("patient_id", "scenario", "arm", "assignment_date", "outcome_end")
OUTCOMES = ("patient_id", "return_visits", "paid_rub", "variable_cost_rub", "contact_cost_rub", "delivered")


def read_rows(path: Path, required: tuple[str, ...]) -> dict[str, dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if not set(required).issubset(reader.fieldnames or []):
            raise ValueError(f"CSV requires these columns: {', '.join(required)}.")
        rows = {}
        for raw in reader:
            row = {key: (raw[key] or "").strip() for key in required}
            key = row["patient_id"]
            if not all(row.values()) or key in rows:
                raise ValueError("Required cells must be filled and each patient must appear once.")
            rows[key] = row
        return rows


def assign_patients(eligible_path: Path, scenario: str, assignment_date: date, seed: int, output_path: Path) -> int:
    eligible = read_rows(eligible_path, ("patient_id", "scenario"))
    patients = sorted(key for key, row in eligible.items() if row["scenario"] == scenario)
    if len(patients) < 4:
        raise ValueError("At least four eligible patients are required to create two groups.")
    Random(seed).shuffle(patients)
    end = assignment_date + WINDOW
    with output_path.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(ASSIGNMENT)
        for index, patient in enumerate(patients):
            writer.writerow((patient, scenario, ARMS[index % 2], assignment_date.isoformat(), end.isoformat()))
    return len(patients)


def money(value: str) -> Decimal:
    result = Decimal(value)
    if not result.is_finite():
        raise ValueError("Money values must be finite.")
    return result


def analyse_outcomes(assignment_path: Path, outcomes_path: Path, data_through: date) -> dict:
    assignment = read_rows(assignment_path, ASSIGNMENT)
    outcomes = read_rows(outcomes_path, OUTCOMES)
    if not assignment or assignment.keys() != outcomes.keys():
        raise ValueError("Supply one outcome for every assigned patient, including zero outcomes.")
    starts = {date.fromisoformat(row["assignment_date"]) for row in assignment.values()}
    scenarios = {row["scenario"] for row in assignment.values()}
    ends = {date.fromisoformat(row["outcome_end"]) for row in assignment.values()}
    if len(starts) != 1 or len(scenarios) != 1 or ends != {next(iter(starts)) + WINDOW}:
        raise ValueError("Assignments must describe one scenario and one 90-day observation window.")
    if data_through < next(iter(ends)):
        raise ValueError("The 90-day observation window is incomplete.")

    arms = {name: [] for name in ARMS}
    for patient, row in outcomes.items():
        arm = assignment[patient]["arm"]
        count = int(row["return_visits"])
        delivered = int(row["delivered"])
        paid, service_cost, contact_cost = (money(row[key]) for key in OUTCOMES[2:5])
        if arm not in arms or count < 0 or delivered not in (0, 1) or min(service_cost, contact_cost) < 0:
            raise ValueError("Invalid arm, visit count, delivery flag, or cost.")
        if arm == "control" and (delivered or contact_cost):
            raise ValueError("The control group must have no pilot message delivery or pilot contact cost.")
        arms[arm].append((count, float(paid - service_cost - contact_cost), delivered))
    if any(len(group) < 2 for group in arms.values()):
        raise ValueError("Both groups need at least two enrolled patients.")

    stats = {}
    for arm, group in arms.items():
        visits = mean(row[0] for row in group)
        rate = mean(row[0] > 0 for row in group)
        margin = mean(row[1] for row in group)
        stats[arm] = {
            "n": len(group),
            "delivered": sum(row[2] for row in group),
            "return_rate": rate,
            "visits_per_100": visits * 100.0,
            "net_margin_per_100_rub": margin * 100.0,
        }
    return {
        "arms": stats,
        "incremental_per_100": {
            "returned_patients": (stats["reminder"]["return_rate"] - stats["control"]["return_rate"]) * 100.0,
            "visits": stats["reminder"]["visits_per_100"] - stats["control"]["visits_per_100"],
            "net_margin_rub": stats["reminder"]["net_margin_per_100_rub"] - stats["control"]["net_margin_per_100_rub"],
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    p_assign = commands.add_parser("assign")
    p_assign.add_argument("--eligible", type=Path, required=True)
    p_assign.add_argument("--scenario", required=True)
    p_assign.add_argument("--assignment-date", type=date.fromisoformat, required=True)
    p_assign.add_argument("--seed", type=int, required=True)
    p_assign.add_argument("--output", type=Path, required=True)

    p_analyse = commands.add_parser("analyse")
    p_analyse.add_argument("--assignment", type=Path, required=True)
    p_analyse.add_argument("--outcomes", type=Path, required=True)
    p_analyse.add_argument("--data-through", type=date.fromisoformat, required=True)
    args = parser.parse_args()

    if args.command == "assign":
        count = assign_patients(args.eligible, args.scenario, args.assignment_date, args.seed, args.output)
        print(f"Assigned {count} patients into reminder/control groups.")
    else:
        res = analyse_outcomes(args.assignment, args.outcomes, args.data_through)
        inc = res["incremental_per_100"]
        print(
            f"Incremental per 100: returned={inc['returned_patients']:+.2f}, "
            f"visits={inc['visits']:+.2f}, net_margin_rub={inc['net_margin_rub']:+.2f}"
        )


if __name__ == "__main__":
    main()
