"""Warn administrators about patterns that single failures do not show."""
from core.ratelimit import count_attempt

# action: (how many, within seconds, counted per, what it may mean)
PATTERNS = {
    "citizen_login_locked": (5, 3600, "ip", "One address locked several citizen accounts: password guessing."),
    "citizen_password_reset_requested": (15, 3600, "ip", "One address asked for many password resets."),
    "citizen_password_reset_failed": (10, 3600, "ip", "One address entered many wrong reset codes."),
    "citizen_password_reset_completed": (3, 3600, "ip", "One address took over several accounts by SMS reset. Check for SIM-swap fraud."),
    "registration_refused": (10, 3600, "ip", "One address tried to register many existing numbers: somebody is looking for accounts."),
    "staff_mfa_failure": (10, 3600, "user", "Many wrong authenticator codes for one staff member: the password may be known to others."),
    "api_step_up_refused": (3, 3600, "user", "Staff API decisions were tried without a valid confirmation: a token may be stolen."),
    "permission_denied": (30, 600, "ip", "One address was refused many times: somebody is probing the site."),
}


def watch(action, *, user_id, ip) -> None:
    """Called for every security event. Alerts once when a pattern reaches its limit."""
    if action not in PATTERNS:
        return
    from accounts.staff_security import alert_administrators
    from audit.models import AuditLog
    limit, seconds, per, meaning = PATTERNS[action]
    who = ip if per == "ip" else user_id
    if count_attempt(f"watch-{action}", who, seconds) == limit:
        AuditLog.objects.create(actor_id=user_id, action="security_alert", entity_type="system", ip_address=ip,
                                new_value={"pattern": action, "count": limit, "seconds": seconds, "per": per})
        alert_administrators("SPIMAS security alert", f"{meaning}\n\nEvent: {action}, {limit} times within {seconds // 60} minutes. Address: {ip}. Account number: {user_id or 'none'}.")
