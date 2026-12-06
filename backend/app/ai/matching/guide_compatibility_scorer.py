from decimal import Decimal
from typing import Optional, Union, List, Dict, Any, Tuple

class GuideScoringWeights:
    """
    Configurable scoring weights for tour guide matchmaking.
    Governed by Decision #26 (Pending product sign-off: 30/25/25/20 proposed vs equal 25/25/25/25).
    """
    def __init__(
        self,
        language: float = 0.50,
        specialisation: float = 0.30,
        budget: float = 0.20,
        rating: float = 0.00
    ):
        self.language = language
        self.specialisation = specialisation
        self.budget = budget
        self.rating = rating

def compute_guide_compatibility(
    user_languages: list[str],
    user_interests: list[str],
    user_max_budget: Optional[Union[Decimal, str, int, float]],
    guide_languages: list[str],   # comma-sep BCP-47 from tour_guides.languages
    guide_specialisation: str,
    guide_secondary_specialisation: Optional[str],
    guide_day_rate: Union[Decimal, str, int, float],
    guide_id: Optional[str] = None,
    guide_rating: Optional[Union[float, Decimal, int]] = None,
    weights: Optional[GuideScoringWeights] = None,
) -> dict:
    """
    Computes deterministic guide compatibility score (0-100 integer range).
    Zero LLM calls in this pure math path.
    Enforces exact Decimal comparisons for money.
    Supports configurable weights policy handling pending Decision #26,
    normalized rating handling, and stable tie-breaking.

    Returns:
    {
        "score": int (0-100),
        "sharedLanguages": list[str],   # deterministically sorted
        "sharedSpecialisations": list[str], # deterministically sorted
        "withinBudget": bool,
        "guideRating": float | None,
        "tieBreakerKey": tuple (-score, -rating, guide_id)
    }
    """
    # Safe exact Decimal conversion for monetary safety
    budget_dec = None
    if user_max_budget is not None:
        budget_dec = user_max_budget if isinstance(user_max_budget, Decimal) else Decimal(str(user_max_budget))

    rate_dec = guide_day_rate if isinstance(guide_day_rate, Decimal) else Decimal(str(guide_day_rate))

    # Language overlap
    guide_lang_set = set(guide_languages)
    user_lang_set = set(user_languages)
    shared_languages = sorted(list(user_lang_set & guide_lang_set))
    lang_ratio = (len(shared_languages) / max(1, len(user_lang_set))) if user_lang_set else 0.0

    # Specialisation overlap
    guide_specs = {guide_specialisation} if guide_specialisation else set()
    if guide_secondary_specialisation:
        guide_specs.add(guide_secondary_specialisation)
    shared_specs = sorted(list(set(user_interests) & guide_specs))
    has_shared_specs = bool(shared_specs)

    # Budget compliance (exact Decimal check)
    within_budget = True
    if budget_dec is not None and rate_dec and rate_dec > budget_dec:
        within_budget = False

    # Rating normalization (0-5 scale normalized to 0.0 - 1.0)
    norm_rating = 0.0
    rating_val = None
    if guide_rating is not None:
        rating_val = float(guide_rating)
        norm_rating = min(1.0, max(0.0, rating_val / 5.0))

    if weights is not None:
        lang_pts = lang_ratio * 100 * weights.language
        spec_pts = (100.0 if has_shared_specs else 0.0) * weights.specialisation
        budget_pts = (100.0 if within_budget else 0.0) * weights.budget
        rating_pts = (norm_rating * 100.0) * weights.rating
        total_score = min(100, max(0, int(round(lang_pts + spec_pts + budget_pts + rating_pts))))
    else:
        # Default policy (Language 50, Spec 30, Budget 20)
        language_points = int(lang_ratio * 50)
        spec_points = 30 if has_shared_specs else 0
        budget_points = 20 if within_budget else 0
        total_score = min(100, max(0, language_points + spec_points + budget_points))

    tie_breaker_key = (-total_score, -round(rating_val if rating_val is not None else 0.0, 4), str(guide_id or ""))

    return {
        "score": int(total_score),
        "sharedLanguages": shared_languages,
        "sharedSpecialisations": shared_specs,
        "withinBudget": bool(within_budget),
        "guideRating": rating_val,
        "tieBreakerKey": tie_breaker_key
    }
