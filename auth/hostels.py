import os
import traceback
import uuid
from typing import Optional

from fastapi import APIRouter, File, HTTPException, Query, Request, UploadFile
from pydantic import BaseModel, field_validator
from typing import Optional
from google.oauth2.credentials import Credentials

from database import UPLOAD_DIR, get_auth_connection
import io
import json
from typing import List
from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseUpload

router = APIRouter()

ALLOWED_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
DRIVE_SCOPES = ["https://www.googleapis.com/auth/drive.file"]


def _get_oauth_drive_service():
    client_id = os.getenv("GOOGLE_CLIENT_ID", "").strip()
    client_secret = os.getenv("GOOGLE_CLIENT_SECRET", "").strip()
    refresh_token = os.getenv("GOOGLE_DRIVE_REFRESH_TOKEN", "").strip()

    if not (client_id and client_secret and refresh_token):
        return None

    creds = Credentials(
        token=None,
        refresh_token=refresh_token,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=client_id,
        client_secret=client_secret,
        scopes=DRIVE_SCOPES,
    )
    return build("drive", "v3", credentials=creds, cache_discovery=False)


def _upload_to_google_drive(content: bytes, filename: str, mime_type: str) -> Optional[str]:
    drive_service = _get_oauth_drive_service()
    if drive_service is None:
        return None

    metadata = {"name": filename}
    folder_id = os.getenv("GOOGLE_DRIVE_FOLDER_ID", "").strip()
    if folder_id:
        metadata["parents"] = [folder_id]

    media = MediaIoBaseUpload(io.BytesIO(content), mimetype=mime_type, resumable=False)
    created_file = (
        drive_service.files()
        .create(body=metadata, media_body=media, fields="id")
        .execute()
    )
    uploaded_id = created_file["id"]

    drive_service.permissions().create(
        fileId=uploaded_id,
        body={"role": "reader", "type": "anyone"},
    ).execute()

    return f"https://lh3.googleusercontent.com/d/{uploaded_id}"


class HostelCreate(BaseModel):
    owner_id: Optional[int] = None
    name: str
    address: Optional[str] = None
    facilities: Optional[str] = None
    rent_per_room: int
    available_rooms: int = 0
    image_url: Optional[str] = None

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Hostel name is required.")
        return cleaned

    @field_validator("rent_per_room")
    @classmethod
    def validate_rent(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("Rent per room must be greater than 0.")
        return value

    @field_validator("available_rooms")
    @classmethod
    def validate_rooms(cls, value: int) -> int:
        if value < 0:
            raise ValueError("Available rooms cannot be negative.")
        return value


class HostelUpdate(BaseModel):
    name: Optional[str] = None
    address: Optional[str] = None
    facilities: Optional[str] = None
    rent_per_room: Optional[int] = None
    available_rooms: Optional[int] = None
    image_url: Optional[str] = None


def _row_to_hostel_dict(r) -> dict:
    if isinstance(r, dict):
        return {
            "id": r["id"],
            "owner_id": r.get("owner_id"),
            "name": r["name"],
            "address": r.get("address"),
            "facilities": r.get("facilities"),
            "rent_per_room": r.get("rent_per_room") or 0,
            "available_rooms": r.get("available_rooms") or 0,
            "image_url": r.get("image_url"),
            "rating": float(r.get("rating") or 0),
            "rating_count": int(r.get("rating_count") or 0),
        }
    return {
        "id": r[0],
        "owner_id": r[1],
        "name": r[2],
        "address": r[3],
        "facilities": r[4],
        "rent_per_room": r[5] or 0,
        "available_rooms": r[6] or 0,
        "image_url": r[7],
        "rating": float(r[8] or 0),
        "rating_count": int(r[9] or 0),
    }


@router.post("/hostels/")
def create_hostel(hostel: HostelCreate):
    sql = """
        INSERT INTO hostels (
            owner_id, name, address, facilities, rent_per_room, available_rooms, image_url
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s)
    """
    params = (
        hostel.owner_id,
        hostel.name.strip(),
        hostel.address.strip() if hostel.address and hostel.address.strip() else None,
        hostel.facilities.strip() if hostel.facilities and hostel.facilities.strip() else None,
        hostel.rent_per_room,
        hostel.available_rooms,
        hostel.image_url.strip() if hostel.image_url and hostel.image_url.strip() else None,
    )

    connection = None
    cursor = None
    try:
        connection = get_auth_connection()
        cursor = connection.cursor()
        cursor.execute(sql, params)
        connection.commit()
        hostel_id = cursor.lastrowid

        return {
            "success": True,
            "message": "Hostel added successfully!",
            "data": {
                "id": hostel_id,
                "owner_id": params[0],
                "name": params[1],
                "address": params[2],
                "facilities": params[3],
                "rent_per_room": params[4],
                "available_rooms": params[5],
                "image_url": params[6],
                "rating": 0.0,
                "rating_count": 0,
            },
        }
    except Exception as e:
        if connection:
            connection.rollback()
        print(f"Insert Hostel Error: {e}")
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Failed to add hostel: {str(e)}")
    finally:
        if cursor:
            cursor.close()
        if connection:
            connection.close()


@router.get("/hostels/")
def list_hostels(
    owner_id: Optional[int] = None,
    search: Optional[str] = None,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    sql = """
        SELECT h.id, h.owner_id, h.name, h.address, h.facilities,
               h.rent_per_room, h.available_rooms, h.image_url,
               COALESCE(ROUND(AVG(r.rating), 1), 0) AS rating,
               COUNT(r.id) AS rating_count
        FROM hostels h
        LEFT JOIN hostel_reviews r ON r.hostel_id = h.id
    """
    conditions = []
    params = []

    if owner_id is not None:
        conditions.append("h.owner_id = %s")
        params.append(owner_id)

    if search and search.strip():
        like = f"%{search.strip()}%"
        conditions.append(
            "(h.name LIKE %s OR COALESCE(h.address, '') LIKE %s OR COALESCE(h.facilities, '') LIKE %s)"
        )
        params += [like, like, like]

    if conditions:
        sql += " WHERE " + " AND ".join(conditions)

    sql += """
        GROUP BY h.id, h.owner_id, h.name, h.address, h.facilities,
                 h.rent_per_room, h.available_rooms, h.image_url
        ORDER BY h.id DESC
        LIMIT %s OFFSET %s
    """
    params += [limit, offset]

    connection = None
    cursor = None
    try:
        connection = get_auth_connection()
        cursor = connection.cursor()
        cursor.execute(sql, params)
        rows = cursor.fetchall()
        return [_row_to_hostel_dict(r) for r in rows]
    except Exception as e:
        print(f"Hostels Error: {e}")
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Server error: {str(e)}")
    finally:
        if cursor:
            cursor.close()
        if connection:
            connection.close()


@router.put("/hostels/{hostel_id}")
def update_hostel(hostel_id: int, payload: HostelUpdate):
    connection = None
    cursor = None
    try:
        connection = get_auth_connection()
        cursor = connection.cursor()
        cursor.execute("SELECT * FROM hostels WHERE id = %s", (hostel_id,))
        existing = cursor.fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Hostel not found.")

        new_name = payload.name.strip() if payload.name and payload.name.strip() else existing["name"]
        new_address = (
            payload.address.strip() if payload.address and payload.address.strip() else existing.get("address")
        )
        new_facilities = (
            payload.facilities.strip()
            if payload.facilities and payload.facilities.strip()
            else existing.get("facilities")
        )
        new_rent = payload.rent_per_room if payload.rent_per_room is not None else existing["rent_per_room"]
        new_rooms = (
            payload.available_rooms if payload.available_rooms is not None else existing["available_rooms"]
        )
        new_image_url = (
            payload.image_url.strip()
            if payload.image_url is not None and payload.image_url.strip()
            else existing.get("image_url")
        )

        if new_rent <= 0:
            raise HTTPException(status_code=400, detail="Rent per room must be greater than 0.")
        if new_rooms < 0:
            raise HTTPException(status_code=400, detail="Available rooms cannot be negative.")

        cursor.execute(
            """
            UPDATE hostels
            SET name = %s, address = %s, facilities = %s,
                rent_per_room = %s, available_rooms = %s, image_url = %s
            WHERE id = %s
            """,
            (new_name, new_address, new_facilities, new_rent, new_rooms, new_image_url, hostel_id),
        )
        connection.commit()

        return {
            "success": True,
            "message": "Hostel updated successfully!",
            "data": {
                "id": hostel_id,
                "owner_id": existing.get("owner_id"),
                "name": new_name,
                "address": new_address,
                "facilities": new_facilities,
                "rent_per_room": new_rent,
                "available_rooms": new_rooms,
                "image_url": new_image_url,
            },
        }
    except HTTPException:
        raise
    except Exception as e:
        if connection:
            connection.rollback()
        print(f"Update Hostel Error: {e}")
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Failed to update hostel: {str(e)}")
    finally:
        if cursor:
            cursor.close()
        if connection:
            connection.close()

@router.post("/hostels/{hostel_id}/upload-images")
async def upload_hostel_images(hostel_id: int, request: Request, files: List[UploadFile] = File(...)):
    if not files:
        raise HTTPException(status_code=400, detail="No images provided.")

    os.makedirs(UPLOAD_DIR, exist_ok=True)
    uploaded_urls: List[str] = []
    base_url = str(request.base_url).rstrip("/")

    for file in files:
        content = await file.read()
        if not content:
            continue
        ext = os.path.splitext(file.filename or "")[1].lower()
        if ext not in ALLOWED_IMAGE_EXTENSIONS:
            ext = ".jpg"
        mime_type = file.content_type or ("image/png" if ext == ".png" else "image/jpeg")
        saved_name = f"hostel_{hostel_id}_{uuid.uuid4().hex[:10]}{ext}"

        drive_url = _upload_to_google_drive(content, saved_name, mime_type)
        if drive_url:
            uploaded_urls.append(drive_url)
        else:
            saved_path = os.path.join(UPLOAD_DIR, saved_name)
            with open(saved_path, "wb") as out_file:
                out_file.write(content)
            uploaded_urls.append(f"{base_url}/uploads/{saved_name}")

    if not uploaded_urls:
        raise HTTPException(status_code=400, detail="Uploaded images are empty.")

    primary_url = uploaded_urls[0]
    connection = None
    cursor = None
    try:
        connection = get_auth_connection()
        cursor = connection.cursor()
        cursor.execute("SELECT * FROM hostels WHERE id = %s", (hostel_id,))
        existing = cursor.fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Hostel not found.")

        cursor.execute("UPDATE hostels SET image_url = %s WHERE id = %s", (primary_url, hostel_id))
        connection.commit()

        return {
            "success": True,
            "message": "Hostel photos uploaded successfully!",
            "data": {
                "id": hostel_id,
                "owner_id": existing.get("owner_id"),
                "name": existing["name"],
                "address": existing.get("address"),
                "facilities": existing.get("facilities"),
                "rent_per_room": existing.get("rent_per_room") or 0,
                "available_rooms": existing.get("available_rooms") or 0,
                "image_url": primary_url,
                "image_urls": uploaded_urls,
            },
        }
    except HTTPException:
        raise
    except Exception as e:
        if connection:
            connection.rollback()
        raise HTTPException(status_code=500, detail=f"Image upload failed: {str(e)}")
    finally:
        if cursor:
            cursor.close()
        if connection:
            connection.close()
