# payment.py
from flask import render_template, request, redirect, url_for, flash, session, jsonify
from db import mysql
from datetime import date, datetime


# =========================
# HELPER FUNCTION
# =========================
def clean_rupiah(value):
    if not value:
        return 0
    return int(''.join(filter(str.isdigit, str(value))))


def normalize_terms(terms, payment_year):
    """Return stored term tokens as YYYY-T (supports legacy 1,2,3,4 values)."""
    normalized = []
    for item in terms:
        item = str(item).strip()
        if not item:
            continue
        if '-' in item:
            year_part, term_part = item.split('-', 1)
            if year_part.isdigit() and term_part in ('1', '2', '3', '4'):
                token = f"{int(year_part)}-{term_part}"
            else:
                continue
        elif item in ('1', '2', '3', '4'):
            token = f"{int(payment_year)}-{item}"
        else:
            continue
        if token not in normalized:
            normalized.append(token)
    return normalized

# =========================
# PAYMENT
# =========================
def model_payment():
    cur = mysql.connection.cursor()
    current_year = datetime.now().year

    cur.execute("""
        SELECT
            p.id_payment,
            s.name,
            p.term,
            p.year,
            p.registration_fee,
            p.discount_type,
            p.discount_fee,
            p.payment_date,
            p.tuition_fee,
            p.total_payment,
            p.registration_amount
        FROM tbl_payment p
        LEFT JOIN tbl_student s ON p.id_student = s.id_student
        WHERE p.id_admin=%s
        ORDER BY p.year DESC, p.term ASC, s.name ASC
    """, (session['id_admin'],))

    data = cur.fetchall()
    cur.close()


    return render_template(
        'admin/payment/payment.html',
        data_payment=data,
        current_year=current_year
    )


# =========================
# ADD PAYMENT
# =========================
def model_add_payment():
    cur = mysql.connection.cursor()


    if request.method == "POST":
        id_student = request.form['form_id_student']
        year = request.form['form_year']
        terms = normalize_terms(request.form.getlist('form_term'), year)

        if not terms:
            flash("Please select at least one term", "danger")
            cur.close()
            return redirect(url_for("add_payment"))

        term_str = ",".join(terms)

        tuition_fee = clean_rupiah(request.form['form_tuition_fee'])
        registration_fee = request.form.get('form_registration_fee', 'no')
        registration_amount = clean_rupiah(request.form.get('form_registration_amount'))

        discount_type = request.form['form_discount_type']
        discount_fee = clean_rupiah(request.form.get('form_discount_fee'))
        payment_date = request.form['form_payment_date']

        reg_fee_value = registration_fee
        total_payment = tuition_fee
        if reg_fee_value == "yes":
            total_payment += registration_amount
        else:
            registration_amount = 0
        total_payment -= discount_fee
        if total_payment < 0:
            total_payment = 0

        # payment_method retained for database compatibility.
        payment_method = 'cash'

        cur.execute("""
            INSERT INTO tbl_payment (
                id_student, id_admin, term, year, registration_fee,
                registration_amount, discount_type, discount_fee,
                payment_method, payment_date, tuition_fee, total_payment
            )
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        """, (
            id_student, session['id_admin'], term_str, year,
            reg_fee_value, registration_amount, discount_type,
            discount_fee, payment_method, payment_date, tuition_fee,
            total_payment
        ))

        mysql.connection.commit()
        cur.close()
        flash("Payment successfully added", "success")
        return redirect(url_for("payment"))

    cur.execute("""
        SELECT id_student, name
        FROM tbl_student
        WHERE id_admin=%s
        AND (is_trial IS NULL OR is_trial = 0)
        ORDER BY name ASC
    """, (session['id_admin'],))

    students = cur.fetchall()
    cur.close()
    return render_template('admin/payment/add_payment.html', data_student=students)


# =========================
# EDIT PAYMENT PAGE
# =========================
def model_edit_payment(id):
    cur = mysql.connection.cursor()
    cur.execute("""
        SELECT
            p.id_payment, p.id_student, s.name, p.term, p.year,
            p.registration_fee, p.discount_type, p.discount_fee,
            p.payment_date, p.tuition_fee, p.registration_amount
        FROM tbl_payment p
        JOIN tbl_student s ON p.id_student = s.id_student
        WHERE p.id_payment=%s AND p.id_admin=%s
    """, (id, session['id_admin']))
    data = cur.fetchone()
    if not data:
        cur.close()
        flash("Payment not found", "danger")
        return redirect(url_for("payment"))

    cur.execute("""
        SELECT id_student, name
        FROM tbl_student
        WHERE id_admin=%s
        ORDER BY name ASC
    """, (session['id_admin'],))
    students = cur.fetchall()
    cur.close()

    registration_paid = check_registration_paid(data[1], data[0])
    return render_template(
        'admin/payment/edit_payment.html',
        data_payment=data,
        data_student=students,
        registration_paid=registration_paid
    )


# =========================
# PROCESS EDIT PAYMENT
# =========================
def model_process_edit_payment():
    id_payment = request.form['form_id_payment']
    id_student = request.form['form_id_student']
    year = request.form['form_year']
    terms = normalize_terms(request.form.getlist('form_term'), year)
    if not terms:
        flash("Please select at least one term", "danger")
        return redirect(url_for('payment'))
    term = ",".join(terms)

    registration_fee = request.form['form_registration_fee']
    discount_type = request.form['form_discount_type']
    tuition_fee = clean_rupiah(request.form['form_tuition_fee'])
    discount_fee = clean_rupiah(request.form['form_discount_fee'])
    registration_amount = clean_rupiah(request.form.get('form_registration_amount'))
    payment_date = request.form['form_payment_date']

    total_payment = tuition_fee
    if registration_fee == "yes":
        total_payment += registration_amount
    else:
        registration_amount = 0
    total_payment -= discount_fee
    if total_payment < 0:
        total_payment = 0

    cur = mysql.connection.cursor()
    cur.execute("""
        UPDATE tbl_payment
        SET id_student=%s, term=%s, year=%s, registration_fee=%s,
            discount_type=%s, discount_fee=%s, payment_date=%s,
            tuition_fee=%s, total_payment=%s, registration_amount=%s
        WHERE id_payment=%s AND id_admin=%s
    """, (
        id_student, term, year, registration_fee, discount_type,
        discount_fee, payment_date, tuition_fee, total_payment,
        registration_amount, id_payment, session['id_admin']
    ))
    mysql.connection.commit()
    cur.close()
    flash("Payment successfully updated", "success")
    return redirect(url_for("payment"))


# =========================
# DELETE PAYMENT
# =========================
def model_delete_payment(id):
    cur = mysql.connection.cursor()
    cur.execute("""
        DELETE FROM tbl_payment
        WHERE id_payment=%s AND id_admin=%s
    """, (id, session.get('id_admin')))
    mysql.connection.commit()
    cur.close()
    flash("Payment successfully deleted", "success")
    return redirect(url_for("payment"))


# =========================
# HELPER FUNCTION
# CHECK REGISTRATION FEE PAID
# =========================
def check_registration_paid(id_student, exclude_id=None):
    cur = mysql.connection.cursor()
    if exclude_id:
        cur.execute("""
            SELECT COUNT(*)
            FROM tbl_payment
            WHERE id_student=%s AND id_payment!=%s
            AND registration_fee IN ('yes','free')
        """, (id_student, exclude_id))
    else:
        cur.execute("""
            SELECT COUNT(*)
            FROM tbl_payment
            WHERE id_student=%s AND registration_fee IN ('yes','free')
        """, (id_student,))
    result = cur.fetchone()
    cur.close()
    return result[0] > 0


# =========================
# REGISTRATION STATUS API
# =========================
def check_registration_status():
    id_student = request.args.get("id_student")
    cur = mysql.connection.cursor()
    cur.execute("""
        SELECT COUNT(*)
        FROM tbl_payment
        WHERE id_student=%s
        AND registration_fee IN ('yes','free')
    """, (id_student,))
    result = cur.fetchone()[0] > 0
    cur.close()
    return jsonify({"already_paid": result})


def model_payment_pdf():
    """Download the payments currently matching the page filters as a PDF."""

    import io
    from html import escape
    from flask import send_file
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib.enums import TA_CENTER, TA_LEFT
    from reportlab.lib.units import mm
    from reportlab.platypus import (
        SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
    )

    selected_year = request.args.get("year", "").strip()
    selected_term = request.args.get("term", "").strip()
    search_name = request.args.get("search", "").strip().lower()

    cur = mysql.connection.cursor()
    try:
        # Branch name for the report heading.
        cur.execute("""
            SELECT b.branch_name
            FROM tbl_admin a
            INNER JOIN tbl_branch b ON a.id_branch = b.id_branch
            WHERE a.id_admin = %s
            LIMIT 1
        """, (session["id_admin"],))
        branch_row = cur.fetchone()
        branch_name = branch_row[0] if branch_row and branch_row[0] else ""

        # Retrieve only this admin's payments.
        cur.execute("""
            SELECT
                p.year,
                p.term,
                s.name,
                p.tuition_fee,
                p.registration_fee,
                p.registration_amount,
                p.discount_type,
                p.discount_fee,
                p.payment_date,
                p.total_payment
            FROM tbl_payment p
            LEFT JOIN tbl_student s ON p.id_student = s.id_student
            WHERE p.id_admin = %s
            ORDER BY p.year DESC, p.term ASC, s.name ASC
        """, (session["id_admin"],))
        payment_rows = cur.fetchall()
    finally:
        cur.close()

    # Apply the same year / term / student-name filtering as payment.html.
    filtered_rows = []
    for row in payment_rows:
        payment_year, term_value, student_name = row[0], row[1], row[2] or ""
        payment_year_text = str(payment_year or "")
        student_name_text = str(student_name).strip()

        term_tokens = []
        for token in str(term_value or "").split(","):
            token = token.strip()
            if not token:
                continue
            if "-" in token:
                year_part, term_part = token.split("-", 1)
            else:
                year_part, term_part = payment_year_text, token
            term_tokens.append((str(year_part).strip(), str(term_part).strip()))

        matches = True
        if selected_year and not any(year == selected_year for year, _ in term_tokens):
            matches = False
        if selected_term and not any(term == selected_term for _, term in term_tokens):
            matches = False
        if search_name and search_name not in student_name_text.lower():
            matches = False

        if matches:
            filtered_rows.append(row)

    def rupiah(value):
        try:
            amount = int(float(value or 0))
        except (TypeError, ValueError):
            amount = 0
        return "Rp " + f"{amount:,}".replace(",", ".")

    def format_date(value):
        if not value:
            return ""
        if hasattr(value, "strftime"):
            return value.strftime("%d-%b-%y")
        value = str(value)
        try:
            parsed = datetime.strptime(value[:10], "%Y-%m-%d")
            return parsed.strftime("%d-%b-%y")
        except (ValueError, TypeError):
            return value[:10]

    def format_terms(term_value, payment_year):
        labels = []
        for token in str(term_value or "").split(","):
            token = token.strip()
            if not token:
                continue
            if "-" in token:
                year_part, term_part = token.split("-", 1)
            else:
                year_part, term_part = str(payment_year), token
            labels.append(f"{year_part} - Term {term_part}")
        return ", ".join(labels)

    # Match the Student Report PDF page setup and typography.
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
        "PaymentReportTitle",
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
        "PaymentReportSubtitle",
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
        "PaymentTableCell",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=7.5,
        leading=9,
        textColor=colors.HexColor("#333333"),
        alignment=TA_LEFT,
        wordWrap="CJK"
    )

    center_style = ParagraphStyle(
        "PaymentTableCellCenter",
        parent=cell_style,
        alignment=TA_CENTER
    )

    header_style = ParagraphStyle(
        "PaymentTableHeader",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=7.5,
        leading=9,
        textColor=colors.HexColor("#222222"),
        alignment=TA_CENTER
    )

    # Use the same title/subtitle hierarchy as Student Report.
    # Year & Term text
    year_text = selected_year if selected_year else "All year"

    term_text = (
        f"Term {selected_term}"
        if selected_term
        else "All term"
    )

    subtitle_text = f"Year and Term: {year_text} - {term_text}"

    story = [
        Paragraph(
            f"Payment Report {escape(str(branch_name))}",
            title_style
        ),
        Paragraph(escape(subtitle_text), subtitle_style),
    ]

    headers = [
        "Term", "Name", "Tuition Fee",
        "Registration", "Discount", "Date", "Total"
    ]

    def make_cell(value, align="left"):
        value = str(value or "")
        value = (
            value.replace("&", "&amp;")
                 .replace("<", "&lt;")
                 .replace(">", "&gt;")
        )
        style = center_style if align == "center" else cell_style
        return Paragraph(value, style)

    def make_header(value):
        return Paragraph(value, header_style)

    table_data = [[make_header(header) for header in headers]]

    for row in filtered_rows:
        (
            year, term, name, tuition, reg_status, reg_amount,
            discount_type, discount_amount, payment_date, total
        ) = row

        registration_text = str(reg_status or "no")
        if registration_text.lower() == "yes" and reg_amount:
            registration_text += f"<br/>({rupiah(reg_amount)})"

        discount_text = str(discount_type or "None")
        if discount_type and discount_amount:
            discount_text += f"<br/>({rupiah(discount_amount)})"

        table_data.append([
            make_cell(format_terms(term, year)),
            make_cell(name),
            make_cell(rupiah(tuition), "center"),
            Paragraph(registration_text, center_style),
            Paragraph(discount_text, center_style),
            make_cell(format_date(payment_date), "center"),
            Paragraph(f"<b>{rupiah(total)}</b>", center_style)
        ])

    if not filtered_rows:
        table_data.append([
            make_cell("No payment records found for the selected filters."),
            "", "", "", "", "", ""
        ])

    available_width = landscape(A4)[0] - (24 * mm)
    col_widths = [
        available_width * 0.21,
        available_width * 0.18,
        available_width * 0.13,
        available_width * 0.14,
        available_width * 0.13,
        available_width * 0.09,
        available_width * 0.12
    ]

    payment_table = Table(
        table_data,
        colWidths=col_widths,
        repeatRows=1,
        hAlign="LEFT"
    )

    # Same monochrome table treatment as Student Report:
    # white body, light-grey header, subtle grey grid, no alternating fills.
    payment_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.white),
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#F0F0F0")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#222222")),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTNAME", (0, 1), (-1, -1), "Helvetica"),
        ("TEXTCOLOR", (0, 1), (-1, -1), colors.HexColor("#333333")),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#C8C8C8")),
        ("LINEBELOW", (0, 0), (-1, 0), 0.8, colors.HexColor("#888888")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5)
    ]))

    story.append(payment_table)
    doc.build(story)
    buffer.seek(0)

    filename = "Payment_Report"
    if selected_year:
        filename += f"_{selected_year}"
    if selected_term:
        filename += f"_Term{selected_term}"
    filename += ".pdf"

    return send_file(
        buffer,
        as_attachment=True,
        download_name=filename,
        mimetype="application/pdf"
    )
