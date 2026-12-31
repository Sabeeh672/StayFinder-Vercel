import os
import pymysql

DB_HOST = os.getenv("DB_HOST", "localhost")
DB_USER = os.getenv("DB_USER", "root")
DB_PASSWORD = os.getenv("DB_PASSWORD", "root")
DB_NAME = os.getenv("DB_NAME", "auth_database")
DB_PORT = int(os.getenv("DB_PORT", "3306"))

UPLOAD_DIR = os.getenv("UPLOAD_DIR", "uploads")


def get_auth_connection():
    return pymysql.connect(
        host=DB_HOST,
        port=DB_PORT,
        user=DB_USER,
        password=DB_PASSWORD,
        database=DB_NAME,
        cursorclass=pymysql.cursors.DictCursor,
        connect_timeout=10,
        autocommit=True,
        ssl={"ca": os.environ["DB_SSL_CA"]} if os.getenv("DB_SSL_CA") else None,
    )


def setup_auth_database():
    conn = None
    try:
        conn = get_auth_connection()
        with conn.cursor() as cursor:
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    id INT AUTO_INCREMENT PRIMARY KEY,
                    name VARCHAR(100),
                    email VARCHAR(100) UNIQUE,
                    phone VARCHAR(20) NULL,
                    password VARCHAR(100),
                    otp_code VARCHAR(10) NULL,
                    otp_expires_at DATETIME NULL,
                    is_active BOOLEAN DEFAULT FALSE,
                    device_id VARCHAR(255) NULL,
                    device_name VARCHAR(150) NULL
                )
            """)
            for sql in [
                "ALTER TABLE users ADD COLUMN otp_expires_at DATETIME NULL",
                "ALTER TABLE users ADD COLUMN phone VARCHAR(20) NULL AFTER email",
                "ALTER TABLE users ADD COLUMN device_id VARCHAR(255) NULL",
                "ALTER TABLE users ADD COLUMN device_name VARCHAR(150) NULL",
                "SELECT id, email, device_id, device_name FROM users WHERE device_id IS NOT NULL;"
            ]:
                try:
                    cursor.execute(sql)
                except pymysql.err.OperationalError:
                    pass
        conn.commit()
        print("[Auth DB]: Users Table Initialized Successfully!")
    except Exception as e:
        if conn:
            conn.rollback()
        print(f"[Auth DB Setup Error]: {e}")
    finally:
        if conn:
            conn.close()


def setup_hostel_tables():
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    conn = None
    try:
        conn = get_auth_connection()
        with conn.cursor() as cursor:
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS hostels (
                    id INT AUTO_INCREMENT PRIMARY KEY,
                    owner_id INT NULL,
                    name VARCHAR(150) NOT NULL,
                    address VARCHAR(255) NULL,
                    image_url VARCHAR(500) NULL,
                    images JSON NULL,
                    facilities VARCHAR(255) NULL,
                    rent_per_room INT NOT NULL DEFAULT 0,
                    available_rooms INT NOT NULL DEFAULT 0,
                    total_rooms INT NOT NULL DEFAULT 0,
                    total_beds INT NOT NULL DEFAULT 0,
                    gender VARCHAR(20) NULL DEFAULT 'Not Specified',
                    INDEX idx_hostel_owner (owner_id)
                )
            """)
            alter_statements = [
                "ALTER TABLE hostels ADD COLUMN owner_id INT NULL AFTER id",
                "ALTER TABLE hostels ADD COLUMN images JSON NULL AFTER image_url",
                "ALTER TABLE hostels ADD COLUMN facilities VARCHAR(255) NULL AFTER address",
                "ALTER TABLE hostels ADD COLUMN available_rooms INT NOT NULL DEFAULT 0 AFTER rent_per_room",
                "ALTER TABLE hostels ADD COLUMN total_rooms INT NOT NULL DEFAULT 0 AFTER available_rooms",
                "ALTER TABLE hostels ADD COLUMN total_beds INT NOT NULL DEFAULT 0 AFTER total_rooms",
                "ALTER TABLE hostels ADD COLUMN gender VARCHAR(20) NULL DEFAULT 'Not Specified' AFTER total_beds",
            ]
            for sql in alter_statements:
                try:
                    cursor.execute(sql)
                except pymysql.err.OperationalError:
                    pass

            cursor.execute("""
                CREATE TABLE IF NOT EXISTS hostel_reviews (
                    id INT AUTO_INCREMENT PRIMARY KEY,
                    hostel_id INT NOT NULL,
                    user_email VARCHAR(100) NOT NULL,
                    rating TINYINT NOT NULL,
                    comment VARCHAR(500) NULL,
                    INDEX idx_hostel (hostel_id)
                )
            """)
        conn.commit()
        print("[Hostel DB]: Tables Initialized Successfully!")
    except Exception as e:
        if conn:
            conn.rollback()
        print(f"[Hostel DB Setup Error]: {e}")
    finally:
        if conn:
            conn.close()


def setup_owner_tables():
    conn = None
    try:
        conn = get_auth_connection()
        with conn.cursor() as cursor:
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS owners (
                    id INT AUTO_INCREMENT PRIMARY KEY,
                    name VARCHAR(100) NOT NULL,
                    email VARCHAR(150) NOT NULL UNIQUE,
                    phone VARCHAR(20) NOT NULL,
                    password VARCHAR(255) NOT NULL,
                    status ENUM('pending','approved','rejected') NOT NULL DEFAULT 'pending',
                    reject_reason VARCHAR(255) NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    reviewed_at DATETIME NULL
                )
            """)
            try:
                cursor.execute("ALTER TABLE owners ADD COLUMN phone VARCHAR(20) NOT NULL AFTER email")
            except pymysql.err.OperationalError:
                pass

            cursor.execute("""
                CREATE TABLE IF NOT EXISTS owner_history (
                    id INT AUTO_INCREMENT PRIMARY KEY,
                    owner_id INT NOT NULL,
                    action VARCHAR(50) NOT NULL,
                    note VARCHAR(255) NULL,
                    performed_by VARCHAR(120) NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    INDEX idx_owner_hist (owner_id)
                )
            """)
        conn.commit()
        print("[Owner DB]: Owners & History Tables Initialized Successfully!")
    except Exception as e:
        if conn:
            conn.rollback()
        print(f"[Owner DB Setup Error]: {e}")
    finally:
        if conn:
            conn.close()


def setup_booking_tables():
    conn = None
    try:
        conn = get_auth_connection()
        with conn.cursor() as cursor:
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS booking_requests (
                    id INT AUTO_INCREMENT PRIMARY KEY,
                    request_code VARCHAR(40) NOT NULL UNIQUE,
                    hostel_id INT NOT NULL,
                    owner_id INT NULL,
                    hostel_name VARCHAR(150) NOT NULL,
                    hostel_address VARCHAR(255) NULL,
                    room_info VARCHAR(120) NOT NULL,
                    requested_on VARCHAR(40) NOT NULL,
                    stay_period VARCHAR(80) NOT NULL,
                    monthly_rent_pkr INT NOT NULL DEFAULT 0,
                    security_deposit_pkr INT NOT NULL DEFAULT 0,
                    status VARCHAR(32) NOT NULL DEFAULT 'PENDING',
                    status_note VARCHAR(255) NOT NULL DEFAULT 'Waiting for warden / admin verification',
                    rent_status VARCHAR(30) NOT NULL DEFAULT 'Pending',
                    owner_contact VARCHAR(40) NULL,
                    student_name VARCHAR(120) NOT NULL,
                    student_email VARCHAR(150) NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    INDEX idx_booking_hostel (hostel_id),
                    INDEX idx_booking_owner (owner_id),
                    INDEX idx_booking_student (student_email)
                )
            """)
            try:
                cursor.execute("ALTER TABLE booking_requests MODIFY COLUMN status VARCHAR(32) NOT NULL DEFAULT 'PENDING'")
            except pymysql.err.OperationalError:
                pass
        conn.commit()
        print("[Booking DB]: Booking Requests Table Initialized Successfully!")
    except Exception as e:
        if conn:
            conn.rollback()
        print(f"[Booking DB Setup Error]: {e}")
    finally:
        if conn:
            conn.close()


def setup_ai_chat_table():
    conn = None
    try:
        conn = get_auth_connection()
        with conn.cursor() as cursor:
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS ai_chat_history (
                    id INT AUTO_INCREMENT PRIMARY KEY,
                    user_email VARCHAR(150) NOT NULL,
                    hostel_id INT NULL,
                    role ENUM('user', 'model') NOT NULL,
                    message TEXT NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    INDEX idx_ai_chat_user (user_email),
                    INDEX idx_ai_chat_user_hostel (user_email, hostel_id)
                )
            """)
        conn.commit()
        print("[AI Chat DB]: ai_chat_history Table Initialized Successfully!")
    except Exception as e:
        if conn:
            conn.rollback()
        print(f"[AI Chat DB Setup Error]: {e}")
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

