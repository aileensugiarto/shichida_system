#schedule.py
from flask import render_template, redirect, url_for, request, flash, jsonify, session
from db import mysql
from datetime import date, datetime, timedelta
import calendar


# =========================================================
# CONSTANTS
# =========================================================

DAYS = ["MON", "TUE", "WED", "THU", "FRI", "SAT"]

TIME_SLOTS = [
    ("09:00", "10:00"),
    ("10:00", "11:00"),
    ("11:00", "12:00"),
    ("12:00", "13:00"),
    ("13:00", "14:00"),
    ("14:00", "15:00"),
    ("15:00", "16:00"),
    ("16:00", "17:00"),
]

TERM_MONTHS = {
    1: [1, 2, 3],
    2: [4, 5, 6],
    3: [7, 8, 9],
    4: [10, 11, 12]
}


# =========================================================
# SCHEDULE DELETION MARKERS
# =========================================================

def ensure_schedule_deletion_table(cur):
    """Store explicit No Schedule selections so older periods do not reappear."""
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



# =========================================================
# DATE / TERM HELPERS
# =========================================================

def get_term_from_month(month):
    if 1 <= month <= 3:
        return 1
    elif 4 <= month <= 6:
        return 2
    elif 7 <= month <= 9:
        return 3
    else:
        return 4


def get_current_year():
    return date.today().year


def get_current_month():
    return date.today().month


def get_current_term():
    return get_term_from_month(get_current_month())


def month_to_word(month_number):
    return calendar.month_name[int(month_number)]


def calculate_age(dob):
    if not dob:
        return ""

    if isinstance(dob, datetime):
        dob = dob.date()
    elif isinstance(dob, str):
        parsed = None
        for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y", "%d-%m-%Y", "%Y/%m/%d"):
            try:
                parsed = datetime.strptime(dob.strip(), fmt).date()
                break
            except ValueError:
                pass
        dob = parsed

    if not dob:
        return ""

    today = date.today()
    years = today.year - dob.year
    months = today.month - dob.month

    if today.day < dob.day:
        months -= 1

    if months < 0:
        years -= 1
        months += 12

    return f"{years}.{months:02d}"
# =========================================================
# STUDENT STATUS
# =========================================================

def get_effective_student_period(cur, id_student, year, month):
    """
    Get the latest student period that is effective
    for the selected year + month.
    """

    cur.execute("""
        SELECT
            sp.id_teacher,
            sp.status,
            sp.id_level,
            sp.class_type,
            sp.year,
            sp.month,
            t.name
        FROM tbl_student_period sp
        LEFT JOIN tbl_teacher t
            ON sp.id_teacher = t.id_teacher
        WHERE sp.id_student = %s
          AND (
                sp.year < %s
                OR (sp.year = %s AND sp.month <= %s)
              )
        ORDER BY sp.year DESC, sp.month DESC
        LIMIT 1
    """, (
        id_student,
        year,
        year,
        month
    ))

    return cur.fetchone()


def is_current_student(cur, id_student, year, month):
    """
    Returns True only when the student's effective status
    for the selected year/month is 'Current Student'.
    """

    period = get_effective_student_period(
        cur,
        id_student,
        year,
        month
    )

    if not period:
        return False

    status = period[1]

    return str(status).strip().lower() == "current student"


# =========================================================
# BUILD TEACHER SCHEDULE MAP
# =========================================================

def build_teacher_schedule_map(selected_day, reference_date=None):
    """Show only schedule records belonging to the current year/term.
    Legacy trial rows (without a period) remain visible. Current students with
    legacy NULL-period schedules are hidden to prevent stale term duplicates.
    """
    cur = mysql.connection.cursor()
    admin_id = session["id_admin"]
    today = reference_date or date.today()
    current_year, current_month = today.year, today.month
    current_term = get_term_from_month(current_month)
    ensure_schedule_deletion_table(cur)

    cur.execute("SELECT id_teacher, name FROM tbl_teacher WHERE id_admin=%s ORDER BY name", (admin_id,))
    teacher_map = {}
    for teacher_id, teacher_name in cur.fetchall():
        teacher_map[teacher_id] = {"id_teacher": teacher_id, "name": teacher_name, "slots": {}}
        for start_time, end_time in TIME_SLOTS:
            teacher_map[teacher_id]["slots"][(start_time, end_time)] = []

    cur.execute("""
        SELECT ts.id_teacher_schedule, ts.id_teacher, ts.class_day, ts.start_time,
               ts.end_time, ts.id_student, ts.id_trial_student, ts.id_level,
               ts.notes, ts.is_replacement, ts.year, ts.term, ts.month,
               st.name, st.dob, tr.name, tr.dob, l.level_name
        FROM tbl_teacher_schedule ts
        LEFT JOIN tbl_student st ON ts.id_student = st.id_student
        LEFT JOIN tbl_trial_student tr ON ts.id_trial_student = tr.id_trial_student
        LEFT JOIN tbl_level l ON ts.id_level = l.id_level
        WHERE ts.id_admin=%s AND ts.class_day=%s
          AND (
              (
                  ts.id_student IS NOT NULL
                  AND COALESCE(ts.is_replacement, 0)=0
                  AND (ts.year IS NULL OR ts.year < %s OR (ts.year=%s AND ts.month<=%s))
                  AND NOT EXISTS (
                      SELECT 1 FROM tbl_teacher_schedule_no_schedule ns_outer
                      WHERE ns_outer.id_student=ts.id_student
                        AND ns_outer.id_admin=ts.id_admin
                        AND (ns_outer.year < %s
                             OR (ns_outer.year=%s AND ns_outer.month<=%s))
                        AND (
                            ts.year IS NULL
                            OR ns_outer.year > ts.year
                            OR (ns_outer.year=ts.year AND ns_outer.month>=ts.month)
                        )
                  )
                  AND ts.id_teacher_schedule=(
                      SELECT ts_latest.id_teacher_schedule
                      FROM tbl_teacher_schedule ts_latest
                      WHERE ts_latest.id_student=ts.id_student
                        AND ts_latest.id_admin=ts.id_admin
                        AND ts_latest.id_trial_student IS NULL
                        AND COALESCE(ts_latest.is_replacement, 0)=0
                        AND (ts_latest.year IS NULL OR ts_latest.year < %s
                             OR (ts_latest.year=%s AND ts_latest.month<=%s))
                      ORDER BY CASE WHEN ts_latest.year IS NULL THEN 1 ELSE 0 END,
                               ts_latest.year DESC, ts_latest.month DESC,
                               ts_latest.id_teacher_schedule DESC
                      LIMIT 1
                  )
              )
              OR (
                  ts.id_student IS NOT NULL
                  AND ts.is_replacement=1
                  AND ts.year=%s AND ts.term=%s AND ts.month<=%s
              )
              OR (ts.year IS NULL AND ts.id_trial_student IS NOT NULL)
          )
        ORDER BY ts.id_teacher, ts.start_time, COALESCE(st.name,tr.name)
    """, (
        admin_id, selected_day,
        current_year, current_year, current_month,
        current_year, current_year, current_month,
        current_year, current_year, current_month,
        current_year, current_term, current_month
    ))
    rows = cur.fetchall()

    for row in rows:
        (schedule_id, teacher_id, day, start_time, end_time, student_id,
         trial_id, level_id, notes, replacement, schedule_year, schedule_term,
         schedule_month, student_name, student_dob, trial_name, trial_dob,
         level_name) = row
        if teacher_id not in teacher_map:
            continue
        slot_key = (str(start_time)[:5], str(end_time)[:5])
        teacher_map[teacher_id]["slots"].setdefault(slot_key, [])

        if student_id:
            # Display the level stored on this schedule entry. This is important:
            # otherwise editing a schedule level is overwritten visually by the
            # student's period level.
            student_type, display_name = "current", student_name
        else:
            student_type, display_name = "trial", trial_name

        teacher_map[teacher_id]["slots"][slot_key].append({
            "id_teacher_schedule": schedule_id,
            "id_student": student_id,
            "id_trial_student": trial_id,
            "student_type": student_type,
            "name": display_name or "",
            "age": calculate_age(student_dob if student_id else trial_dob),
            "id_level": level_id,
            "level_name": level_name or "",
            "notes": notes or "",
            "is_replacement": bool(replacement)
        })
    cur.close()
    return teacher_map

# =========================================================
# MAIN SCHEDULE PAGE
# =========================================================

def model_schedule():
    today = date.today()
    selected_day = request.args.get("day", "").upper()

    if selected_day not in DAYS:
        selected_day = today.strftime("%a").upper()
        if selected_day not in DAYS:
            selected_day = "MON"

    # -----------------------------------------------------
    # ATTENDANCE FILTER
    # -----------------------------------------------------

    today = date.today()

    try:
        attendance_year = int(
            request.args.get("attendance_year", today.year)
        )
    except (TypeError, ValueError):
        attendance_year = today.year

    try:
        attendance_term = int(
            request.args.get(
                "attendance_term",
                get_term_from_month(today.month)
            )
        )
    except (TypeError, ValueError):
        attendance_term = get_term_from_month(today.month)

    if attendance_term not in (1, 2, 3, 4):
        attendance_term = get_term_from_month(today.month)

    # -----------------------------------------------------
    # LOAD SCHEDULE
    # -----------------------------------------------------

    schedule_map = build_teacher_schedule_map(selected_day)

    # -----------------------------------------------------
    # LOAD LEVELS
    # -----------------------------------------------------

    cur = mysql.connection.cursor()

    cur.execute("""
        SELECT
            id_level,
            level_name,
            age_range
        FROM tbl_level
        WHERE id_admin = %s
        ORDER BY
            CAST(
                SUBSTRING_INDEX(age_range, '-', 1)
                AS DECIMAL(4,2)
            )
    """, (session["id_admin"],))

    levels = cur.fetchall()

    cur.close()

    # -----------------------------------------------------
    # LOAD ATTENDANCE STUDENTS
    # -----------------------------------------------------

    attendance_students = get_attendance_students(
        attendance_year,
        attendance_term
    )

    # -----------------------------------------------------
    # LOAD ATTENDANCE RECORDS
    # -----------------------------------------------------

    attendance_records = get_attendance_records(
        attendance_year,
        attendance_term
    )

    return render_template(
        "admin/schedule/schedule.html",

        # Teacher schedule
        selected_day=selected_day,
        current_schedule_year=today.year,
        current_schedule_term=get_term_from_month(today.month),
        current_schedule_month=today.month,
        days=DAYS,
        time_slots=TIME_SLOTS,
        schedule_map=schedule_map,

        # Dropdowns
        levels=levels,

        # Attendance
        attendance_year=attendance_year,
        attendance_term=attendance_term,
        attendance_students=attendance_students,
        attendance_records=attendance_records
    )


# =========================================================
# GET CURRENT STUDENTS FOR ADD STUDENT MODAL
# =========================================================

def get_current_students():

    cur = mysql.connection.cursor()

    admin_id = session["id_admin"]

    today = date.today()

    cur.execute("""
        SELECT
            id_student,
            name,
            dob
        FROM tbl_student
        WHERE id_admin = %s
          AND (is_trial = 0 OR is_trial IS NULL)
        ORDER BY name
    """, (admin_id,))

    rows = cur.fetchall()

    students = []

    for student_id, name, dob in rows:

        if is_current_student(
            cur,
            student_id,
            today.year,
            today.month
        ):
            students.append({
                "id_student": student_id,
                "name": name,
                "age": calculate_age(dob)
            })

    cur.close()

    return students


# =========================================================
# GET TRIAL STUDENTS
# =========================================================

def get_trial_students():

    cur = mysql.connection.cursor()

    cur.execute("""
        SELECT
            id_trial_student,
            name,
            dob,
            trial_date
        FROM tbl_trial_student
        WHERE id_admin = %s
        ORDER BY
            trial_date DESC,
            name
    """, (session["id_admin"],))

    rows = cur.fetchall()

    cur.close()

    return [
        {
            "id_trial_student": row[0],
            "name": row[1],
            "age": calculate_age(row[2]),
            "trial_date": row[3].strftime("%Y-%m-%d")
                if row[3] else ""
        }
        for row in rows
    ]


# =========================================================
# API: GET STUDENTS FOR ADD MODAL
# =========================================================

def model_get_schedule_students():

    try:

        current_students = get_current_students()
        trial_students = get_trial_students()

        return jsonify({
            "success": True,
            "current_students": current_students,
            "trial_students": trial_students
        })

    except Exception as e:

        return jsonify({
            "success": False,
            "message": str(e)
        }), 500


# =========================================================
# ADD STUDENT TO RECURRING TEACHER SCHEDULE
# =========================================================

def model_add_teacher_schedule():

    cur = mysql.connection.cursor()

    try:

        admin_id = session["id_admin"]

        # -------------------------------------------------
        # FORM DATA
        # -------------------------------------------------

        id_teacher = request.form.get("id_teacher")
        class_day = request.form.get("class_day", "").upper()
        start_time = request.form.get("start_time")
        end_time = request.form.get("end_time")

        student_type = request.form.get("student_type")

        id_student = request.form.get("id_student")
        id_trial_student = request.form.get("id_trial_student")

        id_level = request.form.get("id_level")
        notes = request.form.get("notes", "").strip()
        is_replacement = 1 if request.form.get("is_replacement") == "1" else 0
        today = date.today()
        schedule_year = today.year if student_type == "current" else None
        schedule_term = get_term_from_month(today.month) if student_type == "current" else None
        schedule_month = today.month if student_type == "current" else None

        # -------------------------------------------------
        # BASIC VALIDATION
        # -------------------------------------------------

        if not id_teacher:
            raise Exception("Teacher is required.")

        if class_day not in DAYS:
            raise Exception("Invalid class day.")

        if not start_time or not end_time:
            raise Exception("Start time and end time are required.")

        if student_type not in ("current", "trial"):
            raise Exception("Invalid student type.")

        if not id_level:
            raise Exception("Level is required.")

        # -------------------------------------------------
        # VERIFY TEACHER
        # -------------------------------------------------

        cur.execute("""
            SELECT id_teacher
            FROM tbl_teacher
            WHERE id_teacher = %s
              AND id_admin = %s
            LIMIT 1
        """, (
            id_teacher,
            admin_id
        ))

        if not cur.fetchone():
            raise Exception("Teacher not found.")

        # -------------------------------------------------
        # DETERMINE STUDENT
        # -------------------------------------------------

        if student_type == "current":

            if not id_student:
                raise Exception("Please select a student.")

            id_student = int(id_student)

            # Make sure student belongs to this admin
            cur.execute("""
                SELECT id_student
                FROM tbl_student
                WHERE id_student = %s
                  AND id_admin = %s
                  AND (is_trial = 0 OR is_trial IS NULL)
                LIMIT 1
            """, (
                id_student,
                admin_id
            ))

            if not cur.fetchone():
                raise Exception("Student not found.")

            # Check CURRENT status
            today = date.today()

            if not is_current_student(
                cur,
                id_student,
                today.year,
                today.month
            ):
                raise Exception(
                    "Only Current Students can be added "
                    "to the teacher schedule."
                )

            id_trial_student = None

        else:

            if not id_trial_student:
                raise Exception("Please select a trial student.")

            id_trial_student = int(id_trial_student)

            # Make sure trial belongs to this admin
            cur.execute("""
                SELECT id_trial_student
                FROM tbl_trial_student
                WHERE id_trial_student = %s
                  AND id_admin = %s
                LIMIT 1
            """, (
                id_trial_student,
                admin_id
            ))

            if not cur.fetchone():
                raise Exception("Trial student not found.")

            id_student = None

        # -------------------------------------------------
        # CHECK SLOT LIMIT
        # Count active-period students, not stale rows. If this is a regular
        # current student being re-added, exclude that student from the count.
        if id_student and not is_replacement:
            cur.execute("""
                SELECT COUNT(DISTINCT ts.id_student)
                FROM tbl_teacher_schedule ts
                WHERE ts.id_teacher=%s AND ts.class_day=%s
                  AND ts.start_time=%s AND ts.end_time=%s
                  AND ts.id_admin=%s AND ts.year=%s AND ts.term=%s AND ts.month=%s
                  AND ts.id_student<>%s
                  AND ts.id_trial_student IS NULL AND COALESCE(ts.is_replacement, 0)=0
                  AND ts.id_teacher_schedule=(
                    SELECT latest.id_teacher_schedule
                    FROM tbl_teacher_schedule latest
                    WHERE latest.id_student=ts.id_student
                      AND latest.id_admin=ts.id_admin
                      AND latest.id_trial_student IS NULL
                      AND COALESCE(latest.is_replacement, 0)=0
                      AND latest.year=%s AND latest.term=%s AND latest.month=%s
                    ORDER BY latest.id_teacher_schedule DESC LIMIT 1
                  )
            """, (id_teacher, class_day, start_time, end_time, admin_id,
                  schedule_year, schedule_term, schedule_month, id_student,
                  schedule_year, schedule_term, schedule_month))
        else:
            cur.execute("""
                SELECT COUNT(*)
                FROM tbl_teacher_schedule ts
                WHERE ts.id_teacher=%s AND ts.class_day=%s
                  AND ts.start_time=%s AND ts.end_time=%s AND ts.id_admin=%s
                  AND ((ts.year=%s AND ts.term=%s AND ts.month=%s)
                       OR (ts.year IS NULL AND ts.id_trial_student IS NOT NULL))
            """, (id_teacher, class_day, start_time, end_time, admin_id,
                  schedule_year, schedule_term, schedule_month))

        slot_count = cur.fetchone()[0] or 0
        if slot_count >= 6:
            raise Exception("This time slot already has 6 students.")

        # -------------------------------------------------

        # CHECK DUPLICATE CURRENT STUDENT
        # -------------------------------------------------

        if id_student:

            # Only treat the student's latest effective regular schedule as
            # active. Older entries in the same month may be stale slot history
            # from moving the student between days/times.
            cur.execute("""
                SELECT active.id_teacher_schedule
                FROM tbl_teacher_schedule active
                WHERE active.id_teacher = %s
                  AND active.class_day = %s
                  AND active.start_time = %s
                  AND active.end_time = %s
                  AND active.id_student = %s
                  AND active.id_admin = %s
                  AND COALESCE(active.is_replacement, 0)=0
                  AND active.year=%s AND active.term=%s AND active.month=%s
                  AND active.id_teacher_schedule = (
                      SELECT latest.id_teacher_schedule
                      FROM tbl_teacher_schedule latest
                      WHERE latest.id_student = active.id_student
                        AND latest.id_admin = active.id_admin
                        AND latest.id_trial_student IS NULL
                        AND latest.is_replacement = 0
                        AND latest.year=%s AND latest.term=%s AND latest.month=%s
                      ORDER BY latest.id_teacher_schedule DESC
                      LIMIT 1
                  )
                LIMIT 1
            """, (
                id_teacher, class_day, start_time, end_time, id_student, admin_id,
                schedule_year, schedule_term, schedule_month,
                schedule_year, schedule_term, schedule_month
            ))

            # A matching active-period row means the student is being re-added
            # to the same slot. Allow it; the save logic below reuses the
            # latest current-period row and collapses same-period duplicates.
            existing_in_slot = cur.fetchone()

        # -------------------------------------------------
        # CHECK DUPLICATE TRIAL STUDENT
        # -------------------------------------------------

        if id_trial_student:

            cur.execute("""
                SELECT id_teacher_schedule
                FROM tbl_teacher_schedule
                WHERE id_teacher = %s
                  AND class_day = %s
                  AND start_time = %s
                  AND end_time = %s
                  AND id_trial_student = %s
                  AND id_admin = %s
                LIMIT 1
            """, (
                id_teacher,
                class_day,
                start_time,
                end_time,
                id_trial_student,
                admin_id
            ))

            if cur.fetchone():
                raise Exception(
                    "This trial student is already assigned "
                    "to this time slot."
                )

        # -------------------------------------------------
        # VERIFY LEVEL
        # -------------------------------------------------

        cur.execute("""
            SELECT id_level
            FROM tbl_level
            WHERE id_level = %s
              AND id_admin = %s
            LIMIT 1
        """, (
            id_level,
            admin_id
        ))

        if not cur.fetchone():
            raise Exception("Invalid level.")

        # -------------------------------------------------
        # SAVE RECURRING SCHEDULE
        # -------------------------------------------------
        # For a regular current student, reuse the latest schedule row from
        # this month. This prevents stale same-month entries from blocking a
        # student when they move back to a previously used slot.
        if id_student and not is_replacement:
            cur.execute("""
                SELECT id_teacher_schedule
                FROM tbl_teacher_schedule
                WHERE id_student=%s AND id_admin=%s
                  AND id_trial_student IS NULL AND COALESCE(is_replacement, 0)=0
                  AND year=%s AND term=%s AND month=%s
                ORDER BY id_teacher_schedule DESC
                LIMIT 1
            """, (id_student, admin_id, schedule_year, schedule_term, schedule_month))
            existing_current_month = cur.fetchone()

            if existing_current_month:
                current_schedule_id = existing_current_month[0]
                cur.execute("""
                    UPDATE tbl_teacher_schedule
                    SET id_teacher=%s, class_day=%s, start_time=%s, end_time=%s,
                        id_level=%s, notes=%s
                    WHERE id_teacher_schedule=%s AND id_admin=%s
                """, (id_teacher, class_day, start_time, end_time, id_level, notes,
                      current_schedule_id, admin_id))
                # Remove duplicate records from this same effective period only.
                cur.execute("""
                    DELETE FROM tbl_teacher_schedule
                    WHERE id_student=%s AND id_admin=%s
                      AND id_trial_student IS NULL AND COALESCE(is_replacement, 0)=0
                      AND year=%s AND term=%s AND month=%s
                      AND id_teacher_schedule<>%s
                """, (id_student, admin_id, schedule_year, schedule_term,
                      schedule_month, current_schedule_id))
            else:
                # IMPORTANT: Previously this branch did nothing if there was no
                # existing row, so adding a student could silently fail.
                cur.execute("""
                    INSERT INTO tbl_teacher_schedule
                    (id_teacher,class_day,start_time,end_time,id_student,id_trial_student,
                     id_level,notes,is_replacement,id_admin,year,term,month)
                    VALUES (%s,%s,%s,%s,%s,NULL,%s,%s,0,%s,%s,%s,%s)
                """, (id_teacher, class_day, start_time, end_time, id_student,
                      id_level, notes, admin_id, schedule_year, schedule_term,
                      schedule_month))
        else:
            cur.execute("""
                INSERT INTO tbl_teacher_schedule
                (
                    id_teacher, class_day, start_time, end_time, id_student,
                    id_trial_student, id_level, notes, is_replacement, id_admin,
                    year, term, month
                )
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            """, (
                id_teacher, class_day, start_time, end_time, id_student,
                id_trial_student, id_level, notes, is_replacement, admin_id,
                schedule_year, schedule_term, schedule_month
            ))

        # When adding a regular current student from the Schedule Page, also
        # create/update the effective Student Period for this month so both pages
        # stay synchronized. Replacement classes must not alter the student's period.
        if id_student and not is_replacement:
            ensure_schedule_deletion_table(cur)
            cur.execute("""
                DELETE FROM tbl_teacher_schedule_no_schedule
                WHERE id_student=%s AND id_admin=%s AND year=%s AND term=%s AND month=%s
            """, (id_student, admin_id, schedule_year, schedule_term, schedule_month))
            cur.execute("""
                SELECT status, class_type
                FROM tbl_student_period
                WHERE id_student=%s
                  AND (year < %s OR (year=%s AND month<=%s))
                ORDER BY year DESC, month DESC
                LIMIT 1
            """, (id_student, today.year, today.year, today.month))
            current_period = cur.fetchone()
            period_status = current_period[0] if current_period and current_period[0] else "Current Student"
            period_class_type = current_period[1] if current_period else ""

            cur.execute("""
                SELECT 1 FROM tbl_student_period
                WHERE id_student=%s AND year=%s AND term=%s AND month=%s
                LIMIT 1
            """, (id_student, schedule_year, schedule_term, schedule_month))
            if cur.fetchone():
                cur.execute("""
                    UPDATE tbl_student_period
                    SET id_teacher=%s, status=%s, id_level=%s, class_type=%s
                    WHERE id_student=%s AND year=%s AND term=%s AND month=%s
                """, (id_teacher, period_status, id_level, period_class_type,
                      id_student, schedule_year, schedule_term, schedule_month))
            else:
                cur.execute("""
                    INSERT INTO tbl_student_period
                    (id_student, year, term, month, id_teacher, status, id_level, class_type)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
                """, (id_student, schedule_year, schedule_term, schedule_month,
                      id_teacher, period_status, id_level, period_class_type))

        mysql.connection.commit()

        flash(
            "Student successfully added to the schedule.",
            "success"
        )

    except Exception as e:

        mysql.connection.rollback()

        flash(
            f"Error adding student: {str(e)}",
            "danger"
        )

    finally:

        cur.close()

    return redirect(url_for("schedule",day=class_day))


# =========================================================
# EDIT STUDENT FROM RECURRING TEACHER SCHEDULE
# =========================================================

def model_edit_teacher_schedule(schedule_id):
    if request.method != "POST":
        return redirect(url_for("schedule"))

    id_teacher = request.form.get("id_teacher")
    class_day = request.form.get("class_day", "").upper()
    start_time = request.form.get("start_time")
    end_time = request.form.get("end_time")
    student_type = request.form.get("student_type")
    id_student = request.form.get("id_student") if student_type == "current" else None
    id_trial_student = request.form.get("id_trial_student") if student_type == "trial" else None
    id_level = request.form.get("id_level")
    notes = request.form.get("notes", "").strip()
    is_replacement = 1 if request.form.get("is_replacement") == "1" else 0
    admin_id = session["id_admin"]
    today = date.today()
    schedule_year = today.year if student_type == "current" else None
    schedule_term = get_term_from_month(today.month) if student_type == "current" else None
    schedule_month = today.month if student_type == "current" else None
    cur = mysql.connection.cursor()
    try:
        if class_day not in DAYS or not start_time or not end_time or not id_level or not id_teacher:
            raise ValueError("Please provide a teacher, day, time, and level.")
        cur.execute("SELECT 1 FROM tbl_teacher WHERE id_teacher=%s AND id_admin=%s", (id_teacher, admin_id))
        if not cur.fetchone():
            raise ValueError("Invalid teacher.")
        cur.execute("SELECT 1 FROM tbl_level WHERE id_level=%s AND id_admin=%s", (id_level, admin_id))
        if not cur.fetchone():
            raise ValueError("Invalid level.")
        if student_type == "current":
            cur.execute("SELECT 1 FROM tbl_student WHERE id_student=%s AND id_admin=%s AND (is_trial=0 OR is_trial IS NULL)", (id_student, admin_id))
            if not cur.fetchone():
                raise ValueError("Invalid student.")
        elif student_type == "trial":
            cur.execute("SELECT 1 FROM tbl_trial_student WHERE id_trial_student=%s AND id_admin=%s", (id_trial_student, admin_id))
            if not cur.fetchone():
                raise ValueError("Invalid trial student.")
        else:
            raise ValueError("Invalid student type.")
        if student_type == "current" and not is_replacement:
            # Preserve prior regular schedule history. Update an entry only if it
            # already starts in the current month; otherwise add a new effective
            # schedule row from this month forward.
            cur.execute("""
                SELECT year, month FROM tbl_teacher_schedule
                WHERE id_teacher_schedule=%s AND id_admin=%s
            """, (schedule_id, admin_id))
            old_period = cur.fetchone()
            if old_period and old_period[0] == schedule_year and old_period[1] == schedule_month:
                cur.execute("""
                    UPDATE tbl_teacher_schedule
                    SET id_teacher=%s, class_day=%s, start_time=%s, end_time=%s,
                        id_student=%s, id_trial_student=NULL, id_level=%s, notes=%s,
                        is_replacement=0, year=%s, term=%s, month=%s
                    WHERE id_teacher_schedule=%s AND id_admin=%s
                """, (id_teacher, class_day, start_time, end_time, id_student,
                      id_level, notes, schedule_year, schedule_term, schedule_month,
                      schedule_id, admin_id))
            else:
                cur.execute("""
                    INSERT INTO tbl_teacher_schedule
                    (id_teacher,class_day,start_time,end_time,id_student,id_trial_student,
                     id_level,notes,is_replacement,id_admin,year,term,month)
                    VALUES (%s,%s,%s,%s,%s,NULL,%s,%s,0,%s,%s,%s,%s)
                """, (id_teacher, class_day, start_time, end_time, id_student,
                      id_level, notes, admin_id, schedule_year, schedule_term, schedule_month))

            # Collapse same-period duplicates after the edit. Keep the newest row
            # (the row updated or inserted by this edit) and preserve prior periods.
            cur.execute("""
                SELECT id_teacher_schedule FROM tbl_teacher_schedule
                WHERE id_student=%s AND id_admin=%s
                  AND id_trial_student IS NULL AND COALESCE(is_replacement, 0)=0
                  AND year=%s AND term=%s AND month=%s
                ORDER BY id_teacher_schedule DESC LIMIT 1
            """, (id_student, admin_id, schedule_year, schedule_term, schedule_month))
            keep_schedule_id = cur.fetchone()[0]
            cur.execute("""
                DELETE FROM tbl_teacher_schedule
                WHERE id_student=%s AND id_admin=%s
                  AND id_trial_student IS NULL AND COALESCE(is_replacement, 0)=0
                  AND year=%s AND term=%s AND month=%s
                  AND id_teacher_schedule<>%s
            """, (id_student, admin_id, schedule_year, schedule_term,
                  schedule_month, keep_schedule_id))


            # Remove the No Schedule marker because an active schedule is restored.
            ensure_schedule_deletion_table(cur)
            cur.execute("""
                DELETE FROM tbl_teacher_schedule_no_schedule
                WHERE id_student=%s AND id_admin=%s AND year=%s AND term=%s AND month=%s
            """, (id_student, admin_id, schedule_year, schedule_term, schedule_month))

            # Synchronize the effective Student Period (teacher and level).
            cur.execute("""
                SELECT status, class_type FROM tbl_student_period
                WHERE id_student=%s AND (year < %s OR (year=%s AND month<=%s))
                ORDER BY year DESC, month DESC LIMIT 1
            """, (id_student, schedule_year, schedule_year, schedule_month))
            period_row = cur.fetchone()
            period_status = period_row[0] if period_row and period_row[0] else "Current Student"
            period_class_type = period_row[1] if period_row else ""
            cur.execute("""
                SELECT 1 FROM tbl_student_period
                WHERE id_student=%s AND year=%s AND term=%s AND month=%s LIMIT 1
            """, (id_student, schedule_year, schedule_term, schedule_month))
            if cur.fetchone():
                cur.execute("""
                    UPDATE tbl_student_period
                    SET id_teacher=%s,status=%s,id_level=%s,class_type=%s
                    WHERE id_student=%s AND year=%s AND term=%s AND month=%s
                """, (id_teacher, period_status, id_level, period_class_type,
                      id_student, schedule_year, schedule_term, schedule_month))
            else:
                cur.execute("""
                    INSERT INTO tbl_student_period
                    (id_student,year,term,month,id_teacher,status,id_level,class_type)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
                """, (id_student, schedule_year, schedule_term, schedule_month,
                      id_teacher, period_status, id_level, period_class_type))
        else:
            # Trial or replacement schedule entries retain their existing edit behavior.
            cur.execute("""
                UPDATE tbl_teacher_schedule
                SET id_teacher=%s, class_day=%s, start_time=%s, end_time=%s,
                    id_student=%s, id_trial_student=%s, id_level=%s, notes=%s,
                    is_replacement=%s, year=%s, term=%s, month=%s
                WHERE id_teacher_schedule=%s AND id_admin=%s
            """, (id_teacher, class_day, start_time, end_time, id_student or None,
                  id_trial_student or None, id_level, notes, is_replacement,
                  schedule_year, schedule_term, schedule_month, schedule_id, admin_id))
        mysql.connection.commit()
        flash("Student schedule updated successfully.", "success")
    except Exception as e:
        mysql.connection.rollback()
        flash(f"Error updating schedule: {str(e)}", "danger")
    finally:
        cur.close()
    return redirect(url_for("schedule", day=class_day))

# =========================================================
# DELETE STUDENT FROM RECURRING SCHEDULE
# =========================================================

def model_delete_teacher_schedule(id):
    cur = mysql.connection.cursor()
    class_day = request.args.get("day", "MON")
    try:
        admin_id = session["id_admin"]
        cur.execute("""
            SELECT class_day, id_student, id_trial_student, is_replacement,
                   year, term, month
            FROM tbl_teacher_schedule
            WHERE id_teacher_schedule=%s AND id_admin=%s
            LIMIT 1
        """, (id, admin_id))
        row = cur.fetchone()
        if not row:
            raise Exception("Schedule entry not found.")

        class_day, student_id, trial_id, replacement, row_year, row_term, row_month = row
        if student_id and not trial_id and not replacement:
            # The row shown on the Teacher Schedule page may be inherited from
            # an earlier month. Deleting it means "No Schedule from NOW onward",
            # not deleting the historical schedule itself.
            today = date.today()
            year = today.year
            month = today.month
            term = get_term_from_month(month)
            ensure_schedule_deletion_table(cur)

            # Keep the original schedule row for historical periods. The marker
            # becomes the newer effective event and suppresses it from this
            # month onward until a later schedule is explicitly added.
            cur.execute("""
                INSERT INTO tbl_teacher_schedule_no_schedule
                    (id_student,id_admin,year,term,month)
                VALUES (%s,%s,%s,%s,%s)
                ON DUPLICATE KEY UPDATE id_student=VALUES(id_student)
            """, (student_id, admin_id, year, term, month))
        else:
            # Trial and replacement schedule entries are independent.
            cur.execute("""
                DELETE FROM tbl_teacher_schedule
                WHERE id_teacher_schedule=%s AND id_admin=%s
            """, (id, admin_id))

        mysql.connection.commit()
        flash("Student removed from the schedule.", "success")
    except Exception as e:
        mysql.connection.rollback()
        flash(f"Error deleting schedule: {str(e)}", "danger")
    finally:
        cur.close()
    return redirect(url_for("schedule", day=class_day))





# =========================================================
# ATTENDANCE — GET CURRENT STUDENTS
# =========================================================

def get_attendance_students(year, term):
    cur = mysql.connection.cursor()
    admin_id = session["id_admin"]

    # Use the last month of the selected term to determine
    # whether the student is a Current Student for that term.
    reference_month = TERM_MONTHS[term][-1]

    cur.execute("""
        SELECT id_student, name, dob
        FROM tbl_student
        WHERE id_admin = %s
          AND (is_trial = 0 OR is_trial IS NULL)
        ORDER BY name
    """, (admin_id,))

    rows = cur.fetchall()
    students = []

    for student_id, name, dob in rows:
        period = get_effective_student_period(
            cur, student_id, year, reference_month
        )

        if not period:
            continue

        if (
            period[1]
            and str(period[1]).strip().lower() == "current student"
        ):
            students.append({
                "id_student": student_id,
                "name": name,
                "age": calculate_age(dob)
            })

    cur.close()
    return students


# =========================================================
# ATTENDANCE — GET EXISTING MEETINGS
# =========================================================

def get_attendance_records(year, term):
    cur = mysql.connection.cursor()

    cur.execute("""
        SELECT
            id_student_attendance,
            id_student,
            meeting_number,
            class_date,
            status
        FROM tbl_student_attendance
        WHERE year = %s
          AND term = %s
          AND id_admin = %s
        ORDER BY id_student, meeting_number
    """, (
        year,
        term,
        session["id_admin"]
    ))

    rows = cur.fetchall()
    cur.close()

    records = {}

    for (
        attendance_id,
        student_id,
        meeting_number,
        class_date,
        status
    ) in rows:
        student_key = str(student_id)
        meeting_key = str(meeting_number)

        records.setdefault(student_key, {})[meeting_key] = {
            "id_student_attendance": attendance_id,
            "class_date": (
                class_date.strftime("%Y-%m-%d")
                if class_date else None
            ),
            "status": status or "None"
        }

    return records


def _validate_student_for_attendance(cur, id_student, year, term):
    """Verify that the student belongs to this admin and is current."""
    cur.execute("""
        SELECT id_student
        FROM tbl_student
        WHERE id_student = %s
          AND id_admin = %s
        LIMIT 1
    """, (
        id_student,
        session["id_admin"]
    ))

    if not cur.fetchone():
        raise Exception("Student not found.")

    reference_month = TERM_MONTHS[term][-1]

    if not is_current_student(
        cur,
        id_student,
        year,
        reference_month
    ):
        raise Exception(
            "Only Current Students can have attendance meetings."
        )


def _parse_attendance_date(value):
    if not value:
        raise Exception("Start date is required.")

    try:
        return datetime.strptime(
            value,
            "%Y-%m-%d"
        ).date()
    except (TypeError, ValueError):
        raise Exception("Invalid date.")


def _parse_total_meetings(value):
    try:
        total = int(value)
    except (TypeError, ValueError):
        raise Exception("Total meetings must be a whole number.")

    if total < 1:
        raise Exception("Total meetings must be at least 1.")

    return total


# =========================================================
# API — GET ATTENDANCE
# =========================================================

def model_get_student_attendance():
    try:
        year = int(request.args.get("year"))
        term = int(request.args.get("term"))

        if term not in (1, 2, 3, 4):
            raise Exception("Invalid term.")

        students = get_attendance_students(year, term)
        records = get_attendance_records(year, term)

        return jsonify({
            "success": True,
            "students": students,
            "records": records
        })

    except Exception as e:
        return jsonify({
            "success": False,
            "message": str(e)
        }), 500


# =========================================================
# API — GET ONE ATTENDANCE RECORD
# =========================================================

def model_get_student_attendance_record():
    try:
        attendance_id = request.args.get("id_student_attendance")

        if not attendance_id:
            raise Exception("Attendance ID is required.")

        cur = mysql.connection.cursor()

        cur.execute("""
            SELECT
                id_student_attendance,
                id_student,
                year,
                term,
                meeting_number,
                class_date,
                status
            FROM tbl_student_attendance
            WHERE id_student_attendance = %s
              AND id_admin = %s
            LIMIT 1
        """, (
            attendance_id,
            session["id_admin"]
        ))

        row = cur.fetchone()
        cur.close()

        if not row:
            raise Exception("Attendance record not found.")

        return jsonify({
            "success": True,
            "attendance": {
                "id_student_attendance": row[0],
                "id_student": row[1],
                "year": row[2],
                "term": row[3],
                "meeting_number": row[4],
                "class_date": (
                    row[5].strftime("%Y-%m-%d")
                    if row[5] else ""
                ),
                "status": row[6] or "None"
            }
        })

    except Exception as e:
        return jsonify({
            "success": False,
            "message": str(e)
        }), 500


# =========================================================
# API — ADD MEETINGS FOR ONE STUDENT
# =========================================================

def model_add_student_meetings():
    cur = mysql.connection.cursor()

    try:
        data = request.get_json() or {}

        id_student = int(data.get("id_student"))
        year = int(data.get("year"))
        term = int(data.get("term"))
        start_date = _parse_attendance_date(data.get("start_date"))
        total_meetings = _parse_total_meetings(data.get("total_meetings"))

        if term not in (1, 2, 3, 4):
            raise Exception("Invalid term.")

        _validate_student_for_attendance(
            cur,
            id_student,
            year,
            term
        )

        # A student can have one meeting sequence per year/term.
        cur.execute("""
            SELECT meeting_number
            FROM tbl_student_attendance
            WHERE id_student = %s
              AND year = %s
              AND term = %s
              AND id_admin = %s
            ORDER BY meeting_number
        """, (
            id_student,
            year,
            term,
            session["id_admin"]
        ))

        existing = cur.fetchall()

        if existing:
            raise Exception(
                "Meetings already exist for this student. "
                "Use Edit Meetings instead."
            )

        for meeting_number in range(1, total_meetings + 1):
            class_date = start_date + timedelta(
                days=7 * (meeting_number - 1)
            )

            cur.execute("""
                INSERT INTO tbl_student_attendance
                (
                    id_student,
                    year,
                    term,
                    meeting_number,
                    class_date,
                    status,
                    id_admin
                )
                VALUES (%s,%s,%s,%s,%s,%s,%s)
            """, (
                id_student,
                year,
                term,
                meeting_number,
                class_date,
                "None",
                session["id_admin"]
            ))

        mysql.connection.commit()

        return jsonify({
            "success": True,
            "message": "Meetings added successfully."
        })

    except Exception as e:
        mysql.connection.rollback()

        return jsonify({
            "success": False,
            "message": str(e)
        }), 500

    finally:
        cur.close()


# =========================================================
# API — EDIT MEETING SETUP FOR ONE STUDENT
# =========================================================
def model_edit_student_meetings():
    cur = mysql.connection.cursor()

    try:
        data = request.get_json() or {}

        id_student = int(data.get("id_student"))
        year = int(data.get("year"))
        term = int(data.get("term"))
        new_start_date = _parse_attendance_date(
            data.get("start_date")
        )
        new_total = _parse_total_meetings(
            data.get("total_meetings")
        )

        if term not in (1, 2, 3, 4):
            raise Exception("Invalid term.")

        _validate_student_for_attendance(
            cur,
            id_student,
            year,
            term
        )

        cur.execute("""
            SELECT
                meeting_number,
                class_date
            FROM tbl_student_attendance
            WHERE id_student = %s
              AND year = %s
              AND term = %s
              AND id_admin = %s
            ORDER BY meeting_number
        """, (
            id_student,
            year,
            term,
            session["id_admin"]
        ))

        existing_rows = cur.fetchall()
        old_total = len(existing_rows)

        if old_total == 0:
            raise Exception(
                "No meetings exist for this student. "
                "Use Add Meeting instead."
            )

        old_start_date = (
            existing_rows[0][1]
            if existing_rows[0][1]
            else new_start_date
        )

        # If the overall start date changes, shift existing dates by
        # the same number of days. This preserves manually adjusted
        # dates relative to the meeting sequence.
        date_shift = new_start_date - old_start_date

        keep_total = min(old_total, new_total)

        for meeting_number, old_class_date in existing_rows:
            if meeting_number > new_total:
                continue

            if date_shift.days != 0 and old_class_date:
                updated_date = old_class_date + date_shift
            elif date_shift.days != 0:
                updated_date = new_start_date + timedelta(
                    days=7 * (meeting_number - 1)
                )
            else:
                updated_date = old_class_date

            cur.execute("""
                UPDATE tbl_student_attendance
                SET class_date = %s
                WHERE id_student = %s
                  AND year = %s
                  AND term = %s
                  AND meeting_number = %s
                  AND id_admin = %s
            """, (
                updated_date,
                id_student,
                year,
                term,
                meeting_number,
                session["id_admin"]
            ))

        # If the new total is smaller, remove only the meetings
        # beyond the new total. Existing attendance markings stay.
        if new_total < old_total:
            cur.execute("""
                DELETE FROM tbl_student_attendance
                WHERE id_student = %s
                  AND year = %s
                  AND term = %s
                  AND meeting_number > %s
                  AND id_admin = %s
            """, (
                id_student,
                year,
                term,
                new_total,
                session["id_admin"]
            ))

        # If the new total is larger, append new weekly meetings.
        if new_total > old_total:
            for meeting_number in range(old_total + 1, new_total + 1):
                class_date = new_start_date + timedelta(
                    days=7 * (meeting_number - 1)
                )

                cur.execute("""
                    INSERT INTO tbl_student_attendance
                    (
                        id_student,
                        year,
                        term,
                        meeting_number,
                        class_date,
                        status,
                        id_admin
                    )
                    VALUES (%s,%s,%s,%s,%s,%s,%s)
                """, (
                    id_student,
                    year,
                    term,
                    meeting_number,
                    class_date,
                    "None",
                    session["id_admin"]
                ))

        mysql.connection.commit()

        return jsonify({
            "success": True,
            "message": "Meeting setup updated successfully."
        })

    except Exception as e:
        mysql.connection.rollback()

        return jsonify({
            "success": False,
            "message": str(e)
        }), 500

    finally:
        cur.close()


# =========================================================
# API — SAVE INDIVIDUAL MEETING / ATTENDANCE
# =========================================================
def model_save_student_attendance():
    cur = mysql.connection.cursor()

    try:
        admin_id = session["id_admin"]
        data = request.get_json() or {}

        id_student = int(data.get("id_student"))
        year = int(data.get("year"))
        term = int(data.get("term"))
        meeting_number = int(data.get("meeting_number"))
        class_date = data.get("class_date")
        status = data.get("status", "None")

        if term not in (1, 2, 3, 4):
            raise Exception("Invalid term.")

        if meeting_number < 1:
            raise Exception("Invalid meeting number.")

        if status not in ("None", "Absent", "Present"):
            raise Exception("Invalid attendance status.")

        _validate_student_for_attendance(
            cur,
            id_student,
            year,
            term
        )

        parsed_date = _parse_attendance_date(class_date)

        # IMPORTANT:
        # Individual editing only updates an existing meeting.
        # It cannot create a new meeting box.
        cur.execute("""
            SELECT id_student_attendance
            FROM tbl_student_attendance
            WHERE id_student = %s
              AND year = %s
              AND term = %s
              AND meeting_number = %s
              AND id_admin = %s
            LIMIT 1
        """, (
            id_student,
            year,
            term,
            meeting_number,
            admin_id
        ))

        existing = cur.fetchone()

        if not existing:
            raise Exception(
                "This meeting does not exist. "
                "Use Add Meeting first."
            )

        cur.execute("""
            UPDATE tbl_student_attendance
            SET
                class_date = %s,
                status = %s
            WHERE id_student_attendance = %s
              AND id_admin = %s
        """, (
            parsed_date,
            status,
            existing[0],
            admin_id
        ))

        mysql.connection.commit()

        return jsonify({
            "success": True,
            "message": "Attendance saved successfully."
        })

    except Exception as e:
        mysql.connection.rollback()

        return jsonify({
            "success": False,
            "message": str(e)
        }), 500

    finally:
        cur.close()


# =========================================================
# API — DELETE ALL MEETINGS FOR ONE STUDENT
# =========================================================
def model_delete_student_meetings():
    cur = mysql.connection.cursor()

    try:
        data = request.get_json() or {}

        id_student = int(data.get("id_student"))
        year = int(data.get("year"))
        term = int(data.get("term"))

        if term not in (1, 2, 3, 4):
            raise Exception("Invalid term.")

        _validate_student_for_attendance(
            cur,
            id_student,
            year,
            term
        )

        cur.execute("""
            DELETE FROM tbl_student_attendance
            WHERE id_student = %s
              AND year = %s
              AND term = %s
              AND id_admin = %s
        """, (
            id_student,
            year,
            term,
            session["id_admin"]
        ))

        mysql.connection.commit()

        return jsonify({
            "success": True,
            "message": "All meetings deleted successfully."
        })

    except Exception as e:
        mysql.connection.rollback()

        return jsonify({
            "success": False,
            "message": str(e)
        }), 500

    finally:
        cur.close()


# =========================================================
# API — DELETE / CLEAR ONE ATTENDANCE RECORD
# =========================================================
def model_delete_student_attendance():
    cur = mysql.connection.cursor()

    try:
        data = request.get_json() or {}

        id_student = int(data.get("id_student"))
        year = int(data.get("year"))
        term = int(data.get("term"))
        meeting_number = int(data.get("meeting_number"))

        cur.execute("""
            DELETE FROM tbl_student_attendance
            WHERE id_student = %s
              AND year = %s
              AND term = %s
              AND meeting_number = %s
              AND id_admin = %s
        """, (
            id_student,
            year,
            term,
            meeting_number,
            session["id_admin"]
        ))

        mysql.connection.commit()

        return jsonify({
            "success": True,
            "message": "Attendance cleared."
        })

    except Exception as e:
        mysql.connection.rollback()

        return jsonify({
            "success": False,
            "message": str(e)
        }), 500

    finally:
        cur.close()

 