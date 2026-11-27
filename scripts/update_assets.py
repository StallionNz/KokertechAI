"""Deprecated assets updater script."""
import asyncio
try:
    from playwright.async_api import async_playwright
except ImportError:
    async_playwright = None


async def scrape_new_assets():
    if not async_playwright:
        return
    assets = {
        "Cardano (ADA)": "https://www.binance.com/en/price/cardano",
        "Polkadot (DOT)": "https://www.binance.com/en/price/polkadot",
    }
    async with async_playwright() as p:
        browser = await p.firefox.launch(headless=True)
        page = await browser.new_page()
        for _name, url in assets.items():
            try:
                await page.goto(url, wait_until="networkidle")
                _ = await page.content()
            except (RuntimeError, OSError):
                pass
        await browser.close()


if __name__ == "__main__":
    asyncio.run(scrape_new_assets())
