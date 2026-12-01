import json
import logging
import re
from datetime import date
import azure.functions as func
from studies import create_study, DuplicateStudyError, normalize_irb
from local_auth import authenticate, register, login, LocalAuthError, LocalAuthNotConfigured
from memberships import grant_owner, grant_issuer, role_for, studies_for_user

app = func.FunctionApp(http_auth_level=func.AuthLevel.ANONYMOUS)


def response(payload, status):
    return func.HttpResponse(json.dumps(payload), status_code=status, mimetype="application/json")


def current_user(req):
    try:
        return authenticate(req), None
    except LocalAuthNotConfigured:
        return None, response({"error": "POC authentication settings are not configured"}, 503)
    except LocalAuthError as exc:
        return None, response({"error": str(exc)}, 401)


@app.route(route="health", methods=["GET"], auth_level=func.AuthLevel.ANONYMOUS)
def health(req: func.HttpRequest) -> func.HttpResponse:
    return response({"status": "ok", "application": "ResearchPass", "environment": "development", "service": "api"}, 200)


@app.route(route="account/register", methods=["POST"], auth_level=func.AuthLevel.ANONYMOUS)
def register_account(req: func.HttpRequest) -> func.HttpResponse:
    try:
        payload = req.get_json()
        if not isinstance(payload, dict):
            return response({"error": "JSON object required"}, 400)
        result = register(payload.get("email"), payload.get("password"), payload.get("invite_code"))
        return response(result, 201)
    except ValueError as exc:
        return response({"error": str(exc)}, 400)
    except LocalAuthError as exc:
        return response({"error": str(exc)}, 403)
    except LocalAuthNotConfigured:
        return response({"error": "POC authentication settings are not configured"}, 503)
    except Exception:
        logging.exception("POC account registration failed")
        return response({"error": "Unable to register account"}, 500)


@app.route(route="account/login", methods=["POST"], auth_level=func.AuthLevel.ANONYMOUS)
def login_account(req: func.HttpRequest) -> func.HttpResponse:
    try:
        payload = req.get_json()
        if not isinstance(payload, dict):
            return response({"error": "JSON object required"}, 400)
        return response(login(payload.get("email"), payload.get("password")), 200)
    except ValueError:
        return response({"error": "Invalid email or password"}, 401)
    except LocalAuthError as exc:
        return response({"error": str(exc)}, 401)
    except LocalAuthNotConfigured:
        return response({"error": "POC authentication settings are not configured"}, 503)
    except Exception:
        logging.exception("POC login failed")
        return response({"error": "Unable to sign in"}, 500)


@app.route(route="studies", methods=["POST"], auth_level=func.AuthLevel.ANONYMOUS)
def register_study(req: func.HttpRequest) -> func.HttpResponse:
    user_id, error = current_user(req)
    if error is not None:
        return error
    try:
        payload = req.get_json()
    except ValueError:
        return response({"error": "Request body must be valid JSON"}, 400)
    if not isinstance(payload, dict):
        return response({"error": "Request body must be a JSON object"}, 400)
    try:
        result = create_study(payload.get("irb_number"), payload.get("study_title"), user_id)
        grant_owner(result["irb_number"], user_id)
        return response(result, 201)
    except ValueError as exc:
        return response({"error": str(exc)}, 400)
    except DuplicateStudyError as exc:
        return response({"error": str(exc)}, 409)
    except Exception:
        logging.exception("Study registration or owner assignment failed")
        return response({"error": "Unable to complete study registration; administrator review may be required"}, 500)


@app.route(route="studies/{irb_number}/access", methods=["GET"], auth_level=func.AuthLevel.ANONYMOUS)
def study_access(req: func.HttpRequest) -> func.HttpResponse:
    user_id, error = current_user(req)
    if error is not None:
        return error
    try:
        role = role_for(req.route_params["irb_number"], user_id)
        if not role:
            return response({"error": "Access denied"}, 403)
        return response({"irb_number": normalize_irb(req.route_params["irb_number"]), "role": role}, 200)
    except ValueError as exc:
        return response({"error": str(exc)}, 400)
    except Exception:
        logging.exception("Study access lookup failed")
        return response({"error": "Unable to check access"}, 500)


@app.route(route="studies/{irb_number}/users", methods=["POST"], auth_level=func.AuthLevel.ANONYMOUS)
def add_study_user(req: func.HttpRequest) -> func.HttpResponse:
    user_id, error = current_user(req)
    if error is not None:
        return error
    try:
        irb_number = req.route_params["irb_number"]
        if role_for(irb_number, user_id) != "owner":
            return response({"error": "Only study owners can grant access"}, 403)
        payload = req.get_json()
        target = payload.get("user_object_id") if isinstance(payload, dict) else None
        if not isinstance(target, str) or not re.fullmatch(r"[0-9a-fA-F]{8}-[0-9a-fA-F-]{27,40}", target):
            return response({"error": "A valid ResearchPass user ID is required"}, 400)
        grant_issuer(irb_number, target.lower())
        return response({"irb_number": normalize_irb(irb_number), "user_object_id": target.lower(), "role": "issuer"}, 201)
    except ValueError as exc:
        return response({"error": str(exc)}, 400)
    except Exception:
        logging.exception("Study user grant failed")
        return response({"error": "Unable to grant access"}, 500)


@app.route(route="my-studies", methods=["GET"], auth_level=func.AuthLevel.ANONYMOUS)
def my_studies(req: func.HttpRequest) -> func.HttpResponse:
    user_id, error = current_user(req)
    if error is not None:
        return error
    try:
        return response({"studies": studies_for_user(user_id)}, 200)
    except Exception:
        logging.exception("Unable to list user studies")
        return response({"error": "Unable to load your studies"}, 500)


@app.route(route="studies/{irb_number}/settings", methods=["GET", "PUT"], auth_level=func.AuthLevel.ANONYMOUS)
def study_settings(req: func.HttpRequest) -> func.HttpResponse:
    from study_settings import get_settings, save_settings
    user_id, error = current_user(req)
    if error is not None:
        return error
    irb = req.route_params["irb_number"]
    try:
        role = role_for(irb, user_id)
        if not role:
            return response({"error": "Access denied"}, 403)
        if req.method == "PUT":
            if role != "owner":
                return response({"error": "Only study owners can edit settings"}, 403)
            return response(save_settings(irb, req.get_json()), 200)
        return response(get_settings(irb), 200)
    except ValueError as exc:
        return response({"error": str(exc)}, 400)
    except Exception:
        logging.exception("Study settings operation failed")
        return response({"error": "Unable to load or save study settings"}, 500)


@app.route(route="studies/{irb_number}/pass-preview", methods=["POST"], auth_level=func.AuthLevel.ANONYMOUS)
def pass_preview(req: func.HttpRequest) -> func.HttpResponse:
    """Synthetic-only preview; does not issue, sign, or store a wallet pass."""
    user_id, error = current_user(req)
    if error is not None:
        return error
    try:
        irb = req.route_params["irb_number"]
        if role_for(irb, user_id) not in ("owner", "issuer"):
            return response({"error": "Access denied"}, 403)
        payload = req.get_json()
        if not isinstance(payload, dict):
            return response({"error": "JSON object required"}, 400)
        name = payload.get("participant_name")
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 100:
            return response({"error": "Synthetic participant name is required (1-100 characters)"}, 400)
        from study_settings import get_settings
        settings = get_settings(irb)
        dates = {}
        for field, required in (("start_date", "require_start_date"), ("end_date", "require_end_date")):
            value = payload.get(field) or ""
            if not isinstance(value, str):
                return response({"error": field + " must be a date"}, 400)
            if settings[required] and not value:
                return response({"error": field + " is required by this study"}, 400)
            if value:
                try:
                    dates[field] = date.fromisoformat(value)
                except ValueError:
                    return response({"error": field + " must use YYYY-MM-DD"}, 400)
        if dates.get("start_date") and dates.get("end_date") and dates["end_date"] < dates["start_date"]:
            return response({"error": "End date cannot precede start date"}, 400)
        return response({
            "preview_only": True,
            "message": "Synthetic preview only; no wallet pass was generated or saved",
            "participant_name": name.strip(),
            "irb_number": settings["irb_number"],
            "study_name": settings["display_name"],
            "pi_name": settings["pi_name"],
            "contact_email": settings["contact_email"],
            "contact_phone": settings["contact_phone"],
            "start_date": dates["start_date"].isoformat() if "start_date" in dates else None,
            "end_date": dates["end_date"].isoformat() if "end_date" in dates else None,
        }, 200)
    except ValueError as exc:
        return response({"error": str(exc)}, 400)
    except Exception:
        logging.exception("Pass preview failed")
        return response({"error": "Unable to prepare preview"}, 500)


@app.route(route="studies/{irb_number}/google-wallet-link", methods=["POST"], auth_level=func.AuthLevel.ANONYMOUS)
def google_wallet_link(req: func.HttpRequest) -> func.HttpResponse:
    """Create a signed Google Wallet save link for synthetic POC data only."""
    user_id, error = current_user(req)
    if error is not None:
        return error
    try:
        irb = req.route_params["irb_number"]
        if role_for(irb, user_id) not in ("owner", "issuer"):
            return response({"error": "Access denied"}, 403)
        payload = req.get_json()
        if not isinstance(payload, dict):
            return response({"error": "JSON object required"}, 400)
        from study_settings import get_settings
        from system_admin import read_settings
        from google_wallet import generate_save_url
        from admin_studies import is_issuance_enabled
        if not is_issuance_enabled(irb):
            return response({"error":"This study is inactive in ResearchPass; a system administrator must activate it before issuing passes"},403)
        settings = get_settings(irb)
        system_settings = read_settings()
        wallet_settings = {
            **system_settings,
            **settings,
            "platform_label": system_settings.get("platform_label", "Miami CTSI"),
        }
        name = payload.get("participant_name")
        start_date = payload.get("start_date") or ""
        end_date = payload.get("end_date") or ""
        if not isinstance(start_date, str) or not isinstance(end_date, str):
            return response({"error": "Dates must use YYYY-MM-DD"}, 400)
        for field, value, required in (
            ("start_date", start_date, settings.get("require_start_date", False)),
            ("end_date", end_date, settings.get("require_end_date", False)),
        ):
            if required and not value:
                return response({"error": field + " is required by this study"}, 400)
            if value:
                try:
                    date.fromisoformat(value)
                except ValueError:
                    return response({"error": field + " must use YYYY-MM-DD"}, 400)
        if start_date and end_date and end_date < start_date:
            return response({"error": "End date cannot precede start date"}, 400)
        wallet_settings["participant_hub_url"] = published_participant_hub_url(irb)
        save_url, object_id = generate_save_url(wallet_settings, name, start_date, end_date, return_details=True)
        from pass_registry import record
        record(normalize_irb(irb), object_id, user_id, settings.get("display_name", ""))
        return response({
            "save_url": save_url,
            "message": "Google Wallet save link generated. The pass is created when the user saves it to Google Wallet.",
            "test_only": True,
            "study_resources_included": bool(wallet_settings["participant_hub_url"]),
        }, 200)
    except ValueError as exc:
        return response({"error": str(exc)}, 400)
    except RuntimeError as exc:
        return response({"error": str(exc)}, 503)
    except Exception:
        logging.exception("Google Wallet link generation failed")
        return response({"error": "Unable to generate Google Wallet save link"}, 500)


@app.route(route="studies/{irb_number}/google-wallet-diagnostic", methods=["POST"], auth_level=func.AuthLevel.ANONYMOUS)
def google_wallet_diagnostic(req: func.HttpRequest) -> func.HttpResponse:
    """Read back Google-stored link metadata for a pass issued by this study."""
    user_id, error = current_user(req)
    if error is not None:
        return error
    try:
        irb = normalize_irb(req.route_params["irb_number"])
        if role_for(irb, user_id) not in ("owner", "issuer"):
            return response({"error": "Access denied"}, 403)
        body = req.get_json()
        object_id = body.get("object_id") if isinstance(body, dict) else None
        import re
        if not isinstance(object_id, str) or not re.fullmatch(r"[0-9]+\\.[A-Za-z0-9._-]{1,128}", object_id):
            return response({"error": "Valid Google Wallet object_id required"}, 400)
        from pass_registry import table
        from azure.core.exceptions import ResourceNotFoundError
        try:
            event = table().get_entity(partition_key=irb, row_key=object_id.split(".")[-1])
        except ResourceNotFoundError:
            return response({"error": "Pass not found in this study"}, 404)
        if event.get("wallet_object_id") != object_id or event.get("platform") != "Google Wallet":
            return response({"error": "Pass not found in this study"}, 404)
        from system_admin import read_settings
        from study_settings import get_settings
        from google_wallet import inspect_saved_object
        system = read_settings()
        study = get_settings(irb)
        suffix = str(system.get("google_class_id") or "")
        class_irb = re.sub(r"[^A-Za-z0-9._-]", "_", str(study.get("irb_number") or irb))[:48]
        class_id = object_id.split(".")[0] + "." + suffix + "_" + class_irb
        return response(inspect_saved_object(object_id, class_id), 200)
    except ValueError as exc:
        return response({"error": str(exc)}, 400)
    except RuntimeError as exc:
        logging.exception("Google Wallet diagnostic unavailable")
        return response({"error": str(exc)}, 502)
    except Exception:
        logging.exception("Google Wallet diagnostic failed")
        return response({"error": "Unable to inspect saved Google Wallet pass"}, 500)


@app.route(route="system-admin/me", methods=["GET"], auth_level=func.AuthLevel.ANONYMOUS)
def admin_me(req: func.HttpRequest) -> func.HttpResponse:
    from system_admin import is_admin
    user_id, error = current_user(req)
    if error is not None:
        return error
    return response({"system_admin": is_admin(user_id)}, 200)


@app.route(route="system-admin/wallet-settings", methods=["GET", "PUT"], auth_level=func.AuthLevel.ANONYMOUS)
def admin_wallet_settings(req: func.HttpRequest) -> func.HttpResponse:
    from system_admin import is_admin, read_settings, write_settings
    user_id, error = current_user(req)
    if error is not None:
        return error
    if not is_admin(user_id):
        return response({"error": "System administrator access required"}, 403)
    try:
        if req.method == "PUT":
            return response(write_settings(req.get_json()), 200)
        return response(read_settings(), 200)
    except ValueError as exc:
        return response({"error": str(exc)}, 400)
    except Exception:
        logging.exception("System administration settings failed")
        return response({"error": "Unable to manage system settings"}, 500)

@app.route(route="wallet-branding/{asset}", methods=["GET"], auth_level=func.AuthLevel.ANONYMOUS)
def wallet_branding_asset(req: func.HttpRequest) -> func.HttpResponse:
    """Public, non-sensitive institutional image assets for Google Wallet rendering."""
    from branding_assets import get_asset
    try:
        content = get_asset(req.route_params["asset"])
        if content is None:
            return func.HttpResponse(status_code=404)
        return func.HttpResponse(body=content, status_code=200, mimetype="image/png", headers={"Cache-Control": "public, max-age=300", "X-Content-Type-Options": "nosniff"})
    except ValueError:
        return func.HttpResponse(status_code=404)
    except Exception:
        logging.exception("Unable to serve branding image")
        return func.HttpResponse(status_code=500)


@app.route(route="system-admin/branding/{asset}", methods=["PUT"], auth_level=func.AuthLevel.ANONYMOUS)
def admin_branding_upload(req: func.HttpRequest) -> func.HttpResponse:
    from system_admin import is_admin
    from branding_assets import save_asset
    user_id, error = current_user(req)
    if error is not None:
        return error
    if not is_admin(user_id):
        return response({"error": "System administrator access required"}, 403)
    try:
        save_asset(req.route_params["asset"], req.get_json())
        return response({"saved": True, "asset": req.route_params["asset"]}, 200)
    except ValueError as exc:
        return response({"error": str(exc)}, 400)
    except Exception:
        logging.exception("Unable to save branding image")
        return response({"error": "Unable to save branding image"}, 500)


@app.route(route="system-admin/pass-registry", methods=["GET"], auth_level=func.AuthLevel.ANONYMOUS)
def admin_pass_registry(req: func.HttpRequest) -> func.HttpResponse:
    from system_admin import is_admin
    user_id, error = current_user(req)
    if error is not None:
        return error
    if not is_admin(user_id):
        return response({"error": "System administrator access required"}, 403)
    try:
        from pass_registry import list_events
        from local_auth import users_table
        emails = {u.get("user_id"): u["RowKey"] for u in users_table().list_entities()}
        from memberships import table as memberships_table
        for member in memberships_table().list_entities():
            if member.get("demo_tag") and member.get("demo_email"):
                emails[member["RowKey"]] = member["demo_email"]
        events = list_events()
        for event in events:
            event["issued_by"] = emails.get(event["issuer_id"], ("Synthetic demonstration issuer" if event.get("demo") else "Unknown account"))
        return response({"events": events, "note": "Generated links only; Google Wallet save cannot currently be confirmed."}, 200)
    except Exception:
        logging.exception("Unable to load pass registry")
        return response({"error": "Unable to load pass registry"}, 500)


@app.route(route="system-admin/study-access", methods=["GET"], auth_level=func.AuthLevel.ANONYMOUS)
def admin_study_access(req: func.HttpRequest) -> func.HttpResponse:
    from system_admin import is_admin
    user_id, error = current_user(req)
    if error is not None:
        return error
    if not is_admin(user_id):
        return response({"error": "System administrator access required"}, 403)
    try:
        from memberships import list_all_study_access
        return response({"memberships": list_all_study_access()}, 200)
    except Exception:
        logging.exception("Unable to load study access roster")
        return response({"error": "Unable to load study access roster"}, 500)


@app.route(route="system-admin/study-access/{irb_number}/{target_user_id}", methods=["PUT"], auth_level=func.AuthLevel.ANONYMOUS)
def admin_update_study_access(req: func.HttpRequest) -> func.HttpResponse:
    from system_admin import is_admin
    user_id, error = current_user(req)
    if error is not None:
        return error
    if not is_admin(user_id):
        return response({"error": "System administrator access required"}, 403)
    try:
        payload = req.get_json()
        if not isinstance(payload, dict) or type(payload.get("active")) is not bool:
            return response({"error": "Boolean active field required"}, 400)
        from memberships import set_membership_active
        return response(set_membership_active(req.route_params["irb_number"], req.route_params["target_user_id"], payload["active"]), 200)
    except ValueError as exc:
        return response({"error": str(exc)}, 400)
    except Exception:
        logging.exception("Unable to update study access")
        return response({"error": "Unable to update study access"}, 500)


@app.route(route="system-admin/demo-data", methods=["POST", "DELETE"], auth_level=func.AuthLevel.ANONYMOUS)
def admin_demo_data(req: func.HttpRequest) -> func.HttpResponse:
    """Populate or remove only tagged, synthetic POC records."""
    from system_admin import is_admin
    user_id, error = current_user(req)
    if error is not None:
        return error
    if not is_admin(user_id):
        return response({"error": "System administrator access required"}, 403)
    if __import__("os").environ.get("RESEARCHPASS_DISABLE_DEMO_DATA") == "1":
        return response({"error": "Demo data operations are disabled"}, 403)
    try:
        from demo_data import load_demo, clear_demo
        if req.method == "POST":
            return response({"loaded": load_demo()}, 200)
        payload = req.get_json()
        if not isinstance(payload, dict) or payload.get("confirm") != "CLEAR DEMO DATA":
            return response({"error": "Explicit confirmation required"}, 400)
        return response({"cleared": clear_demo()}, 200)
    except Exception:
        logging.exception("Demonstration data operation failed")
        return response({"error": "Unable to manage demonstration data"}, 500)


@app.route(route="studies/{irb_number}/apple-wallet-pass", methods=["POST"], auth_level=func.AuthLevel.ANONYMOUS)
def apple_wallet_pass(req: func.HttpRequest) -> func.HttpResponse:
    """Download a signed synthetic Apple Wallet pass for an authorized study issuer."""
    user_id, error = current_user(req)
    if error is not None:
        return error
    try:
        irb = req.route_params["irb_number"]
        if role_for(irb, user_id) not in ("owner", "issuer"):
            return response({"error": "Access denied"}, 403)
        payload = req.get_json()
        if not isinstance(payload, dict):
            return response({"error": "JSON object required"}, 400)
        from study_settings import get_settings
        from system_admin import read_settings
        from apple_wallet import build_pass
        from pass_registry import record
        settings = get_settings(irb)
        settings["participant_hub_url"] = published_participant_hub_url(irb)
        data, serial = build_pass(settings, read_settings(), payload.get("participant_name"), payload.get("start_date") or "", payload.get("end_date") or "")
        record(normalize_irb(irb), serial, user_id, settings.get("display_name", ""), platform="Apple Wallet", status="pass_generated")
        return func.HttpResponse(
            body=data, status_code=200, mimetype="application/vnd.apple.pkpass",
            headers={"Content-Disposition": 'attachment; filename="ResearchPass.pkpass"',
                     "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
        )
    except ValueError as exc:
        return response({"error": str(exc)}, 400)
    except RuntimeError as exc:
        return response({"error": str(exc)}, 503)
    except Exception:
        logging.exception("Apple Wallet pass generation failed")
        return response({"error": "Unable to generate Apple Wallet pass. Verify Apple certificate configuration."}, 500)


@app.route(route="studies/{irb_number}/wallet-qr-codes", methods=["POST"], auth_level=func.AuthLevel.ANONYMOUS)
def wallet_qr_codes(req: func.HttpRequest) -> func.HttpResponse:
    """Generate Apple and Google one-time QR handoffs for a synthetic participant."""
    user_id, error = current_user(req)
    if error is not None:
        return error
    try:
        irb = req.route_params["irb_number"]
        if role_for(irb, user_id) not in ("owner", "issuer"):
            return response({"error": "Access denied"}, 403)
        payload = req.get_json()
        if not isinstance(payload, dict):
            return response({"error": "JSON object required"}, 400)
        from study_settings import get_settings
        from system_admin import read_settings
        from wallet_handoff import create
        settings = get_settings(irb)
        settings["participant_hub_url"] = published_participant_hub_url(irb)
        return response(create(normalize_irb(irb), user_id, settings, read_settings(), payload), 200)
    except ValueError as exc:
        return response({"error": str(exc)}, 400)
    except RuntimeError as exc:
        return response({"error": str(exc)}, 503)
    except Exception:
        logging.exception("Wallet QR handoff generation failed")
        return response({"error": "Unable to generate wallet QR codes"}, 500)


@app.route(route="wallet-handoff/{handoff_token}", methods=["GET"], auth_level=func.AuthLevel.ANONYMOUS)
def wallet_handoff_open(req: func.HttpRequest) -> func.HttpResponse:
    """Single-use public landing endpoint: QR contains no participant information."""
    try:
        from wallet_handoff import open_handoff
        result = open_handoff(req.route_params.get("handoff_token", ""))
        if not result:
            return func.HttpResponse("This wallet link is expired, invalid, or already used. Ask your research coordinator for a new QR code.", status_code=410, mimetype="text/plain")
        platform, data = result
        if platform == "google":
            return func.HttpResponse(status_code=302, headers={"Location": data.decode(), "Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
        return func.HttpResponse(body=data, status_code=200, mimetype="application/vnd.apple.pkpass",
                                 headers={"Content-Disposition": 'inline; filename="ResearchPass.pkpass"',
                                          "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                                          "Referrer-Policy": "no-referrer"})
    except Exception:
        logging.exception("Wallet handoff open failed")
        return func.HttpResponse("Unable to open this wallet link. Ask your research coordinator for a new QR code.", status_code=500, mimetype="text/plain")


@app.route(route="integrations/ibis/studies", methods=["POST"], auth_level=func.AuthLevel.ANONYMOUS)
def ibis_study_sync(req: func.HttpRequest) -> func.HttpResponse:
    """IT-managed canonical IBIS study sync; never grants ResearchPass access."""
    import hmac
    import os
    expected = os.environ.get("RESEARCHPASS_IBIS_INTEGRATION_KEY", "")
    supplied = req.headers.get("x-researchpass-integration-key", "")
    if len(expected) < 32 or not supplied or not hmac.compare_digest(expected, supplied):
        return response({"error": "Unauthorized integration request"}, 401)
    try:
        from ibis_integration import upsert
        return response(upsert(req.get_json()), 200)
    except ValueError as exc:
        return response({"error": str(exc)}, 400)
    except LookupError as exc:
        return response({"error": str(exc)}, 404)
    except Exception:
        logging.exception("IBIS study synchronization failed")
        return response({"error": "Unable to synchronize IBIS study"}, 500)


@app.route(route="studies/{irb_number}/ibis-information", methods=["GET"], auth_level=func.AuthLevel.ANONYMOUS)
def study_ibis_information(req: func.HttpRequest) -> func.HttpResponse:
    """All authorized study members may view IBIS data; no roster-based authorization."""
    user_id, error = current_user(req)
    if error is not None:
        return error
    irb = req.route_params["irb_number"]
    try:
        if not role_for(irb, user_id):
            return response({"error": "Access denied"}, 403)
        from ibis_integration import get_study_information
        return response(get_study_information(irb), 200)
    except ValueError as exc:
        return response({"error": str(exc)}, 400)
    except Exception:
        logging.exception("Unable to retrieve IBIS study information")
        return response({"error": "Unable to load IBIS study information"}, 500)


@app.route(route="system-admin/study-count", methods=["GET"], auth_level=func.AuthLevel.ANONYMOUS)
def admin_study_count(req: func.HttpRequest) -> func.HttpResponse:
    """Count registered studies, independently of pass activity or membership."""
    from system_admin import is_admin
    user_id, error = current_user(req)
    if error is not None:
        return error
    if not is_admin(user_id):
        return response({"error": "System administrator access required"}, 403)
    try:
        import os
        from azure.data.tables import TableServiceClient
        connection = os.environ["RESEARCHPASS_STORAGE_CONNECTION"]
        table = TableServiceClient.from_connection_string(connection).get_table_client("ResearchPassStudies")
        count = sum(1 for _ in table.query_entities(query_filter="PartitionKey eq 'STUDY'", select=["RowKey"]))
        return response({"registered_studies": count}, 200)
    except Exception:
        logging.exception("Unable to count registered studies")
        return response({"error": "Unable to count registered studies"}, 500)


@app.route(route="system-admin/study-import/preview", methods=["POST"], auth_level=func.AuthLevel.ANONYMOUS)
def admin_study_import_preview(req: func.HttpRequest) -> func.HttpResponse:
    from system_admin import is_admin
    from study_xml_import import plan
    user_id, error = current_user(req)
    if error is not None:
        return error
    if not is_admin(user_id):
        return response({"error": "System administrator access required"}, 403)
    try:
        return response(plan(req.get_body()), 200)
    except ValueError as exc:
        return response({"error": str(exc)}, 400)
    except Exception:
        logging.exception("Study XML preview failed")
        return response({"error": "Unable to preview study import"}, 500)


@app.route(route="system-admin/study-import/commit", methods=["POST"], auth_level=func.AuthLevel.ANONYMOUS)
def admin_study_import_commit(req: func.HttpRequest) -> func.HttpResponse:
    from system_admin import is_admin
    from study_xml_import import apply
    user_id, error = current_user(req)
    if error is not None:
        return error
    if not is_admin(user_id):
        return response({"error": "System administrator access required"}, 403)
    try:
        expected_sha = req.headers.get("x-researchpass-import-sha256", "")
        if not re.fullmatch(r"[a-f0-9]{64}", expected_sha):
            return response({"error": "Preview file before importing"}, 400)
        return response(apply(req.get_body(), expected_sha, user_id), 200)
    except ValueError as exc:
        return response({"error": str(exc)}, 400)
    except Exception:
        logging.exception("Study XML import failed")
        return response({"error": "Unable to complete study import; check records before retrying"}, 500)


@app.route(route="system-admin/studies", methods=["GET"], auth_level=func.AuthLevel.ANONYMOUS)
def admin_all_studies(req: func.HttpRequest) -> func.HttpResponse:
    from system_admin import is_admin
    user_id, error = current_user(req)
    if error is not None:
        return error
    if not is_admin(user_id):
        return response({"error":"System administrator access required"},403)
    try:
        from admin_studies import all_studies
        return response(all_studies(),200)
    except Exception:
        logging.exception("Unable to load institutional studies")
        return response({"error":"Unable to load institutional studies"},500)


@app.route(route="system-admin/studies/{irb_number}/status", methods=["PUT"], auth_level=func.AuthLevel.ANONYMOUS)
def admin_study_status(req: func.HttpRequest) -> func.HttpResponse:
    from system_admin import is_admin
    user_id, error = current_user(req)
    if error is not None:
        return error
    if not is_admin(user_id):
        return response({"error":"System administrator access required"},403)
    try:
        payload=req.get_json()
        if not isinstance(payload,dict):
            return response({"error":"JSON object required"},400)
        from admin_studies import set_status
        return response(set_status(req.route_params["irb_number"],payload.get("status")),200)
    except ValueError as exc:
        return response({"error":str(exc)},400)
    except Exception:
        logging.exception("Unable to update institutional study status")
        return response({"error":"Unable to update study status"},500)

@app.route(route="my-study-claims",methods=["GET"],auth_level=func.AuthLevel.ANONYMOUS)
def my_study_claims(req: func.HttpRequest) -> func.HttpResponse:
    user_id,error=current_user(req)
    if error is not None: return error
    try:
        from study_ownership import eligible_studies
        return response(eligible_studies(user_id),200)
    except Exception:
        logging.exception("Unable to load eligible studies")
        return response({"error":"Unable to load claimable studies"},500)

@app.route(route="studies/{irb_number}/claim",methods=["POST"],auth_level=func.AuthLevel.ANONYMOUS)
def claim_study(req: func.HttpRequest) -> func.HttpResponse:
    user_id,error=current_user(req)
    if error is not None: return error
    try:
        from study_ownership import claim
        return response(claim(req.route_params["irb_number"],user_id),200)
    except PermissionError as exc: return response({"error":str(exc)},403)
    except ValueError as exc: return response({"error":str(exc)},400)
    except Exception:
        logging.exception("Unable to claim study")
        return response({"error":"Unable to claim study"},500)

@app.route(route="system-admin/studies/{irb_number}/owners",methods=["POST"],auth_level=func.AuthLevel.ANONYMOUS)
def admin_assign_owner(req: func.HttpRequest) -> func.HttpResponse:
    from system_admin import is_admin
    user_id,error=current_user(req)
    if error is not None: return error
    if not is_admin(user_id): return response({"error":"System administrator access required"},403)
    try:
        from study_ownership import assign_by_email
        return response(assign_by_email(req.route_params["irb_number"],req.get_json().get("email")),200)
    except ValueError as exc: return response({"error":str(exc)},400)
    except Exception:
        logging.exception("Unable to assign owner")
        return response({"error":"Unable to assign owner"},500)

@app.route(route="system-admin/accounts/verify-email",methods=["POST"],auth_level=func.AuthLevel.ANONYMOUS)
def admin_verify_email(req: func.HttpRequest) -> func.HttpResponse:
    from system_admin import is_admin
    user_id,error=current_user(req)
    if error is not None: return error
    if not is_admin(user_id): return response({"error":"System administrator access required"},403)
    try:
        from study_ownership import verify_account
        return response(verify_account(req.get_json().get("email")),200)
    except ValueError as exc: return response({"error":str(exc)},400)
    except Exception:
        logging.exception("Unable to mark verified account")
        return response({"error":"Unable to verify account"},500)

@app.route(route="system-admin/studies/{irb_number}/pi-email",methods=["PUT"],auth_level=func.AuthLevel.ANONYMOUS)
def admin_pi_email(req: func.HttpRequest) -> func.HttpResponse:
    from system_admin import is_admin
    user_id,error=current_user(req)
    if error is not None: return error
    if not is_admin(user_id): return response({"error":"System administrator access required"},403)
    try:
        from study_ownership import set_pi_email
        return response(set_pi_email(req.route_params["irb_number"],req.get_json().get("email")),200)
    except ValueError as exc: return response({"error":str(exc)},400)
    except Exception:
        logging.exception("Unable to update PI email")
        return response({"error":"Unable to update PI email"},500)

def published_participant_hub_url(irb):
    """Only expose study-wide information when the Hub is published and the study is eligible."""
    from participant_hub import get
    hub = get(irb, public=False)
    if not hub["published"]:
        return None
    import os
    base = os.getenv("RESEARCHPASS_PUBLIC_WEB_BASE", "https://gray-river-0cb04570f.6.azurestaticapps.net").rstrip("/")
    return base + "/participant.html?study=" + normalize_irb(irb)


@app.route(route="studies/{irb_number}/participant-hub",methods=["GET","PUT"],auth_level=func.AuthLevel.ANONYMOUS)
def manage_participant_hub(req: func.HttpRequest) -> func.HttpResponse:
    user_id,error=current_user(req)
    if error is not None:return error
    irb=req.route_params["irb_number"]
    role=role_for(irb,user_id)
    if role not in ("owner","issuer"):return response({"error":"Access denied"},403)
    try:
        from participant_hub import get,save
        if req.method=="PUT":
            if role!="owner":return response({"error":"Only study owners can publish resources"},403)
            return response(save(irb,req.get_json()),200)
        return response(get(irb),200)
    except ValueError as exc:return response({"error":str(exc)},400)
    except Exception:
        logging.exception("Participant hub operation failed")
        return response({"error":"Unable to manage participant resources"},500)

@app.route(route="studies/{irb_number}/participant-hub/documents",methods=["POST"],auth_level=func.AuthLevel.ANONYMOUS)
def upload_participant_hub_document(req: func.HttpRequest) -> func.HttpResponse:
    user_id,error=current_user(req)
    if error is not None:return error
    irb=req.route_params["irb_number"]
    if role_for(irb,user_id)!="owner":return response({"error":"Owner access required"},403)
    try:
        from participant_hub import upload
        return response(upload(irb,req.get_json()),201)
    except ValueError as exc:return response({"error":str(exc)},400)
    except Exception:
        logging.exception("Participant document upload failed")
        return response({"error":"Unable to upload PDF"},500)

@app.route(route="studies/{irb_number}/participant-hub/documents/{doc_id}",methods=["DELETE"],auth_level=func.AuthLevel.ANONYMOUS)
def remove_participant_hub_document(req: func.HttpRequest) -> func.HttpResponse:
    user_id,error=current_user(req)
    if error is not None:return error
    irb=req.route_params["irb_number"]
    if role_for(irb,user_id)!="owner":return response({"error":"Owner access required"},403)
    try:
        from participant_hub import remove
        return response(remove(irb,req.route_params["doc_id"]),200)
    except ValueError as exc:return response({"error":str(exc)},400)
    except Exception:
        logging.exception("Participant document removal failed")
        return response({"error":"Unable to remove PDF"},500)

@app.route(route="public/studies/{irb_number}/participant-hub",methods=["GET"],auth_level=func.AuthLevel.ANONYMOUS)
def public_participant_hub(req: func.HttpRequest) -> func.HttpResponse:
    try:
        from participant_hub import get
        data=get(req.route_params["irb_number"],public=True)
        for doc in data["resources"]:
            doc["url"]="/api/public/studies/"+normalize_irb(req.route_params["irb_number"])+"/participant-hub/documents/"+doc["id"]
        return response(data,200)
    except ValueError as exc:return response({"error":str(exc)},404)
    except Exception:
        logging.exception("Public participant hub failed")
        return response({"error":"Unable to load participant information"},500)

@app.route(route="public/studies/{irb_number}/participant-hub/documents/{doc_id}",methods=["GET"],auth_level=func.AuthLevel.ANONYMOUS)
def public_participant_document(req: func.HttpRequest) -> func.HttpResponse:
    try:
        from participant_hub import download
        raw=download(req.route_params["irb_number"],req.route_params["doc_id"])
        return func.HttpResponse(raw,status_code=200,mimetype="application/pdf",headers={"Cache-Control":"no-store","X-Content-Type-Options":"nosniff","Content-Disposition":"inline"})
    except ValueError:return response({"error":"Document not available"},404)
    except Exception:
        logging.exception("Public participant document failed")
        return response({"error":"Unable to load PDF"},500)
