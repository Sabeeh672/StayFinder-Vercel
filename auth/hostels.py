import io
import json
import os
import traceback
import uuid
from typing import List, Optional

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseUpload
from pydantic import BaseModel, field_validator

from database import UPLOAD_DIR, get_auth_connection

router = APIRouter()

ALLOWED_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
DRIVE_SCOPES = ["https://www.googleapis.com/auth/drive.file"]
MAX_HOSTEL_IMAGES = 8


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
    uploaded_id = created_file.get("id")
    if not uploaded_id:
        return None

    drive_service.permissions().create(
        fileId=uploaded_id,
        body={"role": "reader", "type": "anyone"},
    ).execute()

    return f"https://lh3.googleusercontent.com/d/{uploaded_id}"


def _clean_gender(raw_gender: Optional[str], default: str = "Not Specified") -> str:
    if raw_gender and raw_gender.strip():
        lowered = raw_gender.strip().lower()
        if lowered in ("boys", "boy", "male"):
            return "Boys"
        if lowered in ("girls", "girl", "female"):
            return "Girls"
        return raw_gender.strip()
    return default


def _parse_images(raw_images, fallback_url: Optional[str]) -> List[str]:
    urls: List[str] = []
    if isinstance(raw_images, list):
        urls = [str(u).strip() for u in raw_images if u and str(u).strip()]
    elif isinstance(raw_images, str) and raw_images.strip():
        raw_str = raw_images.strip()
        try:
            parsed = json.loads(raw_str)
            if isinstance(parsed, list):
                urls = [str(u).strip() for u in parsed if u and str(u).strip()]
            elif isinstance(parsed, str) and parsed.strip():
                urls = [parsed.strip()]
        except Exception:
            urls = [part.strip() for part in raw_str.split(",") if part.strip()]

    if fallback_url and fallback_url.strip():
        clean_fallback = fallback_url.strip()
        if clean_fallback not in urls:
            urls.append(clean_fallback)

    return list(dict.fromkeys(urls))[:MAX_HOSTEL_IMAGES]


def _has_column(cursor, table_name: str, column_name: str) -> bool:
    try:
        cursor.execute(f"SHOW COLUMNS FROM `{table_name}` LIKE %s", (column_name,))
        return cursor.fetchone() is not None
    except Exception:
        return False


def _table_exists(cursor, table_name: str) -> bool:
    try:
        cursor.execute("SHOW TABLES LIKE %s", (table_name,))
        return cursor.fetchone() is not None
    except Exception:
        return False


class HostelCreate(BaseModel):
    owner_id: Optional[int] = None
    name: str
    address: Optional[str] = None
    facilities: Optional[str] = None
    gender: Optional[str] = "Not Specified"
    rent_per_room: int
    available_rooms: int = 0
    total_rooms: int = 0
    total_beds: int = 0
    image_url: Optional[str] = None
    images: Optional[List[str]] = None
    image_urls: Optional[List[str]] = None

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

    @field_validator("available_rooms", "total_rooms", "total_beds")
    @classmethod
    def validate_non_negative(cls, value: int) -> int:
        if value < 0:
            raise ValueError("Counts cannot be negative.")
        return value


class HostelUpdate(BaseModel):
    name: Optional[str] = None
    address: Optional[str] = None
    facilities: Optional[str] = None
    gender: Optional[str] = None
    rent_per_room: Optional[int] = None
    available_rooms: Optional[int] = None
    total_rooms: Optional[int] = None
    total_beds: Optional[int] = None
    image_url: Optional[str] = None
    images: Optional[List[str]] = None
    image_urls: Optional[List[str]] = None


def _row_to_hostel_dict(r) -> dict:
    if isinstance(r, dict):
        primary = r.get("image_url")
        images = _parse_images(r.get("images"), primary)
        avail_rooms = int(r.get("available_rooms") or 0)
        tot_rooms = max(int(r.get("total_rooms") or 0), avail_rooms)
        tot_beds = int(r.get("total_beds") or 0)
        return {
            "id": r["id"],
            "owner_id": r.get("owner_id"),
            "name": r["name"],
            "address": r.get("address"),
            "facilities": r.get("facilities"),
            "gender": _clean_gender(r.get("gender")),
            "rent_per_room": int(r.get("rent_per_room") or 0),
            "available_rooms": avail_rooms,
            "total_rooms": tot_rooms,
            "total_beds": tot_beds,
            "image_url": primary or (images[0] if images else None),
            "images": images,
            "image_urls": images,
            "rating": float(r.get("rating") or 0),
            "rating_count": int(r.get("rating_count") or 0),
        }

    primary = r[7]
    images = _parse_images(None, primary)
    avail_rooms = int(r[6] or 0)
    return {
        "id": r[0],
        "owner_id": r[1],
        "name": r[2],
        "address": r[3],
        "facilities": r[4],
        "gender": "Not Specified",
        "rent_per_room": int(r[5] or 0),
        "available_rooms": avail_rooms,
        "total_rooms": avail_rooms,
        "total_beds": 0,
        "image_url": primary,
        "images": images,
        "image_urls": images,
        "rating": float(r[8] or 0),
        "rating_count": int(r[9] or 0),
    }


@router.post("/hostels/")
def create_hostel(hostel: HostelCreate):
    clean_name = hostel.name.strip()
    clean_address = hostel.address.strip() if hostel.address and hostel.address.strip() else None
    clean_facilities = hostel.facilities.strip() if hostel.facilities and hostel.facilities.strip() else None
    clean_gender = _clean_gender(hostel.gender)
    clean_image = hostel.image_url.strip() if hostel.image_url and hostel.image_url.strip() else None

    raw_list = (hostel.images or []) + (hostel.image_urls or [])
    initial_images = _parse_images(raw_list, clean_image)
    primary_url = clean_image or (initial_images[0] if initial_images else None)

    resolved_total_rooms = max(hostel.total_rooms, hostel.available_rooms)
    resolved_total_beds = hostel.total_beds

    connection = None
    cursor = None
    try:
        connection = get_auth_connection()
        cursor = connection.cursor()

        cols = [
            "owner_id",
            "name",
            "address",
            "facilities",
            "rent_per_room",
            "available_rooms",
            "image_url",
        ]
        vals = [
            hostel.owner_id,
            clean_name,
            clean_address,
            clean_facilities,
            hostel.rent_per_room,
            hostel.available_rooms,
            primary_url,
        ]

        if _has_column(cursor, "hostels", "images"):
            cols.append("images")
            vals.append(json.dumps(initial_images))
        if _has_column(cursor, "hostels", "total_rooms"):
            cols.append("total_rooms")
            vals.append(resolved_total_rooms)
        if _has_column(cursor, "hostels", "total_beds"):
            cols.append("total_beds")
            vals.append(resolved_total_beds)
        if _has_column(cursor, "hostels", "gender"):
            cols.append("gender")
            vals.append(clean_gender)

        placeholders = ", ".join(["%s"] * len(cols))
        col_clause = ", ".join(f"`{c}`" for c in cols)
        cursor.execute(f"INSERT INTO hostels ({col_clause}) VALUES ({placeholders})", tuple(vals))
        connection.commit()
        hostel_id = cursor.lastrowid

        return {
            "success": True,
            "message": "Hostel added successfully!",
            "data": {
                "id": hostel_id,
                "owner_id": hostel.owner_id,
                "name": clean_name,
                "address": clean_address,
                "facilities": clean_facilities,
                "gender": clean_gender,
                "rent_per_room": hostel.rent_per_room,
                "available_rooms": hostel.available_rooms,
                "total_rooms": resolved_total_rooms,
                "total_beds": resolved_total_beds,
                "image_url": primary_url,
                "images": initial_images,
                "image_urls": initial_images,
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
    connection = None
    cursor = None
    try:
        connection = get_auth_connection()
        cursor = connection.cursor()

        has_images_col = _has_column(cursor, "hostels", "images")
        has_total_rooms_col = _has_column(cursor, "hostels", "total_rooms")
        has_total_beds_col = _has_column(cursor, "hostels", "total_beds")
        has_gender_col = _has_column(cursor, "hostels", "gender")
        has_reviews_table = _table_exists(cursor, "hostel_reviews")

        extra_cols = []
        if has_images_col:
            extra_cols.append("h.images")
        if has_total_rooms_col:
            extra_cols.append("h.total_rooms")
        if has_total_beds_col:
            extra_cols.append("h.total_beds")
        if has_gender_col:
            extra_cols.append("h.gender")

        extra_select = "".join(f", {c}" for c in extra_cols)
        extra_group = "".join(f", {c}" for c in extra_cols)

        if has_reviews_table:
            sql = f"""
                SELECT h.id, h.owner_id, h.name, h.address, h.facilities,
                       h.rent_per_room, h.available_rooms, h.image_url{extra_select},
                       COALESCE(ROUND(AVG(r.rating), 1), 0) AS rating,
                       COUNT(r.id) AS rating_count
                FROM hostels h
                LEFT JOIN hostel_reviews r ON r.hostel_id = h.id
            """
        else:
            sql = f"""
                SELECT h.id, h.owner_id, h.name, h.address, h.facilities,
                       h.rent_per_room, h.available_rooms, h.image_url{extra_select},
                       0 AS rating,
                       0 AS rating_count
                FROM hostels h
            """

        conditions = []
        params = []

        if owner_id is not None:
            conditions.append("h.owner_id = %s")
            params.append(owner_id)

        if search and search.strip():
            like = f"%{search.strip()}%"
            search_clauses = [
                "h.name LIKE %s",
                "COALESCE(h.address, '') LIKE %s",
                "COALESCE(h.facilities, '') LIKE %s",
            ]
            params += [like, like, like]
            if has_gender_col:
                search_clauses.append("COALESCE(h.gender, '') LIKE %s")
                params.append(like)
            conditions.append("(" + " OR ".join(search_clauses) + ")")

        if conditions:
            sql += " WHERE " + " AND ".join(conditions)

        if has_reviews_table:
            sql += f"""
                GROUP BY h.id, h.owner_id, h.name, h.address, h.facilities,
                         h.rent_per_room, h.available_rooms, h.image_url{extra_group}
            """

        sql += " ORDER BY h.id DESC LIMIT %s OFFSET %s"
        params += [limit, offset]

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
        new_gender = (
            _clean_gender(payload.gender, default=_clean_gender(existing.get("gender")))
            if payload.gender is not None
            else _clean_gender(existing.get("gender"))
        )
        new_rent = payload.rent_per_room if payload.rent_per_room is not None else existing["rent_per_room"]
        new_avail_rooms = (
            payload.available_rooms if payload.available_rooms is not None else existing["available_rooms"]
        )
        existing_total_rooms = int(existing.get("total_rooms") or 0)
        new_total_rooms = max(
            payload.total_rooms if payload.total_rooms is not None else existing_total_rooms,
            new_avail_rooms,
        )
        existing_total_beds = int(existing.get("total_beds") or 0)
        new_total_beds = payload.total_beds if payload.total_beds is not None else existing_total_beds

        if new_rent <= 0:
            raise HTTPException(status_code=400, detail="Rent per room must be greater than 0.")
        if new_avail_rooms < 0 or new_total_rooms < 0 or new_total_beds < 0:
            raise HTTPException(status_code=400, detail="Room and bed counts cannot be negative.")
        if new_avail_rooms > new_total_rooms:
            raise HTTPException(
                status_code=400,
                detail="Available rooms must be less than or equal to total rooms.",
            )

        existing_images = _parse_images(existing.get("images"), existing.get("image_url"))
        if payload.images is not None or payload.image_urls is not None:
            combined_payload_imgs = (payload.images or []) + (payload.image_urls or [])
            new_images = _parse_images(combined_payload_imgs, payload.image_url)
        else:
            new_images = existing_images

        new_image_url = (
            payload.image_url.strip()
            if payload.image_url is not None and payload.image_url.strip()
            else (new_images[0] if new_images else existing.get("image_url"))
        )
        if new_image_url and new_image_url not in new_images:
            new_images = ([new_image_url] + new_images)[:MAX_HOSTEL_IMAGES]

        set_clauses = [
            "`name` = %s",
            "`address` = %s",
            "`facilities` = %s",
            "`rent_per_room` = %s",
            "`available_rooms` = %s",
            "`image_url` = %s",
        ]
        params = [
            new_name,
            new_address,
            new_facilities,
            new_rent,
            new_avail_rooms,
            new_image_url,
        ]

        if _has_column(cursor, "hostels", "images"):
            set_clauses.append("`images` = %s")
            params.append(json.dumps(new_images))
        if _has_column(cursor, "hostels", "total_rooms"):
            set_clauses.append("`total_rooms` = %s")
            params.append(new_total_rooms)
        if _has_column(cursor, "hostels", "total_beds"):
            set_clauses.append("`total_beds` = %s")
            params.append(new_total_beds)
        if _has_column(cursor, "hostels", "gender"):
            set_clauses.append("`gender` = %s")
            params.append(new_gender)

        params.append(hostel_id)
        cursor.execute(
            f"UPDATE hostels SET {', '.join(set_clauses)} WHERE id = %s",
            tuple(params),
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
                "gender": new_gender,
                "rent_per_room": new_rent,
                "available_rooms": new_avail_rooms,
                "total_rooms": new_total_rooms,
                "total_beds": new_total_beds,
                "image_url": new_image_url,
                "images": new_images,
                "image_urls": new_images,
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
async def upload_hostel_images(
    hostel_id: int,
    request: Request,
    files: List[UploadFile] = File(...),
    replace_existing: bool = Form(True),
):
    if not files:
        raise HTTPException(status_code=400, detail="No images provided.")

    limited_files = files[:MAX_HOSTEL_IMAGES]
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    uploaded_urls: List[str] = []
    base_url = str(request.base_url).rstrip("/")

    for file in limited_files:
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

    uploaded_urls = list(dict.fromkeys(uploaded_urls))[:MAX_HOSTEL_IMAGES]
    if not uploaded_urls:
        raise HTTPException(status_code=400, detail="Uploaded images are empty.")

    connection = None
    cursor = None
    try:
        connection = get_auth_connection()
        cursor = connection.cursor()
        cursor.execute("SELECT * FROM hostels WHERE id = %s", (hostel_id,))
        existing = cursor.fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Hostel not found.")

        if replace_existing:
            all_images = uploaded_urls
        else:
            old_images = _parse_images(existing.get("images"), existing.get("image_url"))
            all_images = list(dict.fromkeys(old_images + uploaded_urls))[:MAX_HOSTEL_IMAGES]

        primary_url = all_images[0]

        if _has_column(cursor, "hostels", "images"):
            cursor.execute(
                "UPDATE hostels SET image_url = %s, images = %s WHERE id = %s",
                (primary_url, json.dumps(all_images), hostel_id),
            )
        else:
            cursor.execute(
                "UPDATE hostels SET image_url = %s WHERE id = %s",
                (primary_url, hostel_id),
            )
        connection.commit()

        avail_rooms = int(existing.get("available_rooms") or 0)
        tot_rooms = max(int(existing.get("total_rooms") or 0), avail_rooms)
        tot_beds = int(existing.get("total_beds") or 0)

        return {
            "success": True,
            "message": "Hostel photos uploaded successfully!",
            "data": {
                "id": hostel_id,
                "owner_id": existing.get("owner_id"),
                "name": existing["name"],
                "address": existing.get("address"),
                "facilities": existing.get("facilities"),
                "gender": _clean_gender(existing.get("gender")),
                "rent_per_room": int(existing.get("rent_per_room") or 0),
                "available_rooms": avail_rooms,
                "total_rooms": tot_rooms,
                "total_beds": tot_beds,
                "image_url": primary_url,
                "image_urls": all_images,
                "images": all_images,
            },
        }
    except HTTPException:
        raise
    except Exception as e:
        if connection:
            connection.rollback()
        print(f"Image Upload Error: {e}")
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Image upload failed: {str(e)}")
    finally:
        if cursor:
            cursor.close()
        if connection:
            connection.close()


@router.delete("/hostels/{hostel_id}")
def delete_hostel(hostel_id: int):
    connection = None
    cursor = None
    try:
        connection = get_auth_connection()
        cursor = connection.cursor()

        cursor.execute("SELECT id, name FROM hostels WHERE id = %s", (hostel_id,))
        existing = cursor.fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Hostel not found.")

        hostel_name = existing["name"] if isinstance(existing, dict) else existing[1]

        if _table_exists(cursor, "booking_requests"):
            if _has_column(cursor, "booking_requests", "hostel_id"):
                cursor.execute("DELETE FROM booking_requests WHERE hostel_id = %s", (hostel_id,))
            if _has_column(cursor, "booking_requests", "hostel_name") and hostel_name:
                cursor.execute("DELETE FROM booking_requests WHERE hostel_name = %s", (hostel_name,))

        for table_name in ("bookings", "enrollments"):
            if _table_exists(cursor, table_name) and _has_column(cursor, table_name, "hostel_id"):
                cursor.execute(f"DELETE FROM `{table_name}` WHERE hostel_id = %s", (hostel_id,))

        for user_table in ("users", "students"):
            if _table_exists(cursor, user_table):
                for col_name in ("enrolled_hostel_id", "hostel_id", "current_hostel_id"):
                    if _has_column(cursor, user_table, col_name):
                        cursor.execute(
                            f"UPDATE `{user_table}` SET `{col_name}` = NULL WHERE `{col_name}` = %s",
                            (hostel_id,),
                        )

        if _table_exists(cursor, "hostel_reviews") and _has_column(cursor, "hostel_reviews", "hostel_id"):
            cursor.execute("DELETE FROM hostel_reviews WHERE hostel_id = %s", (hostel_id,))

        cursor.execute("DELETE FROM hostels WHERE id = %s", (hostel_id,))
        connection.commit()

        return {
            "success": True,
            "message": "Hostel and associated student enrollments removed successfully!",
            "deleted_hostel_id": hostel_id,
        }
    except HTTPException:
        raise
    except Exception as e:
        if connection:
            connection.rollback()
        print(f"Delete Hostel Error: {e}")
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Failed to delete hostel: {str(e)}")
    finally:
        if cursor:
            cursor.close()
        if connection:
            connection.close()