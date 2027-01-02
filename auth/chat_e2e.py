from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel
try:
    from database import get_auth_connection as get_db_connection
except ImportError:
    from auth.database import get_auth_connection as get_db_connection
router = APIRouter(prefix="/chat", tags=["E2EE Chat"])


class KeyUploadPayload(BaseModel):
    user_role: str
    user_identifier: str
    public_key: str


class SendMessagePayload(BaseModel):
    booking_id: int
    sender_role: str
    sender_identifier: str
    ciphertext: str
    iv: str


class BlockAccountPayload(BaseModel):
    user_role: str
    user_identifier: str


def create_chat_tables():
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS chat_keys (
            id INT AUTO_INCREMENT PRIMARY KEY,
            user_role VARCHAR(20) NOT NULL,
            user_identifier VARCHAR(255) NOT NULL,
            public_key TEXT NOT NULL,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
            UNIQUE KEY unique_user (user_role, user_identifier)
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS chat_messages (
            id INT AUTO_INCREMENT PRIMARY KEY,
            booking_id INT NOT NULL,
            sender_role VARCHAR(20) NOT NULL,
            sender_identifier VARCHAR(255) NOT NULL,
            ciphertext TEXT NOT NULL,
            iv TEXT NOT NULL,
            is_read TINYINT(1) DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS deleted_accounts (
            id INT AUTO_INCREMENT PRIMARY KEY,
            user_role VARCHAR(20) NOT NULL,
            user_identifier VARCHAR(255) NOT NULL,
            deleted_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE KEY unique_deleted_account (user_role, user_identifier)
        )
    """)
    conn.commit()
    cursor.close()
    conn.close()


try:
    create_chat_tables()
except Exception as e:
    print("Chat table init note:", e)


def _is_deleted(cursor, role: str, identifier: str) -> bool:
    cursor.execute(
        "SELECT 1 FROM deleted_accounts WHERE user_role = %s AND user_identifier = %s LIMIT 1",
        (role, identifier),
    )
    return cursor.fetchone() is not None


def _verify_booking_access(cursor, booking_id: int, role: str, identifier: str):
    if _is_deleted(cursor, role, identifier):
        raise HTTPException(status_code=403, detail="Account has been deleted and chat access is permanently blocked.")

    cursor.execute("SELECT * FROM bookings WHERE id = %s", (booking_id,))
    booking = cursor.fetchone()
    if not booking:
        raise HTTPException(status_code=404, detail="Booking not found.")

    status = str(booking.get("status") or "").strip().upper()
    if status not in ("APPROVED", "ACTIVE"):
        raise HTTPException(status_code=403, detail="Chat is allowed only for APPROVED or ACTIVE bookings.")

    student_email = str(booking.get("student_email") or "").strip().lower()
    owner_id = str(booking.get("owner_id") or "").strip().lower()

    if role == "STUDENT":
        if not student_email or identifier != student_email:
            raise HTTPException(status_code=403, detail="Unauthorized student for this booking.")
        if _is_deleted(cursor, "OWNER", owner_id):
            raise HTTPException(status_code=403, detail="Hostel owner account is deleted.")
    elif role == "OWNER":
        if not owner_id or identifier != owner_id:
            raise HTTPException(status_code=403, detail="Unauthorized owner for this booking.")
        if _is_deleted(cursor, "STUDENT", student_email):
            raise HTTPException(status_code=403, detail="Student account is deleted.")
    else:
        raise HTTPException(status_code=400, detail="Invalid role.")

    return booking


@router.post("/keys")
def upload_public_key(payload: KeyUploadPayload):
    role = payload.user_role.strip().upper()
    identifier = payload.user_identifier.strip().lower()
    pub_key = payload.public_key.strip()

    if role not in ("STUDENT", "OWNER") or not identifier or not pub_key:
        raise HTTPException(status_code=400, detail="Invalid key upload fields.")

    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        if _is_deleted(cursor, role, identifier):
            raise HTTPException(status_code=403, detail="Account is blocked.")

        cursor.execute("""
            INSERT INTO chat_keys (user_role, user_identifier, public_key)
            VALUES (%s, %s, %s)
            ON DUPLICATE KEY UPDATE
                public_key = VALUES(public_key),
                updated_at = CURRENT_TIMESTAMP
        """, (role, identifier, pub_key))
        conn.commit()
        return {"status": "ok", "message": "Public key saved."}
    finally:
        cursor.close()
        conn.close()


@router.get("/peer-key/{booking_id}")
def get_peer_key(
    booking_id: int,
    role: str = Query(...),
    identifier: str = Query(...)
):
    norm_role = role.strip().upper()
    norm_id = identifier.strip().lower()

    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        booking = _verify_booking_access(cursor, booking_id, norm_role, norm_id)

        if norm_role == "STUDENT":
            peer_role = "OWNER"
            peer_id = str(booking.get("owner_id") or "").strip().lower()
        else:
            peer_role = "STUDENT"
            peer_id = str(booking.get("student_email") or "").strip().lower()

        cursor.execute(
            "SELECT public_key FROM chat_keys WHERE user_role = %s AND user_identifier = %s",
            (peer_role, peer_id),
        )
        row = cursor.fetchone()
        if not row or not row.get("public_key"):
            raise HTTPException(status_code=404, detail="Peer public key not uploaded yet.")

        return {
            "peer_role": peer_role,
            "public_key": row["public_key"],
        }
    finally:
        cursor.close()
        conn.close()


@router.post("/send")
def send_message(payload: SendMessagePayload):
    role = payload.sender_role.strip().upper()
    identifier = payload.sender_identifier.strip().lower()

    if not payload.ciphertext.strip() or not payload.iv.strip():
        raise HTTPException(status_code=400, detail="Ciphertext and IV are required.")

    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        _verify_booking_access(cursor, payload.booking_id, role, identifier)

        cursor.execute("""
            INSERT INTO chat_messages (
                booking_id, sender_role, sender_identifier, ciphertext, iv
            ) VALUES (%s, %s, %s, %s, %s)
        """, (
            payload.booking_id,
            role,
            identifier,
            payload.ciphertext.strip(),
            payload.iv.strip(),
        ))
        conn.commit()
        return {"status": "sent", "message": "Encrypted message stored."}
    finally:
        cursor.close()
        conn.close()


@router.get("/messages/{booking_id}")
def get_messages(
    booking_id: int,
    role: str = Query(...),
    identifier: str = Query(...)
):
    norm_role = role.strip().upper()
    norm_id = identifier.strip().lower()

    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        _verify_booking_access(cursor, booking_id, norm_role, norm_id)

        cursor.execute("""
            SELECT id, booking_id, sender_role, sender_identifier, ciphertext, iv, is_read, created_at
            FROM chat_messages
            WHERE booking_id = %s
            ORDER BY id ASC
        """, (booking_id,))
        rows = cursor.fetchall() or []
        result = []
        for r in rows:
            created = r.get("created_at")
            result.append({
                "id": int(r["id"]),
                "booking_id": int(r["booking_id"]),
                "sender_role": str(r["sender_role"]),
                "sender_identifier": str(r["sender_identifier"]),
                "ciphertext": str(r["ciphertext"]),
                "iv": str(r["iv"]),
                "is_read": int(r.get("is_read") or 0),
                "created_at": created.isoformat() if hasattr(created, "isoformat") else (str(created) if created else None),
            })
        return result
    finally:
        cursor.close()
        conn.close()


@router.post("/block-account")
def block_deleted_account(payload: BlockAccountPayload):
    role = payload.user_role.strip().upper()
    identifier = payload.user_identifier.strip().lower()

    if role not in ("STUDENT", "OWNER") or not identifier:
        raise HTTPException(status_code=400, detail="Valid role and identifier required.")

    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("""
            INSERT IGNORE INTO deleted_accounts (user_role, user_identifier)
            VALUES (%s, %s)
        """, (role, identifier))
        cursor.execute("""
            DELETE FROM chat_keys
            WHERE user_role = %s AND user_identifier = %s
        """, (role, identifier))
        conn.commit()
        return {"status": "blocked", "message": f"{role} {identifier} blocked permanently."}
    finally:
        cursor.close()
        conn.close()