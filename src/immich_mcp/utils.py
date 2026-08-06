from datetime import datetime, timezone

from .config import get_settings


def visibility_from_archived(is_archived: bool | None) -> str | None:
    """Map the legacy isArchived bool to Immich v3's visibility enum.

    Returns None when is_archived is None so callers can omit the field
    entirely rather than sending an explicit null.
    """
    if is_archived is None:
        return None
    return "archive" if is_archived else "timeline"


def normalize_datetime(value: str | None, *, end_of_day: bool = False) -> str | None:
    """Normalize a date/datetime string to the RFC3339 UTC form Immich v3 requires.

    - None passes through unchanged.
    - Date-only strings (YYYY-MM-DD) get a time-of-day and a Z suffix.
    - Timezone-naive datetimes get a Z suffix appended.
    - Datetimes that already carry a timezone (Z or +HH:MM) pass through unchanged.
    """
    if value is None:
        return None
    try:
        datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        pass
    else:
        time_part = "23:59:59.999" if end_of_day else "00:00:00.000"
        return f"{value}T{time_part}Z"

    if value.endswith("Z") or "+" in value[10:] or value.count("-") > 2:
        return value

    return f"{value}Z"


def _web_base() -> str:
    s = get_settings()
    return (s.external_url or s.base_url).rstrip("/")


def _api_base() -> str:
    return get_settings().base_url.rstrip("/")


def asset_web_url(asset_id: str) -> str:
    return f"{_web_base()}/photos/{asset_id}"


def album_web_url(album_id: str) -> str:
    return f"{_web_base()}/albums/{album_id}"


def asset_thumbnail_url(asset_id: str) -> str:
    s = get_settings()
    return f"{_api_base()}/api/assets/{asset_id}/thumbnail?apiKey={s.api_key}"


def asset_original_url(asset_id: str) -> str:
    s = get_settings()
    return f"{_api_base()}/api/assets/{asset_id}/original?apiKey={s.api_key}"
