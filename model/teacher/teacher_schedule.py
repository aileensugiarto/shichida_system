from flask import render_template, request
from db import mysql
from datetime import date, datetime
from zoneinfo import ZoneInfo

DAYS = ["MON", "TUE", "WED", "THU", "FRI", "SAT"]
TIME_SLOTS = [
    ("09:00", "10:00"), ("10:00", "11:00"), ("11:00", "12:00"),
    ("12:00", "13:00"), ("13:00", "14:00"), ("14:00", "15:00"),
    ("15:00", "16:00"), ("16:00", "17:00"),
]


def indo_time_today():
    return datetime.now(ZoneInfo("Asia/Jakarta")).date()



def calculate_age(dob):
    if not dob:
        return ""
    if isinstance(dob, str):
        dob = dob.strip()
        if not dob:
            return ""
        parsed = None
        for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y", "%d-%m-%Y", "%Y/%m/%d"):
            try:
                parsed = datetime.strptime(dob, fmt).date()
                break
            except ValueError:
                pass
        dob = parsed
    elif isinstance(dob, datetime):
        dob = dob.date()
    if not dob:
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


def get_term_from_month(month):
    if 1 <= month <= 3:
        return 1
    if 4 <= month <= 6:
        return 2
    if 7 <= month <= 9:
        return 3
    return 4



def model_teacher_schedule(branch_name):

    cur = mysql.connection.cursor()

    # =====================================================
    # SELECTED DAY
    # =====================================================
    selected_day = request.args.get("day", "").upper()

    if selected_day not in DAYS:
        selected_day = indo_time_today().strftime("%a").upper()

        if selected_day not in DAYS:
            selected_day = "MON"

    # =====================================================
    # CURRENT YEAR / MONTH / TERM
    # =====================================================
    today = indo_time_today()

    current_year = today.year
    current_month = today.month
    current_term = get_term_from_month(current_month)

    # =====================================================
    # GET TEACHERS FOR THIS BRANCH
    # =====================================================
    cur.execute("""
        SELECT
            t.id_teacher,
            t.name
        FROM tbl_teacher t
        JOIN tbl_admin a
            ON t.id_admin = a.id_admin
        JOIN tbl_branch b
            ON a.id_branch = b.id_branch
        WHERE LOWER(b.branch_name) = LOWER(%s)
        ORDER BY t.name ASC
    """, (branch_name,))

    teacher_rows = cur.fetchall()

    # =====================================================
    # INITIALIZE TEACHER SCHEDULE MAP
    # =====================================================
    schedule_map = {}

    for teacher_id, teacher_name in teacher_rows:

        schedule_map[teacher_id] = {
            "id_teacher": teacher_id,
            "name": teacher_name,
            "slots": {}
        }

        for start_time, end_time in TIME_SLOTS:
            schedule_map[teacher_id]["slots"][
                (start_time, end_time)
            ] = []

    # =====================================================
    # GET EFFECTIVE SCHEDULES
    # SAME FILTERING AS ADMIN TEACHER SCHEDULE PAGE
    # =====================================================
    cur.execute("""
        SELECT
            ts.id_teacher_schedule,
            ts.id_teacher,
            ts.class_day,
            ts.start_time,
            ts.end_time,
            ts.id_student,
            ts.id_trial_student,
            ts.id_level,
            ts.notes,
            ts.is_replacement,
            ts.year,
            ts.term,
            ts.month,

            st.id_student,
            st.name AS student_name,
            st.dob AS student_dob,

            tr.id_trial_student,
            tr.name AS trial_name,
            tr.dob AS trial_dob,

            l.level_name

        FROM tbl_teacher_schedule ts

        LEFT JOIN tbl_student st
            ON ts.id_student = st.id_student

        LEFT JOIN tbl_trial_student tr
            ON ts.id_trial_student = tr.id_trial_student

        LEFT JOIN tbl_level l
            ON ts.id_level = l.id_level

        JOIN tbl_admin a
            ON ts.id_admin = a.id_admin

        JOIN tbl_branch b
            ON a.id_branch = b.id_branch

        WHERE LOWER(b.branch_name) = LOWER(%s)
          AND ts.class_day = %s

          AND (

              -- =========================================
              -- REGULAR CURRENT STUDENTS
              -- =========================================
              (
                  ts.id_student IS NOT NULL
                  AND st.id_student IS NOT NULL
                  AND COALESCE(ts.is_replacement, 0) = 0

                  AND (
                      ts.year IS NULL
                      OR ts.year < %s
                      OR (
                          ts.year = %s
                          AND ts.month <= %s
                      )
                  )

                  -- IMPORTANT:
                  -- Respect No Schedule deletion markers.
                  AND NOT EXISTS (
                      SELECT 1
                      FROM tbl_teacher_schedule_no_schedule ns_outer

                      WHERE ns_outer.id_student = ts.id_student
                        AND ns_outer.id_admin = ts.id_admin

                        AND (
                            ns_outer.year < %s
                            OR (
                                ns_outer.year = %s
                                AND ns_outer.month <= %s
                            )
                        )

                        AND (
                            ts.year IS NULL
                            OR ns_outer.year > ts.year
                            OR (
                                ns_outer.year = ts.year
                                AND ns_outer.month >= ts.month
                            )
                        )
                  )

                  -- Only get the latest effective regular schedule.
                  AND ts.id_teacher_schedule = (
                      SELECT ts_latest.id_teacher_schedule

                      FROM tbl_teacher_schedule ts_latest

                      WHERE ts_latest.id_student = ts.id_student
                        AND ts_latest.id_admin = ts.id_admin
                        AND ts_latest.id_trial_student IS NULL
                        AND COALESCE(ts_latest.is_replacement, 0) = 0

                        AND (
                            ts_latest.year IS NULL
                            OR ts_latest.year < %s
                            OR (
                                ts_latest.year = %s
                                AND ts_latest.month <= %s
                            )
                        )

                      ORDER BY
                          CASE
                              WHEN ts_latest.year IS NULL THEN 1
                              ELSE 0
                          END,
                          ts_latest.year DESC,
                          ts_latest.month DESC,
                          ts_latest.id_teacher_schedule DESC

                      LIMIT 1
                  )
              )

              -- =========================================
              -- REPLACEMENT SCHEDULES
              -- =========================================
              OR (
                  ts.id_student IS NOT NULL
                  AND st.id_student IS NOT NULL
                  AND ts.is_replacement = 1

                  AND ts.year = %s
                  AND ts.term = %s
                  AND ts.month <= %s
              )

              -- =========================================
              -- LEGACY TRIAL SCHEDULES
              -- =========================================
              OR (
                  ts.year IS NULL
                  AND ts.id_trial_student IS NOT NULL
                  AND tr.id_trial_student IS NOT NULL
              )

          )

        ORDER BY
            ts.id_teacher,
            ts.start_time,
            COALESCE(st.name, tr.name) ASC

    """, (
        branch_name,
        selected_day,

        # Regular schedule date
        current_year,
        current_year,
        current_month,

        # No Schedule deletion markers
        current_year,
        current_year,
        current_month,

        # Latest effective regular schedule
        current_year,
        current_year,
        current_month,

        # Replacement schedule
        current_year,
        current_term,
        current_month
    ))

    schedule_rows = cur.fetchall()

    # =====================================================
    # POPULATE SCHEDULE MAP
    # =====================================================
    for row in schedule_rows:

        (
            schedule_id,
            teacher_id,
            class_day,
            start_time,
            end_time,
            student_id,
            trial_id,
            level_id,
            notes,
            is_replacement,
            schedule_year,
            schedule_term,
            schedule_month,
            joined_student_id,
            student_name,
            student_dob,
            joined_trial_id,
            trial_name,
            trial_dob,
            level_name
        ) = row

        if teacher_id not in schedule_map:
            continue

        # =========================================
        # VALIDATE STUDENT
        # =========================================
        if student_id:

            # Do not display orphaned/deleted students.
            if not joined_student_id or not student_name:
                continue

            student_type = "current"
            display_name = student_name
            dob = student_dob

        elif trial_id:

            # Do not display orphaned/deleted trial students.
            if not joined_trial_id or not trial_name:
                continue

            student_type = "trial"
            display_name = trial_name
            dob = trial_dob

        else:
            continue

        # =========================================
        # ADD TO TEACHER TIME SLOT
        # =========================================
        slot_key = (
            str(start_time)[:5],
            str(end_time)[:5]
        )

        schedule_map[teacher_id]["slots"].setdefault(
            slot_key, []
        )

        schedule_map[teacher_id]["slots"][slot_key].append({
            "id_teacher_schedule": schedule_id,
            "id_student": student_id,
            "id_trial_student": trial_id,
            "student_type": student_type,
            "name": display_name,
            "age": calculate_age(dob),
            "id_level": level_id,
            "level_name": level_name or "",
            "notes": notes or "",
            "is_replacement": bool(is_replacement)
        })

    cur.close()

    # =====================================================
    # DISPLAY TEACHER SCHEDULE
    # =====================================================
    return render_template(
        "admin/teacher/teacher_schedule.html",
        selected_day=selected_day,
        days=DAYS,
        time_slots=TIME_SLOTS,
        schedule_map=schedule_map,
        branch_name=branch_name
    )
