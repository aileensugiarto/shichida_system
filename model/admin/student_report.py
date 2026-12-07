
from flask import render_template, request, session, send_file
from db import mysql
from datetime import date, datetime
import calendar
import re
import io

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.enums import TA_LEFT, TA_CENTER, TA_RIGHT
from reportlab.platypus import (
    SimpleDocTemplate,
    Table,
    TableStyle,
    Paragraph,
    Spacer
)
from reportlab.lib.units import mm
from reportlab.pdfbase.pdfmetrics import stringWidth


TERM_FIRST_MONTH = {
    1: 1,
    2: 4,
    3: 7,
    4: 10,
}

TERM_LAST_MONTH = {
    1: 3,
    2: 6,
    3: 9,
    4: 12,
}


# =========================================================
# HELPER FUNCTIONS
# =========================================================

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
    """Split integer rupiah exactly; remainder goes to earlier terms."""
    total = max(0, int(total or 0))

    if count <= 0:
        return []

    base, remainder = divmod(total, count)

    return [
        base + (1 if index < remainder else 0)
        for index in range(count)
    ]


def _format_rupiah(value):
    value = int(value or 0)

    if value == 0:
        return "-"

    return "Rp " + f"{value:,}".replace(",", ".")


# =========================================================
# STUDENT PERIOD
# =========================================================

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


# =========================================================
# STUDENT SCHEDULE
# =========================================================

def _get_effective_schedule(cur, student_id, admin_id, report_year, report_month):
    """
    Latest regular schedule wins, unless an equal/newer
    No Schedule marker exists.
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
        return " ".join(
            part for part in (
                str(class_day or ""),
                f"{start_text}-{end_text}".strip("-")
            )
            if part
        ).strip()

    return "No Schedule"


# =========================================================
# PAYMENT ALLOCATIONS
# =========================================================

def _get_payment_allocations(cur, admin_id, report_year, report_term):
    """
    Fee = tuition_fee minus discount_fee, divided across covered terms.
    Registration is assigned only to the first covered term.
    Discount label is included in the Note column.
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
            student_id,
            term_value,
            payment_year,
            registration_fee,
            registration_amount,
            tuition_fee,
            discount_fee,
            discount_type
        ) = row

        terms = _term_tokens(term_value, payment_year)

        if not terms or target not in terms:
            continue

        net_tuition = max(
            0,
            int(tuition_fee or 0) - int(discount_fee or 0)
        )

        shares = _allocate_amount(net_tuition, len(terms))
        target_index = terms.index(target)

        fee_share = shares[target_index]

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


# =========================================================
# BUILD STUDENT REPORT DATA
# =========================================================

def _build_student_report_data():

    today = date.today()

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

        # Get branch students, excluding trial students.
        cur.execute("""
            SELECT id_student, name, dob, join_date
            FROM tbl_student
            WHERE id_admin = %s
              AND (is_trial = 0 OR is_trial IS NULL)
            ORDER BY name ASC
        """, (admin_id,))

        student_rows = cur.fetchall()

        payment_allocations = _get_payment_allocations(
            cur,
            admin_id,
            report_year,
            report_term
        )

        # Get all teachers, including teachers with zero students.
        cur.execute("""
            SELECT id_teacher, name
            FROM tbl_teacher
            WHERE id_admin = %s
            ORDER BY name ASC
        """, (admin_id,))

        teacher_rows = cur.fetchall()

        grouped = {}

        for teacher_id, teacher_name in teacher_rows:
            grouped[teacher_id] = {
                "teacher": teacher_name or "Unnamed Teacher",
                "students": []
            }

        grouped[None] = {
            "teacher": "Unassigned",
            "students": []
        }

        for student_id, name, dob, join_date in student_rows:

            period = _get_effective_period(
                cur,
                student_id,
                report_year,
                status_month_num
            )

            if not period:
                continue

            student_status = str(period[1] or "").strip()

            if student_status.casefold() != "current student":
                continue

            teacher_id = period[0]

            if teacher_id not in grouped:
                teacher_id = None

            teacher_name = grouped[teacher_id]["teacher"]

            schedule_display = _get_effective_schedule(
                cur,
                student_id,
                admin_id,
                report_year,
                status_month_num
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

        # Build teacher groups. Unassigned always appears last.
        teacher_groups = []

        sorted_teacher_ids = sorted(
            [
                teacher_id
                for teacher_id in grouped
                if teacher_id is not None
            ],
            key=lambda teacher_id: grouped[teacher_id]["teacher"].lower()
        )

        sorted_teacher_ids.append(None)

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

        return {
            "teacher_groups": teacher_groups,
            "report_year": report_year,
            "report_term": report_term,
            "report_month": report_month,
            "report_month_num": report_month_num,
            "age_month_label": age_month_label,
            "report_label": f"{report_year} - Term {report_term}",
            "current_year": today.year
        }

    finally:
        cur.close()


# =========================================================
# STUDENT REPORT PAGE
# =========================================================

def model_student_report():

    report = _build_student_report_data()

    return render_template(
        "admin/report/student_report.html",
        **report
    )


# =========================================================
# STUDENT REPORT PDF
# =========================================================

def model_student_report_pdf():

    report = _build_student_report_data()

    admin_id = session["id_admin"]

    # Get branch name using admin -> branch relationship.
    cur = mysql.connection.cursor()

    try:
        cur.execute("""
            SELECT b.branch_name
            FROM tbl_admin a
            INNER JOIN tbl_branch b
                ON a.id_branch = b.id_branch
            WHERE a.id_admin = %s
            LIMIT 1
        """, (admin_id,))

        branch_row = cur.fetchone()

        branch_name = (
            branch_row[0]
            if branch_row and branch_row[0]
            else "Branch"
        )

    finally:
        cur.close()

    report_year = report["report_year"]
    report_month = report["report_month"]
    teacher_groups = report["teacher_groups"]

    selected_teacher = (request.args.get("teacher") or "").strip()

    # The HTML selector excludes Unassigned, so PDF export follows that same list.
    selectable_groups = [
        group for group in teacher_groups
        if group["teacher"] != "Unassigned"
    ]

    if selectable_groups:
        selected_group = next(
            (
                group for group in selectable_groups
                if group["teacher"].strip() == selected_teacher
            ),
            selectable_groups[0]
        )
        teacher_groups = [selected_group]
    else:
        # If the branch has no teachers, retain the Unassigned table.
        teacher_groups = [
            group for group in teacher_groups
            if group["teacher"] == "Unassigned"
        ][:1]

    buffer = io.BytesIO()

    doc = SimpleDocTemplate(
        buffer,
        pagesize=landscape(A4),
        rightMargin=12 * mm,
        leftMargin=12 * mm,
        topMargin=12 * mm,
        bottomMargin=12 * mm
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

    subtitle_style = ParagraphStyle(
        "StudentReportSubtitle",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=12,
        leading=17,
        textColor=colors.black,
        alignment=TA_LEFT,
        spaceBefore=0,
        spaceAfter=2 
    )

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

    cell_style = ParagraphStyle(
        "TableCell",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=7.5,
        leading=9,
        textColor=colors.HexColor("#333333"),
        alignment=TA_LEFT,
        wordWrap="CJK"
    )

    center_style = ParagraphStyle(
        "TableCellCenter",
        parent=cell_style,
        alignment=TA_CENTER
    )

    right_style = ParagraphStyle(
        "TableCellRight",
        parent=cell_style,
        alignment=TA_RIGHT
    )

    header_style = ParagraphStyle(
        "TableHeader",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=7.5,
        leading=9,
        textColor=colors.HexColor("#222222"),
        alignment=TA_CENTER
    )

    story = []

    # Main heading.
    story.append(
        Paragraph(
            f"Student Report {branch_name}",
            title_style
        )
    )

    story.append(
        Paragraph(
            f"Term: {report_month} {report_year}",
            subtitle_style
        )
    )

    headers = [
        "No",
        "Name",
        "DOB",
        "Age",
        "Class",
        "Teacher",
        "Fee (Rp)",
        "Registration",
        "Note"
    ]

    # Available width for the table on landscape A4.
    available_width = landscape(A4)[0] - (24 * mm)

    # Estimate each column from its actual contents instead of using
    # fixed proportions. This keeps short Notes columns compact and gives
    # long teacher names enough room to remain on one line where possible.
    def calculate_column_widths(students):
        font_name = "Helvetica"
        font_size = 7.5
        horizontal_padding = 14  # points: comfortable left + right cell padding

        column_values = [
            [str(student.get("no", "")) for student in students],
            [str(student.get("name", "")) for student in students],
            [str(student.get("dob", "")) for student in students],
            [str(student.get("age", "")) for student in students],
            [str(student.get("class_schedule", "")) for student in students],
            [str(student.get("teacher", "")) for student in students],
            [_format_rupiah(student.get("fee", 0)) for student in students],
            [
                _format_rupiah(student.get("registration_fee"))
                if student.get("registration_fee") else ""
                for student in students
            ],
            [str(student.get("notes", "")) for student in students],
        ]

        # Include the header when measuring each column.
        column_values = [
            [headers[index]] + values
            for index, values in enumerate(column_values)
        ]

        min_widths = [
            26,  # No
            58,  # Name
            48,  # DOB
            32,  # Age
            58,  # Class
            52,  # Teacher
            70,  # Fee
            78,  # Registration
            48,  # Notes
        ]

        widths = []
        for index, values in enumerate(column_values):
            measured = max(
                stringWidth(str(value), font_name, font_size)
                for value in values
            )
            widths.append(max(min_widths[index], measured + horizontal_padding))

        total_width = sum(widths)

        # If unusually long content makes the table wider than the page,
        # shrink proportionally. Paragraphs will wrap only when a value
        # genuinely cannot fit within the available landscape page width.
        if total_width > available_width:
            scale = available_width / total_width
            widths = [width * scale for width in widths]
        else:
            # Keep Class and Teacher close to their actual text widths.
            # Give useful breathing room to the financial and Notes columns,
            # while assigning the largest share of spare space to Name.
            remaining = available_width - total_width
            extra_space_weights = [
                0.01,  # No
                0.30,  # Name
                0.02,  # DOB
                0.01,  # Age
                0.08,  # Class
                0.08,  # Teacher
                0.18,  # Fee
                0.18,  # Registration
                0.14,  # Notes
            ]
            widths = [
                width + remaining * weight
                for width, weight in zip(widths, extra_space_weights)
            ]

        return widths

    def make_cell(value, align="left"):
        value = str(value or "")
        value = (
            value.replace("&", "&amp;")
                 .replace("<", "&lt;")
                 .replace(">", "&gt;")
        )

        if align == "center":
            style = center_style
        elif align == "right":
            style = right_style
        else:
            style = cell_style

        return Paragraph(value, style)

    def make_header(value):
        return Paragraph(value, header_style)

    for group in teacher_groups:

        teacher_name = group["teacher"]
        students = group["students"]

        story.append(
            Paragraph(
                f"Teacher: {teacher_name}",
                teacher_style
            )
        )

        table_data = [[
            make_header(header)
            for header in headers
        ]]

        if students:

            for student in students:

                table_data.append([
                    make_cell(student.get("no", ""), "center"),
                    make_cell(student.get("name", "")),
                    make_cell(student.get("dob", ""), "center"),
                    make_cell(student.get("age", ""), "center"),
                    make_cell(student.get("class_schedule", ""), "center"),
                    make_cell(student.get("teacher", ""), "center"),
                    make_cell(_format_rupiah(student.get("fee", 0)), "center"),
                    make_cell(
                        _format_rupiah(student.get("registration_fee"))
                        if student.get("registration_fee")
                        else "",
                        "right"
                    ),
                    make_cell(student.get("notes", ""), "center")
                ])

        else:
            empty_row = [
                make_cell("-", "center"),
                make_cell("No students", "center"),
                make_cell("-", "center"),
                make_cell("-", "center"),
                make_cell("-", "center"),
                make_cell("-", "center"),
                make_cell("-", "center"),
                make_cell("-", "center"),
                make_cell("-", "center")
            ]

            table_data.append(empty_row)

        column_widths = calculate_column_widths(students)

        student_table = Table(
            table_data,
            colWidths=column_widths,
            repeatRows=1,
            hAlign="LEFT"
        )

        student_table.setStyle(TableStyle([

            # White background.
            ("BACKGROUND", (0, 0), (-1, -1), colors.white),

            # Header.
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#F0F0F0")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#222222")),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),

            # Body.
            ("FONTNAME", (0, 1), (-1, -1), "Helvetica"),
            ("TEXTCOLOR", (0, 1), (-1, -1), colors.HexColor("#333333")),

            # Subtle borders.
            ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#C8C8C8")),
            ("LINEBELOW", (0, 0), (-1, 0), 0.8, colors.HexColor("#888888")),

            # Spacing.
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ("TOPPADDING", (0, 0), (-1, -1), 5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),

        ]))

        story.append(student_table)
        story.append(Spacer(1, 5 * mm))

    doc.build(story)

    buffer.seek(0)

    teacher_filename = (
        teacher_groups[0]["teacher"]
        if teacher_groups else "Student_Report"
    )
    safe_teacher_name = re.sub(
        r"[^A-Za-z0-9_-]+",
        "_",
        teacher_filename
    ).strip("_")

    filename = (
        f"Student_Report_{safe_teacher_name}_{report_month}_{report_year}.pdf"
    )

    return send_file(
        buffer,
        as_attachment=True,
        download_name=filename,
        mimetype="application/pdf"
    )
