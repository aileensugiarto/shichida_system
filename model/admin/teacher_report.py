
# teacher_report.py

from flask import render_template, request, session, send_file
from db import mysql
from datetime import date, datetime
import calendar
import io

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.enums import TA_CENTER, TA_LEFT
from reportlab.platypus import (
    SimpleDocTemplate,
    Table,
    TableStyle,
    Paragraph,
    Spacer,
    KeepTogether
)


TERM_MONTHS = {
    1: [1, 2, 3],
    2: [4, 5, 6],
    3: [7, 8, 9],
    4: [10, 11, 12],
}

MONTH_NAMES = {
    1: "January", 2: "February", 3: "March",
    4: "April", 5: "May", 6: "June",
    7: "July", 8: "August", 9: "September",
    10: "October", 11: "November", 12: "December",
}

TERM_LABELS = {
    1: "Jan-Mar",
    2: "Apr-Jun",
    3: "Jul-Sep",
    4: "Oct-Dec",
}


def _parse_date(value):
    if not value:
        return None

    if isinstance(value, datetime):
        return value.date()

    if isinstance(value, date):
        return value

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


def _build_teacher_report_data():
    """Build shared teacher report data for webpage and PDF."""

    today = date.today()

    try:
        selected_year = int(request.args.get("year", today.year))
    except (TypeError, ValueError):
        selected_year = today.year

    default_term = 3 if 7 <= today.month <= 9 else ((today.month - 1) // 3 + 1)

    try:
        selected_term = int(request.args.get("term", default_term))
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

        # Retrieve student period history.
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
                        "year": int(p_year),
                        "month": int(p_month),
                        "teacher_id": teacher_id,
                        "status": (status or "").strip().lower(),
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

                    if not effective_period:
                        continue

                    if effective_period["teacher_id"] != teacher_id:
                        continue

                    status = effective_period["status"]

                    if status in {
                        "past student",
                        "withdrawal",
                        "withdrawn",
                        "withdrawn student",
                        "inactive"
                    }:
                        continue

                    age = _age_in_month(
                        student["dob"],
                        selected_year,
                        month
                    )

                    if age is not None and 1 <= age <= 6:
                        month_counts[month][age - 1] += 1

            # One row per age group.
            rows = []

            for age in range(1, 7):
                monthly = [
                    month_counts[m][age - 1]
                    for m in months
                ]

                rows.append({
                    "age": age,
                    "monthly": monthly,
                    "total": sum(monthly)
                })

            # Monthly totals across age groups.
            month_totals = [
                sum(month_counts[m])
                for m in months
            ]

            teacher_reports.append({
                "name": teacher_name,
                "rows": rows,
                "month_totals": month_totals,
            })

        return {
            "teacher_reports": teacher_reports,
            "selected_year": selected_year,
            "selected_term": selected_term,
            "months": months,
            "month_names": month_names,
        }

    finally:
        cur.close()


def model_teacher_report():
    """Display the teacher report webpage."""

    report = _build_teacher_report_data()

    return render_template(
        "admin/report/teacher_report.html",
        teacher_reports=report["teacher_reports"],
        selected_year=report["selected_year"],
        selected_term=report["selected_term"],
        months=report["months"],
        month_names=report["month_names"],
        term_months=TERM_MONTHS,
    )


def model_teacher_report_pdf():
    """Generate a clean PDF containing all teacher report tables."""

    report = _build_teacher_report_data()

    teacher_reports = report["teacher_reports"]
    selected_year = report["selected_year"]
    selected_term = report["selected_term"]
    month_names = report["month_names"]

    # Retrieve branch name.
    cur = mysql.connection.cursor()

    try:
        cur.execute("""
            SELECT b.branch_name
            FROM tbl_admin a
            JOIN tbl_branch b ON a.id_branch = b.id_branch
            WHERE a.id_admin = %s
        """, (session["id_admin"],))

        branch_row = cur.fetchone()

        branch_name = branch_row[0] if branch_row else ""

    finally:
        cur.close()

    output = io.BytesIO()

    document = SimpleDocTemplate(
        output,
        pagesize=A4,
        rightMargin=45,
        leftMargin=45,
        topMargin=45,
        bottomMargin=45
    )

    styles = getSampleStyleSheet()

    title_style = ParagraphStyle(
        "StudentReportTitle",
        parent=styles["Title"],
        fontName="Helvetica-Bold",
        fontSize=15,
        leading=21,
        textColor=colors.black,
        alignment=TA_LEFT,
        spaceBefore=0,
        spaceAfter=7.5
    )

    # Main PDF term heading.
    term_style = ParagraphStyle(
        "TermHeading",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=12,
        leading=17,
        textColor=colors.HexColor("#000000"),
        alignment=TA_LEFT,
        spaceBefore=0,
        spaceAfter=2
    )

    # Teacher name above each table.
    teacher_style = ParagraphStyle(
        "TeacherHeading",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=12,
        leading=17,
        textColor=colors.black,
        alignment=TA_LEFT,
        spaceBefore=0,
        spaceAfter=6
    )

    normal_style = ParagraphStyle(
        "NormalReport",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=10,
        textColor=colors.HexColor("#333333")
    )

    elements = []

    # Main PDF title with branch name.
    elements.append(
        Paragraph(
            f"Teacher Report {branch_name}",
            title_style
        )
    )

    # Example: Term: Jul-Sep 2026
    term_text = (
        f"Term: {TERM_LABELS[selected_term]} {selected_year}"
    )

    elements.append(
        Paragraph(term_text, term_style)
    )

    if not teacher_reports:
        elements.append(
            Paragraph("No teachers found for this branch.", normal_style)
        )

    for teacher in teacher_reports:

        # Table header.
        table_data = [
            ["Age"] +
            [month[:3] for month in month_names] +
            ["Total"]
        ]

        # Age rows.
        for row in teacher["rows"]:

            table_data.append(
                [
                    f"{row['age']} year{'s' if row['age'] != 1 else ''}"
                ] +
                row["monthly"] +
                [row["total"]]
            )

        # Bottom TOTAL row.
        # The final cell is intentionally blank.
        table_data.append(
            ["TOTAL"] + teacher["month_totals"] + [""]
        )

        # Table dimensions.
        available_width = A4[0] - 90
        column_count = len(table_data[0])

        column_widths = [available_width / column_count] * column_count

        pdf_table = Table(
            table_data,
            colWidths=column_widths,
            repeatRows=1,
            hAlign="LEFT"
        )

        pdf_table.setStyle(TableStyle([

            # Header row bold.
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),

            # Normal body text.
            ("FONTNAME", (0, 1), (-2, -2), "Helvetica"),

            # Right-side TOTAL column bold.
            ("FONTNAME", (-1, 1), (-1, -2), "Helvetica-Bold"),

            # Bottom TOTAL row bold.
            ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),

            # Font size.
            ("FONTSIZE", (0, 0), (-1, -1), 10),

            # Alignment.
            ("ALIGN", (0, 0), (-1, -1), "CENTER"),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),

            # White background.
            ("BACKGROUND", (0, 0), (-1, -1), colors.white),

            # Grey borders.
            ("GRID", (0, 0), (-1, -1), 0.6, colors.HexColor("#BFC3C7")),

            # Header and bottom total borders.
            ("LINEBELOW", (0, 0), (-1, 0), 1, colors.HexColor("#666666")),
            ("LINEABOVE", (0, -1), (-1, -1), 1, colors.HexColor("#666666")),

            # Cell spacing.
            ("TOPPADDING", (0, 0), (-1, -1), 9),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 9),
            ("LEFTPADDING", (0, 0), (-1, -1), 8),
            ("RIGHTPADDING", (0, 0), (-1, -1), 8),

        ]))

        # Keep each teacher heading together with its table.
        teacher_section = [
            Paragraph(
                f"Teacher: {teacher['name']}",
                teacher_style
            ),
            pdf_table,
            Spacer(1, 25)
        ]

        elements.append(KeepTogether(teacher_section))

    document.build(elements)

    output.seek(0)

    filename = (
        f"TeacherReport_{selected_year}_Term{selected_term}.pdf"
    )

    return send_file(
        output,
        as_attachment=True,
        download_name=filename,
        mimetype="application/pdf"
    )
