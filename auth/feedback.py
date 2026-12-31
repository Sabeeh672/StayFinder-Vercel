import traceback
from typing import Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from database import get_auth_connection

router = APIRouter()


class FeedbackCreateRequest(BaseModel):
    hostel_id: int
    owner_id: Optional[int] = None
    hostel_name: str
    hostel_subtitle: Optional[str] = ""
    is_complaint: bool = False
    rating: int = 5
    category: str = "General"
    description: str
    submitted_at: str
    student_name: str
    student_email: str


class FeedbackReplyRequest(BaseModel):
    owner_reply: str


class FeedbackResolveRequest(BaseModel):
    is_resolved: bool = True


def _ensure_table(cursor):
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS hostel_feedback (
            id INT AUTO_INCREMENT PRIMARY KEY,
            hostel_id INT NOT NULL,
            owner_id INT NULL,
            hostel_name VARCHAR(255) NOT NULL,
            hostel_subtitle VARCHAR(255) DEFAULT '',
            is_complaint TINYINT(1) DEFAULT 0,
            rating INT DEFAULT 5,
            category VARCHAR(100) DEFAULT 'General',
            description TEXT NOT NULL,
            submitted_at VARCHAR(64) NOT NULL,
            owner_reply TEXT NULL,
            is_resolved TINYINT(1) DEFAULT 0,
            student_name VARCHAR(255) DEFAULT 'Student',
            student_email VARCHAR(255) NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )


def _row_to_dict(r) -> dict:
    if isinstance(r, dict):
        is_complaint = bool(r.get("is_complaint"))
        is_resolved = bool(r.get("is_resolved"))
        return {
            "id": str(r["id"]),
            "hostel_id": int(r.get("hostel_id") or 0),
            "owner_id": r.get("owner_id"),
            "hostel_name": r.get("hostel_name") or "",
            "hostel_subtitle": r.get("hostel_subtitle") or "",
            "is_complaint": is_complaint,
            "rating": int(r.get("rating") or 5),
            "category": r.get("category") or "General",
            "description": r.get("description") or "",
            "submitted_at": r.get("submitted_at") or "",
            "owner_reply": r.get("owner_reply"),
            "is_resolved": is_resolved,
            "status_label": "Resolved" if is_resolved else ("Open" if is_complaint else "Submitted"),
            "student_name": r.get("student_name") or "Student",
            "student_email": r.get("student_email") or "",
        }
    is_complaint = bool(r[5])
    is_resolved = bool(r[11])
    return {
        "id": str(r[0]),
        "hostel_id": int(r[1] or 0),
        "owner_id": r[2],
        "hostel_name": r[3] or "",
        "hostel_subtitle": r[4] or "",
        "is_complaint": is_complaint,
        "rating": int(r[6] or 5),
        "category": r[7] or "General",
        "description": r[8] or "",
        "submitted_at": r[9] or "",
        "owner_reply": r[10],
        "is_resolved": is_resolved,
        "status_label": "Resolved" if is_resolved else ("Open" if is_complaint else "Submitted"),
        "student_name": r[12] or "Student",
        "student_email": r[13] or "",
    }


def _recalculate_hostel_rating(cursor, hostel_id: int):
    cursor.execute(
        """
        SELECT AVG(rating) AS avg_rating, COUNT(*) AS cnt
        FROM hostel_feedback
        WHERE hostel_id = %s AND is_complaint = 0
        """,
        (hostel_id,),
    )
    stat = cursor.fetchone()
    if stat:
        avg_val = stat["avg_rating"] if isinstance(stat, dict) else stat[0]
        cnt_val = stat["cnt"] if isinstance(stat, dict) else stat[1]
        if avg_val is not None and cnt_val:
            cursor.execute(
                "UPDATE hostels SET rating = %s, rating_count = %s WHERE id = %s",
                (round(float(avg_val), 1), int(cnt_val), hostel_id),
            )


@router.post("/feedback/")
def create_feedback(data: FeedbackCreateRequest):
    connection = None
    cursor = None
    try:
        connection = get_auth_connection()
        cursor = connection.cursor()
        _ensure_table(cursor)

        clean_email = data.student_email.strip().lower()
        clean_desc = data.description.strip()
        if not clean_email or not clean_desc:
            raise HTTPException(status_code=400, detail="Student email and description are required.")

        resolved_owner_id = data.owner_id
        if resolved_owner_id is None and data.hostel_id > 0:
            cursor.execute("SELECT owner_id FROM hostels WHERE id = %s", (data.hostel_id,))
            h_row = cursor.fetchone()
            if h_row:
                resolved_owner_id = h_row["owner_id"] if isinstance(h_row, dict) else h_row[0]

        safe_rating = max(1, min(5, int(data.rating)))
        cursor.execute(
            """
            INSERT INTO hostel_feedback (
                hostel_id, owner_id, hostel_name, hostel_subtitle,
                is_complaint, rating, category, description,
                submitted_at, is_resolved, student_name, student_email
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                data.hostel_id,
                resolved_owner_id,
                data.hostel_name.strip(),
                (data.hostel_subtitle or "").strip(),
                1 if data.is_complaint else 0,
                safe_rating,
                data.category.strip() or "General",
                clean_desc,
                data.submitted_at.strip(),
                0,
                data.student_name.strip() or "Student",
                clean_email,
            ),
        )
        new_id = cursor.lastrowid

        if not data.is_complaint and data.hostel_id > 0:
            _recalculate_hostel_rating(cursor, data.hostel_id)

        connection.commit()

        cursor.execute("SELECT * FROM hostel_feedback WHERE id = %s", (new_id,))
        row = cursor.fetchone()
        return {
            "success": True,
            "message": "Complaint submitted!" if data.is_complaint else "Review submitted!",
            "data": _row_to_dict(row),
        }
    except HTTPException:
        if connection:
            connection.rollback()
        raise
    except Exception as e:
        if connection:
            connection.rollback()
        print(f"Create Feedback Error: {e}")
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Failed to submit feedback: {str(e)}")
    finally:
        if cursor:
            cursor.close()
        if connection:
            connection.close()


@router.get("/feedback/")
def list_feedback(
    owner_id: Optional[int] = Query(default=None),
    hostel_id: Optional[int] = Query(default=None),
    student_email: Optional[str] = Query(default=None),
):
    connection = None
    cursor = None
    try:
        connection = get_auth_connection()
        cursor = connection.cursor()
        _ensure_table(cursor)

        sql = "SELECT * FROM hostel_feedback"
        conditions = []
        params = []

        if owner_id is not None:
            conditions.append("owner_id = %s")
            params.append(owner_id)
        if hostel_id is not None:
            conditions.append("hostel_id = %s")
            params.append(hostel_id)
        if student_email and student_email.strip():
            conditions.append("LOWER(student_email) = %s")
            params.append(student_email.strip().lower())

        if conditions:
            sql += " WHERE " + " AND ".join(conditions)
        sql += " ORDER BY id DESC"

        cursor.execute(sql, params)
        rows = cursor.fetchall() or []
        return [_row_to_dict(r) for r in rows]
    except Exception as e:
        print(f"List Feedback Error: {e}")
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Failed to fetch feedback: {str(e)}")
    finally:
        if cursor:
            cursor.close()
        if connection:
            connection.close()


@router.patch("/feedback/{feedback_id}/reply")
def reply_to_feedback(feedback_id: int, payload: FeedbackReplyRequest):
    clean_reply = payload.owner_reply.strip()
    if not clean_reply:
        raise HTTPException(status_code=400, detail="Reply message cannot be empty.")

    connection = None
    cursor = None
    try:
        connection = get_auth_connection()
        cursor = connection.cursor()
        _ensure_table(cursor)

        cursor.execute("SELECT id FROM hostel_feedback WHERE id = %s", (feedback_id,))
        if not cursor.fetchone():
            raise HTTPException(status_code=404, detail="Feedback not found.")

        cursor.execute(
            "UPDATE hostel_feedback SET owner_reply = %s WHERE id = %s",
            (clean_reply, feedback_id),
        )
        connection.commit()

        cursor.execute("SELECT * FROM hostel_feedback WHERE id = %s", (feedback_id,))
        return {"success": True, "message": "Reply sent.", "data": _row_to_dict(cursor.fetchone())}
    except HTTPException:
        if connection:
            connection.rollback()
        raise
    except Exception as e:
        if connection:
            connection.rollback()
        raise HTTPException(status_code=500, detail=f"Failed to send reply: {str(e)}")
    finally:
        if cursor:
            cursor.close()
        if connection:
            connection.close()


@router.patch("/feedback/{feedback_id}/resolve")
def resolve_feedback(feedback_id: int, payload: FeedbackResolveRequest):
    connection = None
    cursor = None
    try:
        connection = get_auth_connection()
        cursor = connection.cursor()
        _ensure_table(cursor)

        cursor.execute("SELECT id FROM hostel_feedback WHERE id = %s", (feedback_id,))
        if not cursor.fetchone():
            raise HTTPException(status_code=404, detail="Feedback not found.")

        cursor.execute(
            "UPDATE hostel_feedback SET is_resolved = %s WHERE id = %s",
            (1 if payload.is_resolved else 0, feedback_id),
        )
        connection.commit()

        cursor.execute("SELECT * FROM hostel_feedback WHERE id = %s", (feedback_id,))
        return {"success": True, "message": "Status updated.", "data": _row_to_dict(cursor.fetchone())}
    except HTTPException:
        if connection:
            connection.rollback()
        raise
    except Exception as e:
        if connection:
            connection.rollback()
        raise HTTPException(status_code=500, detail=f"Failed to update status: {str(e)}")
    finally:
        if cursor:
            cursor.close()
        if connection:
            connection.close()