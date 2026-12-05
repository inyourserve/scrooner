from .models import DeskAuditEvent


def _json_safe(value):
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    if value is None or isinstance(value, (bool, int, str)):
        return value
    return str(value)  # Decimal, date, UUID: exact text, never float


def record(request_or_user, action, target_type="", target_id="", **detail):
    request = request_or_user if hasattr(request_or_user, "user") else None
    actor = request.user if request is not None else request_or_user
    if actor is not None and not getattr(actor, "is_authenticated", False):
        actor = None
    return DeskAuditEvent.objects.create(
        actor=actor,
        action=action,
        target_type=target_type,
        target_id=str(target_id)[:200],
        detail=_json_safe(detail),
        request_id=str(getattr(request, "request_id", "") or "")[:64],
        ip=(request.META.get("REMOTE_ADDR") if request is not None else None) or None,
    )
