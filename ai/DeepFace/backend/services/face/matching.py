import json
import math
import os
import tempfile
from typing import List, Dict, Any, Optional
import numpy as np

from .models import get_trip_face_profiles

CONFIDENCE_THRESHOLD = 0.90  # matches below this stay "Unknown"


def match_faces_in_photo(
    photo_bytes: bytes,
    trp_id: str,
    db,
) -> List[Dict[str, Any]]:
    """
    Detects faces in a photo, matches against ONLY registered members of this specific trip.
    NEVER matches against a global face database.
    Returns list of { usr_id, confidence, facial_area } for detected faces.
    Low-confidence matches (< CONFIDENCE_THRESHOLD) return usr_id=None (shown as Unknown).
    """
    from deepface import DeepFace

    # Get registered members of this trip only
    registered_members = get_trip_face_profiles(db, trp_id) if db is not None else []

    if not registered_members:
        return []  # no registered members → no matching possible

    with tempfile.NamedTemporaryFile(suffix='.jpg', delete=False) as tmp:
        tmp.write(photo_bytes)
        tmp_path = tmp.name

    results: List[Dict[str, Any]] = []
    try:
        # Extract representations (embeddings) for all faces detected in the photo
        try:
            face_reps = DeepFace.represent(
                img_path=tmp_path,
                model_name='ArcFace',
                enforce_detection=False,
            )
            print(f"[DeepFace] Detected {len(face_reps)} face(s) in photo.")
        except Exception as e:
            print(f"[DeepFace Error] {e}")
            face_reps = []

        for face_data in face_reps:
            best_match_usr_id: Optional[str] = None
            best_match_name: Optional[str] = None
            best_confidence = 0.0
            face_embedding = face_data.get("embedding", [])

            for member in registered_members:
                raw_emb_data = member.get("embedding_data")
                if not raw_emb_data:
                    continue

                stored_embeddings = json.loads(raw_emb_data) if isinstance(raw_emb_data, str) else raw_emb_data

                for stored_emb in stored_embeddings:
                    emb_vector = stored_emb.get("embedding", [])
                    similarity = _cosine_similarity(face_embedding, emb_vector)

                    if similarity > best_confidence:
                        best_confidence = similarity
                        best_match_usr_id = member.get("usr_id")
                        best_match_name = member.get("display_name")

            # In ArcFace, cosine similarity >= 0.45 indicates a verified match
            # Map into the 0.0 - 1.0 confidence scale (>= 0.45 maps to >= 0.90)
            if best_confidence >= 0.45:
                calibrated_conf = round(0.90 + 0.10 * ((min(1.0, best_confidence) - 0.45) / 0.55), 3)
            else:
                calibrated_conf = round(max(0.0, best_confidence * 2.0), 3)

            if calibrated_conf >= CONFIDENCE_THRESHOLD:
                results.append({
                    "usr_id": best_match_usr_id,
                    "display_name": best_match_name,
                    "confidence": calibrated_conf,
                    "facial_area": face_data.get("facial_area"),
                })
            else:
                results.append({
                    "usr_id": None,  # Unknown — never force-tag
                    "display_name": "Unknown",
                    "confidence": calibrated_conf,
                    "facial_area": face_data.get("facial_area"),
                })
    finally:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)

    return results


def _cosine_similarity(v1: list, v2: list) -> float:
    if not v1 or not v2:
        return 0.0
    a = np.array(v1)
    b = np.array(v2)
    denom = (np.linalg.norm(a) * np.linalg.norm(b))
    if denom == 0:
        return 0.0
    return float(np.dot(a, b) / denom)


def _is_compatible_model_version(model_version: Any) -> bool:
    """Verify candidate model_version is compatible with ArcFace when specified."""
    if model_version is None:
        return True
    normalized = str(model_version).strip().lower()
    if not normalized:
        return True
    return normalized.startswith("arcface")


def _coerce_valid_vector(raw_vec: Any, expected_dim: int) -> Optional[List[float]]:
    """Return a finite float vector matching expected_dim, or None if malformed."""
    if not isinstance(raw_vec, (list, tuple)) or len(raw_vec) != expected_dim or expected_dim == 0:
        return None
    coerced: List[float] = []
    for item in raw_vec:
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            return None
        val = float(item)
        if not math.isfinite(val):
            return None
        coerced.append(val)
    return coerced


def _extract_candidate_vectors(raw_emb_data: Any, expected_dim: int) -> List[List[float]]:
    """Parse candidate embedding_data into finite float vectors matching expected_dim."""
    if not raw_emb_data:
        return []
    try:
        parsed = json.loads(raw_emb_data) if isinstance(raw_emb_data, str) else raw_emb_data
    except (ValueError, TypeError):
        return []

    raw_candidates: List[Any] = []
    if isinstance(parsed, list):
        if parsed and not isinstance(parsed[0], dict):
            raw_candidates.append(parsed)
        else:
            for entry in parsed:
                if isinstance(entry, dict) and entry.get("embedding") is not None:
                    raw_candidates.append(entry["embedding"])
    elif isinstance(parsed, dict) and parsed.get("embedding") is not None:
        raw_candidates.append(parsed["embedding"])

    vectors: List[List[float]] = []
    for candidate_vec in raw_candidates:
        valid = _coerce_valid_vector(candidate_vec, expected_dim)
        if valid is not None:
            vectors.append(valid)
    return vectors


def match_photo_against_candidates(
    photo_bytes: bytes,
    candidate_embeddings: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """
    Detect all face instances in photo_bytes and match against provided candidate_embeddings.
    Assigns face_index and bounding box to each detected face; distinguishes 0-face Scenery
    from unknown human faces (unidentified_faces=True, folder='GroupPhotos').
    """
    from deepface import DeepFace

    if not photo_bytes:
        raise ValueError("Empty image payload")

    with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as tmp:
        tmp.write(photo_bytes)
        tmp_path = tmp.name

    try:
        try:
            extracted = DeepFace.extract_faces(
                img_path=tmp_path,
                detector_backend="opencv",
                enforce_detection=True,
            )
        except Exception:
            extracted = []

        if not extracted:
            return {
                "detected_faces_count": 0,
                "matched_count": 0,
                "unidentified_faces": False,
                "folder": "Scenery",
                "tags": [],
                "faces": [],
            }

        face_reps = DeepFace.represent(
            img_path=tmp_path,
            model_name="ArcFace",
            detector_backend="opencv",
            enforce_detection=False,
        )

        faces: List[Dict[str, Any]] = []
        tags: List[Dict[str, Any]] = []
        for face_index, face_data in enumerate(face_reps):
            face_embedding = face_data.get("embedding", [])
            facial_area = face_data.get("facial_area") or {}
            box = {
                "x": int(facial_area.get("x", 0)),
                "y": int(facial_area.get("y", 0)),
                "w": int(facial_area.get("w", 0)),
                "h": int(facial_area.get("h", 0)),
            }

            best_uid: Optional[str] = None
            best_sim = 0.0
            expected_dim = len(face_embedding) if isinstance(face_embedding, (list, tuple)) else 0
            for candidate in candidate_embeddings or []:
                uid = candidate.get("user_id") or candidate.get("usr_id")
                if not uid or not _is_compatible_model_version(candidate.get("model_version")):
                    continue
                for vec in _extract_candidate_vectors(candidate.get("embedding_data"), expected_dim):
                    sim = _cosine_similarity(face_embedding, vec)
                    if sim > best_sim:
                        best_sim = sim
                        best_uid = str(uid)

            if best_sim >= 0.45:
                calibrated_conf = round(0.90 + 0.10 * ((min(1.0, best_sim) - 0.45) / 0.55), 3)
            else:
                calibrated_conf = round(max(0.0, best_sim * 2.0), 3)

            matched_uid = best_uid if calibrated_conf >= CONFIDENCE_THRESHOLD else None
            face_entry = {
                "face_index": face_index,
                "user_id": matched_uid,
                "confidence": calibrated_conf,
                "box": box,
            }
            faces.append(face_entry)
            if matched_uid is not None:
                tags.append(face_entry)

        detected_count = len(faces)
        matched_count = len(tags)
        return {
            "detected_faces_count": detected_count,
            "matched_count": matched_count,
            "unidentified_faces": detected_count > 0 and matched_count < detected_count,
            "folder": "Scenery" if detected_count == 0 else "GroupPhotos",
            "tags": tags,
            "faces": faces,
        }
    finally:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
