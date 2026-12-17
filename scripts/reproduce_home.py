"""Capture home page browser evidence for the blank page investigation."""
import asyncio
import json
from pathlib import Path
from playwright.async_api import async_playwright


async def main():
    out_dir = Path("artifacts")
    out_dir.mkdir(exist_ok=True)
    errors, failures, bad_responses = [], [], []
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        page = await browser.new_page(viewport={"width": 1440, "height": 1000}, device_scale_factor=1)
        page.on("console", lambda message: errors.append({"type": message.type, "text": message.text}) if message.type == "error" else None)
        page.on("pageerror", lambda error: errors.append({"type": "pageerror", "text": str(error)}))
        page.on("requestfailed", lambda request: failures.append({"url": request.url, "error": request.failure}))
        page.on("response", lambda response: bad_responses.append({"url": response.url, "status": response.status}) if response.status >= 400 else None)
        response = await page.goto("http://localhost:3456/", wait_until="networkidle", timeout=45000)
        await page.screenshot(path=str(out_dir / "home-before.png"), full_page=True)
        state = await page.evaluate("""() => ({
          url: location.href, title: document.title, debug: document.body.dataset.debug, viewport: {width: innerWidth, height: innerHeight},
          document: {width: document.documentElement.scrollWidth, height: document.documentElement.scrollHeight},
          elements: Object.fromEntries(['header','main','main section','main section h1','main section > div','main section article','footer'].map(sel => {
            const el=document.querySelector(sel); if(!el)return [sel,null]; const cs=getComputedStyle(el), r=el.getBoundingClientRect();
            return [sel,{display:cs.display,visibility:cs.visibility,opacity:cs.opacity,height:r.height,width:r.width,left:r.left,right:r.right,overflow:cs.overflow,html:el.innerText.slice(0,120)}];
          }))
        })""")
        print(json.dumps({"http_status": response.status if response else None, "state": state, "console_errors": errors, "failed_requests": failures, "bad_responses": bad_responses, "screenshot": str(out_dir / "home-after.png")}, indent=2))
        await page.screenshot(path=str(out_dir / "home-after.png"), full_page=True)
        await page.set_viewport_size({"width": 390, "height": 844})
        await page.goto("http://localhost:3456/", wait_until="networkidle")
        mobile = await page.evaluate("() => ({viewport: innerWidth, document: document.documentElement.scrollWidth, main: document.querySelector('main')?.getBoundingClientRect().width})")
        await page.screenshot(path=str(out_dir / "home-mobile-after.png"), full_page=True)
        public_pages = []
        for path in ["/accounts/login/", "/staff/login/", "/accounts/register/"]:
            response = await page.goto(f"http://localhost:3456{path}", wait_until="networkidle", timeout=45000)
            public_pages.append({"path": path, "status": response.status if response else None, "main_visible": await page.locator("main").is_visible()})
        print(json.dumps({"mobile_layout": mobile, "public_pages": public_pages, "console_errors_after_public_pages": errors, "failed_requests_after_public_pages": failures, "bad_responses_after_public_pages": bad_responses}, indent=2))
        await browser.close()


asyncio.run(main())
