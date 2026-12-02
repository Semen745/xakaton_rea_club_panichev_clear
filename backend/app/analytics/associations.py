"""Patient-level association rules across the 10 clinical categories (Lift > 1.2)."""
from collections import Counter, defaultdict

from ..etl.classify import CLINICAL_CATEGORIES


def compute_rules_from_baskets(
    baskets: list[set[str]],
    min_support: float = 0.015,
    min_confidence: float = 0.15,
    min_lift: float = 1.20,
) -> list[dict]:
    """Pure Apriori 2-itemset association rules on clinical categories."""
    clinical_set = set(CLINICAL_CATEGORIES)
    clean_baskets = [b & clinical_set for b in baskets if (b & clinical_set)]
    n = len(clean_baskets)
    if n == 0:
        return []

    item_counts = Counter()
    pair_counts = Counter()
    for basket in clean_baskets:
        for item in basket:
            item_counts[item] += 1
        for a in basket:
            for b in basket:
                if a != b:
                    pair_counts[(a, b)] += 1

    rules = []
    for (a, b), ab_cnt in pair_counts.items():
        support = ab_cnt / n
        if support < min_support:
            continue
        confidence = ab_cnt / item_counts[a]
        prob_b = item_counts[b] / n
        lift = confidence / prob_b if prob_b > 0 else 0.0
        if confidence >= min_confidence and lift >= min_lift:
            rules.append({
                "antecedent": a,
                "consequent": b,
                "pair_patients": ab_cnt,
                "support": round(support, 5),
                "confidence": round(confidence, 5),
                "lift": round(lift, 4),
            })
    rules.sort(key=lambda r: (-r["lift"], -r["confidence"], -r["pair_patients"]))
    return rules


def transition_rules(cur):
    """Read visit history and compute directional transitions between visits."""
    by_patient = defaultdict(set)
    by_day = defaultdict(lambda: defaultdict(set))
    last_cat = {}
    for pid, day, cat in cur.execute(
        "SELECT patient_id, visit_date, service_category FROM services_rendered "
        "WHERE service_category = ANY(%s) ORDER BY patient_id, visit_date, row_id",
        (list(CLINICAL_CATEGORIES),),
    ):
        by_patient[pid].add(cat)
        by_day[pid][day].add(cat)
        last_cat[pid] = cat

    patient_counts = Counter(cat for basket in by_patient.values() for cat in basket)
    transitions = Counter()
    for days in by_day.values():
        prior = set()
        pairs = set()
        for day in sorted(days):
            current = days[day]
            pairs.update((a, b) for a in prior for b in current if a != b)
            prior.update(current)
        transitions.update(pairs)

    rules_by_pair = {}
    total = len(by_patient)
    for (a, b), count in sorted(transitions.items()):
        if count < 15:
            continue
        confidence = count / patient_counts[a]
        lift = confidence / (patient_counts[b] / total)
        if lift <= 1.2:
            continue
        pair = tuple(sorted((a, b)))
        rule = {"antecedent": a, "consequent": b, "pair_patients": count,
                "support": count / total, "confidence": confidence, "lift": lift}
        if pair not in rules_by_pair or confidence > rules_by_pair[pair]["confidence"]:
            rules_by_pair[pair] = rule
    rules = sorted(rules_by_pair.values(), key=lambda r: (-r["lift"], -r["confidence"], -r["pair_patients"]))
    return rules, by_patient, last_cat


def refresh_associations(cur) -> list[dict]:
    """Store association rules and fill the recommendation fallback."""
    rules, by_patient, last_cat = transition_rules(cur)
    cur.execute("TRUNCATE TABLE service_associations RESTART IDENTITY")
    if rules:
        cur.executemany(
            """INSERT INTO service_associations (antecedent, consequent, pair_patients, support, confidence, lift)
            VALUES (%s, %s, %s, %s, %s, %s)""",
            [
                (r["antecedent"], r["consequent"], r["pair_patients"], r["support"], r["confidence"], r["lift"])
                for r in rules
            ],
        )

    best_for = {}
    for r in rules:
        best_for.setdefault(r["antecedent"], r["consequent"])

    # Fill next_best_service for patients without a hard clinical trigger
    nbo_updates = []
    for pid, cat in last_cat.items():
        rec = best_for.get(cat)
        if rec and rec not in by_patient[pid]:
            nbo_updates.append((f"Уточнить потребность в направлении «{rec}»", pid))
        elif rec:
            nbo_updates.append((f"Повторный визит: {rec}", pid))
    if nbo_updates:
        cur.executemany(
            "UPDATE patient_analytics_mart SET next_best_service = %s "
            "WHERE patient_id = %s AND next_best_service IS NULL",
            nbo_updates,
        )
    return rules
