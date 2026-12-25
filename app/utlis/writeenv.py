from pathlib import Path

def _write_runtime_env_file(repo_path: Path, env: dict[str, str]) -> None:
    """Write .env and .env.production files into the runtime checkout.

    Next.js loads .env.production at both build time and runtime, and standard node/dotenv
    setups look for .env, so we write to both targets to ensure broad compatibility.
    """
    lines = []
    for key, value in env.items():
        if value is None:
            continue
        # Escape any embedded newlines/quotes so the file stays valid.
        escaped = str(value).replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')
        lines.append(f'{key}="{escaped}"')
    
    content = "\n".join(lines) + "\n"

    # 1. Write to .env
    target_env = repo_path / ".env"
    target_env.write_text(content, encoding="utf-8")

    # 2. Write to .env.production
    target_prod = repo_path / ".env.production"
    target_prod.write_text(content, encoding="utf-8")

    try:
        target_env.chmod(0o600)
        target_prod.chmod(0o600)
    except OSError:
        # Best-effort permission tightening; don't fail the deploy if chmod is unsupported.
        pass
    print(f"DEBUG: _write_runtime_env_file: wrote .env and .env.production with keys={list(env.keys())}")
