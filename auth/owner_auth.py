import base64
import hashlib
import hmac
import os
import re
import secrets
import time
from typing import Optional

import bcrypt
from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, field_validator

from auth import hash_password, verify_email_domain
from database import get_auth_connection

owner_router = APIRouter()
admin_router = APIRouter()

ADMIN_EMAIL = os.getenv("ADMIN_EMAIL", "admin@gmail.com").strip().lower()
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "change-me")
TOKEN_SECRET = os.getenv("ADMIN_TOKEN_SECRET", "change-this-secret").encode()
TOKEN_TTL_SECONDS = 60 * 60 * 8


def make_admin_token(email: str) -> str:
    exp = int(time.time()) + TOKEN_TTL_SECONDS
    payload = f"admin:{email}:{exp}"
    sig = hmac.new(TOKEN_SECRET, payload.encode(), hashlib.sha256).hexdigest()
    return base64.urlsafe_b64encode(f"{payload}:{sig}".encode()).decode()


def require_admin(authorization: Optional[str] = Header(default=None)) -> str:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Admin token required")
    token = authorization.split(" ", 1)[1]
    try:
        raw = base64.urlsafe_b64decode(token.encode()).decode()
        role, email, exp, sig = raw.split(":")
        payload = f"{role}:{email}:{exp}"
        expected = hmac.new(TOKEN_SECRET, payload.encode(), hashlib.sha256).hexdigest()
        if role != "admin" or not hmac.compare_digest(sig, expected):
            raise ValueError("bad token")
        if int(exp) < time.time():
            raise HTTPException(status_code=401, detail="Token expired. Please login again.")
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=401, detail="Invalid admin token")
    return email


# ------------------------------------------------------------------
# Request Models
# ------------------------------------------------------------------
class OwnerSignupRequest(BaseModel):
    name: str
    email: str
    phone: str
    password: str

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        if not re.match(r"^[a-zA-Z\s]+$", value.strip()):
            raise ValueError("Name can only contain letters and spaces.")
        return value.strip()

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        return verify_email_domain(value)

    @field_validator("phone")
    @classmethod
    def validate_phone(cls, value: str) -> str:
        cleaned = re.sub(r"[\s\-()]", "", value.strip())
        if not re.match(r"^\+?\d{10,15}$", cleaned):
            raise ValueError("Enter a valid mobile number (10-15 digits).")
        return cleaned


class OwnerLoginRequest(BaseModel):
    email: str
    password: str

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        return verify_email_domain(value)


class AdminLoginRequest(BaseModel):
    email: str
    password: str


class RejectRequest(BaseModel):
    reason: Optional[str] = None


class AdminUpdateStudentRequest(BaseModel):
    name: str
    email: str
    phone: Optional[str] = None
    is_active: bool = True


class AdminUpdateOwnerRequest(BaseModel):
    name: str
    email: str
    phone: str
    status: str
    reject_reason: Optional[str] = None


class AdminBookingStatusRequest(BaseModel):
    status: str
    status_note: Optional[str] = None

class AdminResetDeviceRequest(BaseModel):
    email: Optional[str] = None
    device_id: Optional[str] = None

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        return verify_email_domain(value)


# ------------------------------------------------------------------
# Internal Helpers
# ------------------------------------------------------------------
def _clean_phone(phone: Optional[str]) -> Optional[str]:
    if phone is None:
        return None
    cleaned = re.sub(r"[\s\-()]", "", phone.strip())
    return cleaned or None


def _log_owner_history(cursor, owner_id: int, action: str, note: Optional[str], performed_by: str):
    cursor.execute(
        "INSERT INTO owner_history (owner_id, action, note, performed_by) VALUES (%s, %s, %s, %s)",
        (owner_id, action, note, performed_by),
    )


def _review_owner(owner_id: int, new_status: str, admin_email: str, reason: Optional[str] = None):
    connection = get_auth_connection()
    try:
        cursor = connection.cursor()
        cursor.execute("SELECT id, status FROM owners WHERE id = %s", (owner_id,))
        owner = cursor.fetchone()
        if not owner:
            raise HTTPException(status_code=404, detail="Owner not found")
        if owner["status"] == new_status:
            raise HTTPException(status_code=400, detail=f"Owner is already {new_status}.")

        clean_reason = reason if new_status == "rejected" else None
        cursor.execute(
            "UPDATE owners SET status=%s, reject_reason=%s, reviewed_at=NOW() WHERE id=%s",
            (new_status, clean_reason, owner_id),
        )
        _log_owner_history(cursor, owner_id, new_status.upper(), clean_reason, admin_email)
    except HTTPException:
        raise
    except Exception as e:
        print(f"Review Owner Error: {e}")
        raise HTTPException(status_code=500, detail="Server error. Please try again.")
    finally:
        connection.close()


# ------------------------------------------------------------------
# Owner Endpoints
# ------------------------------------------------------------------
@owner_router.post("/signup/")
def owner_signup(data: OwnerSignupRequest):
    connection = get_auth_connection()
    try:
        cursor = connection.cursor()
        cursor.execute("SELECT * FROM owners WHERE email = %s", (data.email,))
        existing = cursor.fetchone()

        if existing:
            if existing["status"] == "approved":
                raise HTTPException(status_code=400, detail="Email already registered. Please login.")
            if existing["status"] == "pending":
                raise HTTPException(status_code=400, detail="Your request is already pending admin approval.")
            cursor.execute(
                "UPDATE owners SET name=%s, phone=%s, password=%s, status='pending', "
                "reject_reason=NULL, reviewed_at=NULL WHERE email=%s",
                (data.name, data.phone, hash_password(data.password), data.email),
            )
            _log_owner_history(cursor, existing["id"], "RESUBMITTED", "Re-applied after rejection", data.email)
        else:
            cursor.execute(
                "INSERT INTO owners (name, email, phone, password, status) VALUES (%s, %s, %s, %s, 'pending')",
                (data.name, data.email, data.phone, hash_password(data.password)),
            )
            owner_id = cursor.lastrowid
            if owner_id:
                _log_owner_history(cursor, owner_id, "SIGNUP", "Account created (pending approval)", data.email)
    except HTTPException:
        raise
    except Exception as e:
        print(f"Owner Signup Error: {e}")
        raise HTTPException(status_code=500, detail="Server error. Please try again.")
    finally:
        connection.close()

    return {"message": "Signup request sent! Please wait for admin approval."}


@owner_router.post("/login/")
def owner_login(data: OwnerLoginRequest):
    connection = get_auth_connection()
    try:
        cursor = connection.cursor()
        cursor.execute("SELECT * FROM owners WHERE email = %s", (data.email,))
        owner = cursor.fetchone()
    except Exception as e:
        print(f"Owner Login Error: {e}")
        raise HTTPException(status_code=500, detail="Server error. Please try again.")
    finally:
        connection.close()

    if not owner:
        raise HTTPException(status_code=400, detail="Owner not found")

    try:
        ok = bcrypt.checkpw(data.password.encode(), owner["password"].encode())
    except Exception:
        ok = False
    if not ok:
        raise HTTPException(status_code=400, detail="Incorrect password")

    if owner["status"] == "pending":
        raise HTTPException(status_code=403, detail="Your account is pending admin approval.")
    if owner["status"] == "rejected":
        reason = owner.get("reject_reason")
        msg = "Your request was rejected by admin."
        if reason:
            msg += f" Reason: {reason}"
        raise HTTPException(status_code=403, detail=msg)

    return {
        "message": "Login successful",
        "user": {"id": owner["id"], "name": owner["name"], "email": owner["email"], "role": "owner"},
    }


@owner_router.get("/status/")
def owner_status(email: str):
    try:
        email = verify_email_domain(email)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    connection = get_auth_connection()
    try:
        cursor = connection.cursor()
        cursor.execute("SELECT status, reject_reason FROM owners WHERE email = %s", (email,))
        row = cursor.fetchone()
    except Exception as e:
        print(f"Owner Status Error: {e}")
        raise HTTPException(status_code=500, detail="Server error. Please try again.")
    finally:
        connection.close()

    if not row:
        raise HTTPException(status_code=404, detail="Owner not found")
    return {"status": row["status"], "reject_reason": row["reject_reason"]}


# ------------------------------------------------------------------
# Admin Auth & Summary Endpoints
# ------------------------------------------------------------------
@admin_router.post("/login/")
def admin_login(data: AdminLoginRequest):
    email_ok = secrets.compare_digest(data.email.strip().lower(), ADMIN_EMAIL)
    pass_ok = secrets.compare_digest(data.password, ADMIN_PASSWORD)
    if not (email_ok and pass_ok):
        raise HTTPException(status_code=400, detail="Invalid admin credentials")
    return {
        "message": "Admin login successful",
        "token": make_admin_token(ADMIN_EMAIL),
        "user": {"email": ADMIN_EMAIL, "role": "admin"},
    }


@admin_router.get("/summary/")
def admin_summary(_admin: str = Depends(require_admin)):
    connection = get_auth_connection()
    try:
        cursor = connection.cursor()
        stats = {}
        queries = {
            "total_students": "SELECT COUNT(*) AS c FROM users",
            "active_students": "SELECT COUNT(*) AS c FROM users WHERE is_active = 1",
            "total_owners": "SELECT COUNT(*) AS c FROM owners",
            "pending_owners": "SELECT COUNT(*) AS c FROM owners WHERE status = 'pending'",
            "approved_owners": "SELECT COUNT(*) AS c FROM owners WHERE status = 'approved'",
            "total_hostels": "SELECT COUNT(*) AS c FROM hostels",
            "total_bookings": "SELECT COUNT(*) AS c FROM booking_requests",
            "pending_bookings": "SELECT COUNT(*) AS c FROM booking_requests WHERE status = 'PENDING'",
        }
        for key, sql in queries.items():
            cursor.execute(sql)
            stats[key] = (cursor.fetchone() or {}).get("c", 0)
        return stats
    except Exception as e:
        print(f"Admin Summary Error: {e}")
        raise HTTPException(status_code=500, detail="Failed to load dashboard summary.")
    finally:
        connection.close()


# ------------------------------------------------------------------
# Admin Owners Endpoints
# ------------------------------------------------------------------
@admin_router.get("/owners/")
def list_owners(status: Optional[str] = None, _admin: str = Depends(require_admin)):
    if status and status not in ("pending", "approved", "rejected"):
        raise HTTPException(status_code=400, detail="Invalid status filter")

    connection = get_auth_connection()
    try:
        cursor = connection.cursor()
        query = "SELECT id, name, email, phone, status, reject_reason, created_at, reviewed_at FROM owners"
        params = ()
        if status:
            query += " WHERE status = %s"
            params = (status,)
        query += " ORDER BY created_at DESC"
        cursor.execute(query, params)
        rows = cursor.fetchall()
        return {"count": len(rows), "owners": rows}
    except Exception as e:
        print(f"List Owners Error: {e}")
        raise HTTPException(status_code=500, detail="Server error. Please try again.")
    finally:
        connection.close()


@admin_router.get("/owners/pending/")
def list_pending_owners(_admin: str = Depends(require_admin)):
    return list_owners(status="pending", _admin=_admin)


@admin_router.get("/owners/{owner_id}/history/")
def get_owner_history(owner_id: int, _admin: str = Depends(require_admin)):
    connection = get_auth_connection()
    try:
        cursor = connection.cursor()
        cursor.execute(
            "SELECT id, name, email, phone, status, reject_reason, created_at, reviewed_at FROM owners WHERE id = %s",
            (owner_id,),
        )
        owner = cursor.fetchone()
        if not owner:
            raise HTTPException(status_code=404, detail="Owner not found.")

        cursor.execute(
            "SELECT action, note, performed_by, created_at FROM owner_history WHERE owner_id = %s ORDER BY id DESC",
            (owner_id,),
        )
        logs = cursor.fetchall()
        return {"owner": owner, "history": logs}
    except HTTPException:
        raise
    except Exception as e:
        print(f"Owner History Error: {e}")
        raise HTTPException(status_code=500, detail="Failed to fetch owner history.")
    finally:
        connection.close()


@admin_router.post("/owners/{owner_id}/approve/")
def approve_owner(owner_id: int, admin_email: str = Depends(require_admin)):
    _review_owner(owner_id, "approved", admin_email)
    return {"message": "Owner approved. They can now login."}


@admin_router.post("/owners/{owner_id}/reject/")
def reject_owner(owner_id: int, body: RejectRequest, admin_email: str = Depends(require_admin)):
    reason = (body.reason or "").strip()
    if not reason:
        raise HTTPException(status_code=400, detail="Rejection reason is required.")
    _review_owner(owner_id, "rejected", admin_email, reason)
    return {"message": "Owner rejected.", "owner_id": owner_id, "status": "rejected", "reason": reason}


@admin_router.put("/owners/{owner_id}/")
def admin_update_owner(
    owner_id: int,
    payload: AdminUpdateOwnerRequest,
    admin_email: str = Depends(require_admin),
):
    clean_name = payload.name.strip()
    clean_email = verify_email_domain(payload.email)
    clean_phone = _clean_phone(payload.phone) or ""
    new_status = payload.status.strip().lower()

    if not clean_name:
        raise HTTPException(status_code=400, detail="Owner name is required.")
    if not re.match(r"^\+?\d{10,15}$", clean_phone):
        raise HTTPException(status_code=400, detail="Enter a valid phone number (10-15 digits).")
    if new_status not in ("pending", "approved", "rejected"):
        raise HTTPException(status_code=400, detail="Invalid owner status.")

    reason = (payload.reject_reason or "").strip() if new_status == "rejected" else None
    if new_status == "rejected" and not reason:
        raise HTTPException(status_code=400, detail="Rejection reason is required when status is rejected.")

    connection = get_auth_connection()
    try:
        cursor = connection.cursor()
        cursor.execute("SELECT id FROM owners WHERE id = %s", (owner_id,))
        if not cursor.fetchone():
            raise HTTPException(status_code=404, detail="Owner not found.")

        cursor.execute(
            """
            UPDATE owners
            SET name = %s, email = %s, phone = %s, status = %s,
                reject_reason = %s, reviewed_at = NOW()
            WHERE id = %s
            """,
            (clean_name, clean_email, clean_phone, new_status, reason, owner_id),
        )
        _log_owner_history(
            cursor,
            owner_id,
            f"UPDATED ({new_status.upper()})",
            reason or "Profile details edited by admin",
            admin_email,
        )
    except HTTPException:
        raise
    except Exception as e:
        print(f"Update Owner Error: {e}")
        raise HTTPException(status_code=500, detail="Failed to update owner record.")
    finally:
        connection.close()

    return {"message": "Owner record updated successfully."}


@admin_router.delete("/owners/{owner_id}/")
def delete_owner(owner_id: int, _admin: str = Depends(require_admin)):
    connection = get_auth_connection()
    try:
        cursor = connection.cursor()
        cursor.execute("SELECT id FROM owners WHERE id = %s", (owner_id,))
        if not cursor.fetchone():
            raise HTTPException(status_code=404, detail="Owner not found.")
        cursor.execute("DELETE FROM owner_history WHERE owner_id = %s", (owner_id,))
        cursor.execute("DELETE FROM owners WHERE id = %s", (owner_id,))
    except HTTPException:
        raise
    except Exception as e:
        print(f"Delete Owner Error: {e}")
        raise HTTPException(status_code=500, detail="Failed to delete owner.")
    finally:
        connection.close()

    return {"message": "Owner deleted successfully."}


# ------------------------------------------------------------------
# Admin Students Endpoints
# ------------------------------------------------------------------
@admin_router.get("/students/")
def list_students(_admin: str = Depends(require_admin)):
    connection = get_auth_connection()
    try:
        cursor = connection.cursor()
        cursor.execute("SELECT id, name, email, phone, is_active FROM users ORDER BY id DESC")
        rows = cursor.fetchall()
        return {"count": len(rows), "students": rows}
    except Exception as e:
        print(f"List Students Error: {e}")
        raise HTTPException(status_code=500, detail="Failed to fetch student records.")
    finally:
        connection.close()


@admin_router.put("/students/{student_id}/")
def admin_update_student(
    student_id: int,
    payload: AdminUpdateStudentRequest,
    _admin: str = Depends(require_admin),
):
    clean_name = payload.name.strip()
    clean_email = verify_email_domain(payload.email)
    clean_phone = _clean_phone(payload.phone)

    if not clean_name:
        raise HTTPException(status_code=400, detail="Student name is required.")
    if clean_phone and not re.match(r"^\+?\d{10,15}$", clean_phone):
        raise HTTPException(status_code=400, detail="Enter a valid mobile number (10-15 digits).")

    connection = get_auth_connection()
    try:
        cursor = connection.cursor()
        cursor.execute("SELECT id FROM users WHERE id = %s", (student_id,))
        if not cursor.fetchone():
            raise HTTPException(status_code=404, detail="Student not found.")

        cursor.execute(
            "UPDATE users SET name = %s, email = %s, phone = %s, is_active = %s WHERE id = %s",
            (clean_name, clean_email, clean_phone, payload.is_active, student_id),
        )
    except HTTPException:
        raise
    except Exception as e:
        print(f"Update Student Error: {e}")
        raise HTTPException(status_code=500, detail="Failed to update student record.")
    finally:
        connection.close()

    return {"message": "Student record updated successfully."}


@admin_router.delete("/students/{student_id}/")
def delete_student(student_id: int, _admin: str = Depends(require_admin)):
    connection = get_auth_connection()
    try:
        cursor = connection.cursor()
        cursor.execute("SELECT id FROM users WHERE id = %s", (student_id,))
        if not cursor.fetchone():
            raise HTTPException(status_code=404, detail="Student not found.")
        cursor.execute("DELETE FROM users WHERE id = %s", (student_id,))
    except HTTPException:
        raise
    except Exception as e:
        print(f"Delete Student Error: {e}")
        raise HTTPException(status_code=500, detail="Failed to delete student account.")
    finally:
        connection.close()

    return {"message": "Student account deleted successfully."}


# ------------------------------------------------------------------
# Admin Hostels & Bookings Endpoints
# ------------------------------------------------------------------
@admin_router.get("/hostels/")
def list_all_hostels(_admin: str = Depends(require_admin)):
    connection = get_auth_connection()
    try:
        cursor = connection.cursor()
        cursor.execute("""
            SELECT h.id, h.name, h.address, h.rent_per_room, h.available_rooms,
                   COALESCE(o.name, 'Unassigned') AS owner_name
            FROM hostels h
            LEFT JOIN owners o ON h.owner_id = o.id
            ORDER BY h.id DESC
        """)
        rows = cursor.fetchall()
        return {"count": len(rows), "hostels": rows}
    except Exception as e:
        print(f"List Hostels Error: {e}")
        raise HTTPException(status_code=500, detail="Failed to load hostels.")
    finally:
        connection.close()


@admin_router.delete("/hostels/{hostel_id}/")
def admin_delete_hostel(hostel_id: int, _admin: str = Depends(require_admin)):
    connection = get_auth_connection()
    try:
        cursor = connection.cursor()

        # 1. Hostel ka naam nikal lo (kyunki booking_requests mein hostel_name match karna ho sakta hai)
        cursor.execute("SELECT id, name FROM hostels WHERE id = %s", (hostel_id,))
        hostel = cursor.fetchone()
        if not hostel:
            raise HTTPException(status_code=404, detail="Hostel not found.")

        hostel_name = hostel["name"] if isinstance(hostel, dict) else hostel[1]

        # 2. booking_requests se is hostel ke saare enrolled/booked students ko remove karo
        # Agar booking_requests mein hostel_id column hai toh usse bhi delete ho jayega, warna hostel_name se
        try:
            cursor.execute("DELETE FROM booking_requests WHERE hostel_id = %s", (hostel_id,))
        except Exception:
            cursor.execute("DELETE FROM booking_requests WHERE hostel_name = %s", (hostel_name,))

        # 3. Hostel ke reviews bhi clean kar do (optional lekin safe)
        try:
            cursor.execute("DELETE FROM hostel_reviews WHERE hostel_id = %s", (hostel_id,))
        except Exception:
            pass

        # 4. Ab hostel delete karo
        cursor.execute("DELETE FROM hostels WHERE id = %s", (hostel_id,))
        connection.commit()

        return {
            "message": "Hostel and all enrolled student bookings removed successfully.",
            "deleted_hostel_id": hostel_id,
        }
    except HTTPException:
        raise
    except Exception as e:
        connection.rollback()
        print(f"Delete Hostel Error: {e}")
        raise HTTPException(status_code=500, detail="Failed to delete hostel.")
    finally:
        connection.close()


@admin_router.get("/bookings/")
def list_all_bookings(_admin: str = Depends(require_admin)):
    connection = get_auth_connection()
    try:
        cursor = connection.cursor()
        cursor.execute("""
            SELECT id, request_code, student_name, student_email, hostel_name,
                   room_info, monthly_rent_pkr, status, rent_status, requested_on
            FROM booking_requests
            ORDER BY id DESC
        """)
        rows = cursor.fetchall()
        return {"count": len(rows), "bookings": rows}
    except Exception as e:
        print(f"List Bookings Error: {e}")
        raise HTTPException(status_code=500, detail="Failed to load booking requests.")
    finally:
        connection.close()


@admin_router.patch("/bookings/{booking_id}/")
def admin_update_booking_status(
    booking_id: int,
    payload: AdminBookingStatusRequest,
    _admin: str = Depends(require_admin),
):
    new_status = payload.status.strip().upper()
    if new_status not in ("PENDING", "APPROVED", "REJECTED", "CANCELLED"):
        raise HTTPException(status_code=400, detail="Invalid booking status.")

    connection = get_auth_connection()
    try:
        cursor = connection.cursor()
        cursor.execute("SELECT id FROM booking_requests WHERE id = %s", (booking_id,))
        if not cursor.fetchone():
            raise HTTPException(status_code=404, detail="Booking request not found.")

        note = (payload.status_note or f"Updated to {new_status} by Admin").strip()
        cursor.execute(
            "UPDATE booking_requests SET status = %s, status_note = %s WHERE id = %s",
            (new_status, note, booking_id),
        )
        return {"message": f"Booking marked as {new_status}."}
    except HTTPException:
        raise
    except Exception as e:
        print(f"Update Booking Error: {e}")
        raise HTTPException(status_code=500, detail="Failed to update booking.")
    finally:
        connection.close()

@admin_router.post("/users/reset-device/")
def admin_reset_user_device(
    payload: AdminResetDeviceRequest,
    _admin: str = Depends(require_admin),
):
    clean_email = (payload.email or "").strip().lower()
    clean_device_id = (payload.device_id or "").strip()

    if not clean_email and not clean_device_id:
        raise HTTPException(status_code=400, detail="Provide either email or device_id.")

    connection = get_auth_connection()
    try:
        cursor = connection.cursor()

        if clean_device_id:
            # Free this device so another account can log in here,
            # while accounts already bound to OTHER devices remain locked to their own device.
            cursor.execute(
                "UPDATE users SET device_id = NULL, device_name = NULL WHERE device_id = %s",
                (clean_device_id,),
            )
            return {
                "success": True,
                "message": f"Device {clean_device_id} cleared. Another account can now log in on it (accounts bound to other devices still cannot).",
            }

        cursor.execute("SELECT id, email FROM users WHERE LOWER(email) = %s", (clean_email,))
        user = cursor.fetchone()
        if not user:
            raise HTTPException(status_code=404, detail="Student not found.")

        cursor.execute(
            "UPDATE users SET device_id = NULL, device_name = NULL WHERE id = %s",
            (user["id"],),
        )
        return {
            "success": True,
            "message": f"Device binding reset for {user['email']}. They can now log in on a new device once.",
        }
    except HTTPException:
        raise
    except Exception as e:
        print(f"Admin Reset Device Error: {e}")
        raise HTTPException(status_code=500, detail="Failed to reset user device.")
    finally:
        connection.close()