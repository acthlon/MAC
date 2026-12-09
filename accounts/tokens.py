from django.core.signing import TimestampSigner

EMAIL_VERIFY_SALT = "accounts.email_verification.v1"
EMAIL_VERIFY_MAX_AGE = 24 * 60 * 60

EMAIL_RECEIPT_SALT = "accounts.verify_email_receipt.v1"
EMAIL_RECEIPT_MAX_AGE = 15 * 60


def make_email_verification_token(user_id: str, email: str) -> str:
    return TimestampSigner(salt=EMAIL_VERIFY_SALT).sign_object(
        {"uid": str(user_id), "email": email}
    )


def verify_email_verification_token(token: str) -> tuple[str, str]:
    data = TimestampSigner(salt=EMAIL_VERIFY_SALT).unsign_object(
        token, max_age=EMAIL_VERIFY_MAX_AGE
    )
    return data["uid"], data["email"]


def make_verify_email_receipt(user_id: str) -> str:

    return TimestampSigner(salt=EMAIL_RECEIPT_SALT).sign_object({"uid": str(user_id)})


def verify_email_receipt(receipt: str) -> dict:

    return TimestampSigner(salt=EMAIL_RECEIPT_SALT).unsign_object(
        receipt, max_age=EMAIL_RECEIPT_MAX_AGE
    )
