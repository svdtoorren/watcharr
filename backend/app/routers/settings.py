from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from ..database import get_db
from ..schemas import TestResult
from ..services.downloader import DownloadClient
from ..services.spotweb import SpotwebClient
from ..services.store import get_settings_dict, save_settings

router = APIRouter(prefix="/settings", tags=["settings"])

# Keys that hold secrets — masked when read back so they don't leak to the UI.
SECRET_KEYS = {
    "spotweb_api_key",
    "spotweb_db_pass",
    "download_client_api_key",
    "download_client_password",
}
MASK = "••••••••"

# A stored secret may only be used for the host it was saved with.
SECRET_BINDINGS = {
    "spotweb_api_key": ("spotweb_api_url",),
    "spotweb_db_pass": ("spotweb_db_host", "spotweb_db_port"),
    "download_client_api_key": ("download_client_host", "download_client_port"),
    "download_client_password": ("download_client_host", "download_client_port"),
}
MISSING_SECRET_MESSAGE = (
    "Adres of poort gewijzigd: vul de sleutel/het wachtwoord opnieuw in om te "
    "testen. Opgeslagen geheimen worden alleen gebruikt voor het opgeslagen adres."
)


@router.get("")
async def read_settings(db: AsyncSession = Depends(get_db)) -> dict:
    values = await get_settings_dict(db)
    return {k: (MASK if k in SECRET_KEYS and v else v) for k, v in values.items()}


@router.put("")
async def update_settings(payload: dict, db: AsyncSession = Depends(get_db)) -> dict:
    current = await get_settings_dict(db)
    # Don't overwrite a stored secret with the mask placeholder.
    to_save = {
        k: v
        for k, v in payload.items()
        if not (k in SECRET_KEYS and v == MASK)
    }
    await save_settings(db, to_save)
    merged = {**current, **to_save}
    return {k: (MASK if k in SECRET_KEYS and v else v) for k, v in merged.items()}


@router.post("/test-spotweb", response_model=TestResult)
async def test_spotweb(payload: dict, db: AsyncSession = Depends(get_db)):
    config, missing = await _merge_for_test(db, payload)
    needed = (
        "spotweb_db_pass"
        if config.get("spotweb_connection_type") == "mariadb"
        else "spotweb_api_key"
    )
    if needed in missing:
        return TestResult(ok=False, message=MISSING_SECRET_MESSAGE)
    result = await SpotwebClient.from_settings(config).test_connection()
    return TestResult(**result)


@router.post("/test-download-client", response_model=TestResult)
async def test_download_client(payload: dict, db: AsyncSession = Depends(get_db)):
    config, missing = await _merge_for_test(db, payload)
    needed = (
        "download_client_password"
        if config.get("download_client_type") == "nzbget"
        else "download_client_api_key"
    )
    if needed in missing:
        return TestResult(ok=False, message=MISSING_SECRET_MESSAGE)
    result = await DownloadClient.from_settings(config).test_connection()
    return TestResult(ok=result["ok"], message=result["message"])


@router.get("/download-client-categories")
async def download_client_categories(db: AsyncSession = Depends(get_db)) -> dict:
    """Live category list from the configured download client, for the
    per-watch category dropdown."""
    config = await get_settings_dict(db)
    try:
        categories = await DownloadClient.from_settings(config).list_categories()
        return {"categories": categories}
    except Exception as exc:  # noqa: BLE001 — surface the reason, don't 500
        return {"categories": [], "error": str(exc)}


def _same(a, b) -> bool:
    return str(a or "").strip().rstrip("/").lower() == str(b or "").strip().rstrip("/").lower()


async def _merge_for_test(db: AsyncSession, payload: dict) -> tuple[dict, set[str]]:
    """Merge the posted (live form) values over stored ones.

    A stored secret is only reused when the form still shows the mask (or omits
    the key) AND the host/URL it belongs to equals the stored one. Otherwise a
    caller could point the test at a host they control and have the stored
    secret sent there. In that case the secret is blanked and reported in the
    returned set, so the caller can ask for it to be entered again.
    A secret that is present in the payload itself is always used as given."""
    stored = await get_settings_dict(db)
    payload = payload or {}
    merged = dict(stored)
    missing: set[str] = set()
    for k, v in payload.items():
        if k in SECRET_KEYS and v == MASK:
            continue
        merged[k] = v
    for secret, bound in SECRET_BINDINGS.items():
        supplied = payload.get(secret)
        if secret in payload and supplied != MASK:
            continue  # explicit value in the request itself
        if not stored.get(secret):
            continue
        if any(not _same(merged.get(b), stored.get(b)) for b in bound):
            merged[secret] = ""
            missing.add(secret)
    return merged, missing
