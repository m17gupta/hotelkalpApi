"""Bounded Chromium printing with no access to network or local files."""
import threading
import json
import os
import signal
import subprocess
import sys
from pathlib import Path
from fastapi import HTTPException

_slots = threading.BoundedSemaphore(2)

def render_pdf(html):
    if not _slots.acquire(blocking=False):
        raise HTTPException(503, "PDF renderer is busy. Please retry.")
    try:
        process = subprocess.Popen([sys.executable, "-m", "app.services.document_pdf"], cwd=Path(__file__).resolve().parents[2], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=os.name != "nt", creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        try:
            output, error = process.communicate(html.encode("utf-8"), timeout=40)
        except subprocess.TimeoutExpired:
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW, timeout=10)
            else:
                os.killpg(process.pid, signal.SIGKILL)
            process.communicate()
            raise HTTPException(422, "PDF rendering exceeded 40 seconds. Reduce document complexity.")
        if process.returncode:
            try:
                details = json.loads(error)
            except (ValueError, UnicodeDecodeError):
                details = {"status": 503, "detail": "PDF renderer unavailable. Check the Chromium installation."}
            raise HTTPException(details["status"], details["detail"])
        if not output.startswith(b"%PDF-"):
            raise HTTPException(503, "PDF renderer returned invalid output")
        return output
    finally:
        _slots.release()


def _render_pdf(html):
    from playwright.sync_api import sync_playwright, Error
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            try:
                context = browser.new_context(java_script_enabled=False, service_workers="block")
                # Tenant HTML never gets network, cookies or filesystem access.
                context.route("**/*", lambda route: route.abort())
                page = context.new_page()
                page.set_default_timeout(15_000)
                page.set_content(html, wait_until="load", timeout=15_000)
                page.evaluate("document.fonts.ready")
                # Optional branding never blocks export. Keep the saved business
                # name text, remove broken image boxes, and never fetch a substitute.
                page.locator('img').evaluate_all("imgs => imgs.filter(i => !i.complete || i.naturalWidth === 0).forEach(i => i.remove())")
                thermal = page.locator('meta[name="kalp-thermal-width"]').first
                width = thermal.get_attribute('content') if thermal.count() else None
                if width in {'58', '80'}:
                    page.set_viewport_size({'width': round(int(width) * 96 / 25.4), 'height': 800})
                    height = page.locator('body').evaluate('body => Math.ceil(body.getBoundingClientRect().height)')
                    if height > 7500: raise HTTPException(422, 'Thermal document is too long. Use the standard invoice PDF.')
                    result = page.pdf(width=width+'mm', height=str(max(40, (height+4)*25.4/96))+'mm', print_background=True, prefer_css_page_size=False)
                else:
                    result = page.pdf(format="A4", print_background=True, prefer_css_page_size=True)
                if len(result) > 10_000_000:
                    raise HTTPException(422, "PDF exceeds 10 MB. Reduce images or content.")
                return result
            finally:
                browser.close()
    except Error as error:
        raise HTTPException(503, "PDF renderer unavailable. Install the packaged Playwright Chromium runtime and retry.") from error


if __name__ == "__main__":
    try:
        sys.stdout.buffer.write(_render_pdf(sys.stdin.buffer.read(2_000_001).decode("utf-8")))
    except HTTPException as error:
        sys.stderr.write(json.dumps({"status": error.status_code, "detail": error.detail}))
        sys.exit(2)
    except Exception:
        sys.stderr.write(json.dumps({"status": 503, "detail": "PDF renderer unavailable. Check the Chromium installation."}))
        sys.exit(2)
