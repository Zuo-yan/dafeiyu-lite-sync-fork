"""Offline browser regression check. Run with Python Playwright and Chromium installed."""
from pathlib import Path
import shutil

from playwright.sync_api import sync_playwright


ASSETS = Path(__file__).resolve().parents[1] / "dafeiyu_lite" / "web_assets"


def check_cognition(browser, touch):
    page = browser.new_page(has_touch=touch, reduced_motion="reduce")
    # Use the actual markup and stylesheet, without starting the bot or accessing account data.
    page.route("**/*", lambda route: route.abort())
    page.set_content((ASSETS / "index.html").read_text(encoding="utf-8"))
    page.add_style_tag(path=ASSETS / "styles.css")
    page.evaluate("""() => {
        document.querySelector('.tab-panel.active').classList.remove('active');
        document.querySelector('#tab-cognition').classList.add('active');
        document.querySelectorAll('#tab-cognition details').forEach(d => d.open = true);
        document.querySelector('#cog-group-vis').options[0].textContent =
            '群聊仅允许提及城市级，绝不泄露详细住址（推荐）';
        document.querySelector('#cog-tune-reply-len').options[0].textContent = 'LongModelID'.repeat(8);
    }""")
    for width in (1440, 1050, 1024, 901, 768, 390, 320):
        page.set_viewport_size({"width": width, "height": 844})
        issues = page.evaluate("""() => {
            const problems = [];
            const stage = document.querySelector('.cognition-stage-grid');
            if (stage.scrollWidth > stage.clientWidth + 1) problems.push('stage');
            for (const el of document.querySelectorAll('#tab-cognition select')) {
                if (!el.clientWidth) continue;
                const style = getComputedStyle(el);
                const custom = style.appearance === 'base-select';
                const bounds = el.getBoundingClientRect();
                const field = el.parentElement.getBoundingClientRect();
                if (bounds.right > field.right + 1 || bounds.left < field.left - 1 ||
                    (custom && (el.scrollWidth > el.clientWidth + 1 ||
                                el.scrollHeight > el.clientHeight + 1))) {
                    problems.push(el.id || el.dataset.wcLevel);
                }
            }
            return problems;
        }""")
        assert not issues, (width, touch, issues)
    page.close()


if __name__ == "__main__":
    with sync_playwright() as playwright:
        chromium = playwright.chromium.launch(executable_path=shutil.which("chromium"))
        for has_touch in (False, True):
            check_cognition(chromium, has_touch)
        chromium.close()
