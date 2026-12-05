# student_report.py
from flask import render_template, request, session
from db import mysql
from datetime import date, datetime
import calendar
import re


TERM_FIRST_MONTH = {
    1: 1,   # January
    2: 4,   # April
    3: 7,   # July
    4: 10,  # October
}

# Student status and teacher assignment are evaluated at the end
# of the selected term, using the same latest-period rule as teacher.py.
TERM_LAST_MONTH = {
    1: 3,
    2: 6,
    3: 9,
    4: 12,
}

def _parse_date(value):
    """Accept DATE objects and common date strings used by this project."""
    if not value:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value

    value = str(value).strip()
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%Y/%m/%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(value[:10], fmt).date()
        except (ValueError, TypeError):
            pass
    return None


def _age_as_of(dob_value, as_of_date):
    dob = _parse_date(dob_value)
    if not dob or dob > as_of_date:
        return ""

    years = as_of_date.year - dob.year
    months = as_of_date.month - dob.month
    if as_of_date.day < dob.day:
        months -= 1
    if months < 0:
        years -= 1
        months += 12

    return f"{years}.{months:02d}"


def _format_date(value):
    parsed = _parse_date(value)
    return parsed.strftime("%d-%b-%y") if parsed else ""


def _format_time(value):
    if not value:
        return ""
    if hasattr(value, "strftime"):
        return value.strftime("%H:%M")
    return str(value)[:5]


def _term_tokens(term_value, payment_year):
    """
    Parse current YYYY-T tokens and legacy term-only values.
    Returns sorted unique (year, term) pairs.
    """
    found = set()
    for raw in re.split(r"[,;]", str(term_value or "")):
        token = raw.strip()
        if not token:
            continue

        if "-" in token:
            year_part, term_part = token.split("-", 1)
            if year_part.isdigit() and term_part.strip() in ("1", "2", "3", "4"):
                found.add((int(year_part), int(term_part.strip())))
        elif token in ("1", "2", "3", "4"):
            try:
                found.add((int(payment_year), int(token)))
            except (TypeError, ValueError):
                continue

    return sorted(found)


def _allocate_amount(total, count):
    """Split integer rupiah exactly; any remainder goes to earlier terms."""
    total = max(0, int(total or 0))
    if count <= 0:
        return []
    base, remainder = divmod(total, count)
    return [base + (1 if index < remainder else 0) for index in range(count)]


def _get_effective_period(cur, student_id, report_year, report_month):
    cur.execute("""
        SELECT sp.id_teacher, sp.status, t.name
        FROM tbl_student_period sp
        LEFT JOIN tbl_teacher t ON sp.id_teacher = t.id_teacher
        WHERE sp.id_student = %s
          AND (
                sp.year < %s
                OR (sp.year = %s AND sp.month <= %s)
          )
        ORDER BY sp.year DESC, sp.month DESC, sp.id_student_period DESC
        LIMIT 1
    """, (student_id, report_year, report_year, report_month))
    return cur.fetchone()


def _get_effective_schedule(cur, student_id, admin_id, report_year, report_month):
    """
    Same history rule as the Student page:
    latest regular schedule wins, unless an equal/newer No Schedule marker exists.
    """
    cur.execute("""
        SELECT class_day, start_time, end_time, year, month
        FROM tbl_teacher_schedule
        WHERE id_student = %s
          AND id_trial_student IS NULL
          AND COALESCE(is_replacement, 0) = 0
          AND id_admin = %s
          AND (
                year IS NULL
                OR year < %s
                OR (year = %s AND month <= %s)
          )
        ORDER BY CASE WHEN year IS NULL THEN 1 ELSE 0 END,
                 year DESC, month DESC, id_teacher_schedule DESC
        LIMIT 1
    """, (student_id, admin_id, report_year, report_year, report_month))
    schedule = cur.fetchone()

    # The deletion-marker table is created by the Student module in normal use.
    # Create it here too, so the report works independently.
    cur.execute("""
        CREATE TABLE IF NOT EXISTS tbl_teacher_schedule_no_schedule (
            id_no_schedule BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
            id_student BIGINT NOT NULL,
            id_admin BIGINT NOT NULL,
            year INT NOT NULL,
            term INT NOT NULL,
            month INT NOT NULL,
            UNIQUE KEY uq_student_period_no_schedule
                (id_student, id_admin, year, term, month)
        )
    """)

    cur.execute("""
        SELECT year, month
        FROM tbl_teacher_schedule_no_schedule
        WHERE id_student = %s
          AND id_admin = %s
          AND (year < %s OR (year = %s AND month <= %s))
        ORDER BY year DESC, month DESC, id_no_schedule DESC
        LIMIT 1
    """, (student_id, admin_id, report_year, report_year, report_month))
    marker = cur.fetchone()

    if marker:
        marker_period = (int(marker[0]), int(marker[1]))
        schedule_period = (
            (int(schedule[3]), int(schedule[4]))
            if schedule and schedule[3] is not None and schedule[4] is not None
            else (0, 0)
        )
        if not schedule or marker_period >= schedule_period:
            return "No Schedule"

    if not schedule:
        return "No Schedule"

    class_day, start_time, end_time = schedule[0], schedule[1], schedule[2]
    start_text = _format_time(start_time)
    end_text = _format_time(end_time)
    if class_day and start_text and end_text:
        return f"{class_day} {start_text}-{end_text}"
    if class_day or start_text or end_text:
        return " ".join(part for part in (str(class_day or ""), f"{start_text}-{end_text}".strip("-")) if part).strip()
    return "No Schedule"


def _get_payment_allocations(cur, admin_id, report_year, report_term):
    """
    Returns allocations for the selected YYYY-T.
    Fee uses (tuition_fee - discount_fee), divided evenly across every covered term.
    Registration amount is assigned only to the chronologically first term and kept separate from Fee.
    Discount label is repeated for every covered term.
    """
    cur.execute("""
        SELECT
            p.id_student,
            p.term,
            p.year,
            p.registration_fee,
            p.registration_amount,
            p.tuition_fee,
            p.discount_fee,
            p.discount_type
        FROM tbl_payment p
        INNER JOIN tbl_student s ON s.id_student = p.id_student
        WHERE p.id_admin = %s
          AND s.id_admin = %s
          AND (s.is_trial = 0 OR s.is_trial IS NULL)
    """, (admin_id, admin_id))

    allocations = {}
    target = (report_year, report_term)

    for row in cur.fetchall():
        (
            student_id, term_value, payment_year, registration_fee,
            registration_amount, tuition_fee, discount_fee, discount_type
        ) = row

        terms = _term_tokens(term_value, payment_year)
        if not terms or target not in terms:
            continue

        # Fee is tuition minus discount; registration is displayed separately.
        net_tuition = max(0, int(tuition_fee or 0) - int(discount_fee or 0))
        shares = _allocate_amount(net_tuition, len(terms))
        target_index = terms.index(target)
        fee_share = shares[target_index]

        # Registration is shown once, on the first covered term only.
        reg_share = 0
        if target_index == 0 and str(registration_fee or "").lower() == "yes":
            reg_share = int(registration_amount or 0)

        note = str(discount_type or "").strip()
        student_alloc = allocations.setdefault(student_id, {
            "fee": 0,
            "registration_fee": 0,
            "discount_notes": []
        })
        student_alloc["fee"] += fee_share
        student_alloc["registration_fee"] += reg_share
        if note and note not in student_alloc["discount_notes"]:
            student_alloc["discount_notes"].append(note)

    return allocations


def model_student_report():
    today = date.today()

    # Automatically determine the current term based on today's month.
    if 1 <= today.month <= 3:
        current_term = 1
    elif 4 <= today.month <= 6:
        current_term = 2
    elif 7 <= today.month <= 9:
        current_term = 3
    else:
        current_term = 4

    try:
        report_year = int(request.args.get("year", today.year))
    except (TypeError, ValueError):
        report_year = today.year

    try:
        report_term = int(request.args.get("term", current_term))
    except (TypeError, ValueError):
        report_term = current_term

    if report_term not in (1, 2, 3, 4):
        report_term = 1

    report_month_num = TERM_FIRST_MONTH[report_term]
    status_month_num = TERM_LAST_MONTH[report_term]

    report_month = calendar.month_name[report_month_num]
    age_month_label = calendar.month_abbr[report_month_num].upper()
    report_date = date(report_year, report_month_num, 1)
    admin_id = session["id_admin"]

    cur = mysql.connection.cursor()
    try:
        # Students are branch-specific and trial students are excluded.
        cur.execute("""
            SELECT id_student, name, dob, join_date
            FROM tbl_student
            WHERE id_admin = %s
              AND (is_trial = 0 OR is_trial IS NULL)
            ORDER BY name ASC
        """, (admin_id,))
        student_rows = cur.fetchall()

        payment_allocations = _get_payment_allocations(
            cur, admin_id, report_year, report_term
        )

        # Load ALL teachers belonging to this admin's branch.
        # This keeps teachers with zero students in the report.
        cur.execute("""
            SELECT id_teacher, name
            FROM tbl_teacher
            WHERE id_admin = %s
            ORDER BY name ASC
        """, (admin_id,))
        teacher_rows = cur.fetchall()

        # Create an empty group for every teacher before assigning students.
        grouped = {}
        for teacher_id, teacher_name in teacher_rows:
            grouped[teacher_id] = {
                "teacher": teacher_name or "Unnamed Teacher",
                "students": []
            }

        # Students without an assigned teacher appear at the bottom.
        grouped[None] = {
            "teacher": "Unassigned",
            "students": []
        }

        for student_id, name, dob, join_date in student_rows:

            # Match teacher.py: find the latest student-period record
            # up to the selected period, then include only Current Students.
            # For a term report, the selected period is the final month of that term.
            period = _get_effective_period(
                cur, student_id, report_year, status_month_num
            )

            # Students without a period record are not included.
            if not period:
                continue

            student_status = str(period[1] or "").strip()
            if student_status.casefold() != "current student":
                continue

            teacher_id = period[0]

            # If the period's teacher is not in this admin's teacher list,
            # place the student in Unassigned rather than losing the student.
            if teacher_id not in grouped:
                teacher_id = None

            teacher_name = grouped[teacher_id]["teacher"]

            schedule_display = _get_effective_schedule(
                cur, student_id, admin_id, report_year, status_month_num
            )

            payment = payment_allocations.get(student_id, {})
            notes = ", ".join(payment.get("discount_notes", []))

            student_data = {
                "name": name or "",
                "dob": _format_date(dob),
                "age": _age_as_of(dob, report_date),
                "class_schedule": schedule_display,
                "teacher": teacher_name,
                "fee": int(payment.get("fee", 0)),
                "registration_fee": int(payment.get("registration_fee", 0)),
                "notes": notes
            }

            grouped[teacher_id]["students"].append(student_data)

        # Build all teacher tables, including teachers with no students.
        teacher_groups = []
        sorted_teacher_ids = sorted(
            [teacher_id for teacher_id in grouped if teacher_id is not None],
            key=lambda teacher_id: grouped[teacher_id]["teacher"].lower()
        )
        sorted_teacher_ids.append(None)  # Unassigned always appears last.

        for teacher_id in sorted_teacher_ids:
            group = grouped[teacher_id]
            rows = sorted(
                group["students"],
                key=lambda item: item["name"].lower()
            )

            for index, row in enumerate(rows, start=1):
                row["no"] = index

            teacher_groups.append({
                "teacher": group["teacher"],
                "students": rows
            })

        return render_template(
            "admin/report/student_report.html",
            teacher_groups=teacher_groups,
            report_year=report_year,
            report_term=report_term,
            report_month=report_month,
            report_month_num=report_month_num,
            age_month_label=age_month_label,
            report_label=f"{report_year} - Term {report_term}",
            current_year=today.year
        )
    finally:
        cur.close()
