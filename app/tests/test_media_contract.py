from bson import ObjectId
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.db.mongo import build_runtime_database_name, get_runtime_mongo_database
from app.tests.support import login, provision_tenant


def test_media_metadata_uses_session_business_and_manage_authority(client: TestClient) -> None:
    tenant_slug = "media_contract"
    provision_tenant(
        client,
        tenant_slug=tenant_slug,
        vertical_packs=["cms"],
        bypass_onboarding_gate=True,
    )
    token = login(client, email="media-admin@example.test", tenant_slug=tenant_slug)
    headers = {
        "Authorization": f"Bearer {token}",
        # A browser-selected database must never become the data Authority.
        "x-tenant-db": "attacker_selected_database",
    }

    settings = get_settings()
    tenant_db = get_runtime_mongo_database(
        settings,
        database_name=build_runtime_database_name(settings, tenant_slug=tenant_slug),
    )
    other_db = get_runtime_mongo_database(settings, database_name="attacker_selected_database")
    media_id = ObjectId()
    original = {
        "_id": media_id,
        "filename": "dog-diaper-original",
        "alt": "Original product image",
        "foldername": "catalog",
        "isWatermark": False,
    }
    tenant_db["media"].insert_one(original)
    other_db["media"].insert_one(dict(original))

    rejected = client.patch(
        f"/media/{media_id}",
        headers=headers,
        json={
            "filename": "dog-diaper-blue",
            "altText": "Blue reusable dog diaper",
            "foldername": "catalog/dog-diapers",
            "isWatermark": False,
        },
    )
    assert rejected.status_code == 403
    assert tenant_db["media"].find_one({"_id": media_id})["filename"] == "dog-diaper-original"
    assert other_db["media"].find_one({"_id": media_id})["filename"] == "dog-diaper-original"

    response = client.patch(
        f"/media/{media_id}",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "filename": "dog-diaper-blue",
            "altText": "Blue reusable dog diaper",
            "foldername": "catalog/dog-diapers",
            "isWatermark": False,
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["data"]["filename"] == "dog-diaper-blue"
    assert tenant_db["media"].find_one({"_id": media_id})["alt"] == "Blue reusable dog diaper"
    assert other_db["media"].find_one({"_id": media_id})["filename"] == "dog-diaper-original"

    unauthenticated = client.patch(
        f"/media/{media_id}",
        json={"filename": "not-authorized"},
    )
    assert unauthenticated.status_code == 401


def test_media_metadata_rejects_empty_or_unknown_changes(client: TestClient) -> None:
    tenant_slug = "media_validation"
    provision_tenant(
        client,
        tenant_slug=tenant_slug,
        vertical_packs=["cms"],
        bypass_onboarding_gate=True,
    )
    token = login(client, email="media-validation@example.test", tenant_slug=tenant_slug)
    headers = {"Authorization": f"Bearer {token}"}

    settings = get_settings()
    tenant_db = get_runtime_mongo_database(
        settings,
        database_name=build_runtime_database_name(settings, tenant_slug=tenant_slug),
    )
    media_id = ObjectId()
    tenant_db["media"].insert_one({"_id": media_id, "filename": "product-image"})

    assert client.patch(f"/media/{media_id}", headers=headers, json={}).status_code == 422
    assert client.patch(
        f"/media/{media_id}",
        headers=headers,
        json={"database": "forbidden"},
    ).status_code == 422
    assert client.patch(
        f"/media/{media_id}",
        headers=headers,
        json={"filename": "   "},
    ).status_code == 422


def test_media_upload_without_trailing_slash_does_not_redirect(client: TestClient) -> None:
    response = client.post("/media")

    assert response.status_code == 401
    assert response.json()["detail"] == "Authentication required."
