"""Optional browser acceptance test. Uses only a disposable local database."""

import argparse
import tempfile
import threading
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from server import make_server


def verify(browser, url, images):
    first = browser.new_context(viewport={"width": 390, "height": 760}, locale="zh-TW")
    second = browser.new_context(viewport={"width": 390, "height": 760}, locale="zh-TW")
    requests = []
    first.on("request", lambda request: requests.append(request.url))
    try:
        page, other = first.new_page(), second.new_page()
        page.goto(url)
        page.get_by_role("button", name="圓形色卡 領取").click()
        other.goto(url)
        expect(other.get_by_role("button", name="圓形色卡 使用中")).to_be_disabled()
        expect(other.get_by_role("button", name="方形色卡 領取")).to_be_enabled()
        expect(page.get_by_role("button", name="重拍上一張")).to_be_disabled()
        if images:
            images.mkdir(parents=True, exist_ok=True)
            other.screenshot(path=images / "station.png")

        page.get_by_label("暫停傳送").check()
        page.get_by_role("button", name="擷取示意圖").click()
        expect(page.locator("#queue")).to_have_text("待傳 1")
        expect(page.locator("#progress")).to_have_text("0 / 4")
        page.reload()
        expect(page.locator("#queue")).to_have_text("待傳 1")
        expect(page.get_by_role("button", name="歸還色卡")).to_be_disabled()
        if images:
            page.screenshot(path=images / "outbox.png")

        # Commit on the server, then drop the ACK as if the network went away.
        def drop_ack(route):
            response = route.fetch()
            assert response.status == 200
            route.abort("failed")
        page.route("**/api/photo", drop_ack)
        page.get_by_label("暫停傳送").uncheck()
        expect(page.get_by_role("status")).to_contain_text("原圖保留待傳")
        expect(page.locator("#progress")).to_have_text("0 / 4")
        expect(page.locator("#queue")).to_have_text("待傳 1")
        page.unroute("**/api/photo", drop_ack)
        page.get_by_role("button", name="重送暫存").click()
        expect(page.locator("#queue")).to_have_text("待傳 0")
        expect(page.locator("#progress")).to_have_text("1 / 4")
        expect(page.locator("#receipts li")).to_have_count(1)

        page.get_by_role("button", name="重拍上一張").click()
        expect(page.locator("#receipts li").first).to_contain_text("v2")
        expect(page.locator("#receipts li").nth(1)).to_contain_text("v1")
        expect(page.locator("#progress")).to_have_text("1 / 4")
        if images:
            page.screenshot(path=images / "retake.png")
        page.reload()
        expect(page.locator("#progress")).to_have_text("1 / 4")
        page.get_by_role("button", name="歸還色卡").click()
        other.get_by_role("button", name="更新狀態").click()
        other.get_by_role("button", name="圓形色卡 領取").click()
        expect(other.locator("#subject")).to_have_text("圓形色卡")
        expect(other.locator("#progress")).to_have_text("0 / 4")
        assert all(address.startswith(url + "/") for address in requests), "Unexpected external request"
    finally:
        first.close()
        second.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--channel", help="Installed browser channel, for example chrome")
    parser.add_argument("--screenshots", type=Path, help="Save three screenshots to this directory")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp, make_server(Path(tmp) / "demo.sqlite", 0) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(channel=args.channel)
                try:
                    verify(browser, "http://127.0.0.1:" + str(server.server_port), args.screenshots)
                finally:
                    browser.close()
        finally:
            server.shutdown()
            thread.join()
    print("PASS: two browser sessions, exclusive handover, persistent outbox, lost ACK and retake history")


if __name__ == "__main__":
    main()
