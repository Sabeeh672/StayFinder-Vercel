import traceback
from typing import Optional

import pymysql
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from database import get_auth_connection

router = APIRouter()

ACTIVE_REGISTRATION_STATUSES = ("PENDING", "APPROVED", "ACTIVE")


class BookingCreateRequest(BaseModel):
    request_code: str
    hostel_id: int
    owner_id: Optional[int] = None
    hostel_name: str
    hostel_address: Optional[str] = ""
    room_info: str
    requested_on: str
    stay_period: str
    monthly_rent_pkr: int = 0
    security_deposit_pkr: int = 0
    status: str = "PENDING"
    status_note: str = "Waiting for warden / admin verification"
    rent_status: str = "Pending"
    owner_contact: Optional[str] = ""
    student_name: str
    student_email: str


class BookingStatusUpdate(BaseModel):
    status: str
    status_note: Optional[str] = None


class LeaveBookingRequest(BaseModel):
    reason: Optional[str] = None


def _row_to_booking_dict(r) -> dict:
    if isinstance(r, dict):
        return {
            "id": str(r["id"]),
            "request_code": r.get("request_code") or "",
            "hostel_id": r.get("hostel_id") or 0,
            "owner_id": r.get("owner_id"),
            "hostel_name": r.get("hostel_name") or "",
            "hostel_address": r.get("hostel_address") or "",
            "room_info": r.get("room_info") or "",
            "requested_on": r.get("requested_on") or "",
            "stay_period": r.get("stay_period") or "",
            "monthly_rent_pkr": int(r.get("monthly_rent_pkr") or 0),
            "security_deposit_pkr": int(r.get("security_deposit_pkr") or 0),
            "status": r.get("status") or "PENDING",
            "status_note": r.get("status_note") or "",
            "rent_status": r.get("rent_status") or "Pending",
            "owner_contact": r.get("owner_contact") or "",
            "student_name": r.get("student_name") or "",
            "student_email": r.get("student_email") or "",
        }
    return {
        "id": str(r[0]),
        "request_code": r[1] or "",
        "hostel_id": r[2] or 0,
        "owner_id": r[3],
        "hostel_name": r[4] or "",
        "hostel_address": r[5] or "",
        "room_info": r[6] or "",
        "requested_on": r[7] or "",
        "stay_period": r[8] or "",
        "monthly_rent_pkr": int(r[9] or 0),
        "security_deposit_pkr": int(r[10] or 0),
        "status": r[11] or "PENDING",
        "status_note": r[12] or "",
        "rent_status": r[13] or "Pending",
        "owner_contact": r[14] or "",
        "student_name": r[15] or "",
        "student_email": r[16] or "",
    }


@router.post("/bookings/")
def create_booking_request(data: BookingCreateRequest):
    connection = None
    cursor = None
    try:
        connection = get_auth_connection()
        cursor = connection.cursor()

        clean_email = data.student_email.strip().lower()
        if not clean_email:
            raise HTTPException(status_code=400, detail="Student email is required.")

        # Block new request only if student is already APPROVED or ACTIVE in a hostel
        cursor.execute(
            """
            SELECT id, hostel_id, hostel_name, status
            FROM booking_requests
            WHERE LOWER(student_email) = %s
              AND UPPER(status) IN ('APPROVED', 'ACTIVE')
            ORDER BY id DESC
            LIMIT 1
            """,
            (clean_email,),
        )
        existing_active = cursor.fetchone()
        if existing_active:
            active_hostel_name = (
                existing_active.get("hostel_name")
                if isinstance(existing_active, dict)
                else existing_active[2]
            ) or "your current hostel"
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Already in hostel ({active_hostel_name}). "
                    "Please leave your current hostel first before registering in another hostel."
                ),
            )

        # Prevent duplicate pending request for the same hostel
        if data.hostel_id > 0:
            cursor.execute(
                """
                SELECT id
                FROM booking_requests
                WHERE LOWER(student_email) = %s
                  AND hostel_id = %s
                  AND UPPER(status) = 'PENDING'
                LIMIT 1
                """,
                (clean_email, data.hostel_id),
            )
            duplicate_pending = cursor.fetchone()
            if duplicate_pending:
                raise HTTPException(
                    status_code=409,
                    detail="You already have a pending request for this hostel.",
                )

        resolved_owner_id = data.owner_id
        if resolved_owner_id is None and data.hostel_id > 0:
            cursor.execute("SELECT owner_id FROM hostels WHERE id = %s", (data.hostel_id,))
            hostel_row = cursor.fetchone()
            if hostel_row:
                resolved_owner_id = (
                    hostel_row.get("owner_id") if isinstance(hostel_row, dict) else hostel_row[0]
                )

        sql = """
            INSERT INTO booking_requests (
                request_code, hostel_id, owner_id, hostel_name, hostel_address,
                room_info, requested_on, stay_period, monthly_rent_pkr,
                security_deposit_pkr, status, status_note, rent_status,
                owner_contact, student_name, student_email
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """
        params = (
            data.request_code.strip(),
            data.hostel_id,
            resolved_owner_id,
            data.hostel_name.strip(),
            (data.hostel_address or "").strip(),
            data.room_info.strip(),
            data.requested_on.strip(),
            data.stay_period.strip(),
            data.monthly_rent_pkr,
            data.security_deposit_pkr,
            "PENDING",
            (data.status_note or "Waiting for warden / admin verification").strip(),
            (data.rent_status or "Pending").strip(),
            (data.owner_contact or "").strip(),
            data.student_name.strip(),
            clean_email,
        )
        cursor.execute(sql, params)
        connection.commit()
        new_id = cursor.lastrowid

        cursor.execute("SELECT * FROM booking_requests WHERE id = %s", (new_id,))
        row = cursor.fetchone()
        return {
            "success": True,
            "message": "Booking request sent to owner successfully!",
            "data": _row_to_booking_dict(row),
        }
    except HTTPException:
        if connection:
            connection.rollback()
        raise
    except pymysql.err.IntegrityError:
        if connection:
            connection.rollback()
        raise HTTPException(
            status_code=409,
            detail="Duplicate booking request detected. Please try again.",
        )
    except Exception as e:
        if connection:
            connection.rollback()
        print(f"Create Booking Error: {e}")
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Failed to submit booking request: {str(e)}")
    finally:
        if cursor:
            cursor.close()
        if connection:
            connection.close()


@router.get("/bookings/")
def list_booking_requests(
    owner_id: Optional[int] = Query(default=None),
    hostel_id: Optional[int] = Query(default=None),
    student_email: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
):
    sql = "SELECT * FROM booking_requests"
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
    if status and status.strip():
        conditions.append("UPPER(status) = %s")
        params.append(status.strip().upper())

    if conditions:
        sql += " WHERE " + " AND ".join(conditions)

    sql += " ORDER BY id DESC"

    connection = None
    cursor = None
    try:
        connection = get_auth_connection()
        cursor = connection.cursor()

        # Clean up stale PENDING requests for students who are already APPROVED/ACTIVE elsewhere
        cursor.execute(
            """
            UPDATE booking_requests br
            JOIN (
                SELECT DISTINCT LOWER(student_email) AS email
                FROM booking_requests
                WHERE UPPER(status) IN ('APPROVED', 'ACTIVE')
            ) enrolled ON LOWER(br.student_email) = enrolled.email
            SET br.status = 'CANCELLED',
                br.status_note = 'Auto-cancelled: student already registered in a hostel'
            WHERE UPPER(br.status) = 'PENDING'
            """
        )
        connection.commit()

        cursor.execute(sql, params)
        rows = cursor.fetchall()
        result = []
        for r in rows:
            item = _row_to_booking_dict(r)
            if owner_id is not None and item["status"].upper() == "CANCELLED" and "Auto-cancelled" in item["status_note"]:
                continue
            result.append(item)
        return result
    except Exception as e:
        if connection:
            connection.rollback()
        print(f"List Bookings Error: {e}")
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Failed to fetch bookings: {str(e)}")
    finally:
        if cursor:
            cursor.close()
        if connection:
            connection.close()


@router.get("/bookings/registered-hostels")
def get_registered_hostels_for_student(student_email: str = Query(..., min_length=3)):
    clean_email = student_email.strip().lower()
    connection = None
    cursor = None
    try:
        connection = get_auth_connection()
        cursor = connection.cursor()
        cursor.execute(
            """
            SELECT DISTINCT hostel_id, hostel_name, hostel_address, room_info, status
            FROM booking_requests
            WHERE LOWER(student_email) = %s
              AND UPPER(status) IN ('APPROVED', 'ACTIVE')
            ORDER BY id DESC
            """,
            (clean_email,),
        )
        rows = cursor.fetchall() or []
        result = []
        for r in rows:
            if isinstance(r, dict):
                result.append({
                    "hostel_id": r.get("hostel_id"),
                    "hostel_name": r.get("hostel_name") or "",
                    "hostel_address": r.get("hostel_address") or "",
                    "room_info": r.get("room_info") or "",
                    "status": r.get("status") or "APPROVED",
                })
            else:
                result.append({
                    "hostel_id": r[0],
                    "hostel_name": r[1] or "",
                    "hostel_address": r[2] or "",
                    "room_info": r[3] or "",
                    "status": r[4] or "APPROVED",
                })
        return {"student_email": clean_email, "registered_hostels": result}
    except Exception as e:
        print(f"Registered Hostels Error: {e}")
        traceback.print_exc()
        raise HTTPException(status_code=500, detail="Failed to fetch registered hostels.")
    finally:
        if cursor:
            cursor.close()
        if connection:
            connection.close()


@router.post("/bookings/{booking_id}/leave")
def leave_hostel_booking(booking_id: int, payload: Optional[LeaveBookingRequest] = None):
    connection = None
    cursor = None
    try:
        connection = get_auth_connection()
        cursor = connection.cursor()
        cursor.execute("SELECT * FROM booking_requests WHERE id = %s", (booking_id,))
        existing = cursor.fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Booking not found.")

        current_status = (
            existing.get("status") if isinstance(existing, dict) else existing[11]
        ) or ""
        if current_status.strip().upper() == "LEFT":
            raise HTTPException(status_code=400, detail="You have already left this hostel.")

        reason_text = (
            payload.reason.strip()
            if payload and payload.reason and payload.reason.strip()
            else "Left hostel by student"
        )
        cursor.execute(
            "UPDATE booking_requests SET status = %s, status_note = %s WHERE id = %s",
            ("LEFT", reason_text, booking_id),
        )
        connection.commit()

        cursor.execute("SELECT * FROM booking_requests WHERE id = %s", (booking_id,))
        updated = cursor.fetchone()
        return {
            "success": True,
            "message": "You have left the hostel. You can now register in another hostel.",
            "data": _row_to_booking_dict(updated),
        }
    except HTTPException:
        if connection:
            connection.rollback()
        raise
    except Exception as e:
        if connection:
            connection.rollback()
        print(f"Leave Booking Error: {e}")
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Failed to leave hostel: {str(e)}")
    finally:
        if cursor:
            cursor.close()
        if connection:
            connection.close()


@router.patch("/bookings/{booking_id}/status")
def update_booking_status(booking_id: int, payload: BookingStatusUpdate):
    normalized = payload.status.strip().upper()
    if normalized not in ("PENDING", "APPROVED", "REJECTED", "CANCELLED", "COMPLETED", "LEFT"):
        raise HTTPException(status_code=400, detail="Invalid booking status.")

    connection = None
    cursor = None
    try:
        connection = get_auth_connection()
        cursor = connection.cursor()
        cursor.execute("SELECT * FROM booking_requests WHERE id = %s", (booking_id,))
        existing = cursor.fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Booking request not found.")

        student_email = (
            (existing.get("student_email") if isinstance(existing, dict) else existing[16]) or ""
        ).strip().lower()
        approved_hostel_name = (
            (existing.get("hostel_name") if isinstance(existing, dict) else existing[4]) or "another hostel"
        ).strip()

        if normalized in ("APPROVED", "ACTIVE") and student_email:
            cursor.execute(
                """
                SELECT id, hostel_name
                FROM booking_requests
                WHERE LOWER(student_email) = %s
                  AND id != %s
                  AND UPPER(status) IN ('APPROVED', 'ACTIVE')
                LIMIT 1
                """,
                (student_email, booking_id),
            )
            already_enrolled = cursor.fetchone()
            if already_enrolled:
                existing_hostel = (
                    already_enrolled.get("hostel_name")
                    if isinstance(already_enrolled, dict)
                    else already_enrolled[1]
                ) or "another hostel"
                raise HTTPException(
                    status_code=409,
                    detail=f"Already in hostel ({existing_hostel}).",
                )

        note = (
            payload.status_note.strip()
            if payload.status_note and payload.status_note.strip()
            else f"Status updated to {normalized}"
        )
        cursor.execute(
            "UPDATE booking_requests SET status = %s, status_note = %s WHERE id = %s",
            (normalized, note, booking_id),
        )

        # Auto-cancel other pending requests once student is approved/active in one hostel
        if normalized in ("APPROVED", "ACTIVE") and student_email:
            cursor.execute(
                """
                UPDATE booking_requests
                SET status = 'CANCELLED',
                    status_note = %s
                WHERE LOWER(student_email) = %s
                  AND id != %s
                  AND UPPER(status) = 'PENDING'
                """,
                (f"Auto-cancelled: approved in {approved_hostel_name}", student_email, booking_id),
            )

        connection.commit()

        cursor.execute("SELECT * FROM booking_requests WHERE id = %s", (booking_id,))
        updated = cursor.fetchone()
        return {
            "success": True,
            "message": "Booking status updated.",
            "data": _row_to_booking_dict(updated),
        }
    except HTTPException:
        if connection:
            connection.rollback()
        raise
    except Exception as e:
        if connection:
            connection.rollback()
        print(f"Update Booking Status Error: {e}")
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Failed to update status: {str(e)}")
    finally:
        if cursor:
            cursor.close()
        if connection:
            connection.close()