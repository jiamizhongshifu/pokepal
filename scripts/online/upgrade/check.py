"""Prepare a returning family's browser on the previous release, then verify its automatic upgrade."""
import argparse
import json
import inspect
import re
import shutil
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import Error as BrowserError, sync_playwright

from background import background_browser
from active_game import daily_result, play_pending
from gameplay import VoicePlaybackError, play_minigame, progress, read_save, require

HERE = Path(__file__).resolve().parent
FIXTURE = HERE.parents[1] / "tests/fixtures/release-upgrade.json"
CHROME = dict(channel="chrome", viewport={"width": 1000, "height": 800}, locale="zh-CN", timezone_id="Asia/Shanghai")


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, value):
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def artifact_entry(directory, release):
    require(read(directory / "release.json") == release, f"发布包版本与准备记录不符：{directory}")
    html = (directory / "index.html").read_text(encoding="utf-8")
    match = re.search(r'<script\b[^>]*\bsrc="(/assets/main-[^"]+\.js)"', html)
    require(match, f"找不到网页入口脚本：{directory}")
    return match[1]


def live_release(request, origin):
    response = request.get(f"{origin}/release.json?upgrade-test={time.time_ns()}", timeout=10000)
    try:
        require(response.ok, f"读取线上版本失败，HTTP {response.status}")
        return response.json()
    finally:
        response.dispose()


def wait_for_candidate(request, baseline):
    # Do not reconnect the old tab while the public alias still serves the old release.
    deadline = time.monotonic() + 120
    last = None
    while time.monotonic() < deadline:
        try:
            last = live_release(request, baseline["origin"])
        except (BrowserError, ValueError, RuntimeError) as error:
            last = str(error)
        if last == baseline["candidate"]:
            return
        if isinstance(last, dict) and last != baseline["previous"]:
            raise RuntimeError(f"正式站点已切换到另一版本：{last}")
        time.sleep(2)
    raise RuntimeError(f"正式站点尚未确认本次发布，最近一次查询结果：{last}")


def open_parent(page):
    page.locator(".path-tools .parent-btn").press("Enter")
    question = page.locator(".gate-q").inner_text()
    operands = re.match(r"\s*(\d+)\s*\+\s*(\d+)", question)
    require(operands, f"无法识别家长验证题目：{question}")
    keypad = page.locator(".keypad")
    for digit in str(int(operands[1]) + int(operands[2])):
        keypad.get_by_role("button", name=digit, exact=True).click()
    keypad.get_by_role("button", name="确定").click()
    page.locator(".parent-path-summary").wait_for()


def prepare(engine, directory, receipt_path):
    receipt = read(receipt_path)
    origin = receipt["origin"]
    compatibility = receipt["compatibility"]
    previous, candidate = compatibility["production"], receipt["candidate"]
    require(previous["id"] != candidate["id"], "线上已经是此版本，请用原发布验收目录重跑 verify。")
    baseline = dict(origin=origin, previous=previous, candidate=candidate,
                    previousEntry=artifact_entry(Path(compatibility["source"]), previous),
                    candidateEntry=artifact_entry(Path("dist-online"), candidate))
    profile = directory / "previous-profile"
    profile.mkdir()  # Starting a baseline always requires a fresh profile.
    with engine.chromium.launch_persistent_context(profile, **CHROME) as context:
        page = context.pages[0]
        page.goto(origin, wait_until="domcontentloaded")
        page.locator(f'script[src="{baseline["previousEntry"]}"]').wait_for(state="attached")
        for label in ("先看须知", "我是家长，已了解，一起开始", "交给孩子"):
            page.get_by_role("button", name=label, exact=True).click()
        page.locator(".avatar-choice").first.click()
        open_parent(page)
        page.get_by_role("button", name="应用维护").click()
        page.locator('.parent-fold input[type=file][accept="application/json"]').set_input_files(FIXTURE)
        open_parent(page)
        saved = progress(page)
        fixture = read(FIXTURE)
        completed = {key for key, unit in saved["learning"]["units"].items() if unit.get("completedAt")}
        require(completed == set(fixture["learning"]["units"]) and
                set(saved["learning"]["records"]) == set(fixture["learning"]["records"]) and
                [c["id"] for c in saved["captures"]] == [c["id"] for c in fixture["captures"]] and
                saved["stars"] > 0, "上一版未能载入测试存档的课程、词条、伙伴或星星。")
        baseline["progress"] = saved
        page.screenshot(path=directory / "before.png")
        deadline = time.monotonic() + 60
        while not page.evaluate("() => !!navigator.serviceWorker.controller"):
            require(time.monotonic() < deadline, "上一版未能安装网页缓存。")
            page.wait_for_timeout(150)
        live = page.evaluate("""async () => {
          const response = await fetch('/release.json?baseline=' + Date.now(), {
            cache: 'no-store', signal: AbortSignal.timeout(15000)
          });
          if (!response.ok) throw Error('读取上一版发布信息失败');
          return response.json();
        }""")
        require(live == previous, "建立基线时正式站点已经换版。")
        open_cached_previous(context, page, baseline)
    write(directory / "baseline.json", baseline)
    print(f"上一版基线已就绪：{previous['id']}，{len(completed)} 课、{len(saved['captures'])} 位伙伴、{saved['stars']} 颗星。")


def open_cached_previous(context, page, baseline):
    context.set_offline(True)
    page.goto(baseline["origin"], wait_until="domcontentloaded")
    page.locator(".start-go").wait_for()
    page.locator(f'script[src="{baseline["previousEntry"]}"]').wait_for(state="attached")
    require(page.evaluate("() => !!navigator.serviceWorker.controller"), "断网重开时旧版缓存未接管页面。")


def verify_attempt(engine, directory, attempt, baseline, navigations, errors, activity, away_seconds=None):
    # Chrome consumes the old cache during the upgrade. Keep the baseline intact for a repeat run.
    with tempfile.TemporaryDirectory() as temp:
        profile = shutil.copytree(directory / "previous-profile", Path(temp) / "profile")
        launch = (background_browser(engine, profile) if away_seconds is not None
                  else engine.chromium.launch_persistent_context(profile, **CHROME))
        with launch as context:
            context.add_init_script(path=HERE / "observe-voice.browser.js")
            page = context.pages[0]
            responses = []
            page.on("framenavigated", lambda frame: navigations.append(frame.url) if frame == page.main_frame else None)
            page.on("response", lambda r: responses.append(r) if r.ok and "/voice-online/" in r.url else None)
            page.on("pageerror", lambda error: errors.append(str(error)))
            open_cached_previous(context, page, baseline)
            expected = baseline["progress"]
            details = {}
            if activity == "returning":
                context.set_offline(False)
            else:
                expected, details = play_pending(context, page, baseline, responses, activity, attempt, away_seconds)
                write(attempt / "settled.json", {"progress": expected, **details})
            page.locator(f'script[src="{baseline["candidateEntry"]}"]').wait_for(state="attached", timeout=90000)
            page.locator(".start-go").wait_for()
            tried = page.evaluate("() => sessionStorage.getItem('pokepal-auto-update')")
            require(tried == baseline["candidate"]["id"] and
                    any(urlsplit(url).path in ("/release-entry", "/release-entry.html") for url in navigations),
                    "页面未通过自动更新入口打开本次发布。")
            if details:
                require(page.evaluate("() => sessionStorage.getItem('qa-return-to-path')") == details['oldDocument'],
                        "自动换版早于返回学习路线。")
            page.locator(".start-go").press("Enter")
            open_parent(page)
            saved = progress(page)
            write(attempt / "after.json", saved)
            page.screenshot(path=attempt / "after.png")
            differences = [key for key, value in expected.items() if saved.get(key) != value]
            require(not differences, f"升级前后存档不一致：{', '.join(differences)}")
            if details:
                current = read_save(page)
                day = details["settledDaily"]
                if current["daily"]["date"] == day["date"]:
                    require(daily_result(current) == day, "本局结算的当日进度在升级后改变。")
                else:
                    require(any(row["date"] == day["date"] and row["tasksCompleted"] == day["tasksCompleted"]
                                for row in current["history"]), "跨日后找不到本局结算当天的完成次数。")
                voice = details.get("voice")
            else:
                voice = play_minigame(page, responses)
            require(not errors, f"页面脚本报错：{errors}")
            if activity == "returning":
                page.screenshot(path=attempt / "minigame.png")
    return dict(previous=baseline["previous"], candidate=baseline["candidate"],
                courses=sum(bool(unit.get("completedAt")) for unit in saved["learning"]["units"].values()),
                records=len(saved["learning"]["records"]), stars=saved["stars"],
                partners=[c["id"] for c in saved["captures"]], voice=voice,
                navigation=navigations, activity=activity, details=details)


def verify(engine, directory):
    baseline = read(directory / "baseline.json")
    attempt = Path(tempfile.mkdtemp(prefix="verify-", dir=directory))
    print(f"本次验收结果：{attempt}", flush=True)
    activity = "等待上线"
    navigations, errors, reports = [], [], {}
    try:
        api = engine.request.new_context()
        try:
            wait_for_candidate(api, baseline)
        finally:
            api.dispose()
        journeys = (
            ("returning", "重新打开", None), ("practice", "小游戏中更新", None), ("review", "复习中更新", None),
            ("practice", "小游戏切回", 6), ("practice", "小游戏长时间切回", 11 * 60),
            ("review", "复习长时间切回", 11 * 60),
        )
        for game, label, away_seconds in journeys:
            activity = game if away_seconds is None else f"{game}-background-{away_seconds}s"
            target = attempt if activity == "returning" else attempt / activity
            target.mkdir(exist_ok=True)
            navigations, errors = [], []
            result = verify_attempt(engine, directory, target, baseline, navigations, errors, game, away_seconds)
            reports[activity] = result
            if activity != "returning":
                write(target / "passed.json", result)
            print(f"{label}验收通过，升级后有 {result['stars']} 颗星。", flush=True)
        # Keep the original summary fields. A release passes only after all journeys finish.
        write(attempt / "passed.json", {**reports["returning"], "scenarios": reports})
    except Exception as error:
        failure = dict(activity=activity, error=str(error), navigation=navigations, pageErrors=errors)
        if isinstance(error, VoicePlaybackError):
            failure["voice"] = error.evidence
        write(attempt / "failure.json", failure)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    seed = commands.add_parser("prepare")
    seed.add_argument("directory", type=Path)
    seed.add_argument("receipt", type=Path)
    commands.add_parser("verify").add_argument("directory", type=Path)
    args = parser.parse_args()
    with sync_playwright() as engine:
        require('no_defaults' in inspect.signature(engine.chromium.connect_over_cdp).parameters,
                '后台切换验收需要支持 no_defaults 的 Playwright。请按 docs/cloudflare-online.md 安装发布环境。')
        if args.command == "prepare":
            prepare(engine, args.directory, args.receipt)
        else:
            verify(engine, args.directory)


if __name__ == "__main__":
    main()
