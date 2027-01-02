import os
from contextlib import asynccontextmanager
import uvicorn
from pathlib import Path
from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from feedback import router as feedback_router
from fastapi.staticfiles import StaticFiles
from chat_e2e import router as chat_router

load_dotenv(Path(__file__).resolve().parent / "auth" / ".env")

from AIChat import router as ai_chat_router
from auth import router as auth_router
from booking import router as bookings_router
from database import (
    UPLOAD_DIR,
    setup_ai_chat_table,
    setup_auth_database,
    setup_booking_tables,
    setup_hostel_tables,
    setup_owner_tables,
)
from hostels import router as hostels_router
from owner_auth import admin_router, owner_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_auth_database()
    setup_hostel_tables()
    setup_owner_tables()
    setup_booking_tables()
    setup_ai_chat_table()

    yield


app = FastAPI(title="Authentication API", lifespan=lifespan)

os.makedirs(UPLOAD_DIR, exist_ok=True)
app.mount("/uploads", StaticFiles(directory=UPLOAD_DIR), name="uploads")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(RequestValidationError)
def validation_exception_handler(request: Request, exc: RequestValidationError):
    errors = exc.errors()
    if errors:
        msg = errors[0].get("msg", "Invalid input")
        return JSONResponse(status_code=400, content={"detail": msg.replace("Value error, ", "")})
    return JSONResponse(status_code=400, content={"detail": "Validation Error"})


app.include_router(auth_router)
app.include_router(hostels_router)
app.include_router(owner_router, prefix="/owner")
app.include_router(admin_router, prefix="/admin")
app.include_router(bookings_router)
app.include_router(ai_chat_router)
app.include_router(feedback_router)
app.include_router(chat_router)
if __name__ == "__main__":
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)