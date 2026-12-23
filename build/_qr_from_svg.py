import asyncio, sys
from pathlib import Path
import numpy as np, zxingcpp
from PIL import Image
from playwright.async_api import async_playwright

svg = Path("/tmp/qr_svg.svg").read_text(encoding="utf-8")
Path("/tmp/qr_page.html").write_text(
    "<!doctype html><html><body style='margin:0;background:#fff'>"
    "<div style='width:420px;height:420px'>" + svg.replace('width="', 'width="100%" data-w="')
    + "</div></body></html>", encoding="utf-8")

async def main():
    async with async_playwright() as p:
        b = await p.chromium.launch()
        pg = await b.new_page(viewport={"width": 420, "height": 420})
        await pg.goto("file:///tmp/qr_page.html")
        await pg.wait_for_timeout(300)
        await pg.screenshot(path="/tmp/qr_from_server.png")
        await b.close()

asyncio.run(main())

img = np.array(Image.open("/tmp/qr_from_server.png").convert("L"))
res = zxingcpp.read_barcodes(img)
decoded = res[0].text if res else ""
expected = Path("/tmp/pair_expected.txt").read_text(encoding="utf-8").splitlines()[0]
print("decoded :", decoded)
print("expected:", expected)
print("QR_MATCH:", decoded == expected)
sys.exit(0 if decoded == expected else 1)
