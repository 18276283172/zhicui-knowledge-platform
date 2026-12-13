"""Open the project's persistent XHS browser for manual login."""
import os
import json
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
os.chdir(PROJECT_ROOT)

from playwright.sync_api import sync_playwright
from src.search.browser_profile import BrowserProfileLease
from src.config import get_config
from src.search.searcher import USER_DATA_DIR


def release_web_browser():
    request = Request("http://127.0.0.1:8080/api/browser/release", data=b"{}", headers={"Content-Type": "application/json"})
    try:
        with urlopen(request, timeout=5) as response:
            result = json.load(response)
            if not result.get("released"):
                raise RuntimeError("网页后台没有释放浏览器，请稍后重试登录。")
    except HTTPError as exc:
        if exc.code in (401,403):
            raise RuntimeError('当前为知萃团队版，请登录网页并在当前工作区点击“小红书登录”；各工作区独立保存登录状态。若要使用此脚本登录首个账号的旧个人库，请先停止网页服务。') from exc
        if exc.code == 404:
            return  # A previous server version may still be running.
        try:
            message = json.load(exc).get("error", "网页后台暂时无法释放浏览器。")
        except Exception:
            message = "网页后台暂时无法释放浏览器。"
        raise RuntimeError(message) from exc
    except URLError:
        pass  # Logging in also works when the web server is not running.


def main():
    release_web_browser()
    config = get_config()
    print("即将打开小红书登录浏览器。")
    print("请在浏览器里点击登录，并用手机小红书 App 扫码确认。")
    print("登录完成后回到本窗口按回车，程序会保存登录状态并关闭浏览器。")
    USER_DATA_DIR.mkdir(parents=True, exist_ok=True)
    with BrowserProfileLease(owner="login"), sync_playwright() as pw:
        context = pw.chromium.launch_persistent_context(
            user_data_dir=str(USER_DATA_DIR),
            channel=config.browser_channel,
            headless=False,
            viewport={"width": 1280, "height": 900},
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/125.0.0.0 Safari/537.36"
            ),
            args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
        )
        try:
            page = context.new_page()
            try:
                page.goto("https://www.xiaohongshu.com/explore", wait_until="domcontentloaded", timeout=30000)
            except Exception:
                print("页面加载较慢，可在浏览器中刷新后继续登录。")
            input("完成登录后，在这里按回车结束：")
        except KeyboardInterrupt:
            print("\n正在关闭登录浏览器。")
        finally:
            context.close()
    print("浏览器资料已保存。现在可以回到 http://localhost:8080 使用采集功能。")


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as exc:
        print(str(exc))
        raise SystemExit(1)
