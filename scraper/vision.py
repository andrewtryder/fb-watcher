# scraper/vision.py
import os
import base64
import datetime as dt
import requests
from scraper.logging import log, log_event
from scraper.db import (
    get_vision_image_cache,
    upsert_vision_image_cache,
    record_vision_image_event,
    hash_image_url,
    get_vision_usage,
    increment_vision_usage,
)
from scraper.resilience import vision_breaker
from scraper.state import health_state
from scraper.facebook_parser import find_matching_keyword_in_labels

GOOGLE_VISION_MONTHLY_LIMIT = int(os.getenv("GOOGLE_VISION_MONTHLY_LIMIT", "1000"))
AZURE_VISION_MONTHLY_LIMIT = int(os.getenv("AZURE_VISION_MONTHLY_LIMIT", "5000"))


def _azure_vision_configured(azure_vision_endpoint: str = "", azure_vision_enabled: bool = True) -> bool:
    if not azure_vision_enabled:
        return False
    endpoint = azure_vision_endpoint or os.environ.get("AZURE_VISION_ENDPOINT", "")
    has_key = bool(os.environ.get("AZURE_VISION_API_KEY", "").strip() or os.environ.get("AZURE_VISION_KEY", "").strip())
    return bool(endpoint.strip() and has_key)


def _google_vision_configured(google_vision_enabled: bool = True) -> bool:
    if not google_vision_enabled:
        return False
    return bool(
        os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
        or os.environ.get("GOOGLE_APPLICATION_CREDENTIALS_JSON")
        or os.environ.get("GOOGLE_VISION_API_KEY")
    )


def _get_google_vision_client():
    from google.cloud import vision
    from google.api_core.client_options import ClientOptions

    creds_json = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS_JSON")
    if creds_json and not os.environ.get("GOOGLE_APPLICATION_CREDENTIALS"):
        temp_creds_path = "/tmp/google_creds.json"
        with open(temp_creds_path, "w", encoding="utf-8") as f:
            f.write(creds_json)
        os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = temp_creds_path
        log(f"[vision] Wrote temporary Google credentials file to {temp_creds_path}")

    api_key = os.environ.get("GOOGLE_VISION_API_KEY")
    if api_key:
        client_options = ClientOptions(api_key=api_key)
        return vision.ImageAnnotatorClient(client_options=client_options)
    return vision.ImageAnnotatorClient()


def _parse_azure_vision_response(data: dict) -> tuple[list[str], list[str]]:
    labels: list[str] = []
    objects: list[str] = []
    tags_result = data.get("tagsResult") or {}
    for tag in tags_result.get("values") or []:
        name = tag.get("name")
        if name:
            labels.append(name)
    objects_result = data.get("objectsResult") or {}
    for obj in objects_result.get("values") or []:
        for tag in obj.get("tags") or []:
            name = tag.get("name")
            if name:
                objects.append(name)
    return labels, objects


def _match_from_labels_and_objects(
    labels: list[str],
    objects: list[str],
    keywords: list[str],
    provider_name: str,
) -> tuple[str | None, str | None]:
    found_kw = find_matching_keyword_in_labels(labels, keywords)
    if found_kw:
        tag_str = ", ".join(labels)
        return found_kw, f"{provider_name} matched keyword '{found_kw}' from detected tags: {tag_str}"

    found_kw = find_matching_keyword_in_labels(objects, keywords)
    if found_kw:
        all_tags = list(dict.fromkeys(labels + objects))
        tag_str = ", ".join(all_tags)
        return found_kw, f"{provider_name} matched keyword '{found_kw}' from detected tags: {tag_str}"
    return None, None


def _analyze_image_bytes_with_azure(
    image_bytes: bytes,
    keywords: list[str],
    conn,
    settings=None,
) -> tuple[str | None, str | None, int]:
    endpoint = (settings.azure_vision_endpoint if settings else "").strip().rstrip("/")
    if not endpoint:
        endpoint = os.environ.get("AZURE_VISION_ENDPOINT", "").strip().rstrip("/")
    api_version = (settings.azure_vision_api_version if settings else "").strip()
    if not api_version:
        api_version = os.environ.get("AZURE_VISION_API_VERSION", "2023-10-01").strip()
    primary_key = (os.environ.get("AZURE_VISION_API_KEY") or os.environ.get("AZURE_VISION_KEY") or "").strip()
    secondary_key = (
        os.environ.get("AZURE_VISION_API_KEY_SECONDARY") or os.environ.get("AZURE_VISION_KEY_SECONDARY") or ""
    ).strip()

    url = f"{endpoint}/computervision/imageanalysis:analyze?api-version={api_version}&features=tags,objects"
    keys_to_try = [k for k in (primary_key, secondary_key) if k]

    last_error = None
    for key_idx, api_key in enumerate(keys_to_try):
        try:
            resp = requests.post(
                url,
                headers={
                    "Ocp-Apim-Subscription-Key": api_key,
                    "Content-Type": "application/octet-stream",
                },
                data=image_bytes,
                timeout=30,
            )
            if resp.status_code in (401, 403, 429) and key_idx + 1 < len(keys_to_try):
                log(f"[vision] Azure returned {resp.status_code}, retrying with secondary key...")
                continue
            if resp.status_code != 200:
                last_error = f"status {resp.status_code}: {resp.text[:200]}"
                log(f"[vision] Azure analyze failed ({last_error})")
                return None, None, 0

            labels, objects = _parse_azure_vision_response(resp.json())
            log(f"[vision] Azure detected labels: {labels}")
            log(f"[vision] Azure detected objects: {objects}")
            increment_vision_usage(conn, "azure", 1)
            matched_kw, rationale = _match_from_labels_and_objects(labels, objects, keywords, "Azure Vision")
            return matched_kw, rationale, 1
        except Exception as e:
            last_error = str(e)
            if key_idx + 1 < len(keys_to_try):
                log(f"[vision] Azure error ({e}), retrying with secondary key...")
                continue
            log(f"[vision] Azure analyze error: {e}")

    if last_error:
        log(f"[vision] Azure analyze failed: {last_error}")
        raise RuntimeError(f"Azure Vision error: {last_error}")
    return None, None, 0


def _analyze_image_bytes_with_google(
    image_bytes: bytes,
    keywords: list[str],
    conn,
    client,
    monthly_limit: int | None = None,
) -> tuple[str | None, str | None, int]:
    from google.cloud import vision

    limit = monthly_limit if monthly_limit is not None else GOOGLE_VISION_MONTHLY_LIMIT
    api_calls = 0
    if get_vision_usage(conn, "google") >= limit:
        return None, None, api_calls

    image = vision.Image(content=image_bytes)

    log("[vision] Calling Google label detection...")
    label_response = client.label_detection(image=image, max_results=20)
    api_calls += 1
    increment_vision_usage(conn, "google", 1)
    labels = [label.description for label in label_response.label_annotations if label.description]
    log(f"[vision] Google detected labels: {labels}")

    matched_kw, rationale = _match_from_labels_and_objects(labels, [], keywords, "Google Vision")
    if matched_kw:
        return matched_kw, rationale, api_calls

    if get_vision_usage(conn, "google") >= limit:
        return None, None, api_calls

    log("[vision] Calling Google object localization...")
    object_response = client.object_localization(image=image, max_results=20)
    api_calls += 1
    increment_vision_usage(conn, "google", 1)
    objects = [obj.name for obj in object_response.localized_object_annotations if obj.name]
    log(f"[vision] Google detected objects: {objects}")

    matched_kw, rationale = _match_from_labels_and_objects(labels, objects, keywords, "Google Vision")
    return matched_kw, rationale, api_calls


def download_images_base64(image_urls: list[str], max_images: int = 5) -> list[str]:
    images_b64: list[str] = []
    for idx, img_url in enumerate(image_urls[:max_images]):
        try:
            log(f"[images] Downloading image #{idx + 1}: {img_url[:80]}...")
            resp = requests.get(img_url, timeout=10)
            if resp.status_code == 200 and resp.content:
                images_b64.append(base64.b64encode(resp.content).decode("utf-8"))
            else:
                log(f"[images] Failed to download image (status {resp.status_code})")
        except Exception as img_err:
            log(f"[images] Error downloading image #{idx + 1}: {img_err}")
    return images_b64


def analyze_post_images_with_vision(
    conn,
    image_urls: list[str],
    keywords: list[str],
    settings=None,
    rules_fingerprint: str | None = None,
) -> tuple[str | None, list[str], str | None]:
    if not keywords or not image_urls:
        return None, [], None

    from scraper.settings import RuntimeSettings

    if settings is None:
        settings = RuntimeSettings.load_from_db(conn)

    azure_ok = _azure_vision_configured(settings.azure_vision_endpoint, getattr(settings, "azure_vision_enabled", True))
    google_ok = _google_vision_configured(settings.google_vision_enabled)
    if not azure_ok and not google_ok:
        log("[vision] No vision provider configured. Skipping image analysis.")
        return None, [], None

    google_client = None
    if google_ok:
        try:
            google_client = _get_google_vision_client()
        except Exception as e:
            log(f"[vision] Failed to initialize Google Vision client: {e}")
            if not azure_ok:
                return None, [], None

    # Check if vision circuit breaker is open
    allow_fresh = vision_breaker.allow_execution()
    if not allow_fresh:
        log_event(
            "WARNING",
            "vision",
            "vision_breaker_active",
            "Vision circuit breaker is OPEN. Skipping fresh vision calls, allowing cache lookup only.",
        )

    max_images = min(len(image_urls), settings.vision_max_images_per_post)
    all_images_b64: list[str] = []
    matched_kw = None
    match_rationale = None
    fresh_count = 0
    cache_hit_count = 0
    azure_quota_logged = False
    google_quota_logged = False
    google_disabled_logged = False
    both_exhausted_logged = False

    for idx, img_url in enumerate(image_urls[:max_images]):
        url_hash = hash_image_url(img_url)
        cached = get_vision_image_cache(conn, url_hash, rules_fingerprint=rules_fingerprint)
        if cached:
            cache_hit_count += 1
            log(f"[vision] SKIP: image already processed (hash={url_hash[:8]}...)")
            record_vision_image_event(conn, url_hash, img_url, cache_hit=True)
            if cached["image_b64"]:
                all_images_b64.append(cached["image_b64"])
            if not matched_kw and cached["matched_keyword"]:
                matched_kw = cached["matched_keyword"]
                match_rationale = cached["match_rationale"]
            if matched_kw:
                break
            continue

        if not allow_fresh:
            log(f"[vision] Cache miss but fresh vision calls disabled for {img_url[:80]} due to circuit breaker")
            continue

        azure_has_quota = azure_ok and get_vision_usage(conn, "azure") < settings.azure_vision_monthly_limit
        google_has_quota = (
            google_ok
            and google_client is not None
            and get_vision_usage(conn, "google") < settings.google_vision_monthly_limit
        )

        if not azure_has_quota and not google_has_quota:
            if not both_exhausted_logged:
                if not settings.google_vision_enabled and azure_ok:
                    log("[vision] Azure monthly quota exhausted; skipping image analysis (Google Vision disabled)")
                else:
                    log("[vision] Azure and Google monthly quotas exhausted, skipping image analysis")
                both_exhausted_logged = True
            continue

        try:
            fresh_count += 1
            log_event("INFO", "vision", "vision_call_start", f"Processing image #{idx + 1} (fresh): {img_url[:80]}...")
            resp = requests.get(img_url, timeout=10)
            if resp.status_code != 200:
                log(f"[vision] Failed to download image (status {resp.status_code})")
                continue

            image_bytes = resp.content
            img_b64 = base64.b64encode(image_bytes).decode("utf-8")
            all_images_b64.append(img_b64)

            image_matched_kw = None
            image_match_rationale = None

            used_azure = False
            azure_succeeded = False

            if azure_has_quota:
                log("[vision] Using Azure for image analysis...")
                try:
                    found_kw, rationale, api_calls = _analyze_image_bytes_with_azure(
                        image_bytes, keywords, conn, settings=settings
                    )
                    used_azure = True
                    azure_succeeded = api_calls > 0
                    if found_kw:
                        image_matched_kw = found_kw
                        image_match_rationale = rationale
                        matched_kw = found_kw
                        match_rationale = rationale
                    # Reset circuit breaker on success
                    vision_breaker.record_success()
                    health_state.reset_failure("consecutive_vision_failures")
                except Exception as ex:
                    log(f"[vision] Azure API failed: {ex}")
                    vision_breaker.record_failure(str(ex))
                    health_state.increment_failure("consecutive_vision_failures")
                    health_state.update(
                        last_error_component="vision",
                        last_error_message=f"Azure Vision error: {ex}",
                        last_error_at=dt.datetime.now(dt.UTC).isoformat(),
                    )
            elif azure_ok and not azure_quota_logged:
                log(
                    f"[vision] Azure monthly quota reached ({settings.azure_vision_monthly_limit}), using Google fallback..."
                )
                azure_quota_logged = True

            if not image_matched_kw and not azure_succeeded:
                if google_client and google_has_quota:
                    if not used_azure:
                        log("[vision] Using Google for image analysis...")
                    try:
                        found_kw, rationale, _ = _analyze_image_bytes_with_google(
                            image_bytes,
                            keywords,
                            conn,
                            google_client,
                            monthly_limit=settings.google_vision_monthly_limit,
                        )
                        if found_kw:
                            image_matched_kw = found_kw
                            image_match_rationale = rationale
                            matched_kw = found_kw
                            match_rationale = rationale
                        vision_breaker.record_success()
                        health_state.reset_failure("consecutive_vision_failures")
                    except Exception as ex:
                        log(f"[vision] Google API failed: {ex}")
                        vision_breaker.record_failure(str(ex))
                        health_state.increment_failure("consecutive_vision_failures")
                        health_state.update(
                            last_error_component="vision",
                            last_error_message=f"Google Vision error: {ex}",
                            last_error_at=dt.datetime.now(dt.UTC).isoformat(),
                        )
                elif google_ok and not google_quota_logged:
                    log(f"[vision] Google monthly quota reached ({settings.google_vision_monthly_limit})")
                    google_quota_logged = True
                elif not google_ok and used_azure and not google_disabled_logged:
                    log("[vision] Skipping Google fallback (Google Vision disabled or not configured)")
                    google_disabled_logged = True

            record_vision_image_event(conn, url_hash, img_url, cache_hit=False)
            upsert_vision_image_cache(
                conn,
                url_hash,
                img_url,
                image_matched_kw,
                image_match_rationale,
                img_b64,
                rules_fingerprint=rules_fingerprint,
            )

            if matched_kw:
                log_event("INFO", "vision", "vision_call_success", f"Vision match found: '{matched_kw}'")
                break

        except Exception as img_err:
            log(f"[vision] Error analyzing image #{idx + 1}: {img_err}")
            vision_breaker.record_failure(str(img_err))
            health_state.increment_failure("consecutive_vision_failures")
            health_state.update(
                last_error_component="vision",
                last_error_message=str(img_err),
                last_error_at=dt.datetime.now(dt.UTC).isoformat(),
            )
            continue

    if fresh_count or cache_hit_count:
        log(f"[vision] Cycle summary: {fresh_count} fresh, {cache_hit_count} cache hits")

    return matched_kw, all_images_b64, match_rationale
