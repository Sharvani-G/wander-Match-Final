"""Resilient HTTP client adapter for the DeepFace microservice on port 8001 (docs/PANCHAMI.md §9.10)."""

from dataclasses import dataclass, field
import json
import os
from typing import Any, Dict, List, Optional

import httpx


DEFAULT_DEEPFACE_URL = os.getenv("DEEPFACE_SERVICE_URL", "http://127.0.0.1:8001")


@dataclass
class DeepFaceMatchResult:
    """Structured result from DeepFace photo matching (never contains raw embeddings)."""

    is_success: bool
    detected_faces_count: int = 0
    matched_count: int = 0
    unidentified_faces: bool = False
    tags: List[Dict[str, Any]] = field(default_factory=list)
    faces: List[Dict[str, Any]] = field(default_factory=list)
    folder: str = "All"
    error_code: Optional[str] = None
    error_detail: Optional[str] = None
    status_code: Optional[int] = None


class FaceRecognitionAdapter:
    """Streams multipart image files + trip-scoped candidate vectors to the DeepFace worker."""

    def __init__(
        self,
        base_url: str = DEFAULT_DEEPFACE_URL,
        timeout_seconds: float = 15.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds

    async def match_photo(
        self,
        *,
        file_path: str,
        filename: str,
        content_type: str,
        trip_id: str,
        candidate_embeddings: List[Dict[str, Any]],
    ) -> DeepFaceMatchResult:
        """Stream multipart binary bytes and candidate embeddings to POST /api/face/match-photo."""
        url = f"{self.base_url}/api/face/match-photo"
        data = {
            "trip_id": trip_id,
            "candidate_embeddings": json.dumps(candidate_embeddings or []),
        }
        try:
            # httpx 0.28.1 MultipartStream.__aiter__ reads file objects in 64 KB chunks
            # (FileField.CHUNK_SIZE = 65536) without buffering the full file in RAM.
            with open(file_path, "rb") as stream:
                async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
                    files = {"file": (filename, stream, content_type)}
                    resp = await client.post(url, files=files, data=data)
        except httpx.TimeoutException as exc:
            return DeepFaceMatchResult(
                is_success=False,
                error_code="ERR_WORKER_TIMEOUT",
                error_detail=f"DeepFace worker timed out: {type(exc).__name__}",
                status_code=504,
            )
        except httpx.RequestError as exc:
            return DeepFaceMatchResult(
                is_success=False,
                error_code="ERR_WORKER_UNAVAILABLE",
                error_detail=f"DeepFace worker unreachable: {type(exc).__name__}",
                status_code=503,
            )

        if resp.status_code != 200:
            return DeepFaceMatchResult(
                is_success=False,
                error_code="ERR_WORKER_HTTP",
                error_detail=f"DeepFace worker returned HTTP {resp.status_code}",
                status_code=resp.status_code,
            )

        try:
            payload = resp.json()
        except ValueError:
            return DeepFaceMatchResult(
                is_success=False,
                error_code="ERR_WORKER_BAD_RESPONSE",
                error_detail="DeepFace worker returned non-JSON payload",
                status_code=502,
            )

        raw_tags = payload.get("tags")
        if raw_tags is None:
            raw_tags = [
                m
                for m in (payload.get("matches") or [])
                if m.get("user_id") or m.get("usr_id")
            ]

        normalized_tags: List[Dict[str, Any]] = []
        for idx, item in enumerate(raw_tags):
            uid = item.get("user_id") or item.get("usr_id")
            if not uid or "confidence" not in item or item.get("confidence") is None:
                continue
            normalized_tags.append(
                {
                    "user_id": str(uid),
                    "confidence": float(item["confidence"]),
                    "face_index": item.get("face_index", idx),
                    "box": item.get("box") or item.get("facial_area"),
                }
            )

        detected_count = int(
            payload.get("detected_faces_count", len(payload.get("faces") or normalized_tags))
        )
        matched_count = int(payload.get("matched_count", len(normalized_tags)))
        unidentified = bool(
            payload.get(
                "unidentified_faces",
                detected_count > 0 and matched_count < detected_count,
            )
        )
        folder = payload.get("folder") or (
            "Scenery" if detected_count == 0 else "GroupPhotos"
        )

        return DeepFaceMatchResult(
            is_success=True,
            detected_faces_count=detected_count,
            matched_count=matched_count,
            unidentified_faces=unidentified,
            tags=normalized_tags,
            faces=list(payload.get("faces") or []),
            folder=folder,
            status_code=200,
        )
