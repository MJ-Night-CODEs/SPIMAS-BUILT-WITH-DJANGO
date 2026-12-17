"""Rwanda phone normalization shared by signup and authentication."""
import re


def normalize_rwanda_phone(value: str) -> str:
    """Return a Rwanda mobile number as E.164 or raise ValueError."""
    raw = (value or "").strip()
    digits = re.sub(r"[\s().-]", "", raw)
    if digits.startswith("+"):
        digits = digits[1:]
    if digits.startswith("00250"):
        digits = digits[2:]
    if digits.startswith("2500"):  # for example +250 0788 123 456
        digits = "250" + digits[4:]
    if digits.startswith("0"):
        digits = "250" + digits[1:]
    elif digits.startswith("7"):
        digits = "250" + digits
    if not re.fullmatch(r"2507\d{8}", digits):
        raise ValueError("Enter a valid Rwanda mobile number.")
    return f"+{digits}"
