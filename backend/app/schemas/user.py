"""Pydantic v2 wire schemas for user registration, login, profile, and preferences."""

from typing import List, Optional

from . import CamelModel


class PreferencesInput(CamelModel):
    age: Optional[int] = None
    languages: Optional[List[str]] = None  # BCP-47 tags e.g. ["en", "hi", "kn"]
    interests: Optional[List[str]] = None  # e.g. ["trekking", "food", "heritage"]
    hashtags: Optional[List[str]] = None  # e.g. ["#adventure", "#beach"]
    preferredMode: Optional[str] = None  # 'Mode A' | 'Mode NA'
    tripTypePreference: Optional[str] = None  # 'solo' | 'group' | 'both'
    sameAgeGroupOnly: Optional[bool] = None
    furtherPreferences: Optional[str] = None
    pace: Optional[str] = None
    maxDailyBudget: Optional[float] = None


class ProfileUpdateInput(CamelModel):
    displayName: Optional[str] = None
    travelStyle: Optional[str] = None
    budgetBand: Optional[str] = None
    homeCityId: Optional[str] = None
    avatarUrl: Optional[str] = None
    bio: Optional[str] = None


class RegisterInput(CamelModel):
    displayName: str
    email: str
    password: Optional[str] = None
    age: Optional[int] = None
    languages: Optional[List[str]] = None
    interests: Optional[List[str]] = None
    pace: Optional[str] = None


class LoginInput(CamelModel):
    email: str
    password: Optional[str] = None
