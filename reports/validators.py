from django.core.exceptions import ValidationError

MAX_PHOTO_BYTES = 5 * 1024 * 1024


def validate_photo_size(photo):
    if photo and photo.size > MAX_PHOTO_BYTES:
        raise ValidationError("Images must be 5 MB or smaller.")
