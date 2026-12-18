# student.py
from flask import Flask, render_template, redirect, url_for, request, flash, session
import os
from db import mysql
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
import calendar

TERM_MONTHS = {
    1: [1, 2, 3],
    2: [4, 5, 6],
    3: [7, 8, 9],
    4: [10, 11, 12],
}

# Explicit schedule deletion markers (period-specific "No Schedule" selections).
def ensure_schedule_deletion_table(cur):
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


def get_effective_student_schedule(cur, student_id, admin_id, year, month):
    """
    Return the latest regular schedule effective for a selected year/month.
    A No Schedule marker suppresses an older schedule until a newer schedule
    is explicitly added.
    """
    cur.execute("""
        SELECT id_teacher_schedule, id_teacher, class_day, start_time,
               end_time, notes, year, month
        FROM tbl_teacher_schedule
        WHERE id_student=%s
          AND id_trial_student IS NULL
          AND COALESCE(is_replacement, 0)=0
          AND id_admin=%s
          AND (year IS NULL OR year < %s OR (year=%s AND month<=%s))
        ORDER BY CASE WHEN year IS NULL THEN 1 ELSE 0 END,
                 year DESC, month DESC, id_teacher_schedule DESC
        LIMIT 1
    """, (student_id, admin_id, year, year, month))
    schedule = cur.fetchone()

    cur.execute("""
        SELECT year, month
        FROM tbl_teacher_schedule_no_schedule
        WHERE id_student=%s AND id_admin=%s
          AND (year < %s OR (year=%s AND month<=%s))
        ORDER BY year DESC, month DESC
        LIMIT 1
    """, (student_id, admin_id, year, year, month))
    marker = cur.fetchone()

    if marker:
        marker_period = (int(marker[0]), int(marker[1]))
        schedule_period = (
            (int(schedule[6]), int(schedule[7]))
            if schedule and schedule[6] is not None and schedule[7] is not None
            else (0, 0)
        )
        if not schedule or marker_period >= schedule_period:
            return None

    return schedule


def indo_time_today():
    return datetime.now(
        ZoneInfo("Asia/Jakarta")
    ).date()

def format_date_display(value):
    if not value:
        return ""

    if isinstance(value, datetime):
        dob_date = value.date()
    elif isinstance(value, date):
        dob_date = value
    else:
        dob_date = datetime.strptime(str(value)[:10], "%Y-%m-%d").date()

    return dob_date.strftime("%d-%b-%y")

# GET STUDENT PERIOD
def get_student_period(cur, student_id, year, month):
    ym = year * 100 + month
    cur.execute("""
        SELECT
            sp.term,
            sp.month,
            sp.status,
            t.name
        FROM tbl_student_period sp
        LEFT JOIN tbl_teacher t
            ON sp.id_teacher = t.id_teacher
        WHERE sp.id_student = %s
          AND (sp.year * 100 + sp.month) <= %s
        ORDER BY sp.year DESC, sp.month DESC
        LIMIT 1
    """, (student_id, ym))
    return cur.fetchone()


# STUDENT
def model_student():
    """Render the student list using batched queries instead of N+1 queries."""
    cur = mysql.connection.cursor()
    admin_id = session["id_admin"]

    try:
        # Ensure the explicit No Schedule marker table exists for this installation.
        ensure_schedule_deletion_table(cur)

        # Use the same Indonesia timezone as the rest of the application.
        today = indo_time_today()

        # Filters: tolerate missing or invalid query-string values.
        filter_year = safe_int(request.args.get("year"), today.year)
        raw_term = request.args.get("term", "")
        raw_month = request.args.get("month", "")
        is_all_terms = raw_term == "all"

        if is_all_terms:
            filter_month = None
            filter_term = "all"
            display_months = list(range(1, 13))
        else:
            requested_month = safe_int(raw_month, today.month)
            filter_month = requested_month if requested_month in range(1, 13) else today.month
            filter_term = get_term_from_month(filter_month)
            display_months = [filter_month]

        # Levels are fetched once and reused for both the filter and student rows.
        cur.execute("""
            SELECT id_level, level_name,
                   CAST(SUBSTRING_INDEX(age_range, '-', 1) AS DECIMAL(4,2)) AS min_age
            FROM tbl_level
            WHERE id_admin = %s
            ORDER BY min_age ASC
        """, (admin_id,))
        level_records = cur.fetchall()
        levels = [row[1] for row in level_records]
        level_by_id = {row[0]: row[1] for row in level_records}

        cur.execute("""
            SELECT id_student, name, dob, join_date,
                   parent_name, parent_telp, address
            FROM tbl_student
            WHERE id_admin = %s
              AND (is_trial = 0 OR is_trial IS NULL)
            ORDER BY name
        """, (admin_id,))
        student_records = cur.fetchall()

        students = []
        student_term_histories = []
        if not student_records:
            filter_month_name = month_to_word(filter_month) if filter_month else ""
            return render_template(
                "admin/student/student.html",
                data_student=students,
                filter_year=filter_year,
                filter_term=filter_term,
                filter_month=filter_month,
                filter_month_name=filter_month_name,
                levels=levels,
                student_term_histories=student_term_histories
            )

        student_ids = [row[0] for row in student_records]
        placeholders = ",".join(["%s"] * len(student_ids))

        # Fetch all period history in ONE query. The same records serve both
        # the monthly Student History statuses and the main table's period data.
        cur.execute(f"""
            SELECT sp.id_student, sp.year, sp.month, sp.status,
                   sp.id_teacher, sp.id_level, sp.class_type, t.name
            FROM tbl_student_period sp
            LEFT JOIN tbl_teacher t ON t.id_teacher = sp.id_teacher
            WHERE sp.id_student IN ({placeholders})
              AND sp.year <= %s
            ORDER BY sp.id_student, sp.year, sp.month
        """, tuple(student_ids) + (max(filter_year, today.year),))
        period_records = cur.fetchall()

        periods_by_student = {student_id: [] for student_id in student_ids}
        for record in period_records:
            periods_by_student[record[0]].append(record)

        # Fetch all payments once, rather than once for every student.
        cur.execute(f"""
            SELECT id_student, id_payment, term, year, tuition_fee,
                   registration_fee, registration_amount, discount_type,
                   discount_fee, payment_date
            FROM tbl_payment
            WHERE id_admin = %s AND id_student IN ({placeholders})
            ORDER BY id_student, payment_date ASC, id_payment ASC
        """, (admin_id, *student_ids))
        payment_records = cur.fetchall()
        payments_by_student = {student_id: [] for student_id in student_ids}
        for payment in payment_records:
            payments_by_student[payment[0]].append(payment[1:])

        # Fetch regular schedules and explicit No Schedule markers in batches.
        # Replacement and trial schedules are intentionally excluded, matching
        # get_effective_student_schedule().
        cur.execute(f"""
            SELECT id_student, id_teacher_schedule, id_teacher, class_day,
                   start_time, end_time, notes, year, month
            FROM tbl_teacher_schedule
            WHERE id_admin = %s
              AND id_student IN ({placeholders})
              AND id_trial_student IS NULL
              AND COALESCE(is_replacement, 0) = 0
              AND (year IS NULL OR year <= %s)
            ORDER BY id_student,
                     CASE WHEN year IS NULL THEN 1 ELSE 0 END,
                     year DESC, month DESC, id_teacher_schedule DESC
        """, (admin_id, *student_ids, filter_year))
        schedule_records = cur.fetchall()
        schedules_by_student = {student_id: [] for student_id in student_ids}
        for schedule in schedule_records:
            schedules_by_student[schedule[0]].append(schedule[1:])

        cur.execute(f"""
            SELECT id_student, year, month
            FROM tbl_teacher_schedule_no_schedule
            WHERE id_admin = %s
              AND id_student IN ({placeholders})
              AND year <= %s
            ORDER BY id_student, year DESC, month DESC
        """, (admin_id, *student_ids, filter_year))
        marker_records = cur.fetchall()
        markers_by_student = {student_id: [] for student_id in student_ids}
        for marker in marker_records:
            markers_by_student[marker[0]].append((int(marker[1]), int(marker[2])))

        def normalize_join_date(value):
            if isinstance(value, datetime):
                return value.date()
            if isinstance(value, date):
                return value
            if isinstance(value, str) and value.strip():
                try:
                    return datetime.strptime(value[:10], "%Y-%m-%d").date()
                except ValueError:
                    return None
            return None

        def history_rupiah(value):
            try:
                amount = int(float(value or 0))
            except (TypeError, ValueError):
                amount = 0
            return "Rp " + f"{amount:,}".replace(",", ".")

        def history_payment_date(value):
            if not value:
                return ""
            if isinstance(value, (datetime, date)):
                formatted = value.strftime("%d-%b-%y")
            else:
                try:
                    formatted = datetime.strptime(str(value)[:10], "%Y-%m-%d").strftime("%d-%b-%y")
                except (TypeError, ValueError):
                    return str(value)
            return formatted.lstrip("0")

        def latest_period(periods, year, month):
            """Return latest period row at or before a year/month."""
            target = (year, month)
            for period in reversed(periods):
                if (int(period[1]), int(period[2])) <= target:
                    return period
            return None

        def effective_schedule(student_id, year, month):
            """Apply the same dated-schedule / No Schedule marker precedence."""
            schedule = None
            for candidate in schedules_by_student[student_id]:
                schedule_year, schedule_month = candidate[6], candidate[7]
                if schedule_year is None or (int(schedule_year), int(schedule_month or 1)) <= (year, month):
                    schedule = candidate
                    break

            marker = next((m for m in markers_by_student[student_id] if m <= (year, month)), None)
            if marker:
                schedule_period = (
                    (int(schedule[6]), int(schedule[7]))
                    if schedule and schedule[6] is not None and schedule[7] is not None
                    else (0, 0)
                )
                if not schedule or marker >= schedule_period:
                    return None
            return schedule

        history_end = today
        for student_record in student_records:
            (student_id, name, dob, raw_join_date,
             parent_name, parent_telp, address) = student_record
            join_date = normalize_join_date(raw_join_date)
            age = calculate_age(dob)
            periods = periods_by_student[student_id]

            # Build monthly history from the already-fetched period records.
            history_rows = []
            if join_date:
                history_year, history_month = join_date.year, join_date.month
                while (history_year, history_month) <= (history_end.year, history_end.month):
                    period = latest_period(periods, history_year, history_month)
                    history_status = (period[3] if period and period[3] else "Current Student")
                    history_rows.append({
                        "year": history_year,
                        "term": get_term_from_month(history_month),
                        "month": history_month,
                        "month_name": month_to_word(history_month),
                        "status": history_status,
                        "payment_group": ""
                    })
                    if history_month == 12:
                        history_year, history_month = history_year + 1, 1
                    else:
                        history_month += 1

            # Map this student's already-batched payments to history month rows.
            for payment in payments_by_student[student_id]:
                (payment_id, raw_terms, payment_year, tuition_fee,
                 registration_fee, registration_amount, discount_type,
                 discount_fee, payment_date) = payment
                tokens = set(payment_term_tokens(raw_terms, payment_year))
                matching_indices = [
                    i for i, item in enumerate(history_rows)
                    if f"{item['year']}-{item['term']}" in tokens
                ]
                if not matching_indices:
                    continue

                registration_status = str(registration_fee or "none").strip().lower()
                if registration_status not in ("yes", "free", "no"):
                    registration_status = "none"
                registration_amount_display = (
                    history_rupiah(registration_amount)
                    if registration_status == "yes" and registration_amount not in (None, "")
                    else ""
                )
                discount_name = str(discount_type or "").strip()
                discount_amount_display = (
                    history_rupiah(discount_fee)
                    if discount_fee not in (None, "", 0, "0") else ""
                )
                payment_display = {
                    "tuition_fee": history_rupiah(tuition_fee) if tuition_fee not in (None, "") else "",
                    "registration_status": registration_status,
                    "registration_amount": registration_amount_display,
                    "discount_name": discount_name,
                    "discount_amount": discount_amount_display,
                    "date": history_payment_date(payment_date)
                }

                segments = []
                current_segment = [matching_indices[0]]
                for idx in matching_indices[1:]:
                    if idx == current_segment[-1] + 1:
                        current_segment.append(idx)
                    else:
                        segments.append(current_segment)
                        current_segment = [idx]
                segments.append(current_segment)

                for segment_number, segment in enumerate(segments):
                    group_id = f"payment-{payment_id}-{segment_number}"
                    history_rows[segment[0]]["payment"] = payment_display
                    history_rows[segment[0]]["payment_rowspan"] = len(segment)
                    for idx in segment:
                        history_rows[idx]["payment_group"] = group_id

            # Fill unpaid terms with one merged No Payment cell, as before.
            idx = 0
            while idx < len(history_rows):
                item = history_rows[idx]
                if item.get("payment_group"):
                    idx += 1
                    continue
                term_key = (item["year"], item["term"])
                segment = []
                while idx < len(history_rows):
                    candidate = history_rows[idx]
                    if candidate.get("payment_group") or (candidate["year"], candidate["term"]) != term_key:
                        break
                    segment.append(idx)
                    idx += 1
                if segment:
                    group_id = f"no-payment-{student_id}-{term_key[0]}-{term_key[1]}"
                    history_rows[segment[0]]["payment"] = {
                        "tuition_fee": "No Payment",
                        "registration_fee": "No Payment",
                        "discount": "No Payment",
                        "date": "No Payment"
                    }
                    history_rows[segment[0]]["payment_rowspan"] = len(segment)
                    for row_index in segment:
                        history_rows[row_index]["payment_group"] = group_id

            student_term_histories.append({
                "id": student_id,
                "name": name,
                "join_date": format_date_display(join_date),
                "rows": history_rows
            })

            # Main table: one selected month or all twelve months. No extra SQL
            # is needed; periods, levels, schedules and deletion markers are cached.
            for month in display_months:
                term = get_term_from_month(month)
                joined = bool(join_date and (join_date.year, join_date.month) <= (filter_year, month))
                if not is_all_terms and not joined:
                    continue

                if not joined:
                    display_status, teacher_name, level_name = "Not Joined", "", ""
                else:
                    period = latest_period(periods, filter_year, month)
                    if period:
                        display_status = period[3] or "Current Student"
                        teacher_name = period[7] or ""
                        level_name = level_by_id.get(period[5], "")
                    else:
                        display_status, teacher_name, level_name = "Current Student", "", ""

                schedule = effective_schedule(student_id, filter_year, month)
                if schedule:
                    class_day, start_time, end_time = schedule[2], schedule[3], schedule[4]
                    start_time = start_time.strftime("%H:%M") if hasattr(start_time, "strftime") else str(start_time)[:5]
                    end_time = end_time.strftime("%H:%M") if hasattr(end_time, "strftime") else str(end_time)[:5]
                    class_display = f"{class_day} {start_time}-{end_time}"
                else:
                    class_display = "No Schedule"

                students.append({
                    "id": student_id,
                    "name": name,
                    "dob": format_date_display(dob),
                    "age": age,
                    "level": level_name,
                    "class_schedule": class_display,
                    "join_date": format_date_display(join_date),
                    "parent_name": parent_name,
                    "parent_telp": parent_telp,
                    "address": address,
                    "year": filter_year,
                    "term": term,
                    "month_num": month,
                    "month_name": month_to_word(month),
                    "teacher": teacher_name,
                    "status": display_status
                })

        filter_month_name = month_to_word(filter_month) if filter_month else ""
        return render_template(
            "admin/student/student.html",
            data_student=students,
            filter_year=filter_year,
            filter_term=filter_term,
            filter_month=filter_month,
            filter_month_name=filter_month_name,
            levels=levels,
            student_term_histories=student_term_histories
        )
    finally:
        cur.close()


# ADD STUDENT
def model_add_student():
    cur = mysql.connection.cursor()

    # Load dropdown data
    cur.execute("""
        SELECT id_level, level_name, age_range
        FROM tbl_level
        WHERE id_admin = %s
    """, (session['id_admin'],))
    levels = cur.fetchall()

    cur.execute("""
        SELECT id_teacher, name
        FROM tbl_teacher
        WHERE id_admin = %s
    """, (session['id_admin'],))
    teachers = cur.fetchall()

    if request.method == "POST":
        try:
            # ==================================
            # STUDENT DATA
            # ==================================
            name = request.form['form_name'].strip()
            dob = request.form['form_dob']
            id_level = int(request.form['form_id_level'])
            join_date_str = request.form['form_join_date']
            status = request.form['form_status']
            parent_name = request.form['form_parent_name'].strip()
            parent_telp = request.form.get('form_parent_telp', '').strip()
            address = request.form.get('form_address', '').strip()

            # ==================================
            # SCHEDULE DATA
            # ==================================
            # Schedule is OPTIONAL. If every schedule field is blank, skip it.
            id_teacher_raw = request.form.get('form_schedule_id_teacher', '').strip()
            class_day = request.form.get('form_class_day', '').strip().upper()
            class_time = request.form.get('form_class_time', '').strip()
            schedule_notes = request.form.get('form_schedule_notes', '').strip()

            # Teacher is mandatory, but class day/time/notes are optional.
            if not id_teacher_raw:
                raise ValueError("Please select a Teacher.")
            id_teacher = int(id_teacher_raw)
            schedule_filled = bool(class_day or class_time)
            start_time = None
            end_time = None

            if schedule_filled:
                # Day and time must either both be selected or both left blank.
                if not class_day or not class_time:
                    raise ValueError("Please select both Class Day and Class Time, or leave both blank.")
                start_time, end_time = class_time.split('-', 1)

            # ==================================
            # PAYMENT DATA (OPTIONAL)
            # ==================================
            payment_year = request.form.get('form_payment_year', '').strip()
            payment_terms = request.form.getlist('form_payment_terms')
            tuition_raw = request.form.get('form_tuition_fee', '').strip()
            registration_fee = request.form.get('form_registration_fee', '').strip()
            registration_amount_raw = request.form.get(
                'form_registration_amount', ''
            ).strip()
            discount_type = request.form.get('form_discount_type', '').strip()
            discount_raw = request.form.get('form_discount_fee', '').strip()
            payment_date = request.form.get('form_payment_date', '').strip()

            # ==================================
            # VALIDATE DATES & TIME
            # ==================================
            join_date = datetime.strptime(
                join_date_str, "%Y-%m-%d"
            ).date()

            datetime.strptime(dob, "%Y-%m-%d")

            if schedule_filled and start_time >= end_time:
                raise ValueError("End time must be later than start time.")

            join_year = join_date.year
            join_month = join_date.month
            join_term = get_term_from_month(join_month)

            # ==================================
            # VALIDATE PAYMENT
            # ==================================
            # Only actual payment details count as entering payment.
            # Year/Term selections and the frontend's default Discount Amount "0"
            # must not trigger payment validation on an otherwise blank form.
            payment_filled = any([
                tuition_raw,
                registration_fee == "yes",
                registration_amount_raw if registration_fee == "yes" else "",
                discount_type,
                payment_date
            ])

            if payment_filled:
                if not payment_year or not payment_terms:
                    raise ValueError(
                        "Payment Year and at least one Term are required when entering payment."
                    )

                if not payment_date:
                    raise ValueError(
                        "Payment Date is required when entering payment."
                    )

                payment_year = int(payment_year)
                valid_terms = []
                for token in payment_terms:
                    try:
                        token_year, token_term = map(int, token.split('-', 1))
                    except (ValueError, AttributeError):
                        raise ValueError("Invalid selected payment term.")
                    if token_term not in (1, 2, 3, 4) or token_year not in (payment_year, payment_year + 1):
                        raise ValueError("Invalid selected payment term.")
                    valid_terms.append(f'{token_year}-{token_term}')
                payment_terms = sorted(set(valid_terms))
                payment_term = ','.join(payment_terms)

                # Inputs may be formatted by the frontend as "Rp 1,000,000".
                # Strip formatting before converting to integer values.
                tuition_fee = int(''.join(ch for ch in tuition_raw if ch.isdigit()) or 0)
                registration_amount = int(''.join(ch for ch in registration_amount_raw if ch.isdigit()) or 0)
                discount_fee = int(''.join(ch for ch in discount_raw if ch.isdigit()) or 0)

                if registration_fee not in ("yes", "no", "free"):
                    raise ValueError("Please select a Registration Fee option.")

                if registration_fee != "yes":
                    registration_amount = 0

                total_payment = max(
                    0,
                    tuition_fee + registration_amount - discount_fee
                )

                datetime.strptime(payment_date, "%Y-%m-%d")

            # ==================================
            # VALIDATE TEACHER & LEVEL OWNERSHIP
            # ==================================
            if schedule_filled:
                cur.execute("""
                    SELECT 1
                    FROM tbl_teacher
                    WHERE id_teacher = %s
                      AND id_admin = %s
                """, (id_teacher, session['id_admin']))

                if not cur.fetchone():
                    raise ValueError("Selected teacher is invalid.")

            cur.execute("""
                SELECT 1
                FROM tbl_level
                WHERE id_level = %s
                  AND id_admin = %s
            """, (id_level, session['id_admin']))

            if not cur.fetchone():
                raise ValueError("Selected level is invalid.")

            # ==================================
            # 1. INSERT STUDENT
            # ==================================
            cur.execute("""
                INSERT INTO tbl_student
                (
                    name,
                    dob,
                    address,
                    parent_name,
                    parent_telp,
                    id_level,
                    class_type,
                    id_admin,
                    join_date,
                    is_trial
                )
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            """, (
                name,
                dob,
                address,
                parent_name,
                parent_telp,
                id_level,
                "",  # Legacy class_type column; no longer used
                session['id_admin'],
                join_date,
                0
            ))

            id_student = cur.lastrowid

            if not id_student:
                raise Exception(
                    "Student insert failed: id_student was not generated."
                )

            # ==================================
            # 2. INSERT STUDENT PERIOD
            # ==================================
            cur.execute("""
                INSERT INTO tbl_student_period
                (
                    id_student,
                    year,
                    term,
                    month,
                    id_teacher,
                    status,
                    id_level,
                    class_type
                )
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
            """, (
                id_student,
                join_year,
                join_term,
                join_month,
                id_teacher,
                status,
                id_level,
                ""  # Legacy class_type; schedule is now separate
            ))

            # ==================================
            # 3. INSERT STUDENT SCHEDULE
            # ==================================
            # A newly registered student's initial schedule is effective from the
            # Join Date (same year/term/month as the first Student Period).
            if schedule_filled:
                cur.execute("""
                    INSERT INTO tbl_teacher_schedule
                    (
                        id_teacher, class_day, start_time, end_time, id_student,
                        id_trial_student, id_level, notes, is_replacement, id_admin,
                        year, term, month
                    )
                    VALUES (%s,%s,%s,%s,%s,NULL,%s,%s,0,%s,%s,%s,%s)
                """, (
                    id_teacher, class_day, start_time, end_time, id_student,
                    id_level, schedule_notes, session['id_admin'],
                    join_year, join_term, join_month
                ))

            # ==================================
            # 4. INSERT PAYMENT (ONLY IF FILLED)
            # ==================================
            if payment_filled:
                cur.execute("""
                    INSERT INTO tbl_payment
                    (
                        id_student,
                        id_admin,
                        term,
                        year,
                        registration_fee,
                        registration_amount,
                        total_payment,
                        payment_date,
                        tuition_fee,
                        discount_type,
                        discount_fee
                    )
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                """, (
                    id_student,
                    session['id_admin'],
                    payment_term,
                    str(payment_year),
                    registration_fee,
                    registration_amount,
                    total_payment,
                    payment_date,
                    tuition_fee,
                    discount_type,
                    discount_fee
                ))

            # ==================================
            # COMMIT EVERYTHING
            # ==================================
            mysql.connection.commit()

            flash("Student successfully added", "success")
            return redirect(url_for('student'))

        except Exception as e:
            mysql.connection.rollback()
            flash(f"Error adding student: {str(e)}", "danger")

        finally:
            cur.close()

    return render_template(
        'admin/student/add_student.html',
        data_level=levels,
        data_teacher=teachers
    )


def payment_term_tokens(raw_term, payment_year):
    """Return normalized YYYY-T tokens from current or legacy tbl_payment.term values."""
    tokens = set()
    raw = str(raw_term or '').strip()
    for item in raw.split(','):
        item = item.strip()
        if not item:
            continue
        if '-' in item:
            parts = item.split('-', 1)
            try:
                token_year, token_term = int(parts[0]), int(parts[1])
                if token_term in (1, 2, 3, 4):
                    tokens.add(f'{token_year}-{token_term}')
            except ValueError:
                continue
        else:
            try:
                token_term = int(item)
                if token_term in (1, 2, 3, 4):
                    tokens.add(f'{int(payment_year)}-{token_term}')
            except ValueError:
                continue
    return sorted(tokens)


def safe_int(value, default):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default

# EDIT STUDENT
def model_edit_student(id):
    today = indo_time_today()
    year = safe_int(request.args.get("year"), today.year)
    term = safe_int(request.args.get("term"), get_term_from_month(today.month))
    month = safe_int(request.args.get("month"), today.month)
    if month not in TERM_MONTHS.get(term, []):
        month = TERM_MONTHS[term][0]

    cur = mysql.connection.cursor()
    try:
        cur.execute("""
            SELECT id_student, name, dob, class_type, join_date, parent_name, parent_telp, address
            FROM tbl_student WHERE id_student=%s AND id_admin=%s
        """, (id, session['id_admin']))
        student = cur.fetchone()
        if not student:
            flash("Student not found", "danger")
            return redirect(url_for("student"))

        # Inherit the latest student period up to the selected year/month.
        # A later term with no period row should retain the previous term's
        # teacher, level, and status instead of rendering dropdown defaults.
        cur.execute("""
            SELECT id_teacher, status, id_level, class_type
            FROM tbl_student_period
            WHERE id_student=%s
              AND (year < %s OR (year=%s AND month<=%s))
            ORDER BY year DESC, month DESC
            LIMIT 1
        """, (id, year, year, month))
        period_data = cur.fetchone()
        period_teacher_id = period_data[0] if period_data else None
        period_status = period_data[1] if period_data else "Current Student"
        period_level_id = period_data[2] if period_data else None

        cur.execute("SELECT id_level, level_name, age_range FROM tbl_level WHERE id_admin=%s", (session['id_admin'],))
        levels = cur.fetchall()
        cur.execute("SELECT id_teacher, name FROM tbl_teacher WHERE id_admin=%s", (session['id_admin'],))
        teachers = cur.fetchall()

        # Resolve the same effective schedule event used by the Student page.
        # COALESCE handles older regular rows whose is_replacement is NULL.
        ensure_schedule_deletion_table(cur)
        schedule = get_effective_student_schedule(
            cur, id, session['id_admin'], year, month
        )
        schedule_id = schedule[0] if schedule else None
        # Do not substitute the Student Period teacher when there is no schedule:
        # leave the schedule controls blank so they do not imply an active class.
        schedule_teacher_id = schedule[1] if schedule else None
        schedule_day = schedule[2] if schedule else None
        schedule_time = None
        if schedule:
            st = schedule[3].strftime('%H:%M') if hasattr(schedule[3], 'strftime') else str(schedule[3])[:5]
            et = schedule[4].strftime('%H:%M') if hasattr(schedule[4], 'strftime') else str(schedule[4])[:5]
            schedule_time = f"{st}-{et}"
        schedule_notes = schedule[5] if schedule else ""
        schedule_slots = [f"{h:02d}:00-{h+1:02d}:00" for h in range(9,17)]

        # Find the payment record whose selected-term tokens cover the displayed year/term.
        cur.execute("""
            SELECT term, year, payment_date, tuition_fee, registration_fee, registration_amount,
                   discount_type, discount_fee, id_payment, total_payment
            FROM tbl_payment WHERE id_student=%s AND id_admin=%s
            ORDER BY id_payment DESC
        """, (id, session['id_admin']))
        payment_rows = cur.fetchall()
        payment_data = None
        payment_terms = []
        for row in payment_rows:
            row_terms = payment_term_tokens(row[0], row[1])
            if f'{year}-{term}' in row_terms:
                payment_data = row
                payment_terms = row_terms
                break
        # If this selected period has no payment record yet, preselect its
        # year-term so an admin can add the missing payment directly here.
        # Existing payment records keep their own saved term selections.
        if payment_data is None:
            payment_terms = [f'{year}-{term}']

        payment_year_options = list(range(year-1, year+2))
        return render_template(
            "admin/student/edit_student.html", data_student=student,
            period_teacher_id=period_teacher_id, period_status=period_status,
            period_level_id=period_level_id, selected_year=year, selected_term=term,
            selected_month=month, data_level=levels, data_teacher=teachers,
            payment_data=payment_data, payment_terms=payment_terms,
            payment_year_options=payment_year_options,
            schedule_id=schedule_id, schedule_teacher_id=schedule_teacher_id,
            schedule_day=schedule_day, schedule_time=schedule_time,
            schedule_notes=schedule_notes, schedule_slots=schedule_slots
        )
    finally:
        cur.close()


# PROCESS EDIT STUDENT
def model_process_edit_student():
    cur = mysql.connection.cursor()
    today = indo_time_today()
    year = safe_int(request.form.get("form_year"), today.year)
    term = safe_int(request.form.get("form_term"), get_term_from_month(today.month))
    month = safe_int(request.form.get("form_month"), today.month)
    if term not in TERM_MONTHS:
        term = get_term_from_month(month)
    if month not in TERM_MONTHS.get(term, []):
        month = TERM_MONTHS[term][0]
    try:
        id_student = request.form["form_id_student"]
        name = request.form["form_name"]
        dob = request.form["form_dob"]
        class_type = request.form.get("form_class_type", "")
        join_date = request.form["form_join_date"]
        parent_name = request.form["form_parent_name"]
        parent_telp = request.form["form_parent_telp"]
        address = request.form["form_address"]
        id_teacher = request.form["form_schedule_id_teacher"]
        status = request.form["form_status"]
        id_level = request.form["form_id_level"]

        cur.execute("""UPDATE tbl_student SET name=%s,dob=%s,address=%s,parent_name=%s,parent_telp=%s,
                    class_type=%s,join_date=%s WHERE id_student=%s AND id_admin=%s""",
                    (name, dob, address, parent_name, parent_telp, class_type, join_date, id_student, session['id_admin']))

        cur.execute("""SELECT 1 FROM tbl_student_period WHERE id_student=%s AND year=%s AND term=%s AND month=%s""",
                    (id_student, year, term, month))
        if cur.fetchone():
            cur.execute("""UPDATE tbl_student_period SET id_teacher=%s,status=%s,id_level=%s,class_type=%s
                        WHERE id_student=%s AND year=%s AND term=%s AND month=%s""",
                        (id_teacher, status, id_level, class_type, id_student, year, term, month))
        else:
            cur.execute("""INSERT INTO tbl_student_period (id_student,year,term,month,id_teacher,status,id_level,class_type)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
                        (id_student, year, term, month, id_teacher, status, id_level, class_type))

        # Schedule update/create for the exact selected effective year + term + month.
        # This keeps older schedule rows intact and lets the Schedule Page display
        # the newest schedule effective for the date being viewed.
        schedule_teacher = request.form.get('form_schedule_id_teacher') or id_teacher
        class_day = request.form.get('form_class_day', '').upper()
        class_time = request.form.get('form_class_time', '')
        schedule_notes = request.form.get('form_schedule_notes', '')
        if '-' in class_time:
            start_time, end_time = class_time.split('-', 1)
        else:
            start_time, end_time = '', ''
        ensure_schedule_deletion_table(cur)
        cur.execute("""SELECT id_teacher_schedule FROM tbl_teacher_schedule
                    WHERE id_student=%s AND id_trial_student IS NULL
                      AND COALESCE(is_replacement, 0)=0 AND id_admin=%s
                      AND year=%s AND term=%s AND month=%s
                    ORDER BY id_teacher_schedule DESC LIMIT 1""",
                    (id_student, session['id_admin'], year, term, month))
        sched_row = cur.fetchone()
        if sched_row:
            cur.execute("""UPDATE tbl_teacher_schedule
                        SET id_teacher=%s,class_day=%s,start_time=%s,end_time=%s,
                            id_level=%s,notes=%s,is_replacement=0
                        WHERE id_teacher_schedule=%s AND id_admin=%s""",
                        (schedule_teacher, class_day, start_time, end_time, id_level,
                         schedule_notes, sched_row[0], session['id_admin']))
        else:
            cur.execute("""INSERT INTO tbl_teacher_schedule
                        (id_teacher,class_day,start_time,end_time,id_student,
                         id_trial_student,id_level,notes,is_replacement,id_admin,year,term,month)
                        VALUES (%s,%s,%s,%s,%s,NULL,%s,%s,0,%s,%s,%s,%s)""",
                        (schedule_teacher, class_day, start_time, end_time, id_student,
                         id_level, schedule_notes, session['id_admin'], year, term, month))

        # A schedule explicitly added for this period supersedes a No Schedule
        # marker for this exact period. Older markers remain as history.
        cur.execute("""
            DELETE FROM tbl_teacher_schedule_no_schedule
            WHERE id_student=%s AND id_admin=%s AND year=%s AND term=%s AND month=%s
        """, (id_student, session['id_admin'], year, term, month))

        # Payment supports multiple year-term selections, matching the Payment page.
        payment_year = safe_int(request.form.get('form_payment_year'), year)
        selected_payment_terms = request.form.getlist('form_payment_terms')
        payment_term = ''
        reg_fee = request.form.get('form_registration_fee', 'no')
        def money(field):
            raw = str(request.form.get(field, '0') or '0').replace('Rp', '').replace(',', '').replace('.', '')
            return safe_int(raw, 0)
        tuition = money('form_tuition_fee')
        reg_amount = money('form_registration_amount') if reg_fee == 'yes' else 0
        discount_type = request.form.get('form_discount_type', '').strip()
        discount_fee = money('form_discount_fee') if discount_type else 0
        total = max(0, tuition + reg_amount - discount_fee)
        payment_date = request.form.get('form_payment_date') or None
        payment_fields_filled = (
            tuition > 0 or reg_amount > 0 or bool(discount_type) or
            discount_fee > 0 or bool(payment_date)
        )
        if payment_fields_filled and not payment_date:
            raise ValueError('Payment Date is required when entering payment details.')
        if payment_fields_filled and not selected_payment_terms:
            raise ValueError('Please select at least one payment term.')
        valid_payment_terms = []
        for token in selected_payment_terms:
            try:
                token_year, token_term = map(int, token.split('-', 1))
            except (ValueError, AttributeError):
                raise ValueError('Invalid selected payment term.')
            if token_term not in (1, 2, 3, 4) or token_year not in (payment_year, payment_year + 1):
                raise ValueError('Invalid selected payment term.')
            valid_payment_terms.append(f'{token_year}-{token_term}')
        payment_term = ','.join(sorted(set(valid_payment_terms)))
        if payment_fields_filled and payment_date:
            payment_id = safe_int(request.form.get('form_payment_id'), 0)
            if payment_id:
                cur.execute("""UPDATE tbl_payment SET term=%s,year=%s,registration_fee=%s,registration_amount=%s,
                            total_payment=%s,payment_date=%s,tuition_fee=%s,discount_type=%s,discount_fee=%s
                            WHERE id_payment=%s AND id_student=%s AND id_admin=%s""",
                            (payment_term, payment_year, reg_fee, reg_amount, total, payment_date, tuition,
                             discount_type, discount_fee, payment_id, id_student, session['id_admin']))
            else:
                cur.execute("""INSERT INTO tbl_payment (id_student,id_admin,term,year,registration_fee,registration_amount,
                            total_payment,payment_date,tuition_fee,discount_type,discount_fee)
                            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                            (id_student, session['id_admin'], payment_term, payment_year, reg_fee, reg_amount, total,
                             payment_date, tuition, discount_type, discount_fee))

        mysql.connection.commit()
        flash("Student successfully updated", "success")
    except Exception as e:
        mysql.connection.rollback()
        flash(f"Error updating student: {str(e)}", "danger")
    finally:
        cur.close()
    return redirect(url_for("student", year=year, term=term, month=month))


# DELETE STUDENT
def model_delete_student(id):
    cur = mysql.connection.cursor()

    try:
        # 1️⃣ Get all schedule IDs linked to this student
        cur.execute("""
            SELECT id_schedule
            FROM tbl_attendance
            WHERE id_student = %s
              AND id_admin = %s
        """, (id, session['id_admin']))

        schedule_ids = [row[0] for row in cur.fetchall()]

        # 2️⃣ Delete attendance for this student
        cur.execute("""
            DELETE FROM tbl_attendance
            WHERE id_student = %s
              AND id_admin = %s
        """, (id, session['id_admin']))

        # 3️⃣ Delete orphan schedules (no students left)
        if schedule_ids:
            ids = ",".join(map(str, schedule_ids))

            cur.execute(f"""
                DELETE FROM tbl_schedule
                WHERE id_schedule IN ({ids})
                  AND id_admin = %s
                  AND NOT EXISTS (
                      SELECT 1
                      FROM tbl_attendance a
                      WHERE a.id_schedule = tbl_schedule.id_schedule
                  )
            """, (session['id_admin'],))

        # 4️⃣ Delete student period
        cur.execute("""
            DELETE FROM tbl_student_period
            WHERE id_student = %s
        """, (id,))

        # 5️⃣ Delete student
        cur.execute("""
            DELETE FROM tbl_student
            WHERE id_student = %s
              AND id_admin = %s
        """, (id, session['id_admin']))

        mysql.connection.commit()
        flash("Student successfully deleted", "success")

    except Exception as e:
        mysql.connection.rollback()
        flash(f"Error deleting student: {str(e)}", "danger")

    finally:
        cur.close()

    return redirect(url_for("student"))


# CALCULATE AGE BASED ON DOB (Decimal format)
def calculate_age(dob):

    if not dob or dob == "":
        return ""

    if isinstance(dob, str):
        try:
            dob = datetime.strptime(dob, "%Y-%m-%d").date()
        except ValueError:
            return ""

    today = indo_time_today()

    years = today.year - dob.year
    months = today.month - dob.month

    if today.day < dob.day:
        months -= 1

    if months < 0:
        years -= 1
        months += 12

    return f"{years}.{months:02d}"

# GET LEVEL BY AGE
def get_level_by_age(age):
    cur = mysql.connection.cursor()
    cur.execute("""
        SELECT id_level, level_name
        FROM tbl_level
        WHERE %s BETWEEN
            CAST(SUBSTRING_INDEX(age_range, ' - ', 1) AS DECIMAL(4,2))
            AND CAST(SUBSTRING_INDEX(age_range, ' - ', -1) AS DECIMAL(4,2))
        LIMIT 1
    """, (age,))
    result = cur.fetchone()
    cur.close()
    return result


# GET TERM FROM MONTH
def get_term_from_month(month):
    if 1 <= month <= 3:
        return 1
    elif 4 <= month <= 6:
        return 2
    elif 7 <= month <= 9:
        return 3
    else:
        return 4

# MONTH TO WORD
def month_to_word(month_number):
    return calendar.month_name[int(month_number)]

# GET EFFECTIVE STUDENT PERIOD
def get_effective_student_period(cur, id_student, year, month):
    """
    Returns the latest period <= given year+month
    """
    cur.execute("""
        SELECT id_teacher, status, year, month
        FROM tbl_student_period
        WHERE id_student = %s
          AND (year < %s OR (year = %s AND month <= %s))
        ORDER BY year DESC, month DESC
        LIMIT 1
    """, (id_student, year, year, month))

    return cur.fetchone()
