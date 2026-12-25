"""Source export for an explicitly registered local adapter root."""
from io import BytesIO
from pathlib import Path
import hashlib
import json
import re
import zipfile
from fastapi import HTTPException
from app.services.kcp_canonical import canonical_checksum


def build_project_archive(root: Path, package: dict) -> bytes:
    root = root.resolve()
    document = package["document"]
    home = document["pages"]["home"]
    replacements = {
        "theme.json": {"public_theme": document["public_theme"]},
        "src/lib/site-config.json": {k: home[k] for k in ("brand", "footer", "navigation")},
        "src/lib/products.json": home["products"],
        "src/lib/categories.json": home["categories"],
    }
    for slug, page in document["pages"].items():
        if (root / "src/lib/pages" / f"{slug}.json").is_file():
            replacements[f"src/lib/pages/{slug}.json"] = {k: page[k] for k in ("slug", "title", "content")}
    files = []
    for name in ("src", "public", "scripts", "qa"):
        folder = root / name
        if folder.is_symlink():
            raise HTTPException(422, "Source aliases require explicit adapter registration.")
        if folder.is_dir():
            files.extend(p for p in folder.rglob("*") if p.is_file())
    files.extend(root / name for name in ("package.json", "package-lock.json", "theme.json", "tsconfig.json", "next-env.d.ts", "next.config.mjs", ".gitignore", "README.md") if (root / name).is_file())
    output = BytesIO(); inventory = {}; total = 0
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(files):
            relative = path.relative_to(root).as_posix()
            if path.is_symlink() or not path.resolve().is_relative_to(root):
                raise HTTPException(422, "Source files must stay inside the registered adapter.")
            if any(part.startswith(".env") or part in {"node_modules", ".git", ".next", ".next-dev", "out", "__pycache__"} for part in Path(relative).parts) or path.suffix in {".log", ".zip", ".pyc", ".tsbuildinfo"}:
                continue
            data = (json.dumps(replacements[relative], ensure_ascii=False, indent=2) + "\n").encode() if relative in replacements else path.read_bytes()
            if relative == "src/lib/media-library.ts":
                source, count = re.subn(
                    r"export const initialMedia: MediaAsset\[\] = \[.*?\n\];",
                    lambda _: "export const initialMedia: MediaAsset[] = " + json.dumps(document["media"], ensure_ascii=False, indent=2) + ";",
                    data.decode("utf-8"), count=1, flags=re.S,
                )
                if count != 1:
                    raise HTTPException(409, "Media adapter changed; source export needs recalibration.")
                data = source.encode("utf-8")
            total += len(data)
            if total > 150_000_000:
                raise HTTPException(422, "Source package exceeds the 150 MB export limit.")
            archive.writestr(relative, data)
            inventory[relative] = "sha256:" + hashlib.sha256(data).hexdigest()
        manifest = {**package, "runtime": {"profile": package["renderer"], "sourceIncluded": True}, "files": inventory}
        manifest["checksum"] = canonical_checksum(manifest)
        archive.writestr("kalp-project-package.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        archive.writestr("START_HERE.txt", "Kalp Atelier project package\n\nRun npm ci, then npm run dev.\nNo database credentials or browser sessions are included.\nDesign/content and local preview features are included; production commerce/auth/form integrations require calibration.\nExternal URL media remain external references.\nImport kalp-project-package.json to review the design in Theme Creator.\n")
    return output.getvalue()
