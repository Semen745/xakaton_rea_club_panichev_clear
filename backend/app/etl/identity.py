"""Resolve a visit's patient before accepting it into the analytical history."""
import hashlib
import os

from .classify import norm


class IdentityReview(ValueError):
    """The card lacks the minimum fields required for import."""


def mis_source(card: dict) -> str:
    return card["identity_source"] or norm(os.getenv("ILFA_MIS_SOURCE", "")) or "ilfa-mis"


def resolve_patient(cur, card: dict) -> int:
    source, external_id = mis_source(card), card["external_id"]
    name, birthday = card["name"], card["birth_date"]
    if not name or not card["date"]:
        raise IdentityReview("MISSING_PATIENT" if not name else "MISSING_VISIT_DATE")
    if external_id:
        existing = cur.execute(
            """SELECT patient_id FROM patients
               WHERE identity_source = %s AND external_patient_id = %s AND NOT is_demo""",
            (source, external_id),
        ).fetchone()
        if existing:
            return existing[0]

    for column, value in (("birth_date", birthday), ("phone_norm", card["phone"]), (None, None)):
        if column and value is None:
            continue
        extra = f"AND {column} = %(value)s" if column else ""
        existing = cur.execute(
            f"""SELECT patient_id FROM patients WHERE full_name_norm = %(name)s AND NOT is_demo
                 AND (identity_source = %(source)s OR identity_source IS NULL)
                 AND (external_patient_id IS NULL OR %(external_id)s::text IS NULL
                      OR external_patient_id = %(external_id)s)
                 AND (%(birthday)s::date IS NULL OR birth_date IS NULL OR birth_date = %(birthday)s)
                 {extra} ORDER BY patient_id LIMIT 1""",
            {"name": name, "source": source, "external_id": external_id, "birthday": birthday, "value": value},
        ).fetchone()
        if existing:
            if external_id:
                cur.execute("""UPDATE patients SET identity_source = %s, external_patient_id = %s
                               WHERE patient_id = %s AND external_patient_id IS NULL""",
                            (source, external_id, existing[0]))
            return existing[0]

    return cur.execute(
        """INSERT INTO patients (full_name_norm, first_name, gender, identity_source, external_patient_id, birth_date)
           VALUES (%s, %s, %s, %s, %s, %s) RETURNING patient_id""",
        (name, card["first"], card["gender"], source, external_id, birthday),
    ).fetchone()[0]


def update_patient(cur, patient_id: int, card: dict) -> None:
    phone = card["phone"]
    verified_on = card["phone_verified_on"]
    cur.execute(
        """UPDATE patients SET
               first_visit_date = least(first_visit_date, %(visit_date)s),
               last_visit_date = greatest(last_visit_date, %(visit_date)s),
               first_name = CASE WHEN last_visit_date IS NULL OR last_visit_date <= %(visit_date)s
                                 THEN coalesce(%(first_name)s, first_name)
                                 ELSE coalesce(first_name, %(first_name)s) END,
               full_name_norm = CASE WHEN %(authoritative)s
                                     AND (last_visit_date IS NULL OR last_visit_date <= %(visit_date)s)
                                     THEN %(name)s ELSE full_name_norm END,
               birth_date = coalesce(birth_date, %(birth_date)s),
               gender = CASE WHEN gender = 'U' THEN %(gender)s ELSE gender END
           WHERE patient_id = %(patient_id)s""",
        {"patient_id": patient_id, "visit_date": card["date"], "first_name": card["first"],
         "birth_date": card["birth_date"], "gender": card["gender"], "name": card["name"],
         "authoritative": bool(card["external_id"])},
    )
    if not phone:
        return

    if verified_on is None:
        cur.execute(
            """UPDATE patients SET phone_norm = %s, phone_source = 'mis_unverified'
               WHERE patient_id = %s AND phone_norm IS NULL""",
            (phone, patient_id),
        )
        return

    cur.execute(
        """UPDATE patients SET phone_norm = %s, phone_source = 'mis_verified', phone_verified_on = %s
           WHERE patient_id = %s AND (phone_verified_on IS NULL OR phone_verified_on < %s)""",
        (phone, verified_on, patient_id, verified_on),
    )
    cur.execute(
        """INSERT INTO patient_contacts_private (patient_id, phone, phone_hash, source, phone_source, phone_verified_on)
           SELECT patient_id, phone_norm, %s, 'mis_verified', 'mis_verified', phone_verified_on
           FROM patients WHERE patient_id = %s AND phone_verified_on = %s AND phone_norm = %s
           ON CONFLICT (patient_id) DO UPDATE SET phone = EXCLUDED.phone, phone_hash = EXCLUDED.phone_hash,
               phone_source = EXCLUDED.phone_source, phone_verified_on = EXCLUDED.phone_verified_on, updated_at = now()
           WHERE (patient_contacts_private.phone IS NULL AND patient_contacts_private.phone_source IS NULL)
              OR (patient_contacts_private.phone_source = 'mis_verified'
                  AND patient_contacts_private.phone_verified_on < EXCLUDED.phone_verified_on)""",
        (hashlib.sha256(phone.encode()).hexdigest(), patient_id, verified_on, phone),
    )
