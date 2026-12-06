"""
Sharvani Security & Clerk Provisioning Service.
Implements authoritative Svix webhook signature verification using the maintained svix library,
and idempotent atomic user provisioning without synthesizing fake personal profiles
and without preference ID truncation collisions.
"""
from typing import Dict, Any, Optional
from datetime import datetime, timezone
import os
import uuid
from sqlalchemy.orm import Session
from backend.app.models.provided import User, UserPreference
from backend.app.services.contracts import MalformedPayloadError

class SecurityService:
    def verify_svix_signature(self, payload: bytes, headers: Dict[str, str], secret: Optional[str] = None) -> Dict[str, Any]:
        """
        Cryptographically verifies Svix webhook headers using secret and official Svix verifier.
        Headers required: svix-id, svix-timestamp, svix-signature.
        Enforces timestamp freshness tolerance and signature validity over raw request bytes.
        """
        webhook_secret = secret or os.getenv("CLERK_WEBHOOK_SECRET")
        if not webhook_secret:
            raise MalformedPayloadError("Missing CLERK_WEBHOOK_SECRET configuration")

        # Normalize header keys to lowercase for robust lookup
        lower_headers = {k.lower(): v for k, v in headers.items()}
        svix_id = lower_headers.get("svix-id") or lower_headers.get("webhook-id")
        svix_timestamp = lower_headers.get("svix-timestamp") or lower_headers.get("webhook-timestamp")
        svix_signature = lower_headers.get("svix-signature") or lower_headers.get("webhook-signature")

        if not svix_id or not svix_timestamp or not svix_signature:
            raise MalformedPayloadError("Missing required Svix webhook headers (svix-id, svix-timestamp, svix-signature)")

        try:
            from svix.webhooks import Webhook
            import json
            wh = Webhook(webhook_secret)
            # Webhook.verify verifies signature and timestamp tolerance on raw bytes
            wh.verify(payload, headers)
            return json.loads(payload.decode("utf-8"))
        except ImportError:
            raise MalformedPayloadError("Maintained 'svix' package is required for authoritative webhook verification")
        except Exception as e:
            raise MalformedPayloadError(f"Svix signature verification failed: {str(e)}")

    def sync_clerk_user_to_db(self, db: Session, clerk_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Idempotently syncs Clerk user event data into the users table and user_preferences.
        Enforces:
        1. Valid user_id and email required (no invented fake emails or locations)
        2. Collision-resistant preference_id generation (no truncated user_id prefixes)
        3. Preserves existing user preferences on update
        4. Single atomic transaction
        """
        try:
            user_id = clerk_data.get("id") or clerk_data.get("user_id")
            if not user_id:
                raise MalformedPayloadError("Missing user id in Clerk webhook payload")

            # Extract email without inventing fake synthetic domains
            email_addresses = clerk_data.get("email_addresses", [])
            primary_email_id = clerk_data.get("primary_email_address_id")
            email = None
            for email_obj in email_addresses:
                if isinstance(email_obj, dict):
                    if email_obj.get("id") == primary_email_id:
                        email = email_obj.get("email_address")
                        break
                    elif not email:
                        email = email_obj.get("email_address")
                elif isinstance(email_obj, str):
                    email = email_obj

            if not email and "email" in clerk_data:
                email = clerk_data.get("email")

            if not email:
                raise MalformedPayloadError(f"Missing mandatory email address for Clerk user '{user_id}'")

            first_name = clerk_data.get("first_name") or ""
            last_name = clerk_data.get("last_name") or ""
            full_name = f"{first_name} {last_name}".strip() or None
            display_name = full_name or email.split("@")[0]

            # Query existing user
            user = db.query(User).filter(User.user_id == user_id).first()
            if not user:
                user = User(
                    user_id=user_id,
                    clerk_user_id=user_id,
                    email=email.lower().strip(),
                    display_name=display_name,
                    full_name=full_name,
                    home_city_id=clerk_data.get("home_city_id"),
                    home_currency=clerk_data.get("home_currency"),
                    locale=clerk_data.get("locale"),
                    budget_band=clerk_data.get("budget_band"),
                    travel_style=clerk_data.get("travel_style"),
                    traveller_type=clerk_data.get("traveller_type"),
                    segment=clerk_data.get("segment"),
                    status="active",
                    created_at=datetime.now(timezone.utc),
                    updated_at=datetime.now(timezone.utc)
                )
                db.add(user)

                # Provision user_preferences with collision-resistant ID and un-invented personal attributes
                pref = UserPreference(
                    preference_id=f"prf_{uuid.uuid4().hex[:12]}",
                    user_id=user_id,
                    preferred_languages=clerk_data.get("preferred_languages"),
                    guide_language=clerk_data.get("guide_language"),
                    interests=clerk_data.get("interests"),
                    hashtags=clerk_data.get("hashtags"),
                    preferred_mode="Mode NA",
                    trip_type_preference="both",
                    same_age_group_only=False,
                    further_preferences=None,
                    dietary_flags=None,
                    accessibility_needs=None,
                    preferred_currency=clerk_data.get("preferred_currency"),
                    max_daily_budget=None,
                    max_daily_budget_currency=None,
                    pace=clerk_data.get("pace"),
                    updated_at=datetime.now(timezone.utc)
                )
                db.add(pref)
            else:
                user.email = email.lower().strip()
                if full_name:
                    user.full_name = full_name
                    user.display_name = full_name
                # Update supported incoming attributes if explicitly provided
                for attr in ("home_city_id", "home_currency", "locale", "budget_band", "travel_style", "traveller_type", "segment"):
                    if attr in clerk_data and clerk_data[attr] is not None:
                        setattr(user, attr, clerk_data[attr])
                user.updated_at = datetime.now(timezone.utc)

                # Check if preference row exists; if not, create one preserving explicit settings
                existing_pref = db.query(UserPreference).filter(UserPreference.user_id == user_id).first()
                if not existing_pref:
                    pref = UserPreference(
                        preference_id=f"prf_{uuid.uuid4().hex[:12]}",
                        user_id=user_id,
                        preferred_languages=clerk_data.get("preferred_languages"),
                        guide_language=clerk_data.get("guide_language"),
                        interests=clerk_data.get("interests"),
                        hashtags=clerk_data.get("hashtags"),
                        preferred_mode="Mode NA",
                        trip_type_preference="both",
                        same_age_group_only=False,
                        further_preferences=None,
                        dietary_flags=None,
                        accessibility_needs=None,
                        preferred_currency=clerk_data.get("preferred_currency"),
                        max_daily_budget=None,
                        max_daily_budget_currency=None,
                        pace=clerk_data.get("pace"),
                        updated_at=datetime.now(timezone.utc)
                    )
                    db.add(pref)

            db.commit()

            return {
                "user_id": user.user_id,
                "email": user.email,
                "display_name": user.display_name,
                "status": user.status
            }
        except Exception:
            db.rollback()
            raise
