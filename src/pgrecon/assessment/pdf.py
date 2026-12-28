"""Print the HTML report to PDF through headless Chromium.

Chromium's print engine is the renderer the HTML is styled against,
so the PDF looks as the page does in a browser; the template's @media
print rules control the page breaks.
"""

from pathlib import Path

from pgrecon.extras import MissingExtra, need

_FOOTER = (
    '<div style="width:100%; font-size:8px; color:#8a97a3;'
    " padding:0 12mm; display:flex;"
    ' justify-content:space-between;">'
    "<span>Confidential</span>"
    '<span>page <span class="pageNumber"></span>'
    ' of <span class="totalPages"></span></span></div>'
)


def html_to_pdf(html: str, out: Path) -> None:
    api = need("playwright.sync_api", "Playwright", "pdf")
    with api.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except api.Error as exc:
            # Playwright installs without a browser; its own message is
            # a banner that says so in many lines.
            if "Executable doesn't exist" not in str(exc):
                raise
            raise MissingExtra(
                "Playwright has no Chromium to print with;"
                " install it with: playwright install chromium"
            ) from exc
        try:
            page = browser.new_page()
            page.set_content(html, wait_until="load")
            page.pdf(
                path=str(out),
                format="A4",
                print_background=True,
                display_header_footer=True,
                header_template="<span></span>",
                footer_template=_FOOTER,
                margin={
                    "top": "14mm",
                    "bottom": "18mm",
                    "left": "12mm",
                    "right": "12mm",
                },
            )
        finally:
            browser.close()
