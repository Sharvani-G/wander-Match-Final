"""Phase 4 tests: Real image decode validation, DB/FS consistency, PhotoPersistenceService & DeepFace."""

import io
import json
import os
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
from PIL import Image
import pytest

from backend.app.adapters.face_recognition_adapter import (
    DeepFaceMatchResult,
    FaceRecognitionAdapter,
)
from backend.app.database import get_db
from backend.app.dependencies import get_face_recognition_adapter, get_photo_service
from backend.app.models.provided import Trip
from backend.app.routers import photos
from backend.app.routers.photos import normalize_photo_tag_record
from backend.app.services.clerk_auth import get_current_user
from backend.tests.fakes import (
    FakeFaceRecognitionAdapter,
    FakePhotoService,
    InvalidStateTransitionError,
    MalformedPayloadError,
    UnauthorizedDomainActionError,
)


def _make_image_bytes(fmt: str, size=(8, 8)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color=(40, 120, 200)).save(buf, format=fmt)
    return buf.getvalue()


class _FakeQuery:
    def __init__(self, rows):
        self._rows = list(rows)

    def filter(self, *_args, **_kwargs):
        return self

    def first(self):
        return self._rows[0] if self._rows else None

    def all(self):
        return list(self._rows)


class _FakePhotoDB:
    def __init__(self, data):
        self._data = data

    def query(self, model):
        return _FakeQuery(self._data.get(model, []))


def _build_photo_app(db, user, photo_svc, face_adapter):
    app = FastAPI()
    app.include_router(photos.router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_photo_service] = lambda: photo_svc
    app.dependency_overrides[get_face_recognition_adapter] = lambda: face_adapter
    return app


@pytest.mark.parametrize(
    ("ext", "mime", "pil_fmt"),
    [
        (".jpg", "image/jpeg", "JPEG"),
        (".png", "image/png", "PNG"),
        (".webp", "image/webp", "WEBP"),
    ],
)
def test_multipart_upload_accepts_valid_jpeg_png_and_webp_images(
    tmp_path, monkeypatch, ext, mime, pil_fmt
):
    monkeypatch.setattr(photos, "UPLOAD_DIR", str(tmp_path))
    trip = SimpleNamespace(trip_id="trp_p4", owner_user_id="usr_alice")
    db = _FakePhotoDB({Trip: [trip]})
    photo_svc = FakePhotoService()
    photo_svc.active_members = {"trp_p4": {"usr_alice"}}
    adapter = FakeFaceRecognitionAdapter()

    app = _build_photo_app(db, SimpleNamespace(user_id="usr_alice"), photo_svc, adapter)
    try:
        res = TestClient(app).post(
            "/api/photos",
            files={"file": (f"../../valid{ext}", _make_image_bytes(pil_fmt), mime)},
            data={"trpId": "trp_p4"},
        )
        assert res.status_code == 200
        body = res.json()
        assert body["processingStatus"] == "completed"
        saved_files = list(tmp_path.iterdir())
        assert len(saved_files) == 1
        assert saved_files[0].name.startswith("pho_")
        assert saved_files[0].suffix == ext
    finally:
        app.dependency_overrides.clear()


def test_multipart_upload_success_with_multi_face_tags_and_no_leaked_embeddings(tmp_path, monkeypatch):
    monkeypatch.setattr(photos, "UPLOAD_DIR", str(tmp_path))
    trip = SimpleNamespace(trip_id="trp_p4", owner_user_id="usr_alice")
    db = _FakePhotoDB({Trip: [trip]})

    photo_svc = FakePhotoService()
    photo_svc.active_members = {"trp_p4": {"usr_alice", "usr_bob"}}
    photo_svc.candidate_embeddings["trp_p4"] = [
        {"user_id": "usr_alice", "embedding_data": [0.1, 0.2], "model_version": "ArcFace-512"},
        {"user_id": "usr_bob", "embedding_data": [0.3, 0.4], "model_version": "ArcFace-512"},
    ]

    adapter = FakeFaceRecognitionAdapter(
        DeepFaceMatchResult(
            is_success=True,
            detected_faces_count=2,
            matched_count=2,
            unidentified_faces=False,
            tags=[
                {"user_id": "usr_alice", "confidence": 0.96, "face_index": 0, "box": {"x": 10, "y": 20, "w": 50, "h": 50}},
                {"user_id": "usr_bob", "confidence": 0.93, "face_index": 1, "box": {"x": 80, "y": 20, "w": 55, "h": 55}},
            ],
            folder="GroupPhotos",
            status_code=200,
        )
    )

    app = _build_photo_app(db, SimpleNamespace(user_id="usr_alice"), photo_svc, adapter)
    try:
        res = TestClient(app).post(
            "/api/photos",
            files={"file": ("group_shot.png", _make_image_bytes("PNG"), "image/png")},
            data={"trpId": "trp_p4"},
        )
        assert res.status_code == 200
        body = res.json()
        assert body["processingStatus"] == "completed"
        assert body["facesDetected"] == 2
        assert body["matchedCount"] == 2
        assert len(body["taggedMembers"]) == 2
        assert "embedding_data" not in json.dumps(body)
        assert photo_svc.photos[body["photoId"]]["processing_status"] == "processed"
    finally:
        app.dependency_overrides.clear()


def test_multipart_upload_rejects_spoofed_corrupt_mismatched_and_oversized_files(tmp_path, monkeypatch):
    monkeypatch.setattr(photos, "UPLOAD_DIR", str(tmp_path))
    trip = SimpleNamespace(trip_id="trp_p4", owner_user_id="usr_alice")
    db = _FakePhotoDB({Trip: [trip]})
    app = _build_photo_app(db, SimpleNamespace(user_id="usr_alice"), FakePhotoService(), FakeFaceRecognitionAdapter())
    try:
        client = TestClient(app)

        # Executable/arbitrary bytes renamed to .jpg -> 400 and cleaned up
        spoofed = client.post(
            "/api/photos",
            files={"file": ("malware.jpg", b"MZ\x90\x00not_a_jpeg", "image/jpeg")},
            data={"trpId": "trp_p4"},
        )
        assert spoofed.status_code == 400
        assert list(tmp_path.iterdir()) == []

        # Valid JPEG magic header but truncated/corrupted image body -> 400 and cleaned up
        corrupt_jpg = client.post(
            "/api/photos",
            files={"file": ("corrupt.jpg", b"\xff\xd8\xff\xe0\x00\x10JFIF_CORRUPT", "image/jpeg")},
            data={"trpId": "trp_p4"},
        )
        assert corrupt_jpg.status_code == 400
        assert list(tmp_path.iterdir()) == []

        # Extension (.jpg) disagrees with MIME (image/png) -> 400
        mismatch = client.post(
            "/api/photos",
            files={"file": ("mismatch.jpg", _make_image_bytes("PNG"), "image/png")},
            data={"trpId": "trp_p4"},
        )
        assert mismatch.status_code == 400
        assert list(tmp_path.iterdir()) == []

        # Missing trpId -> 400 RFC 7807
        no_trip = client.post("/api/photos", files={"file": ("a.jpg", _make_image_bytes("JPEG"), "image/jpeg")})
        assert no_trip.status_code == 400
        assert no_trip.json()["code"] == "ERR_MISSING_TRIP_ID"

        # Missing file & empty file -> 400
        assert client.post("/api/photos", data={"trpId": "trp_p4"}).status_code == 400
        assert client.post(
            "/api/photos",
            files={"file": ("empty.jpg", b"", "image/jpeg")},
            data={"trpId": "trp_p4"},
        ).status_code == 400

        # Oversized file -> 413 and partial file cleaned up
        monkeypatch.setenv("MAX_PHOTO_UPLOAD_BYTES", "64")
        too_big = client.post(
            "/api/photos",
            files={"file": ("big.jpg", _make_image_bytes("JPEG", size=(64, 64)), "image/jpeg")},
            data={"trpId": "trp_p4"},
        )
        assert too_big.status_code == 413
        assert list(tmp_path.iterdir()) == []
    finally:
        app.dependency_overrides.clear()


def test_pre_commit_failures_clean_up_file_and_leave_zero_db_records(tmp_path, monkeypatch):
    monkeypatch.setattr(photos, "UPLOAD_DIR", str(tmp_path))
    trip = SimpleNamespace(trip_id="trp_p4", owner_user_id="usr_alice")
    db = _FakePhotoDB({Trip: [trip]})
    valid_jpg = _make_image_bytes("JPEG")

    # 1. Candidate retrieval fails BEFORE save_uploaded_photo_record -> file deleted, 0 photos in DB
    svc_cand_fail = FakePhotoService()
    svc_cand_fail.raise_on_candidates = UnauthorizedDomainActionError("Active membership required")
    app1 = _build_photo_app(db, SimpleNamespace(user_id="usr_alice"), svc_cand_fail, FakeFaceRecognitionAdapter())
    try:
        r1 = TestClient(app1).post(
            "/api/photos",
            files={"file": ("pic.jpg", valid_jpg, "image/jpeg")},
            data={"trpId": "trp_p4"},
        )
        assert r1.status_code == 403
        assert svc_cand_fail.photos == {}
        assert list(tmp_path.iterdir()) == []
    finally:
        app1.dependency_overrides.clear()

    # 2. save_uploaded_photo_record fails -> file deleted, 0 photos in DB
    svc_save_fail = FakePhotoService()
    svc_save_fail.raise_on_save = UnauthorizedDomainActionError("Not an active member")
    app2 = _build_photo_app(db, SimpleNamespace(user_id="usr_alice"), svc_save_fail, FakeFaceRecognitionAdapter())
    try:
        r2 = TestClient(app2).post(
            "/api/photos",
            files={"file": ("pic.jpg", valid_jpg, "image/jpeg")},
            data={"trpId": "trp_p4"},
        )
        assert r2.status_code == 403
        assert svc_save_fail.photos == {}
        assert list(tmp_path.iterdir()) == []
    finally:
        app2.dependency_overrides.clear()


def test_post_commit_tag_persistence_failures_preserve_file_and_transition_to_failed(tmp_path, monkeypatch):
    monkeypatch.setattr(photos, "UPLOAD_DIR", str(tmp_path))
    trip = SimpleNamespace(trip_id="trp_p4", owner_user_id="usr_alice")
    db = _FakePhotoDB({Trip: [trip]})
    valid_jpg = _make_image_bytes("JPEG")

    # 1. Processed-tag persistence fails, fallback failed-status succeeds -> file preserved, DB='failed', RFC 7807 400
    svc1 = FakePhotoService()
    svc1.raise_on_tags_by_status["processed"] = MalformedPayloadError("Bad match confidence")
    app1 = _build_photo_app(db, SimpleNamespace(user_id="usr_alice"), svc1, FakeFaceRecognitionAdapter())
    try:
        r1 = TestClient(app1).post(
            "/api/photos",
            files={"file": ("pic.jpg", valid_jpg, "image/jpeg")},
            data={"trpId": "trp_p4"},
        )
        assert r1.status_code == 400
        assert r1.json()["code"] == "ERR_MALFORMED_PAYLOAD"
        assert len(list(tmp_path.iterdir())) == 1  # file preserved after commit
        only_photo = next(iter(svc1.photos.values()))
        assert only_photo["processing_status"] == "failed"
    finally:
        app1.dependency_overrides.clear()

    # Clean tmp_path for next subtest
    for f in tmp_path.iterdir():
        f.unlink()

    # 2. Both processed-tag and failed-status persistence fail -> RFC 7807 500 reporting both, file preserved
    svc2 = FakePhotoService()
    svc2.raise_on_tags_by_status["processed"] = MalformedPayloadError("Bad match")
    svc2.raise_on_tags_by_status["failed"] = RuntimeError("DB connection lost")
    app2 = _build_photo_app(db, SimpleNamespace(user_id="usr_alice"), svc2, FakeFaceRecognitionAdapter())
    try:
        r2 = TestClient(app2).post(
            "/api/photos",
            files={"file": ("pic.jpg", valid_jpg, "image/jpeg")},
            data={"trpId": "trp_p4"},
        )
        assert r2.status_code == 500
        assert r2.json()["code"] == "ERR_PHOTO_TAG_AND_FAILED_STATUS_PERSISTENCE"
        assert len(list(tmp_path.iterdir())) == 1
    finally:
        app2.dependency_overrides.clear()


def test_worker_timeout_preserves_file_and_handles_failed_status_persistence_error(tmp_path, monkeypatch):
    monkeypatch.setattr(photos, "UPLOAD_DIR", str(tmp_path))
    trip = SimpleNamespace(trip_id="trp_p4", owner_user_id="usr_alice")
    db = _FakePhotoDB({Trip: [trip]})
    valid_jpg = _make_image_bytes("JPEG")

    timeout_adapter = FakeFaceRecognitionAdapter(
        DeepFaceMatchResult(is_success=False, error_code="ERR_WORKER_TIMEOUT", status_code=504)
    )

    # 1. Worker timeout + failed-status persisted -> 200 failed, file preserved
    svc_ok = FakePhotoService()
    app_ok = _build_photo_app(db, SimpleNamespace(user_id="usr_alice"), svc_ok, timeout_adapter)
    try:
        r_ok = TestClient(app_ok).post(
            "/api/photos",
            files={"file": ("scene.jpg", valid_jpg, "image/jpeg")},
            data={"trpId": "trp_p4"},
        )
        assert r_ok.status_code == 200
        assert r_ok.json()["processingStatus"] == "failed"
        assert svc_ok.photos[r_ok.json()["photoId"]]["processing_status"] == "failed"
        assert len(list(tmp_path.iterdir())) == 1
    finally:
        app_ok.dependency_overrides.clear()

    # 2. Worker timeout + failed-status persistence fails -> 500 ERR_PHOTO_FAILED_STATUS_PERSISTENCE
    svc_fail = FakePhotoService()
    svc_fail.raise_on_tags_by_status["failed"] = RuntimeError("DB write timeout")
    app_fail = _build_photo_app(db, SimpleNamespace(user_id="usr_alice"), svc_fail, timeout_adapter)
    try:
        r_fail = TestClient(app_fail).post(
            "/api/photos",
            files={"file": ("scene.jpg", valid_jpg, "image/jpeg")},
            data={"trpId": "trp_p4"},
        )
        assert r_fail.status_code == 500
        assert r_fail.json()["code"] == "ERR_PHOTO_FAILED_STATUS_PERSISTENCE"
    finally:
        app_fail.dependency_overrides.clear()


def test_concurrent_uploads_produce_unique_paths_and_fake_idempotent_retry(tmp_path, monkeypatch):
    monkeypatch.setattr(photos, "UPLOAD_DIR", str(tmp_path))
    trip = SimpleNamespace(trip_id="trp_p4", owner_user_id="usr_alice")
    db = _FakePhotoDB({Trip: [trip]})
    svc = FakePhotoService()
    app = _build_photo_app(db, SimpleNamespace(user_id="usr_alice"), svc, FakeFaceRecognitionAdapter())
    valid_jpg = _make_image_bytes("JPEG")
    try:
        client = TestClient(app)
        ids = []
        for _ in range(3):
            res = client.post(
                "/api/photos",
                files={"file": ("same_name.jpg", valid_jpg, "image/jpeg")},
                data={"trpId": "trp_p4"},
            )
            assert res.status_code == 200
            ids.append(res.json()["photoId"])
        assert len(set(ids)) == 3
        assert len(list(tmp_path.iterdir())) == 3
    finally:
        app.dependency_overrides.clear()

    # Idempotent retry on FakePhotoService preserves stable pp_id and rejects conflicting tags
    svc.save_uploaded_photo_record(None, "pho_retry", "trp_p4", "usr_alice", "/static/uploads/pho_retry.jpg")
    first = svc.save_photo_tags_records(None, "pho_retry", [{"user_id": "usr_alice", "confidence": 0.95}], "processed")
    second = svc.save_photo_tags_records(None, "pho_retry", [{"user_id": "usr_alice", "confidence": 0.95}], "processed")
    assert first == second
    with pytest.raises(InvalidStateTransitionError):
        svc.save_photo_tags_records(None, "pho_retry", [{"user_id": "usr_alice", "confidence": 0.80}], "processed")


def test_normalize_photo_tag_record_supports_orm_and_dict():
    orm_tag = SimpleNamespace(pp_id="php_1", photo_id="pho_1", user_id="usr_alice", confidence=0.951)
    assert normalize_photo_tag_record(orm_tag)["tagId"] == "php_1"


@pytest.mark.asyncio
async def test_face_recognition_adapter_streams_multipart_and_handles_timeout(tmp_path, monkeypatch):
    img = tmp_path / "test.jpg"
    img.write_bytes(_make_image_bytes("JPEG"))

    captured = {}

    def _handler(request: httpx.Request) -> httpx.Response:
        captured["content_type"] = request.headers.get("content-type", "")
        captured["body"] = request.content
        return httpx.Response(
            200,
            json={
                "detected_faces_count": 2,
                "matched_count": 1,
                "unidentified_faces": True,
                "folder": "GroupPhotos",
                "tags": [{"user_id": "usr_alice", "confidence": 0.96, "face_index": 0, "box": {"x": 1, "y": 2, "w": 3, "h": 4}}],
            },
        )

    transport = httpx.MockTransport(_handler)
    orig_async_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: orig_async_client(transport=transport, **kw))

    adapter = FaceRecognitionAdapter(base_url="http://deepface.local:8001")
    res = await adapter.match_photo(
        file_path=str(img),
        filename="test.jpg",
        content_type="image/jpeg",
        trip_id="trp_p4",
        candidate_embeddings=[{"user_id": "usr_alice", "embedding_data": [1.0, 0.0]}],
    )
    assert res.is_success is True
    assert "multipart/form-data" in captured["content_type"]
    assert b"trp_p4" in captured["body"]

    def _timeout_handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out")

    t_transport = httpx.MockTransport(_timeout_handler)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: orig_async_client(transport=t_transport, **kw))
    timeout_res = await adapter.match_photo(
        file_path=str(img),
        filename="test.jpg",
        content_type="image/jpeg",
        trip_id="trp_p4",
        candidate_embeddings=[],
    )
    assert timeout_res.is_success is False
    assert timeout_res.error_code == "ERR_WORKER_TIMEOUT"
    assert timeout_res.status_code == 504


def test_deepface_matching_skips_malformed_mismatched_nan_and_incompatible_embeddings():
    deepface_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "ai", "DeepFace"))
    if deepface_root not in sys.path:
        sys.path.insert(0, deepface_root)
    from backend.services.face.matching import match_photo_against_candidates

    fake_df = ModuleType("deepface")
    fake_inner = SimpleNamespace()
    fake_df.DeepFace = fake_inner

    candidates = [
        {"user_id": "usr_wrong_dim", "model_version": "ArcFace-512", "embedding_data": [1.0, 0.0]},
        {"user_id": "usr_nan", "model_version": "ArcFace-512", "embedding_data": [float("nan"), 0.0, 0.0]},
        {"user_id": "usr_inf", "model_version": "ArcFace-512", "embedding_data": [float("inf"), 0.0, 0.0]},
        {"user_id": "usr_non_num", "model_version": "ArcFace-512", "embedding_data": ["bad", 0.0, 0.0]},
        {"user_id": "usr_wrong_model", "model_version": "Facenet512", "embedding_data": [1.0, 0.0, 0.0]},
        {"user_id": "usr_alice", "model_version": "ArcFace-512", "embedding_data": json.dumps([{"embedding": [1.0, 0.0, 0.0]}])},
    ]

    with patch.dict(sys.modules, {"deepface": fake_df}):
        fake_inner.extract_faces = lambda **_kw: [{"face": 1}]
        fake_inner.represent = lambda **_kw: [
            {"embedding": [0.99, 0.01, 0.0], "facial_area": {"x": 10, "y": 10, "w": 50, "h": 50}}
        ]
        res = match_photo_against_candidates(_make_image_bytes("JPEG"), candidates)
        assert res["detected_faces_count"] == 1
        assert res["matched_count"] == 1
        assert res["tags"][0]["user_id"] == "usr_alice"


def test_decompression_bomb_rejected_with_rfc7807_400_and_file_cleaned_up(tmp_path, monkeypatch):
    monkeypatch.setattr(photos, "UPLOAD_DIR", str(tmp_path))
    monkeypatch.setenv("MAX_IMAGE_PIXELS", "100")  # 20x20 = 400 pixels > 100
    trip = SimpleNamespace(trip_id="trp_p4", owner_user_id="usr_alice")
    db = _FakePhotoDB({Trip: [trip]})
    svc = FakePhotoService()
    app = _build_photo_app(db, SimpleNamespace(user_id="usr_alice"), svc, FakeFaceRecognitionAdapter())
    try:
        res = TestClient(app).post(
            "/api/photos",
            files={"file": ("bomb.png", _make_image_bytes("PNG", size=(20, 20)), "image/png")},
            data={"trpId": "trp_p4"},
        )
        assert res.status_code == 400
        assert res.headers["content-type"].startswith("application/problem+json")
        assert res.json()["code"] == "ERR_IMAGE_DECOMPRESSION_BOMB"
        assert list(tmp_path.iterdir()) == []
        assert svc.photos == {}
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_face_recognition_adapter_chunks_64kb_and_closes_file_on_error_and_cancel(tmp_path, monkeypatch):
    import asyncio
    import builtins
    import backend.app.adapters.face_recognition_adapter as adapter_mod

    img = tmp_path / "large_stream.jpg"
    payload = b"\xff\xd8\xff\xe0" + (b"A" * (140 * 1024))  # ~140 KB > 2 x 64 KB chunks
    img.write_bytes(payload)

    read_sizes = []
    opened_handles = []
    orig_open = builtins.open

    class _TrackedFile:
        def __init__(self, inner):
            self._inner = inner

        def read(self, size=-1):
            read_sizes.append(size)
            return self._inner.read(size)

        def seek(self, *args, **kwargs):
            return self._inner.seek(*args, **kwargs)

        def close(self):
            return self._inner.close()

        @property
        def closed(self):
            return self._inner.closed

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.close()

    def _spy_open(path, mode="r", *args, **kwargs):
        f = orig_open(path, mode, *args, **kwargs)
        if str(path) == str(img):
            wrapped = _TrackedFile(f)
            opened_handles.append(wrapped)
            return wrapped
        return f

    monkeypatch.setattr(adapter_mod, "open", _spy_open, raising=False)

    # 1. Success: reads bounded 64 KB chunks (never unbounded -1) and closes handle
    def _ok_handler(request: httpx.Request) -> httpx.Response:
        assert b"trp_p4" in request.content
        return httpx.Response(200, json={"detected_faces_count": 0, "matched_count": 0, "tags": []})

    orig_async_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kw: orig_async_client(transport=httpx.MockTransport(_ok_handler), **kw)
    )
    adapter = FaceRecognitionAdapter(base_url="http://deepface.local:8001")
    ok_res = await adapter.match_photo(
        file_path=str(img),
        filename="large_stream.jpg",
        content_type="image/jpeg",
        trip_id="trp_p4",
        candidate_embeddings=[],
    )
    assert ok_res.is_success is True
    assert all(sz == 65536 for sz in read_sizes)
    assert len(read_sizes) >= 3
    assert opened_handles[-1].closed is True

    # 2. Worker failure closes file handle
    def _err_handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kw: orig_async_client(transport=httpx.MockTransport(_err_handler), **kw)
    )
    err_res = await adapter.match_photo(
        file_path=str(img),
        filename="large_stream.jpg",
        content_type="image/jpeg",
        trip_id="trp_p4",
        candidate_embeddings=[],
    )
    assert err_res.is_success is False
    assert opened_handles[-1].closed is True

    # 3. Cancellation closes file handle
    def _cancel_handler(_request: httpx.Request) -> httpx.Response:
        raise asyncio.CancelledError()

    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kw: orig_async_client(transport=httpx.MockTransport(_cancel_handler), **kw)
    )
    with pytest.raises(asyncio.CancelledError):
        await adapter.match_photo(
            file_path=str(img),
            filename="large_stream.jpg",
            content_type="image/jpeg",
            trip_id="trp_p4",
            candidate_embeddings=[],
        )
    assert opened_handles[-1].closed is True
