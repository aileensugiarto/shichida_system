from flask import render_template, request, session, jsonify, send_file
from db import mysql
from datetime import date, datetime
import calendar
import io

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.units import mm
from reportlab.platypus import (
    SimpleDocTemplate,
    Table,
    TableStyle,
    Paragraph,
    Spacer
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


def _normalize_status(value):
    return str(value or "").strip().lower()


def _get_monthly_history(cur, admin_id, report_year, report_month):
    """
    Get student status history up to the selected month.
    Only students belonging to the logged-in admin are included.
    """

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
        report_month
    ))

    history_rows = cur.fetchall()

    status_history = {}

    for row in history_rows:

        student_id, year, month, status, period_id = row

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

    # Keep the latest record for each student in each month.
    # This handles multiple term records in the same month.
    monthly_history = {}

    for student_id, history in status_history.items():

        monthly_status = {}

        for item in history:
            key = (item["year"], item["month"])
            monthly_status[key] = item

        monthly_history[student_id] = [
            monthly_status[key]
            for key in sorted(monthly_status.keys())
        ]

    return monthly_history


# =========================================================
# MONTHLY STUDENT SUMMARY
# =========================================================

def model_monthly_summary():

    today = date.today()

    # -----------------------------------------------------
    # SELECTED MONTH AND YEAR
    # -----------------------------------------------------

    try:
        report_year = int(request.values.get("year", today.year))
    except (TypeError, ValueError):
        report_year = today.year

    try:
        report_month_num = int(request.values.get("month", today.month))
    except (TypeError, ValueError):
        report_month_num = today.month

    if report_month_num not in range(1, 13):
        report_month_num = today.month

    if report_year < 1900 or report_year > 9999:
        report_year = today.year

    report_month = calendar.month_name[report_month_num]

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
        # GET LOGGED-IN ADMIN'S BRANCH
        # -------------------------------------------------

        cur.execute("""
            SELECT
                a.id_branch,
                b.branch_name
            FROM tbl_admin a
            INNER JOIN tbl_branch b
                ON a.id_branch = b.id_branch
            WHERE a.id_admin = %s
            LIMIT 1
        """, (admin_id,))

        branch_row = cur.fetchone()

        if not branch_row:
            return "Branch information not found.", 404

        branch_id = branch_row[0]
        branch_name = branch_row[1]

        # -------------------------------------------------
        # SAVE TEMPORARY LEAVE (INLINE EDIT)
        # -------------------------------------------------

        if request.method == "POST":

            data = request.get_json(silent=True) or request.form

            try:
                temporary_leave = int(data.get("temporary_leave", 0))
            except (TypeError, ValueError):
                return jsonify({
                    "success": False,
                    "message": "Please enter a valid number."
                }), 400

            if temporary_leave < 0:
                return jsonify({
                    "success": False,
                    "message": "The number cannot be negative."
                }), 400

            cur.execute("""
                INSERT INTO tbl_student_summary
                    (id_branch, year, month, temporary_leave)
                VALUES (%s, %s, %s, %s)
                ON DUPLICATE KEY UPDATE
                    temporary_leave = VALUES(temporary_leave)
            """, (
                branch_id,
                report_year,
                report_month_num,
                temporary_leave
            ))

            mysql.connection.commit()

            return jsonify({
                "success": True,
                "temporary_leave": temporary_leave
            })

        # -------------------------------------------------
        # GET ALL NON-TRIAL STUDENTS IN THIS ADMIN'S BRANCH
        # -------------------------------------------------

        cur.execute("""
            SELECT
                id_student,
                name,
                join_date
            FROM tbl_student
            WHERE id_admin = %s
              AND (is_trial = 0 OR is_trial IS NULL)
        """, (admin_id,))

        student_rows = cur.fetchall()

        # Total students ever registered in this branch.
        total_students = len(student_rows)

        # -------------------------------------------------
        # GET STATUS HISTORY UP TO SELECTED MONTH
        # -------------------------------------------------

        monthly_history = _get_monthly_history(
            cur,
            admin_id,
            report_year,
            report_month_num
        )

        active_students = 0
        new_enrollments = 0
        withdrawals = 0

        # -------------------------------------------------
        # CALCULATE MONTHLY TOTALS
        # -------------------------------------------------

        for student_id, student_name, join_date_value in student_rows:

            join_date = _parse_date(join_date_value)

            history = monthly_history.get(student_id, [])

            # ---------------------------------------------
            # NEW ENROLLMENT
            #
            # First-time enrollment is counted using the
            # student's actual join_date.
            # ---------------------------------------------

            if join_date and month_start <= join_date <= month_end:
                new_enrollments += 1

            # ---------------------------------------------
            # ACTIVE STUDENTS
            #
            # Use the latest effective status up to the
            # selected month.
            #
            # If there is no period record yet, follow the
            # Student page behavior: default to Current
            # Student, provided the student has joined.
            # ---------------------------------------------

            if join_date and join_date > month_end:
                continue

            if history:
                effective_status = history[-1]["status"]
            else:
                effective_status = "current student"

            if effective_status == "current student":
                active_students += 1

            # ---------------------------------------------
            # ENROLLMENT / WITHDRAWAL STATUS TRANSITIONS
            # ---------------------------------------------

            previous_status = None

            for item in history:

                current_status = item["status"]

                event_date = date(
                    item["year"],
                    item["month"],
                    1
                )

                if previous_status is not None:

                    # Returning student:
                    # Past Student -> Current Student
                    if (
                        previous_status == "past student"
                        and current_status == "current student"
                        and month_start <= event_date <= month_end
                    ):
                        new_enrollments += 1

                    # Withdrawal:
                    # Current Student -> Past Student
                    elif (
                        previous_status == "current student"
                        and current_status == "past student"
                        and month_start <= event_date <= month_end
                    ):
                        withdrawals += 1

                previous_status = current_status

        # -------------------------------------------------
        # GET TEMPORARY LEAVE FOR SELECTED BRANCH/MONTH
        # -------------------------------------------------

        cur.execute("""
            SELECT temporary_leave
            FROM tbl_student_summary
            WHERE id_branch = %s
              AND year = %s
              AND month = %s
            LIMIT 1
        """, (
            branch_id,
            report_year,
            report_month_num
        ))

        temporary_leave_row = cur.fetchone()

        temporary_leave = (
            int(temporary_leave_row[0] or 0)
            if temporary_leave_row
            else 0
        )

        # -------------------------------------------------
        # RENDER PAGE
        # -------------------------------------------------

        return render_template(
            "admin/report/summary.html",
            branch_name=branch_name,
            report_year=report_year,
            report_month=report_month,
            report_month_num=report_month_num,
            total_students=total_students,
            active_students=active_students,
            new_enrollments=new_enrollments,
            withdrawals=withdrawals,
            temporary_leave=temporary_leave
        )

    finally:
        cur.close()



# =========================================================
# DOWNLOAD MONTHLY SUMMARY PDF
# =========================================================

def model_monthly_summary_pdf():
    """Generate PDF for the selected monthly summary."""

    today = date.today()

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

    if report_year < 1900 or report_year > 9999:
        report_year = today.year

    report_month = calendar.month_name[report_month_num]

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
        # GET BRANCH NAME
        # -------------------------------------------------

        cur.execute("""
            SELECT
                a.id_branch,
                b.branch_name
            FROM tbl_admin a
            INNER JOIN tbl_branch b
                ON a.id_branch = b.id_branch
            WHERE a.id_admin = %s
            LIMIT 1
        """, (admin_id,))

        branch_row = cur.fetchone()

        if not branch_row:
            return "Branch information not found.", 404

        branch_id = branch_row[0]
        branch_name = branch_row[1]

        # -------------------------------------------------
        # GET STUDENTS
        # -------------------------------------------------

        cur.execute("""
            SELECT
                id_student,
                name,
                join_date
            FROM tbl_student
            WHERE id_admin = %s
              AND (is_trial = 0 OR is_trial IS NULL)
        """, (admin_id,))

        student_rows = cur.fetchall()

        total_students = len(student_rows)

        # -------------------------------------------------
        # GET STUDENT STATUS HISTORY
        # -------------------------------------------------

        monthly_history = _get_monthly_history(
            cur,
            admin_id,
            report_year,
            report_month_num
        )

        active_students = 0
        new_enrollments = 0
        withdrawals = 0

        # -------------------------------------------------
        # CALCULATE MONTHLY TOTALS
        # -------------------------------------------------

        for student_id, student_name, join_date_value in student_rows:

            join_date = _parse_date(join_date_value)

            history = monthly_history.get(student_id, [])

            # New enrollment based on actual join date.
            if join_date and month_start <= join_date <= month_end:
                new_enrollments += 1

            # Students who have not joined yet are excluded.
            if join_date and join_date > month_end:
                continue

            # Active students.
            if history:
                effective_status = history[-1]["status"]
            else:
                effective_status = "current student"

            if effective_status == "current student":
                active_students += 1

            # Enrollment and withdrawal transitions.
            previous_status = None

            for item in history:

                current_status = item["status"]

                event_date = date(
                    item["year"],
                    item["month"],
                    1
                )

                if previous_status is not None:

                    # Returning student.
                    if (
                        previous_status == "past student"
                        and current_status == "current student"
                        and month_start <= event_date <= month_end
                    ):
                        new_enrollments += 1

                    # Withdrawal.
                    elif (
                        previous_status == "current student"
                        and current_status == "past student"
                        and month_start <= event_date <= month_end
                    ):
                        withdrawals += 1

                previous_status = current_status

        # -------------------------------------------------
        # GET TEMPORARY LEAVE
        # -------------------------------------------------

        cur.execute("""
            SELECT temporary_leave
            FROM tbl_student_summary
            WHERE id_branch = %s
              AND year = %s
              AND month = %s
            LIMIT 1
        """, (
            branch_id,
            report_year,
            report_month_num
        ))

        temporary_leave_row = cur.fetchone()

        temporary_leave = (
            int(temporary_leave_row[0] or 0)
            if temporary_leave_row
            else 0
        )

    finally:
        cur.close()

    # -----------------------------------------------------
    # CREATE PDF
    # -----------------------------------------------------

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

    # Main title: same design as Teacher Report PDF.
    title_style = ParagraphStyle(
        "SummaryTitle",
        parent=styles["Title"],
        fontName="Helvetica-Bold",
        fontSize=15,
        leading=21,
        textColor=colors.black,
        alignment=TA_LEFT,
        spaceBefore=0,
        spaceAfter=7.5
    )

    branch_style = ParagraphStyle (
        "SummaryBranch",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=12,
        leading=17,
        textColor=colors.black,
        alignment=TA_LEFT,
        spaceBefore=0,
        spaceAfter=6
    )

    # Selected month and year.
    term_style = ParagraphStyle(
        "SummaryMonth",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=12,
        leading=17,
        textColor=colors.black,
        alignment=TA_LEFT,
        spaceBefore=0,
        spaceAfter=2
    )

    elements = []

    # Title with branch name.
    elements.append(
        Paragraph(
            f"Monthly Summary",
            title_style
        )
    )

    # Selected month and year.
    elements.append(
        Paragraph(
            f"Month and Year: {report_month} {report_year}",
            term_style
        )
    )

    elements.append(
        Paragraph(
            f"Name of Center: {branch_name}",
            branch_style
        )
    )



    # -----------------------------------------------------
    # SUMMARY TABLE
    # -----------------------------------------------------

    table_data = [
        ["Description", "Total"],
        ["Total No. of Students (Enrollment)", total_students],
        ["No. of Active Students", active_students],
        ["No. of New Enrollments", new_enrollments],
        ["No. of Withdrawals", withdrawals],
        ["No. of Temporary Leave", temporary_leave]
    ]

    available_width = A4[0] - 90

    summary_table = Table(
        table_data,
        colWidths=[
            available_width * 0.75,
            available_width * 0.25
        ],
        repeatRows=1,
        hAlign="LEFT"
    )

    summary_table.setStyle(TableStyle([

        # Header.
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#F4F6F8")),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#3D4B5C")),

        # Body.
        ("BACKGROUND", (0, 1), (-1, -1), colors.white),
        ("FONTNAME", (0, 1), (-1, -1), "Helvetica"),
        ("TEXTCOLOR", (0, 1), (-1, -1), colors.HexColor("#333333")),

        # Total column.
        ("FONTNAME", (1, 1), (1, -1), "Helvetica-Bold"),
        ("ALIGN", (1, 0), (1, -1), "CENTER"),

        # General alignment.
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("ALIGN", (0, 0), (0, -1), "LEFT"),

        # Font size.
        ("FONTSIZE", (0, 0), (-1, -1), 10),

        # Borders.
        ("GRID", (0, 0), (-1, -1), 0.6, colors.HexColor("#BFC3C7")),
        ("LINEBELOW", (0, 0), (-1, 0), 1, colors.HexColor("#666666")),

        # Cell spacing.
        ("TOPPADDING", (0, 0), (-1, -1), 9),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 9),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
        ("RIGHTPADDING", (0, 0), (-1, -1), 8),

    ]))

    elements.append(summary_table)

    document.build(elements)

    output.seek(0)

    filename = (
        f"MonthlySummary_{report_year}_{report_month}.pdf"
    )

    return send_file(
        output,
        as_attachment=True,
        download_name=filename,
        mimetype="application/pdf"
    )
