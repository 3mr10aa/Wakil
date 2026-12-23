import asyncio, json
from playwright.async_api import async_playwright

async def main():
    async with async_playwright() as p:
        b = await p.chromium.launch()
        pg = await b.new_page(viewport={"width": 1180, "height": 820}, device_scale_factor=2)
        await pg.goto("http://127.0.0.1:8765/desktop?t=shot-token", wait_until="load")
        await pg.wait_for_timeout(2000)
        await pg.click('#nav button[data-screen="settings"]')
        await pg.wait_for_timeout(2500)
        info = await pg.evaluate("""() => {
          const el=document.querySelector('#bench-box');
          if(!el) return {found:false};
          el.scrollIntoView({block:'center'});
          return {found:true, text: el.innerText.slice(0,400)};
        }""")
        print(json.dumps(info, ensure_ascii=False, indent=1))
        await pg.wait_for_timeout(800)
        await pg.screenshot(path="/downloads/shots/bench-row.png")
        await b.close()

asyncio.run(main())
