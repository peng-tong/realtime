from typing import Any

from realtime_assistant.hospital.cache import TTLCache
from realtime_assistant.hospital.embeddings import HashEmbedder
from realtime_assistant.hospital.repository import HospitalRepository


def test_ttl_cache_expires_and_invalidates_groups() -> None:
    now = 0.0
    cache = TTLCache(maxsize=2, ttl=5.0, clock=lambda: now)
    cache.set(("doctors", "pediatrics"), {"value": 1})
    cache.set(("knowledge", "parking"), {"value": 2})

    assert cache.get(("doctors", "pediatrics")) == {"value": 1}
    assert len(cache) == 2

    now = 6.0
    assert cache.get(("doctors", "pediatrics")) is None
    assert cache.get(("knowledge", "parking")) is None

    cache.set(("doctors", "pediatrics"), {"value": 1})
    cache.set(("knowledge", "parking"), {"value": 2})
    cache.invalidate_group("doctors")
    assert cache.get(("doctors", "pediatrics")) is None
    assert cache.get(("knowledge", "parking")) == {"value": 2}


def test_repository_caches_static_doctor_profile() -> None:
    calls = 0

    class Cursor:
        def fetchone(self) -> dict[str, Any]:
            return {
                "doctor_code": "doc-ped-01",
                "name": "刘子涵",
                "title": "主任医师",
                "specialties": ["儿童发热"],
                "profile": "简介",
                "languages": ["中文"],
                "department_code": "pediatrics",
                "department_name": "儿科",
                "location": "门诊楼1层C区",
                "phone": "000-0000-1003",
            }

    class Connection:
        def execute(self, *_: object) -> Cursor:
            nonlocal calls
            calls += 1
            return Cursor()

    class Context:
        def __enter__(self) -> Connection:
            return Connection()

        def __exit__(self, *_: object) -> None:
            return None

    repository = HospitalRepository(
        ops_dsn="postgresql://user:pass@127.0.0.1:15432/hospital_ops",
        kb_dsn="postgresql://user:pass@127.0.0.1:15432/hospital_kb",
        embedder=HashEmbedder(128),
    )
    repository._ops = lambda: Context()  # type: ignore[method-assign]

    first = repository.get_doctor("doc-ped-01")
    second = repository.get_doctor("doc-ped-01")

    assert first == second
    assert calls == 1


def test_availability_cache_is_cleared_after_invalidation() -> None:
    repository = HospitalRepository(
        ops_dsn="postgresql://user:pass@127.0.0.1:15432/hospital_ops",
        kb_dsn="postgresql://user:pass@127.0.0.1:15432/hospital_kb",
        embedder=HashEmbedder(128),
    )
    repository._availability_cache.set(("doctors", "pediatrics"), [{"id": 1}])
    assert repository._availability_cache.get(("doctors", "pediatrics")) == [{"id": 1}]

    repository._invalidate_availability()
    assert repository._availability_cache.get(("doctors", "pediatrics")) is None
