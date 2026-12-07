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
    SimpleDocTemplate,
    Table,
    TableStyle,
    Paragraph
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
# SHARED ENROLLMENT REPORT DATA
# =========================================================

def _build_enrollment_report_data():

    today = date.today()

    # -----------------------------------------------------
    # SELECTED MONTH AND YEAR
    # -----------------------------------------------------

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

    month_end = date.fromordinal(next_month.toordinal() - 1)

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
        # GET ALL STATUS HISTORY
        #
        # We need the full history to determine whether the
        # first recorded status was Current Student.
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
            ORDER BY
                sp.id_student ASC,
                sp.year ASC,
                sp.month ASC,
                sp.id_student_period ASC
        """, (admin_id,))

        history_rows = cur.fetchall()

        # -------------------------------------------------
        # GROUP STATUS HISTORY BY STUDENT
        # -------------------------------------------------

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
        # DETECT ENROLLMENT EVENTS
        # -------------------------------------------------

        enrollment_rows = []

        for student_id, name, dob, join_date in student_rows:

            joined_date = _parse_date(join_date)

            history = status_history.get(student_id, [])

            if not history:
                continue

            # Keep the latest status record for each month.
            # This handles multiple term records in one month.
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

                # -------------------------------------------------
                # FIRST RECORDED STATUS
                #
                # If the first status is Current Student,
                # this is the student's initial enrollment.
                # Use the actual join_date.
                # -------------------------------------------------

                if previous_status is None:

                    if current_status == "current student":

                        enrollment_date = joined_date or event_date

                        if month_start <= enrollment_date <= month_end:

                            enrollment_rows.append({
                                "date": _format_date(enrollment_date),
                                "sort_date": enrollment_date,
                                "name": name or "",
                                "dob": _format_date(dob),
                                "age": _age_as_of(dob, enrollment_date),
                                "class_language": "English"
                            })

                # -------------------------------------------------
                # RETURNING STUDENT
                #
                # Past Student -> Current Student
                # Use the first day of the recorded month.
                # -------------------------------------------------

                elif (
                    previous_status == "past student"
                    and current_status == "current student"
                ):

                    if month_start <= event_date <= month_end:

                        enrollment_rows.append({
                            "date": _format_date(event_date),
                            "sort_date": event_date,
                            "name": name or "",
                            "dob": _format_date(dob),
                            "age": _age_as_of(dob, event_date),
                            "class_language": "English"
                        })

                previous_status = current_status

        # -------------------------------------------------
        # SORT AND NUMBER ENROLLMENTS
        # -------------------------------------------------

        enrollment_rows.sort(
            key=lambda item: (
                item["sort_date"],
                item["name"].lower()
            )
        )

        for index, row in enumerate(enrollment_rows, start=1):
            row["no"] = index

        return {
            "enrollment_rows": enrollment_rows,
            "branch_name": branch_name,
            "report_year": report_year,
            "report_month": report_month,
            "report_month_num": report_month_num,
            "age_month_label": age_month_label,
            "report_label": f"{report_month} {report_year}"
        }

    finally:
        cur.close()


# =========================================================
# ENROLLMENT REPORT PAGE
# =========================================================

def model_enrollment_report():

    report = _build_enrollment_report_data()

    return render_template(
        "admin/report/enrollment.html",
        enrollment_rows=report["enrollment_rows"],
        branch_name=report["branch_name"],
        report_year=report["report_year"],
        report_month=report["report_month"],
        report_month_num=report["report_month_num"],
        age_month_label=report["age_month_label"],
        report_label=report["report_label"],
        current_year=date.today().year
    )


# =========================================================
# DOWNLOAD ENROLLMENT REPORT PDF
# =========================================================

def model_enrollment_report_pdf():
    """Generate PDF containing the selected month's enrollments."""

    report = _build_enrollment_report_data()

    enrollment_rows = report["enrollment_rows"]
    branch_name = report["branch_name"]
    report_year = report["report_year"]
    report_month = report["report_month"]
    age_month_label = report["age_month_label"]

    output = io.BytesIO()

    document = SimpleDocTemplate(
        output,
        pagesize=landscape(A4),
        rightMargin=45,
        leftMargin=45,
        topMargin=45,
        bottomMargin=45
    )

    styles = getSampleStyleSheet()

    # -----------------------------------------------------
    # PDF TEXT STYLES
    # Same reference design as Teacher Report PDF.
    # -----------------------------------------------------

    title_style = ParagraphStyle(
        "EnrollmentReportTitle",
        parent=styles["Title"],
        fontName="Helvetica-Bold",
        fontSize=15,
        leading=21,
        textColor=colors.black,
        alignment=TA_LEFT,
        spaceBefore=0,
        spaceAfter=7.5
    )

    term_style = ParagraphStyle(
        "EnrollmentReportTerm",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=12,
        leading=17,
        textColor=colors.black,
        alignment=TA_LEFT,
        spaceBefore=0,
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

    body_style = ParagraphStyle(
        "EnrollmentReportBody",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=9,
        leading=12,
        textColor=colors.HexColor("#333333"),
        alignment=TA_LEFT
    )

    center_style = ParagraphStyle(
        "EnrollmentReportCenter",
        parent=body_style,
        alignment=TA_CENTER
    )

    header_style = ParagraphStyle(
        "EnrollmentReportHeader",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=9,
        leading=11,
        textColor=colors.HexColor("#3D4B5C"),
        alignment=TA_CENTER
    )

    elements = []

    # -----------------------------------------------------
    # TITLE
    # -----------------------------------------------------

    elements.append(
        Paragraph(
            f"Enrollment Report",
            title_style
        )
    )

    # Selected month and year.
    elements.append(
        Paragraph(
            f"Month and Year: {escape(str(report_month))} {report_year}",
            term_style
        )
    )

    elements.append(
        Paragraph(
            f"Name of Center: {escape(str(branch_name or ''))}",
            branch_style
        )
    )

    # -----------------------------------------------------
    # TABLE DATA
    # -----------------------------------------------------

    headers = [
        "No",
        "Date of Enrollment",
        "Child's Name",
        "Date of Birth",
        f"Age ({age_month_label})",
        "Class (Language)"
    ]

    table_data = [[
        Paragraph(header, header_style)
        for header in headers
    ]]

    if enrollment_rows:

        for student in enrollment_rows:

            table_data.append([
                Paragraph(
                    escape(str(student.get("no", ""))),
                    center_style
                ),
                Paragraph(
                    escape(str(student.get("date", ""))),
                    center_style
                ),
                Paragraph(
                    escape(str(student.get("name", ""))),
                    body_style
                ),
                Paragraph(
                    escape(str(student.get("dob", ""))),
                    center_style
                ),
                Paragraph(
                    escape(str(student.get("age", ""))),
                    center_style
                ),
                Paragraph(
                    escape(str(student.get("class_language", ""))),
                    center_style
                )
            ])

    else:

        table_data.append([
            Paragraph("No enrollment data found.", center_style),
            "",
            "",
            "",
            "",
            ""
        ])

    # -----------------------------------------------------
    # TABLE DIMENSIONS
    # -----------------------------------------------------

    available_width = landscape(A4)[0] - 90

    proportions = [
        0.055,  # No.
        0.15,   # Date of Enrollment
        0.25,   # Child's Name
        0.15,   # Date of Birth
        0.12,   # Age
        0.275   # Class (Language)
    ]

    column_widths = [
        available_width * proportion
        for proportion in proportions
    ]

    enrollment_table = Table(
        table_data,
        colWidths=column_widths,
        repeatRows=1,
        hAlign="LEFT"
    )

    table_style_commands = [
        # Header.
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#F4F6F8")),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#3D4B5C")),

        # Body.
        ("BACKGROUND", (0, 1), (-1, -1), colors.white),
        ("FONTNAME", (0, 1), (-1, -1), "Helvetica"),
        ("TEXTCOLOR", (0, 1), (-1, -1), colors.black),

        # Alignment.
        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),

        # Borders.
        ("GRID", (0, 0), (-1, -1), 0.6, colors.HexColor("#BFC3C7")),
        ("LINEBELOW", (0, 0), (-1, 0), 1, colors.HexColor("#666666")),

        # Cell spacing.
        ("TOPPADDING", (0, 0), (-1, -1), 8),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
    ]

    if not enrollment_rows:
        table_style_commands.extend([
            ("SPAN", (0, 1), (-1, 1)),
            ("ALIGN", (0, 1), (-1, 1), "CENTER"),
        ])

    enrollment_table.setStyle(TableStyle(table_style_commands))

    elements.append(enrollment_table)

    document.build(elements)

    output.seek(0)

    filename = (
        f"EnrollmentReport_{report_year}_{report_month}.pdf"
    )

    return send_file(
        output,
        as_attachment=True,
        download_name=filename,
        mimetype="application/pdf"
    )
