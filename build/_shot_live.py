import asyncio, json
from playwright.async_api import async_playwright

URL = "http://127.0.0.1:8765/desktop?t=shot-token"
OUT = "/downloads/shots"

async def main():
    async with async_playwright() as p:
        b = await p.chromium.launch()
        pg = await b.new_page(viewport={"width": 1180, "height": 820}, device_scale_factor=2)
        await pg.goto(URL, wait_until="load")
        await pg.wait_for_timeout(2500)
        report = {}
        # الشاشات الخمسة: بنضغط على الأيقونة الحقيقية في الشريط
        plan = [("chat", "chat"), ("approvals", "approvals"), ("status", "status"),
                ("ops", "ops"), ("settings", "settings")]
        for name, screen in plan:
            if name == "ops":
                await pg.evaluate("window.show('status')")
                await pg.wait_for_timeout(300)
                await pg.click('#screen-status [data-goto="ops"]')
            else:
                await pg.click(f'#nav button[data-screen="{name}"]')
            await pg.wait_for_timeout(1400)
            m = await pg.evaluate("""() => {
              const on=document.querySelector('.screen.on');
              const sc=on?on.querySelector('.scroll'):null;
              const bar=on?on.querySelector('.bar'):null;
              const rail=document.querySelector('.sidebar');
              return {screen:on?on.id:'-',
                scroll_w: sc?sc.scrollWidth:-1, client_w: sc?sc.clientWidth:-1,
                body_scroll: document.body.scrollWidth, body_client: document.body.clientWidth,
                bar_h: bar?Math.round(bar.getBoundingClientRect().height):-1,
                rail_w: rail?Math.round(rail.getBoundingClientRect().width):-1,
                nav: document.querySelectorAll('#nav button').length,
                nav_text: [...document.querySelectorAll('#nav button')].map(b=>b.textContent.trim())};
            }""")
            report[name] = m
            await pg.screenshot(path=f"{OUT}/{name}.png")
        print(json.dumps(report, ensure_ascii=False, indent=1))
        await b.close()

asyncio.run(main())
