# teacher_report.py
from flask import render_template, request, session
from db import mysql
from datetime import date, datetime
import calendar

TERM_MONTHS = {
    1: [1, 2, 3],
    2: [4, 5, 6],
    3: [7, 8, 9],
    4: [10, 11, 12],
}
MONTH_NAMES = {
    1: "January", 2: "February", 3: "March", 4: "April",
    5: "May", 6: "June", 7: "July", 8: "August",
    9: "September", 10: "October", 11: "November", 12: "December",
}


def _parse_date(value):
    if not value:
        return None
    if isinstance(value, date):
        return value
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, str):
        for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%Y/%m/%d"):
            try:
                return datetime.strptime(value.strip(), fmt).date()
            except ValueError:
                pass
    return None



def _age_in_month(dob_value, year, month):
    """Age in whole years as of the last day of the report month."""
    dob = _parse_date(dob_value)
    if not dob:
        return None
    last_day = calendar.monthrange(year, month)[1]
    report_date = date(year, month, last_day)
    age = report_date.year - dob.year
    if (report_date.month, report_date.day) < (dob.month, dob.day):
        age -= 1
    return age



def model_teacher_report():
    """Build the teacher teaching-count report for the selected year and term."""
    today = date.today()
    try:
        selected_year = int(request.args.get("year", today.year))
    except (TypeError, ValueError):
        selected_year = today.year
    try:
        selected_term = int(request.args.get("term", 3 if 7 <= today.month <= 9 else ((today.month - 1) // 3 + 1)))
    except (TypeError, ValueError):
        selected_term = 1
    if selected_term not in TERM_MONTHS:
        selected_term = 1

    months = TERM_MONTHS[selected_term]
    month_names = [MONTH_NAMES[m] for m in months]
    admin_id = session["id_admin"]
    cur = mysql.connection.cursor()
    try:
        # Teachers belonging to this admin/branch.
        cur.execute("""
            SELECT id_teacher, name
            FROM tbl_teacher
            WHERE id_admin = %s
            ORDER BY name
        """, (admin_id,))
        teacher_rows = cur.fetchall()

        # Non-trial students belonging to this branch.
        cur.execute("""
            SELECT id_student, name, dob, join_date
            FROM tbl_student
            WHERE id_admin = %s
              AND (is_trial = 0 OR is_trial IS NULL)
            ORDER BY name
        """, (admin_id,))
        student_rows = cur.fetchall()

        students = []
        student_ids = []
        for sid, name, dob, join_date in student_rows:
            students.append({
                "id": sid,
                "name": name,
                "dob": dob,
                "join_date": _parse_date(join_date),
            })
            student_ids.append(sid)

        # Retrieve period history for branch students, then use the latest
        # student-period row effective by each report month.
        periods_by_student = {sid: [] for sid in student_ids}
        if student_ids:
            placeholders = ",".join(["%s"] * len(student_ids))
            cur.execute(f"""
                SELECT id_student, year, month, id_teacher, status
                FROM tbl_student_period
                WHERE id_student IN ({placeholders})
                ORDER BY year ASC, month ASC
            """, tuple(student_ids))
            for sid, p_year, p_month, teacher_id, status in cur.fetchall():
                if p_year is not None and p_month is not None:
                    periods_by_student.setdefault(sid, []).append({
                        "year": int(p_year), "month": int(p_month),
                        "teacher_id": teacher_id, "status": (status or "").strip().lower(),
                    })

        teacher_reports = []
        for teacher_id, teacher_name in teacher_rows:
            month_counts = {m: [0] * 6 for m in months}
            for student in students:
                joined = student["join_date"]
                periods = periods_by_student.get(student["id"], [])
                for month in months:
                    # Students are not counted before their join month.
                    if joined and (joined.year, joined.month) > (selected_year, month):
                        continue
                    effective_period = None
                    for period in periods:
                        if (period["year"], period["month"]) <= (selected_year, month):
                            effective_period = period
                        else:
                            break
                    if not effective_period or effective_period["teacher_id"] != teacher_id:
                        continue
                    status = effective_period["status"]
                    if status in {"past student", "withdrawal", "withdrawn", "withdrawn student", "inactive"}:
                        continue
                    age = _age_in_month(student["dob"], selected_year, month)
                    if age is not None and 1 <= age <= 6:
                        month_counts[month][age - 1] += 1

            # Table rows: one row per age. The right total sums the monthly
            # teaching counts (not unique students across the term).
            rows = []
            for age in range(1, 7):
                monthly = [month_counts[m][age - 1] for m in months]
                rows.append({"age": age, "monthly": monthly, "total": sum(monthly)})
            # Monthly totals across age groups (keep the bottom TOTAL row),
            # but there is intentionally no grand total for the whole term.
            month_totals = [sum(month_counts[m]) for m in months]
            teacher_reports.append({
                "name": teacher_name,
                "rows": rows,
                "month_totals": month_totals,
            })

        return render_template(
            "admin/report/teacher_report.html",
            teacher_reports=teacher_reports,
            selected_year=selected_year,
            selected_term=selected_term,
            months=months,
            month_names=month_names,
            term_months=TERM_MONTHS,
        )
    finally:
        cur.close()
