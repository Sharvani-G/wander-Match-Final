from datetime import date
from typing import Optional, List, Dict, Any

def compute_group_compatibility(
    user_interests: list[str],
    user_languages: list[str],
    user_age_group: str,
    trip_start: date,
    trip_end: date,
    trip_member_interests: list[str],   # aggregated from all trip members
    trip_member_languages: list[str],   # aggregated
    trip_member_age_groups: list[str],  # list of all members' age groups
    reference_date: Optional[date] = None, # Injectable reference date for deterministic scoring
    user_available_from: Optional[date] = None,
    user_available_to: Optional[date] = None,
    use_canonical_weights: bool = False,
) -> dict:
    """
    Computes deterministic group compatibility score (0-100 integer range).
    Zero LLM calls in this pure math path.
    Supports both:
    1. Legacy 40/30/20/10 breakdown (when use_canonical_weights=False)
    2. Canonical 45/35/20 formula (0.45 * Jaccard + 0.35 * Language + 0.20 * Age)
    And true availability overlap across traveler available window [user_available_from, user_available_to]
    against [trip_start, trip_end].

    Returns:
    {
        "score": int (0-100),
        "ageGroupMatch": bool,
        "sharedLanguages": list[str],   # BCP-47 codes, deterministically sorted
        "sharedInterests": list[str],   # deterministically sorted
        "dateOverlapDays": int,
        "breakdown": {
            "interestPoints": int,
            "languagePoints": int,
            "datePoints": int,
            "ageGroupPoints": int,
        }
    }
    """
    # 1. Interest overlap (Jaccard-style)
    user_set = set(user_interests)
    trip_set = set(trip_member_interests)
    shared_interests = sorted(list(user_set & trip_set))
    union = user_set | trip_set
    interest_sim = (len(shared_interests) / len(union)) if union else 0.0

    # 2. Language overlap
    user_lang_set = set(user_languages)
    trip_lang_set = set(trip_member_languages)
    shared_languages = sorted(list(user_lang_set & trip_lang_set))
    language_sim = (len(shared_languages) / len(user_lang_set)) if user_lang_set else 0.0

    # 3. Date availability overlap
    if user_available_from is not None and user_available_to is not None:
        overlap_start = max(user_available_from, trip_start)
        overlap_end = min(user_available_to, trip_end)
        overlap_days = max(0, (overlap_end - overlap_start).days)
    else:
        current_reference = reference_date if reference_date is not None else date.today()
        overlap_start = max(current_reference, trip_start)
        overlap_end = trip_end
        overlap_days = max(0, (overlap_end - overlap_start).days)

    trip_duration = max(1, (trip_end - trip_start).days)
    date_sim = min(1.0, max(0.0, overlap_days / trip_duration))

    # 4. Age group match
    age_group_match = user_age_group in trip_member_age_groups if trip_member_age_groups else True
    age_sim = 1.0 if age_group_match else 0.0

    if use_canonical_weights:
        # Canonical 45 / 35 / 20 weighting
        interest_points = int(round(interest_sim * 45))
        language_points = int(round(language_sim * 35))
        date_points = int(round(date_sim * 20))  # tracked in breakdown
        age_group_points = int(round(age_sim * 20))
        total_score = min(100, max(0, interest_points + language_points + age_group_points))
    else:
        # Legacy 40 / 30 / 20 / 10 weighting
        interest_points = int(interest_sim * 40)
        language_points = int(language_sim * 30)
        date_points = min(20, int(date_sim * 20))
        age_group_points = 10 if age_group_match else 0
        total_score = min(100, max(0, interest_points + language_points + date_points + age_group_points))

    return {
        "score": int(total_score),
        "ageGroupMatch": bool(age_group_match),
        "sharedLanguages": shared_languages,
        "sharedInterests": shared_interests,
        "dateOverlapDays": int(overlap_days),
        "breakdown": {
            "interestPoints": int(interest_points),
            "languagePoints": int(language_points),
            "datePoints": int(date_points),
            "ageGroupPoints": int(age_group_points),
        }
    }
