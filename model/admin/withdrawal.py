from flask import render_template, request, session, send_file
from db import mysql
from datetime import date, datetime
import calendar
import io
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.enums import TA_LEFT, TA_CENTER
from reportlab.platypus import (
    SimpleDocTemplate, Table, TableStyle, Paragraph
)


# =========================================================
# HELPERS
# =========================================================

def _parse_date(value):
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


def _format_date(value):
    parsed = _parse_date(value)
    return parsed.strftime("%d-%b-%y") if parsed else ""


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


def _normalize_status(value):
    return str(value or "").strip().lower()


# =========================================================
# SHARED WITHDRAWAL REPORT DATA
# =========================================================

def _build_withdrawal_report_data():
    today = date.today()

    # Selected month
    try:
        report_year = int(request.args.get("year", today.year))
    except (TypeError, ValueError):
        report_year = today.year

    try:
        report_month_num = int(request.args.get("month", today.month))
    except (TypeError, ValueError):
        report_month_num = today.month

    if report_month_num not in range(1, 13):
        report_month_num = today.month

    report_month = calendar.month_name[report_month_num]
    age_month_label = calendar.month_abbr[report_month_num].upper()

    month_start = date(report_year, report_month_num, 1)

    if report_month_num == 12:
        next_month = date(report_year + 1, 1, 1)
    else:
        next_month = date(report_year, report_month_num + 1, 1)

    month_end = next_month.fromordinal(next_month.toordinal() - 1)

    admin_id = session["id_admin"]
    cur = mysql.connection.cursor()

    try:
        # -------------------------------------------------
        # GET LOGGED-IN ADMIN'S BRANCH NAME
        # -------------------------------------------------

        cur.execute("""
            SELECT b.branch_name
            FROM tbl_admin a
            INNER JOIN tbl_branch b
                ON a.id_branch = b.id_branch
            WHERE a.id_admin = %s
            LIMIT 1
        """, (admin_id,))

        branch_row = cur.fetchone()
        branch_name = branch_row[0] if branch_row else ""

        # -------------------------------------------------
        # GET STUDENTS BELONGING TO THIS ADMIN ONLY
        # EXCLUDE TRIAL STUDENTS
        # -------------------------------------------------

        cur.execute("""
            SELECT
                s.id_student,
                s.name,
                s.dob,
                s.join_date
            FROM tbl_student s
            WHERE s.id_admin = %s
              AND (s.is_trial = 0 OR s.is_trial IS NULL)
            ORDER BY s.name ASC
        """, (admin_id,))

        student_rows = cur.fetchall()

        # -------------------------------------------------
        # GET STUDENT STATUS HISTORY UP TO SELECTED MONTH
        # -------------------------------------------------

        cur.execute("""
            SELECT
                sp.id_student,
                sp.year,
                sp.month,
                sp.status,
                sp.id_student_period
            FROM tbl_student_period sp
            INNER JOIN tbl_student s
                ON s.id_student = sp.id_student
            WHERE s.id_admin = %s
              AND (s.is_trial = 0 OR s.is_trial IS NULL)
              AND (
                    sp.year < %s
                    OR (sp.year = %s AND sp.month <= %s)
              )
            ORDER BY
                sp.id_student ASC,
                sp.year ASC,
                sp.month ASC,
                sp.id_student_period ASC
        """, (
            admin_id,
            report_year,
            report_year,
            report_month_num
        ))

        history_rows = cur.fetchall()

        # Group status history by student.
        status_history = {}

        for row in history_rows:
            student_id, year, month, status, period_id = row

            if not year or not month:
                continue

            try:
                year = int(year)
                month = int(month)
            except (TypeError, ValueError):
                continue

            if month not in range(1, 13):
                continue

            status_history.setdefault(student_id, []).append({
                "year": year,
                "month": month,
                "status": _normalize_status(status),
                "period_id": period_id
            })

        # -------------------------------------------------
        # DETECT WITHDRAWAL EVENTS
        # -------------------------------------------------

        withdrawal_rows = []

        for student_id, name, dob, join_date in student_rows:
            joined_date = _parse_date(join_date)
            history = status_history.get(student_id, [])

            if not history:
                continue

            # Keep only the latest status record for each month.
            monthly_status = {}

            for item in history:
                key = (item["year"], item["month"])
                monthly_status[key] = item

            history = [
                monthly_status[key]
                for key in sorted(monthly_status.keys())
            ]

            previous_status = None

            for item in history:
                current_status = item["status"]

                event_date = date(
                    item["year"],
                    item["month"],
                    1
                )

                # First recorded Current Student status:
                # this is the student's initial enrollment.
                if previous_status is None:
                    if current_status == "current student":
                        initial_enrollment_date = joined_date or event_date

                        if (
                            month_start <= initial_enrollment_date <= month_end
                            and initial_enrollment_date <= event_date
                        ):
                            # Enrollment is not a withdrawal.
                            pass

                # Current Student -> Past Student
                elif (
                    previous_status == "current student"
                    and current_status == "past student"
                ):
                    if month_start <= event_date <= month_end:
                        withdrawal_rows.append({
                            "date": _format_date(event_date),
                            "sort_date": event_date,
                            "name": name or "",
                            "dob": _format_date(dob),
                            "age": _age_as_of(dob, event_date),
                            "class_language": "English",
                            "note": "Postponed"
                        })

                previous_status = current_status

        # -------------------------------------------------
        # SORT AND NUMBER WITHDRAWALS
        # -------------------------------------------------

        withdrawal_rows.sort(
            key=lambda item: (
                item["sort_date"],
                item["name"].lower()
            )
        )

        for index, row in enumerate(withdrawal_rows, start=1):
            row["no"] = index

        return {
            "withdrawal_rows": withdrawal_rows,
            "branch_name": branch_name,
            "report_year": report_year,
            "report_month": report_month,
            "report_month_num": report_month_num,
            "age_month_label": age_month_label,
            "report_label": f"{report_month} {report_year}",
            "current_year": today.year
        }

    finally:
        cur.close()


# =========================================================
# WITHDRAWAL REPORT PAGE
# =========================================================

def model_withdrawal_report():
    report_data = _build_withdrawal_report_data()

    return render_template(
        "admin/report/withdrawal.html",
        **report_data
    )


# =========================================================
# WITHDRAWAL REPORT PDF
# =========================================================

def model_withdrawal_report_pdf():
    report_data = _build_withdrawal_report_data()

    withdrawal_rows = report_data["withdrawal_rows"]
    branch_name = report_data["branch_name"]
    report_year = report_data["report_year"]
    report_month = report_data["report_month"]
    age_month_label = report_data["age_month_label"]

    buffer = io.BytesIO()

    pdf = SimpleDocTemplate(
        buffer,
        pagesize=landscape(A4),
        rightMargin=35,
        leftMargin=35,
        topMargin=35,
        bottomMargin=35
    )

    styles = getSampleStyleSheet()

    title_style = ParagraphStyle(
        "ReportTitle",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=15,
        leading=21,
        textColor=colors.black,
        alignment=TA_LEFT,
        spaceAfter=7.5
    )

    month_style = ParagraphStyle(
        "ReportMonth",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=12,
        leading=17,
        textColor=colors.black,
        alignment=TA_LEFT,
        spaceAfter=2
    )

    branch_style = ParagraphStyle (
        "EnrollmentReportBranch",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=12,
        leading=17,
        textColor=colors.black,
        alignment=TA_LEFT,
        spaceBefore=0,
        spaceAfter=6
    )

    header_style = ParagraphStyle(
        "TableHeader",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=8,
        leading=10,
        textColor=colors.HexColor("#3d4b5c"),
        alignment=TA_CENTER
    )

    cell_style = ParagraphStyle(
        "TableCell",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=8,
        leading=10,
        textColor=colors.black,
        alignment=TA_CENTER
    )

    name_style = ParagraphStyle(
        "NameCell",
        parent=cell_style,
        alignment=TA_LEFT
    )

    story = [
        Paragraph(
            f"Withdrawal Report",
            title_style
        ),
        Paragraph(
            f"Month and Year: {escape(report_month)} {report_year}",
            month_style
        ),
        Paragraph(
            f"Name of Center: {escape(str(branch_name))}",
            branch_style
        )
    ]

    headers = [
        "No",
        "Date of Withdrawal",
        "Child's Name",
        "Date of Birth",
        f"Age ({age_month_label})",
        "Class (Language)",
        "Note"
    ]

    table_data = [[
        Paragraph(escape(header), header_style)
        for header in headers
    ]]

    if withdrawal_rows:
        for student in withdrawal_rows:
            table_data.append([
                Paragraph(str(student["no"]), cell_style),
                Paragraph(escape(str(student["date"])), cell_style),
                Paragraph(escape(str(student["name"])), name_style),
                Paragraph(escape(str(student["dob"])), cell_style),
                Paragraph(escape(str(student["age"])), cell_style),
                Paragraph(escape(str(student["class_language"])), cell_style),
                Paragraph(escape(str(student["note"])), cell_style)
            ])
    else:
        table_data.append([
            Paragraph(
                f"No withdrawal data found for "
                f"{escape(report_month)} {report_year}.",
                cell_style
            ),
            "", "", "", "", "", ""
        ])

    page_width = landscape(A4)[0] - 70
    column_widths = [
        35,
        105,
        180,
        90,
        65,
        115,
        page_width - (35 + 105 + 180 + 90 + 65 + 115)
    ]

    table = Table(
        table_data,
        colWidths=column_widths,
        repeatRows=1,
        hAlign="LEFT"
    )

    table_style = [
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#F4F6F8")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#3d4b5c")),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#d9dee3")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, 0), 9),
        ("BOTTOMPADDING", (0, 0), (-1, 0), 9),
        ("TOPPADDING", (0, 1), (-1, -1), 7),
        ("BOTTOMPADDING", (0, 1), (-1, -1), 7),
        ("BACKGROUND", (0, 1), (-1, -1), colors.white)
    ]

    if not withdrawal_rows:
        table_style.extend([
            ("SPAN", (0, 1), (-1, 1)),
            ("TOPPADDING", (0, 1), (-1, 1), 18),
            ("BOTTOMPADDING", (0, 1), (-1, 1), 18)
        ])

    table.setStyle(TableStyle(table_style))
    story.append(table)

    pdf.build(story)

    buffer.seek(0)

    filename = f"WithdrawalReport_{report_year}_{report_data['report_month_num']}.pdf"

    return send_file(
        buffer,
        as_attachment=True,
        download_name=filename,
        mimetype="application/pdf"
    )
