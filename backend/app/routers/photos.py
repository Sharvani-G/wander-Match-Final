import asyncio
import os
from pathlib import Path
import uuid
import logging
import warnings
from datetime import datetime, timezone
from typing import Optional, List, Dict, Any, Union

from fastapi import APIRouter, UploadFile, File, Form, Depends, HTTPException, Request, status
from PIL import Image, UnidentifiedImageError
from sqlalchemy.orm import Session

from ..database import get_db
from ..dependencies import (
    get_face_recognition_adapter,
    get_photo_service,
    verify_trip_member,
)
from ..errors import RFC7807ValidationRoute, domain_error_to_problem_response, problem_detail_response
from ..models.provided import Trip, TripMember, User
from ..models.additive import Photo, PhotoPerson
from ..services.clerk_auth import get_current_user

logger = logging.getLogger("wandermatch.photos")

router = APIRouter(prefix="/api", tags=["photos & memories"], route_class=RFC7807ValidationRoute)

# Directory for static photo uploads
UPLOAD_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "static", "uploads"))
os.makedirs(UPLOAD_DIR, exist_ok=True)

ALLOWED_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
ALLOWED_IMAGE_CONTENT_TYPES = {"image/jpeg", "image/jpg", "image/png", "image/webp"}
EXTENSION_TO_PIL_FORMAT = {
    ".jpg": "JPEG",
    ".jpeg": "JPEG",
    ".png": "PNG",
    ".webp": "WEBP",
}
MIME_TO_PIL_FORMAT = {
    "image/jpeg": "JPEG",
    "image/jpg": "JPEG",
    "image/png": "PNG",
    "image/webp": "WEBP",
}
PIL_FORMAT_TO_MIME = {
    "JPEG": "image/jpeg",
    "PNG": "image/png",
    "WEBP": "image/webp",
}
CHUNK_SIZE = 64 * 1024
DEFAULT_MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MB
DEFAULT_MAX_IMAGE_PIXELS = 25_000_000  # 25 MP safe decode cap


def _get_max_upload_bytes() -> int:
    try:
        return max(1, int(os.getenv("MAX_PHOTO_UPLOAD_BYTES", str(DEFAULT_MAX_UPLOAD_BYTES))))
    except ValueError:
        return DEFAULT_MAX_UPLOAD_BYTES


def _get_max_image_pixels() -> int:
    try:
        return max(1, int(os.getenv("MAX_IMAGE_PIXELS", str(DEFAULT_MAX_IMAGE_PIXELS))))
    except ValueError:
        return DEFAULT_MAX_IMAGE_PIXELS


class _UploadValidationError(Exception):
    """Structured upload validation failure mapped to RFC 7807."""

    def __init__(self, status_code: int, code: str, error_type: str, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.code = code
        self.error_type = error_type
        self.detail = detail


def generate_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


def _safe_cleanup_file(file_path: Optional[str]) -> None:
    """Remove a temporary or partially uploaded file without raising."""
    if not file_path:
        return
    try:
        if os.path.exists(file_path):
            os.unlink(file_path)
    except OSError:
        logger.warning("Failed to clean up upload file %s", file_path)


def normalize_photo_tag_record(record: Union[PhotoPerson, Dict[str, Any]]) -> Dict[str, Any]:
    """Normalize PhotoPerson ORM rows and FakePhotoService dicts into a single DTO shape."""
    if isinstance(record, dict):
        tag_id = record.get("pp_id") or record.get("tagId") or record.get("tag_id")
        photo_id = record.get("photo_id") or record.get("photoId")
        if not tag_id or not photo_id:
            raise ValueError(
                f"ERR_INVALID_TAG_RECORD: Missing required identity (pp_id/tagId or photo_id) in {record}"
            )
        return {
            "tagId": str(tag_id),
            "photoId": str(photo_id),
            "userId": record.get("user_id") or record.get("userId"),
            "confidence": float(record.get("confidence", 0.0)),
            "box": record.get("box") or record.get("bounding_box"),
        }

    pp_id = getattr(record, "pp_id", None)
    if not pp_id:
        raise ValueError(f"ERR_INVALID_ORM_TAG: PhotoPerson record missing primary key pp_id: {record}")
    return {
        "tagId": str(pp_id),
        "photoId": str(record.photo_id),
        "userId": str(record.user_id),
        "confidence": float(record.confidence) if record.confidence is not None else 0.0,
        "box": None,
    }


def _matches_magic_bytes(header: bytes, expected_format: str) -> bool:
    """Verify leading image file signature bytes match expected_format."""
    if expected_format == "JPEG":
        return len(header) >= 3 and header[:3] == b"\xff\xd8\xff"
    if expected_format == "PNG":
        return len(header) >= 8 and header[:8] == b"\x89PNG\r\n\x1a\n"
    if expected_format == "WEBP":
        return len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WEBP"
    return False


def _verify_decoded_image(file_path: str, expected_format: str) -> None:
    """Decode the full image via Pillow with strict pixel-limit & decompression-bomb guards."""
    max_pixels = _get_max_image_pixels()
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        with Image.open(file_path) as img:
            detected_format = (img.format or "").upper()
            if detected_format != expected_format:
                raise ValueError(
                    f"Detected image format '{detected_format}' does not match expected '{expected_format}'."
                )
            width, height = img.size
            if width * height > max_pixels:
                raise Image.DecompressionBombError(
                    f"Image dimensions ({width}x{height} = {width * height} pixels) exceed safe limit of {max_pixels}."
                )
            img.load()


async def _validate_and_stream_upload(
    upload_file: Optional[UploadFile],
    target_dir: str,
    photo_id: str,
) -> tuple[str, str, str]:
    """Validate upload metadata, stream chunks to disk, and decode-verify image content."""
    if upload_file is None or not getattr(upload_file, "filename", None):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing required multipart image file ('file' or 'photo').",
        )

    safe_basename = os.path.basename(upload_file.filename.replace("\\", "/")).strip()
    if not safe_basename:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded file must have a valid filename.",
        )

    ext = Path(safe_basename).suffix.lower()
    content_type = (getattr(upload_file, "content_type", None) or "").lower().strip()
    if ext not in ALLOWED_IMAGE_EXTENSIONS or (
        content_type and content_type not in ALLOWED_IMAGE_CONTENT_TYPES
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Unsupported image format. Allowed types: jpg, jpeg, png, webp.",
        )

    expected_format = EXTENSION_TO_PIL_FORMAT[ext]
    if content_type and MIME_TO_PIL_FORMAT.get(content_type) != expected_format:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded Content-Type does not match image file extension.",
        )

    os.makedirs(target_dir, exist_ok=True)
    abs_target_dir = os.path.abspath(target_dir)
    saved_filename = f"{photo_id}{ext}"
    file_path = os.path.abspath(os.path.join(abs_target_dir, saved_filename))
    if os.path.commonpath([abs_target_dir, file_path]) != abs_target_dir:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid target storage path.",
        )

    max_bytes = _get_max_upload_bytes()
    total_bytes = 0
    first_chunk_checked = False
    try:
        with open(file_path, "wb") as out:
            while True:
                chunk = await upload_file.read(CHUNK_SIZE)
                if not chunk:
                    break
                if not first_chunk_checked:
                    first_chunk_checked = True
                    if not _matches_magic_bytes(chunk, expected_format):
                        out.close()
                        _safe_cleanup_file(file_path)
                        raise HTTPException(
                            status_code=status.HTTP_400_BAD_REQUEST,
                            detail="Invalid image file signature for declared image format.",
                        )
                total_bytes += len(chunk)
                if total_bytes > max_bytes:
                    out.close()
                    _safe_cleanup_file(file_path)
                    raise HTTPException(
                        status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                        detail=f"Uploaded image exceeds maximum allowed size of {max_bytes} bytes.",
                    )
                out.write(chunk)
    except HTTPException:
        raise
    except Exception as exc:
        _safe_cleanup_file(file_path)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Failed to read uploaded image stream: {type(exc).__name__}",
        ) from exc

    if total_bytes == 0:
        _safe_cleanup_file(file_path)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded image file is empty.",
        )

    try:
        await asyncio.to_thread(_verify_decoded_image, file_path, expected_format)
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        _safe_cleanup_file(file_path)
        raise _UploadValidationError(
            status_code=status.HTTP_400_BAD_REQUEST,
            code="ERR_IMAGE_DECOMPRESSION_BOMB",
            error_type="image-decompression-bomb",
            detail=f"Image exceeds safe pixel decompression limits: {exc}",
        ) from exc
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        _safe_cleanup_file(file_path)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Corrupted or invalid {expected_format} image content.",
        ) from exc

    effective_ct = PIL_FORMAT_TO_MIME[expected_format]
    return file_path, f"/static/uploads/{saved_filename}", effective_ct


@router.post("/photos")
async def upload_photo(
    request: Request,
    file: Optional[UploadFile] = File(None),
    photo: Optional[UploadFile] = File(None),
    trp_id: Optional[str] = Form(None),
    trpId: Optional[str] = Form(None),
    uploader_id: Optional[str] = Form(None),
    uploaderId: Optional[str] = Form(None),
    caption: Optional[str] = Form(""),
    title: Optional[str] = Form("Trip Memory"),
    folder: Optional[str] = Form("All"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    photo_service: Any = Depends(get_photo_service),
    face_adapter: Any = Depends(get_face_recognition_adapter),
):
    """
    Trip Photo Upload, Orchestration & DeepFace Tagging:
    1. Verifies trip membership and validates/streams multipart binary to disk.
    2. Persists initial 'pending' Photo record via PhotoPersistenceService.
    3. Fetches trip-scoped active member embeddings (never exposed to clients).
    4. Streams multipart binary + candidates to DeepFace worker via FaceRecognitionAdapter.
    5. Persists final 'processed' or 'failed' status & tags atomically via PhotoPersistenceService.
    """
    trip_id = (trp_id or trpId or "").strip()
    if not trip_id:
        return problem_detail_response(
            error_type="missing-trip-id",
            title="Validation Error",
            status=400,
            detail="Missing required trip ID (trp_id or trpId).",
            instance=request.url.path,
            code="ERR_MISSING_TRIP_ID",
        )

    user_id = current_user.user_id
    verify_trip_member(db, trip_id, user_id)

    pho_id = generate_id("pho")
    upload_file = file or photo
    try:
        file_path, photo_url, content_type = await _validate_and_stream_upload(
            upload_file, UPLOAD_DIR, pho_id
        )
    except _UploadValidationError as exc:
        return problem_detail_response(
            error_type=exc.error_type,
            title="Validation Error",
            status=exc.status_code,
            detail=exc.detail,
            instance=request.url.path,
            code=exc.code,
        )

    # Fetch candidate embeddings BEFORE committing the Photo row so failures clean up disk safely.
    try:
        candidate_embeddings = photo_service.get_candidate_member_embeddings(
            db=db,
            trip_id=trip_id,
            requesting_user_id=user_id,
        )
        photo_record = photo_service.save_uploaded_photo_record(
            db=db,
            photo_id=pho_id,
            trip_id=trip_id,
            uploader_id=user_id,
            photo_url=photo_url,
            initial_status="pending",
        )
    except Exception:
        _safe_cleanup_file(file_path)
        raise

    # Photo row is now committed: never delete file_path on post-commit failures.
    match_result = await face_adapter.match_photo(
        file_path=file_path,
        filename=os.path.basename(file_path),
        content_type=content_type,
        trip_id=trip_id,
        candidate_embeddings=candidate_embeddings,
    )

    storage_status = "processed" if match_result.is_success else "failed"
    tags_input = (
        [
            {"user_id": t["user_id"], "confidence": t["confidence"]}
            for t in match_result.tags
        ]
        if match_result.is_success
        else []
    )

    if storage_status == "processed":
        try:
            persisted_tags = photo_service.save_photo_tags_records(
                db=db,
                photo_id=pho_id,
                face_matches=tags_input,
                final_status="processed",
            )
        except Exception as processed_exc:
            logger.error(
                "Processed tag persistence failed for photo '%s': %s",
                pho_id,
                type(processed_exc).__name__,
            )
            try:
                photo_service.save_photo_tags_records(
                    db=db,
                    photo_id=pho_id,
                    face_matches=[],
                    final_status="failed",
                )
            except Exception as failed_exc:
                logger.error(
                    "Fallback failed-status persistence also failed for photo '%s': %s",
                    pho_id,
                    type(failed_exc).__name__,
                )
                return problem_detail_response(
                    error_type="photo-persistence-inconsistency",
                    title="Internal Server Error",
                    status=500,
                    detail=(
                        f"Processed tag persistence failed ({type(processed_exc).__name__}: {processed_exc}) "
                        f"and fallback failed-status persistence also failed "
                        f"({type(failed_exc).__name__}: {failed_exc}). Photo '{pho_id}' remains pending."
                    ),
                    instance=request.url.path,
                    code="ERR_PHOTO_TAG_AND_FAILED_STATUS_PERSISTENCE",
                )

            mapped = domain_error_to_problem_response(request, processed_exc)
            if mapped is not None:
                return mapped
            return problem_detail_response(
                error_type="photo-tag-persistence-failed",
                title="Internal Server Error",
                status=500,
                detail=f"Processed tag persistence failed ({type(processed_exc).__name__}); photo '{pho_id}' marked failed.",
                instance=request.url.path,
                code="ERR_PHOTO_TAG_PERSISTENCE_FAILED",
            )
    else:
        try:
            persisted_tags = photo_service.save_photo_tags_records(
                db=db,
                photo_id=pho_id,
                face_matches=[],
                final_status="failed",
            )
        except Exception as failed_exc:
            logger.error(
                "Failed-status persistence failed for photo '%s': %s",
                pho_id,
                type(failed_exc).__name__,
            )
            return problem_detail_response(
                error_type="photo-failed-status-persistence-error",
                title="Internal Server Error",
                status=500,
                detail=(
                    f"DeepFace processing failed ({match_result.error_code or 'ERR_WORKER'}) "
                    f"and persisting 'failed' status also failed ({type(failed_exc).__name__}: {failed_exc})."
                ),
                instance=request.url.path,
                code="ERR_PHOTO_FAILED_STATUS_PERSISTENCE",
            )

    runtime_boxes = {
        str(t["user_id"]): t.get("box")
        for t in (match_result.tags or [])
        if t.get("user_id")
    }
    normalized_tags: List[Dict[str, Any]] = []
    for raw_tag in persisted_tags:
        dto = normalize_photo_tag_record(raw_tag)
        if dto.get("box") is None and dto.get("userId") in runtime_boxes:
            dto["box"] = runtime_boxes[dto["userId"]]
        normalized_tags.append(dto)

    wire_status = "completed" if storage_status == "processed" else "failed"
    created_at_iso = datetime.now(timezone.utc).isoformat()

    return {
        "status": "uploaded",
        "phoId": pho_id,
        "photoId": pho_id,
        "photo_id": pho_id,
        "trpId": photo_record.get("trip_id", trip_id),
        "tripId": photo_record.get("trip_id", trip_id),
        "trip_id": photo_record.get("trip_id", trip_id),
        "uploaderId": photo_record.get("uploader_id", user_id),
        "uploader_id": photo_record.get("uploader_id", user_id),
        "photoUrl": photo_record.get("photo_url", photo_url),
        "photo_url": photo_record.get("photo_url", photo_url),
        "caption": caption or title or "Trip Memory",
        "processingStatus": wire_status,
        "processing_status": wire_status,
        "facesDetected": match_result.detected_faces_count,
        "matchedCount": match_result.matched_count,
        "unidentifiedFaces": match_result.unidentified_faces,
        "folder": match_result.folder if match_result.is_success else (folder or "All"),
        "taggedMembers": normalized_tags,
        "tagged_members": normalized_tags,
        "createdAt": created_at_iso,
        "created_at": created_at_iso,
    }


@router.get("/photos/{trp_id}")
def get_trip_photos(
    trp_id: str,
    folder: Optional[str] = None,
    taggedUserId: Optional[str] = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Retrieve all photos for a trip directly from Neon PostgreSQL."""
    trip = verify_trip_member(db, trp_id, current_user.user_id)

    query = db.query(Photo).filter(Photo.trip_id == trp_id).order_by(Photo.created_at.desc())
    photos = query.all()

    results = []
    for p in photos:
        uploader = db.query(User).filter(User.user_id == p.uploader_id).first()
        tagged = db.query(PhotoPerson).filter(PhotoPerson.photo_id == p.photo_id).all()
        tagged_users = []
        for t in tagged:
            u = db.query(User).filter(User.user_id == t.user_id).first()
            tagged_users.append({
                "user_id": t.user_id,
                "name": u.full_name if (u and hasattr(u, "full_name")) else t.user_id,
                "confidence": float(t.confidence) if t.confidence is not None else 0.95
            })

        if taggedUserId and not any(t["user_id"] == taggedUserId for t in tagged_users):
            continue

        results.append({
            "photo_id": p.photo_id,
            "trip_id": p.trip_id,
            "photo_url": p.photo_url,
            "processing_status": getattr(p, "processing_status", "completed"),
            "uploader_id": p.uploader_id,
            "uploader_name": uploader.full_name if (uploader and hasattr(uploader, "full_name")) else "Traveler",
            "created_at": p.created_at.isoformat(),
            "tagged_users": tagged_users,
        })

    return results


@router.get("/photos/memories/{trp_id}")
def get_memories_boards(
    trp_id: str,
    usrId: Optional[str] = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Retrieve categorized Memories boards for a trip."""
    trip = verify_trip_member(db, trp_id, current_user.user_id)

    photos = db.query(Photo).filter(Photo.trip_id == trp_id).order_by(Photo.created_at.desc()).all()

    all_board = []
    my_board = []
    folders: Dict[str, List[Any]] = {"GroupPhotos": [], "Scenery": []}

    for p in photos:
        tagged = db.query(PhotoPerson).filter(PhotoPerson.photo_id == p.photo_id).all()
        tagged_uids = [t.user_id for t in tagged]

        photo_item = {
            "photo_id": p.photo_id,
            "photo_url": p.photo_url,
            "processing_status": getattr(p, "processing_status", "completed"),
            "uploader_id": p.uploader_id,
            "created_at": p.created_at.isoformat(),
            "tagged_user_ids": tagged_uids,
        }
        all_board.append(photo_item)

        if usrId and (p.uploader_id == usrId or usrId in tagged_uids):
            my_board.append(photo_item)

        if len(tagged_uids) >= 2:
            folders["GroupPhotos"].append(photo_item)
        elif len(tagged_uids) == 0:
            folders["Scenery"].append(photo_item)

    return {
        "trpId": trp_id,
        "boards": {
            "all": all_board,
            "my": my_board,
            "folders": folders,
        }
    }
