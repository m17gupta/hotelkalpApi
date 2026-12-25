def deep_merge(base: dict, update: dict) -> dict:
    for key, value in update.items():
        # Filter out Swagger/OpenAPI placeholders
        if key.startswith("additionalProp"):
            continue
        if isinstance(value, dict) and key in base and isinstance(base[key], dict):
            deep_merge(base[key], value)
        else:
            base[key] = value
    return base
