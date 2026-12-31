from database import get_auth_connection, setup_auth_database

setup_auth_database()

conn = get_auth_connection()
with conn.cursor() as cursor:
    cursor.execute("UPDATE users SET device_id = NULL, device_name = NULL")
conn.commit()
conn.close()
print("DONE: Columns ready aur saare device locks clear ho gaye!")