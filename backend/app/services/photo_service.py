"""
Sharvani Photo Persistence Domain Service.
Implements authorized photo record creation, active-member candidate embedding retrieval,
and PhotoPerson face-tag persistence using the actual mapped schema.
Enforces caller authorization on vector retrieval, strict confidence validation (no invented defaults),
strict photo-trip membership validation, atomic rollback on invalid matches,
and idempotent tag preservation (retaining stable pp_id across identical deliveries).
Biometric vectors remain server-internal; never sent to clients.
"""
from typing import Dict, Any, List, Optional
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import math
import uuid
from sqlalchemy.orm import Session
from backend.app.models.provided import Trip, TripMember
from backend.app.models.additive import Photo, PhotoPerson, FaceProfile
from backend.app.services.contracts import (
    EntityNotFoundError,
    UnauthorizedDomainActionError,
    InvalidStateTransitionError,
    MalformedPayloadError
)

ALLOWED_INITIAL_PHOTO_STATUSES = {"pending"}
ALLOWED_FINAL_PHOTO_STATUSES = {"processed", "failed"}

class PhotoPersistenceService:
    def get_candidate_member_embeddings(
        self,
        db: Session,
        trip_id: str,
        requesting_user_id: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """
        Retrieves candidate enrolled travelers with their ArcFace embeddings for face matching.
        Strictly scoped to active members of trip_id.
        Requires requesting_user_id to be an active member of the trip.
        """
        if not trip_id:
            raise EntityNotFoundError("Trip ID must not be empty")

        if not requesting_user_id:
            raise UnauthorizedDomainActionError("Requesting user context is required to access trip biometric candidates")

        # Verify requesting user is an active member
        member = db.query(TripMember).filter(
            TripMember.trip_id == trip_id,
            TripMember.user_id == requesting_user_id,
            TripMember.status == "active"
        ).first()
        if not member:
            raise UnauthorizedDomainActionError(
                f"User '{requesting_user_id}' is not an active member of trip '{trip_id}'"
            )

        active_members = db.query(TripMember.user_id).filter(
            TripMember.trip_id == trip_id,
            TripMember.status == "active"
        ).all()
        active_uids = [m[0] for m in active_members]

        if not active_uids:
            return []

        profiles = db.query(FaceProfile).filter(
            FaceProfile.user_id.in_(active_uids)
        ).all()

        return [
            {
                "user_id": p.user_id,
                "embedding_data": p.embedding_data,
                "model_version": p.model_version
            }
            for p in profiles
        ]

    def save_uploaded_photo_record(
        self,
        db: Session,
        photo_id: str,
        trip_id: str,
        uploader_id: str,
        photo_url: str,
        initial_status: str = "pending"
    ) -> Dict[str, Any]:
        """
        Creates a Photo record in initial status (default 'pending').
        Enforces:
        1. trip exists
        2. uploader_id is active trip member
        3. initial_status is allowed
        """
        if initial_status not in ALLOWED_INITIAL_PHOTO_STATUSES:
            raise MalformedPayloadError(f"Invalid initial photo status: '{initial_status}'")

        try:
            trip = db.query(Trip).filter(Trip.trip_id == trip_id).first()
            if not trip:
                raise EntityNotFoundError(f"Trip '{trip_id}' not found")

            member = db.query(TripMember).filter(
                TripMember.trip_id == trip_id,
                TripMember.user_id == uploader_id,
                TripMember.status == "active"
            ).first()
            if not member:
                raise UnauthorizedDomainActionError(f"Uploader '{uploader_id}' is not an active member of trip '{trip_id}'")

            photo = Photo(
                photo_id=photo_id,
                trip_id=trip_id,
                uploader_id=uploader_id,
                photo_url=photo_url,
                processing_status=initial_status,
                created_at=datetime.now(timezone.utc)
            )
            db.add(photo)
            db.commit()

            return {
                "photo_id": photo.photo_id,
                "trip_id": photo.trip_id,
                "uploader_id": photo.uploader_id,
                "photo_url": photo.photo_url,
                "processing_status": photo.processing_status
            }
        except Exception:
            db.rollback()
            raise

    def save_photo_tags_records(
        self,
        db: Session,
        photo_id: str,
        face_matches: List[Dict[str, Any]],
        final_status: str = "processed"
    ) -> List[Dict[str, Any]]:
        """
        Updates photo processing_status ('processed' on success, 'failed' on worker error)
        and persists PhotoPerson associations under row lock, preserving stable pp_id across retries.
        Enforces:
        1. Photo exists and is locked with with_for_update() to serialize concurrent completions
        2. final_status in ('processed', 'failed')
        3. Stale failure callbacks on already 'processed' photos are rejected (never erases tags)
        4. Identical retry on 'processed' photo returns stable pp_ids without rewriting confidence or recreating tags
        5. Changed confidence or user associations on already 'processed' photo are rejected with InvalidStateTransitionError
        6. Explicit reprocessing from terminal state is unsupported (rejects conflicting completions)
        7. Every match has an explicit, numeric, finite, non-boolean confidence in [0.0, 1.0] (no invented 0.950 default)
        8. Matched users must be active members of the photo's trip
        9. Repeated matches for the same user in a single payload are normalized/deduplicated to highest confidence
        10. Atomic validation: rolls back completely on any invalid match
        11. Owns its transaction: completes/commits transaction and releases locks on all exit paths (success or no-op)
        """
        if final_status not in ALLOWED_FINAL_PHOTO_STATUSES:
            raise MalformedPayloadError(f"Invalid final photo status '{final_status}'")

        try:
            # 1. Row lock on Photo to serialize competing deliveries
            photo = db.query(Photo).filter(Photo.photo_id == photo_id).with_for_update().first()
            if not photo:
                raise EntityNotFoundError(f"Photo '{photo_id}' not found")

            # 2. Check terminal state & lifecycle ordering
            if photo.processing_status == "processed":
                if final_status == "failed":
                    # Stale failure after success must not overwrite processed status or erase tags
                    raise InvalidStateTransitionError(
                        f"Stale failure rejected: Photo '{photo_id}' has already been processed successfully"
                    )

            if photo.processing_status == "failed":
                if final_status == "failed":
                    # Idempotent retry of failure: release lock explicitly and return []
                    db.commit()
                    return []
                else:
                    raise InvalidStateTransitionError(
                        f"Conflicting completion: Photo '{photo_id}' is already in terminal 'failed' status (reprocessing unsupported)"
                    )

            if final_status == "failed":
                photo.processing_status = "failed"
                db.commit()
                return []

            # 3. Get eligible active members for this photo's trip
            eligible_members = db.query(TripMember.user_id).filter(
                TripMember.trip_id == photo.trip_id,
                TripMember.status == "active"
            ).all()
            eligible_uids = {m[0] for m in eligible_members}

            # 4. Validate matches payload structure before any mutation
            raw_records = []
            for idx, match in enumerate(face_matches or []):
                if not isinstance(match, dict):
                    raise MalformedPayloadError(f"Match item at index {idx} must be a dictionary")

                uid = match.get("user_id")
                if not uid or not str(uid).strip():
                    raise MalformedPayloadError(f"Match item at index {idx} missing user_id")
                clean_uid = str(uid).strip()

                # Verify user belongs to this trip
                if clean_uid not in eligible_uids:
                    raise UnauthorizedDomainActionError(
                        f"Matched user '{clean_uid}' is not an active member of photo trip '{photo.trip_id}'"
                    )

                # Strict confidence validation: NO silent 0.950 default!
                if "confidence" not in match or match.get("confidence") is None:
                    raise MalformedPayloadError(f"Match item at index {idx} missing mandatory confidence")

                conf_raw = match["confidence"]
                if isinstance(conf_raw, bool):
                    raise MalformedPayloadError(f"Confidence at index {idx} cannot be a boolean")

                try:
                    conf_dec = Decimal(str(conf_raw))
                except (InvalidOperation, TypeError, ValueError):
                    raise MalformedPayloadError(f"Confidence at index {idx} must be a numeric value")

                if conf_dec.is_nan() or conf_dec.is_infinite():
                    raise MalformedPayloadError(f"Confidence at index {idx} must be a finite number")

                if conf_dec < Decimal("0.000") or conf_dec > Decimal("1.000"):
                    raise MalformedPayloadError(
                        f"Confidence at index {idx} ({conf_dec}) must be within [0.0, 1.0]"
                    )

                # Fixed scale Numeric(4, 3) normalization: exactly 3 decimal places
                conf_norm = conf_dec.quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)

                raw_records.append({
                    "user_id": clean_uid,
                    "confidence": conf_norm
                })

            # 5. Normalize repeated users in single payload (deduplicate to highest confidence)
            deduped_records = {}
            for r in raw_records:
                target_uid = r["user_id"]
                if target_uid in deduped_records:
                    if r["confidence"] > deduped_records[target_uid]["confidence"]:
                        deduped_records[target_uid] = r
                else:
                    deduped_records[target_uid] = r
            validated_records = list(deduped_records.values())

            # 6. Complete semantic result comparison on already-processed photo
            existing_tags = db.query(PhotoPerson).filter(PhotoPerson.photo_id == photo_id).all()
            existing_by_uid = {t.user_id: t for t in existing_tags}

            if photo.processing_status == "processed":
                existing_norm = {
                    t.user_id: Decimal(str(t.confidence)).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
                    for t in existing_tags
                }
                incoming_norm = {
                    r["user_id"]: r["confidence"]
                    for r in validated_records
                }

                if existing_norm == incoming_norm:
                    # Genuinely identical retry: preserve stable pp_ids and return without rewriting
                    existing_sorted = sorted(existing_tags, key=lambda t: t.user_id)
                    result = [
                        {
                            "pp_id": t.pp_id,
                            "photo_id": t.photo_id,
                            "user_id": t.user_id,
                            "confidence": float(Decimal(str(t.confidence)).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP))
                        }
                        for t in existing_sorted
                    ]
                    # Release Photo row lock and complete transaction
                    db.commit()
                    return result
                else:
                    # Conflicting match completion (different user associations or changed confidence)
                    raise InvalidStateTransitionError(
                        f"Conflicting match completion for already processed photo '{photo_id}': incoming tags/confidences do not match existing persisted completion"
                    )

            # 7. Initial processing completion (photo.processing_status == 'pending'):
            saved_tags = []
            for r in validated_records:
                target_uid = r["user_id"]
                if target_uid in existing_by_uid:
                    # Update existing record, preserving pp_id
                    existing_tag = existing_by_uid[target_uid]
                    existing_tag.confidence = r["confidence"]
                    saved_tags.append(existing_tag)
                else:
                    # Insert new record with stable prefixed ID
                    new_tag = PhotoPerson(
                        pp_id=f"php_{uuid.uuid4().hex[:8]}",
                        photo_id=photo_id,
                        user_id=target_uid,
                        confidence=r["confidence"]
                    )
                    db.add(new_tag)
                    # Update map immediately so repeated users cannot create duplicate rows
                    existing_by_uid[target_uid] = new_tag
                    saved_tags.append(new_tag)

            # Delete tags for users no longer matched
            new_uids = {r["user_id"] for r in validated_records}
            for uid_old, tag_old in list(existing_by_uid.items()):
                if uid_old not in new_uids:
                    db.delete(tag_old)
                    del existing_by_uid[uid_old]

            # Update Photo status
            photo.processing_status = "processed"

            # Materialize result before completing transaction
            result = [
                {
                    "pp_id": t.pp_id,
                    "photo_id": t.photo_id,
                    "user_id": t.user_id,
                    "confidence": float(Decimal(str(t.confidence)).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP))
                }
                for t in saved_tags
            ]
            db.commit()
            return result
        except Exception:
            db.rollback()
            raise
