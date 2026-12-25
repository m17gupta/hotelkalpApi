import secrets
import string


def generate_password(min_length=8, max_length=15):
    """
    Generate a secure random password.

    - Length: Random between min_length and max_length
    - Contains at least:
        - 1 lowercase letter
        - 1 uppercase letter
        - 1 digit
        - 1 special character
    """
    if min_length < 8:
        raise ValueError("Minimum length must be at least 8.")
    if max_length < min_length:
        raise ValueError("max_length must be greater than or equal to min_length.")

    length = secrets.randbelow(max_length - min_length + 1) + min_length

    lowercase = string.ascii_lowercase
    uppercase = string.ascii_uppercase
    digits = string.digits
    special = "!@#$%^&*()-_=+[]{}|;:,.<>?/"

    all_chars = lowercase + uppercase + digits + special

    # Ensure at least one character from each required category
    password = [
        secrets.choice(lowercase),
        secrets.choice(uppercase),
        secrets.choice(digits),
        secrets.choice(special),
    ]

    # Fill remaining length
    password.extend(secrets.choice(all_chars) for _ in range(length - 4))

    # Shuffle securely
    secrets.SystemRandom().shuffle(password)

    return "".join(password)
